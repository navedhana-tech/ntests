from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from browser_use.browser.session import BrowserSession
from browser_use.exploration.preconditions import PreconditionValidationStatus, PreconditionValidator
from browser_use.exploration.safety import ExplorationSafetyGate, SafetyDecisionStatus
from browser_use.exploration.state_engine import StateEngine
from browser_use.exploration.validator import OutcomeValidator
from browser_use.exploration.views import ActionAttempt, ValidationOutcome, ValidationResult
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import ActionTransition, PageState, ValidationStatus

logger = logging.getLogger(__name__)


class WorkflowReplayResult(BaseModel):
    """Result of attempting to replay a previously discovered workflow."""
    success: bool
    steps_executed: int = 0
    final_state_id: str | None = None
    stale_transition_ids: list[str] = Field(default_factory=list)
    failure_reason: str | None = None
    precondition_status: str | None = None

    model_config = ConfigDict(arbitrary_types_allowed=True)


class WorkflowReplayService:
    """
    Safely executes previously validated workflow paths with:
    - Live state pre-validation
    - Dynamic locator resolution with candidate fallbacks
    - Consequential action checks (protecting against unconfirmed submissions)
    - Stale knowledge detection and graceful handoff to incremental exploration
    """

    def __init__(
        self,
        knowledge_store: WebsiteKnowledgeStore,
        state_engine: StateEngine,
        safety_gate: ExplorationSafetyGate | None = None,
    ):
        self.knowledge_store = knowledge_store
        self.state_engine = state_engine
        self.safety_gate = safety_gate or ExplorationSafetyGate()
        self.validator = OutcomeValidator()

    def resolve_locator(
        self,
        candidate_selectors: list[str],
        current_elements: list[dict[str, Any]],
        expected_ax_name: str | None = None,
    ) -> str | None:
        """
        Attempts to resolve an actionable locator:
        1. Checks if primary selector candidate is valid among current elements
        2. Tries alternative candidates
        3. Attempts accessible name (ax_name) match as fallback
        """
        if not candidate_selectors and not expected_ax_name:
            return None

        # 1. Check direct selector match in live elements
        for cand in candidate_selectors:
            for elem in current_elements:
                if cand in elem.get('selector_candidates', []):
                    return cand

        # 2. Check ax_name fallback
        if expected_ax_name:
            expected_lower = expected_ax_name.strip().lower()
            for elem in current_elements:
                elem_ax = (elem.get('ax_name') or '').strip().lower()
                if elem_ax == expected_lower:
                    cands = elem.get('selector_candidates', [])
                    if cands:
                        return cands[0]

        return candidate_selectors[0] if candidate_selectors else None

    async def execute_step(
        self,
        browser_session: BrowserSession,
        transition: ActionTransition,
        current_live_state: dict[str, Any],
        resolved_selector: str | None = None,
    ) -> tuple[bool, str | None]:
        """
        Executes a single step in the workflow safely.
        Returns (success, error_message).
        """
        action_type = transition.action_type
        params = transition.action_params
        if hasattr(current_live_state, 'dom_state') and getattr(current_live_state, 'dom_state', None):
            current_elements = self.state_engine.extract_interactive_elements(current_live_state)
        elif isinstance(current_live_state, dict):
            current_elements = current_live_state.get('interactive_elements', [])
        else:
            current_elements = []

        # Centralized Safety Gate Check immediately before execution
        curr_url = getattr(current_live_state, 'url', None) or (
            current_live_state.get('url') if isinstance(current_live_state, dict) else None
        )
        target_meta = {}
        target_selector = resolved_selector
        if action_type in ('click', 'click_element', 'input', 'type', 'type_text', 'input_text'):
            if not target_selector:
                candidate_selectors = params.get('selector_candidates', [])
                if 'selector' in params and params['selector']:
                    candidate_selectors = [params['selector']] + [c for c in candidate_selectors if c != params['selector']]
                expected_ax = params.get('ax_name')
                target_selector = self.resolve_locator(candidate_selectors, current_elements, expected_ax)
            if target_selector:
                for elem in current_elements:
                    if target_selector in elem.get('selector_candidates', []):
                        target_meta = elem
                        break

        safety_decision = self.safety_gate.evaluate_action(
            action_type=action_type,
            action_params=params,
            target_metadata=target_meta,
            current_url=curr_url,
        )
        if safety_decision.decision != SafetyDecisionStatus.ALLOWED:
            logger.warning(
                f"[WorkflowReplayService] Safety gate stopped action '{action_type}': "
                f"{safety_decision.reason_code} - {safety_decision.rationale}"
            )
            return False, f"Safety Gate {safety_decision.decision.value.upper()} ({safety_decision.reason_code}): {safety_decision.rationale}"

        try:
            # 1. Mocked or custom session handler
            if hasattr(browser_session, 'execute_action'):
                await browser_session.execute_action(action_type, params)
                logger.info(f"Replayed action '{action_type}' with params {params}")
                return True, None

            # 2. Real BrowserSession execution
            import asyncio
            import json

            if action_type in ('navigate', 'go_to_url'):
                url = params.get('url')
                if not url:
                    return False, "Missing 'url' parameter for navigation"
                from browser_use.browser.events import NavigateToUrlEvent
                event = browser_session.event_bus.dispatch(NavigateToUrlEvent(url=url))
                await event
                await event.event_result(raise_if_any=True, raise_if_none=False)
                await asyncio.sleep(0.5)
                logger.info(f"Replayed real navigation to '{url}'")
                return True, None

            elif action_type in ('click', 'click_element'):
                if not target_selector:
                    candidate_selectors = params.get('selector_candidates', [])
                    if 'selector' in params and params['selector']:
                        candidate_selectors = [params['selector']] + [c for c in candidate_selectors if c != params['selector']]
                    expected_ax = params.get('ax_name')
                    target_selector = self.resolve_locator(candidate_selectors, current_elements, expected_ax)
                if not target_selector:
                    return False, f"Could not resolve locator for click action: candidates={params.get('selector_candidates', [])}"

                cdp_session = await browser_session.get_or_create_cdp_session(focus=True)
                js_code = f"""
                (() => {{
                    let matches = [];
                    const sel = {json.dumps(target_selector)};
                    try {{
                        if (sel.startsWith('/') || sel.startsWith('(')) {{
                            let snap = document.evaluate(sel, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
                            for (let i = 0; i < snap.snapshotLength; i++) {{
                                matches.push(snap.snapshotItem(i));
                            }}
                        }} else {{
                            matches = Array.from(document.querySelectorAll(sel));
                        }}
                    }} catch (e) {{
                        try {{
                            let snap = document.evaluate(sel, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
                            for (let i = 0; i < snap.snapshotLength; i++) {{
                                matches.push(snap.snapshotItem(i));
                            }}
                        }} catch (e2) {{}}
                    }}
                    if (matches.length === 0) return {{ success: false, error: 'ELEMENT_NOT_FOUND: ' + sel }};
                    if (matches.length > 1) return {{ success: false, error: 'AMBIGUOUS_TARGET: Found ' + matches.length + ' matching elements for ' + sel }};

                    let el = matches[0];
                    if (!el.isConnected) return {{ success: false, error: 'ELEMENT_DETACHED: Target element is no longer attached to DOM' }};
                    if (el.disabled || el.getAttribute('aria-disabled') === 'true' || (el.closest && el.closest('[disabled]'))) {{
                        return {{ success: false, error: 'ELEMENT_DISABLED: Target element is disabled or has aria-disabled=true' }};
                    }}

                    el.scrollIntoView({{ block: 'center', inline: 'center' }});
                    el.click();
                    return {{ success: true }};
                }})()
                """
                res = await cdp_session.cdp_client.send.Runtime.evaluate(
                    params={'expression': js_code, 'returnByValue': True},
                    session_id=cdp_session.session_id,
                )
                val = res.get('result', {}).get('value', {})
                if not val or not val.get('success'):
                    err = val.get('error', f"Failed to click {target_selector}") if isinstance(val, dict) else f"Failed to click {target_selector}"
                    return False, err
                await asyncio.sleep(0.5)
                logger.info(f"Replayed real click on selector '{target_selector}'")
                return True, None

            elif action_type in ('input', 'type', 'type_text', 'input_text'):
                if not target_selector:
                    candidate_selectors = params.get('selector_candidates', [])
                    if 'selector' in params and params['selector']:
                        candidate_selectors = [params['selector']] + [c for c in candidate_selectors if c != params['selector']]
                    expected_ax = params.get('ax_name')
                    target_selector = self.resolve_locator(candidate_selectors, current_elements, expected_ax)
                text = params.get('text', '')
                if not target_selector:
                    return False, f"Could not resolve locator for input action: candidates={params.get('selector_candidates', [])}"

                cdp_session = await browser_session.get_or_create_cdp_session(focus=True)
                js_code = f"""
                (() => {{
                    let matches = [];
                    const sel = {json.dumps(target_selector)};
                    try {{
                        if (sel.startsWith('/') || sel.startsWith('(')) {{
                            let snap = document.evaluate(sel, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
                            for (let i = 0; i < snap.snapshotLength; i++) {{
                                matches.push(snap.snapshotItem(i));
                            }}
                        }} else {{
                            matches = Array.from(document.querySelectorAll(sel));
                        }}
                    }} catch (e) {{
                        try {{
                            let snap = document.evaluate(sel, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
                            for (let i = 0; i < snap.snapshotLength; i++) {{
                                matches.push(snap.snapshotItem(i));
                            }}
                        }} catch (e2) {{}}
                    }}
                    if (matches.length === 0) return {{ success: false, error: 'ELEMENT_NOT_FOUND: ' + sel }};
                    if (matches.length > 1) return {{ success: false, error: 'AMBIGUOUS_TARGET: Found ' + matches.length + ' matching elements for ' + sel }};

                    let el = matches[0];
                    if (!el.isConnected) return {{ success: false, error: 'ELEMENT_DETACHED: Target element is no longer attached to DOM' }};
                    if (el.disabled || el.getAttribute('aria-disabled') === 'true' || el.readOnly || (el.closest && el.closest('[disabled]'))) {{
                        return {{ success: false, error: 'ELEMENT_DISABLED: Target element is disabled or read-only' }};
                    }}

                    el.focus();
                    el.value = {json.dumps(text)};
                    el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                    el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                    return {{ success: true }};
                }})()
                """
                res = await cdp_session.cdp_client.send.Runtime.evaluate(
                    params={'expression': js_code, 'returnByValue': True},
                    session_id=cdp_session.session_id,
                )
                val = res.get('result', {}).get('value', {})
                if not val or not val.get('success'):
                    err = val.get('error', f"Failed to type into {target_selector}") if isinstance(val, dict) else f"Failed to type into {target_selector}"
                    return False, err
                await asyncio.sleep(0.3)
                logger.info(f"Replayed real text input into '{target_selector}'")
                return True, None

            elif action_type == 'wait':
                secs = params.get('seconds', 1.0)
                await asyncio.sleep(secs)
                return True, None

            else:
                logger.warning(f"Unsupported replay action type: '{action_type}'")
                return False, f"Unsupported replay action type: '{action_type}'"

        except Exception as e:
            logger.warning(f"Replay action '{action_type}' failed: {e}")
            return False, str(e)

    async def replay_workflow(
        self,
        browser_session: BrowserSession,
        workflow_path: list[ActionTransition],
        get_current_browser_state_fn: Any,
    ) -> WorkflowReplayResult:
        """
        Iterates through the workflow path, verifying the browser state before and after each action.
        If validation fails, marks the affected transition as stale and safely stops replay.
        """
        steps_executed = 0
        stale_ids = []

        for step_idx, transition in enumerate(workflow_path):
            current_raw_state = await get_current_browser_state_fn()
            _, current_page_state = self.state_engine.observe(current_raw_state)

            if hasattr(current_raw_state, 'dom_state') and getattr(current_raw_state, 'dom_state', None):
                live_elems = self.state_engine.extract_interactive_elements(current_raw_state)
            elif isinstance(current_raw_state, dict):
                live_elems = current_raw_state.get('interactive_elements', [])
            else:
                live_elems = []

            # 1. Phase 6 Grounded Precondition Validation
            precond_res = PreconditionValidator.validate(
                preconditions_data=transition.preconditions,
                current_live_state=current_raw_state,
                safety_gate=self.safety_gate,
                current_elements=live_elems,
                action_type=transition.action_type,
                action_params=transition.action_params,
            )

            # If target not found immediately, allow a bounded wait policy (max 1 retry)
            # to handle delayed client-side DOM rendering
            if (
                not precond_res.is_satisfied
                and precond_res.status == PreconditionValidationStatus.TARGET_NOT_FOUND
                and getattr(self, 'allow_delayed_target_retry', True)
            ):
                import asyncio
                logger.debug(f"[WorkflowReplayService] Target not found immediately at step {step_idx + 1}. Bounded wait 0.7s for delayed DOM elements.")
                await asyncio.sleep(0.7)
                current_raw_state = await get_current_browser_state_fn()
                _, current_page_state = self.state_engine.observe(current_raw_state)
                if hasattr(current_raw_state, 'dom_state') and getattr(current_raw_state, 'dom_state', None):
                    live_elems = self.state_engine.extract_interactive_elements(current_raw_state)
                elif isinstance(current_raw_state, dict):
                    live_elems = current_raw_state.get('interactive_elements', [])
                else:
                    live_elems = []

                precond_res = PreconditionValidator.validate(
                    preconditions_data=transition.preconditions,
                    current_live_state=current_raw_state,
                    safety_gate=self.safety_gate,
                    current_elements=live_elems,
                    action_type=transition.action_type,
                    action_params=transition.action_params,
                )

            transition.precondition_status = precond_res.status.value

            if not precond_res.is_satisfied:
                reason = f"Precondition failed at step {step_idx + 1} ({precond_res.status.value}: {precond_res.reason_code}): {precond_res.rationale}"
                logger.warning(reason)
                self.knowledge_store.graph.mark_edge_stale(transition.id, error_message=reason)
                stale_ids.append(transition.id)
                return WorkflowReplayResult(
                    success=False,
                    steps_executed=steps_executed,
                    final_state_id=current_page_state.id,
                    stale_transition_ids=stale_ids,
                    failure_reason=reason,
                    precondition_status=precond_res.status.value,
                )

            # Re-observe live URL to verify page has not mutated/navigated before action dispatch
            from browser_use.browser import BrowserSession
            if isinstance(browser_session, BrowserSession):
                target_id = getattr(browser_session, "agent_focus_target_id", None)
                target = browser_session.session_manager.get_target(target_id) if target_id else None
                fresh_url = target.url if target else None
                curr_url = getattr(current_raw_state, 'url', None) or (current_raw_state.get('url') if isinstance(current_raw_state, dict) else "")
                if isinstance(fresh_url, str) and curr_url and fresh_url != curr_url:
                    logger.warning(f"[WorkflowReplayService] Page mutated between validation and dispatch ({curr_url} -> {fresh_url}). Re-evaluating.")
                    fresh_raw = await get_current_browser_state_fn()
                    current_raw_state = fresh_raw
                    _, current_page_state = self.state_engine.observe(current_raw_state)
                    if hasattr(current_raw_state, 'dom_state') and getattr(current_raw_state, 'dom_state', None):
                        live_elems = self.state_engine.extract_interactive_elements(current_raw_state)
                    elif isinstance(current_raw_state, dict):
                        live_elems = current_raw_state.get('interactive_elements', [])
                    precond_res = PreconditionValidator.validate(
                        preconditions_data=transition.preconditions,
                        current_live_state=current_raw_state,
                        safety_gate=self.safety_gate,
                        current_elements=live_elems,
                        action_type=transition.action_type,
                        action_params=transition.action_params,
                    )
                    if not precond_res.is_satisfied:
                        reason = f"Precondition invalidated after DOM mutation ({precond_res.status.value}: {precond_res.reason_code}): {precond_res.rationale}"
                        logger.warning(reason)
                        self.knowledge_store.graph.mark_edge_stale(transition.id, error_message=reason)
                        stale_ids.append(transition.id)
                        return WorkflowReplayResult(
                            success=False,
                            steps_executed=steps_executed,
                            final_state_id=current_page_state.id,
                            stale_transition_ids=stale_ids,
                            failure_reason=reason,
                            precondition_status=precond_res.status.value,
                        )

            # 2. Source State Consistency Check fallback
            if current_page_state.id != transition.source_state_id:
                source_state = self.knowledge_store.get_state_by_id(transition.source_state_id)
                route_matches = bool(source_state and (source_state.url_route == current_page_state.url_route))
                comparison = self.state_engine.compare_states(
                    transition.source_state_id,
                    live_elems,
                )
                if comparison['similarity_ratio'] < 0.6 and not (route_matches and comparison['is_consistent']):
                    reason = f"Precondition failed at step {step_idx + 1}: expected state {transition.source_state_id}, got {current_page_state.id}"
                    logger.warning(reason)
                    self.knowledge_store.graph.mark_edge_stale(transition.id, error_message=reason)
                    stale_ids.append(transition.id)
                    return WorkflowReplayResult(
                        success=False,
                        steps_executed=steps_executed,
                        final_state_id=current_page_state.id,
                        stale_transition_ids=stale_ids,
                        failure_reason=reason,
                        precondition_status=precond_res.status.value,
                    )

            # 3. Execute Step
            success, err = await self.execute_step(
                browser_session,
                transition,
                current_raw_state,
                resolved_selector=precond_res.resolved_target_selector,
            )
            if not success:
                self.knowledge_store.graph.mark_edge_stale(transition.id, error_message=err)
                stale_ids.append(transition.id)
                return WorkflowReplayResult(
                    success=False,
                    steps_executed=steps_executed,
                    final_state_id=current_page_state.id,
                    stale_transition_ids=stale_ids,
                    failure_reason=err,
                )

            # 3. Phase 5: Live Outcome Validation & Evidence Provenance
            post_raw_state = await get_current_browser_state_fn()
            attempt = ActionAttempt(
                source_state_id=transition.source_state_id,
                action_type=transition.action_type,
                action_params=transition.action_params,
                executed=True,
            )
            validation_result = self.validator.validate_action(
                attempt=attempt,
                before_state=current_raw_state,
                after_state=post_raw_state,
                expected_outcome=transition.expected_outcome,
            )
            # Record current validation attempt and resulting evidence independently of history
            if self.knowledge_store:
                try:
                    self.knowledge_store.record_validation_attempt(
                        result=validation_result,
                        transition_id=transition.id,
                    )
                except Exception as ex:
                    logger.warning(f"Could not persist validation attempt for transition {transition.id}: {ex}")

            if validation_result.outcome == ValidationOutcome.OUTCOME_CONTRADICTED:
                fail_reason = f"Replay outcome contradicted: {validation_result.validation_rationale}"
                logger.warning(fail_reason)
                self.knowledge_store.graph.mark_edge_stale(transition.id, error_message=fail_reason)
                stale_ids.append(transition.id)
                _, post_page_state = self.state_engine.observe(post_raw_state)
                return WorkflowReplayResult(
                    success=False,
                    steps_executed=steps_executed,
                    final_state_id=post_page_state.id,
                    stale_transition_ids=stale_ids,
                    failure_reason=fail_reason,
                )

            steps_executed += 1

        # Finished all steps
        final_raw = await get_current_browser_state_fn()
        _, final_page_state = self.state_engine.observe(final_raw)

        return WorkflowReplayResult(
            success=True,
            steps_executed=steps_executed,
            final_state_id=final_page_state.id,
            stale_transition_ids=[],
        )
