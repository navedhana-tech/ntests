from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4

from browser_use.browser.views import BrowserStateSummary
from browser_use.exploration.state_engine import StateEngine
from browser_use.exploration.views import ExplorationConfig, ExplorationSummary
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import ActionTransition, PageState, ValidationStatus, WebsiteIdentity

logger = logging.getLogger(__name__)


class ExplorationRunner:
    """
    Orchestrates website exploration and knowledge ingestion:
    - Ingests pre- and post-action page states
    - Tracks state transitions, element locators, and validation evidence
    - Updates WebsiteKnowledgeStore with discovered workflows
    - Reports exploration coverage and reused paths
    """

    def __init__(
        self,
        knowledge_store: WebsiteKnowledgeStore | None = None,
        config: ExplorationConfig | None = None,
    ):
        self.config = config or ExplorationConfig()
        self.knowledge_store = knowledge_store or WebsiteKnowledgeStore(self.config.storage_dir)
        self.state_engine = StateEngine(self.knowledge_store)

        self._active_run_id: str | None = None
        self._current_website: WebsiteIdentity | None = None
        self._last_state: PageState | None = None
        self._discovered_state_ids: set[str] = set()
        self._reused_transitions_count = 0
        self._failed_actions_count = 0
        self._total_steps = 0

        # Phase 5 Outcome Validation & Provenance Metrics
        self._total_action_attempts = 0
        self._blocked_actions_count = 0
        self._browser_execution_failures_count = 0
        self._unverified_actions_count = 0
        self._observed_state_changes_count = 0
        self._verified_outcomes_count = 0
        self._contradicted_outcomes_count = 0
        self._inconclusive_validations_count = 0
        self._deferred_actions_count = 0

        # Phase 9 Operational Metrics
        self._unique_canonical_ids: set[str] = set()
        self._duplicate_observations_count = 0
        self._replay_steps_attempted = 0
        self._replay_steps_completed = 0
        self._replay_steps_rejected = 0
        self._precondition_rejections: dict[str, int] = {}
        self._policy_violations_count = 0
        self._persistence_failures_count = 0
        self._start_time: float = 0.0

    def start_run(self, origin_or_url: str, task: str) -> str:
        """Starts a tracked exploration run."""
        import time
        self._start_time = time.time()
        self._current_website = self.knowledge_store.get_or_create_website(
            origin_or_url, environment=self.config.environment
        )
        run = self.knowledge_store.start_exploration_run(
            website_id=self._current_website.id,
            task=task,
        )
        self._active_run_id = run.id
        self._last_state = None
        self._discovered_state_ids.clear()
        self._reused_transitions_count = 0
        self._failed_actions_count = 0
        self._total_steps = 0

        self._total_action_attempts = 0
        self._blocked_actions_count = 0
        self._browser_execution_failures_count = 0
        self._unverified_actions_count = 0
        self._observed_state_changes_count = 0
        self._verified_outcomes_count = 0
        self._contradicted_outcomes_count = 0
        self._inconclusive_validations_count = 0
        self._deferred_actions_count = 0

        self._unique_canonical_ids.clear()
        self._duplicate_observations_count = 0
        self._replay_steps_attempted = 0
        self._replay_steps_completed = 0
        self._replay_steps_rejected = 0
        self._precondition_rejections.clear()
        self._policy_violations_count = 0
        self._persistence_failures_count = 0

        logger.info(f"Started Exploration Run {run.id} for website {self._current_website.domain}")
        return run.id

    def record_step_transition(
        self,
        before_state: BrowserStateSummary | dict[str, Any],
        action_type: str,
        action_params: dict[str, Any],
        after_state: BrowserStateSummary | dict[str, Any] | None = None,
        is_success: bool = True,
        error_message: str | None = None,
        tab_id: str | None = None,
        target_tab_id: str | None = None,
        validation_result: Any | None = None,
        target_metadata: dict[str, Any] | None = None,
    ) -> ActionTransition:
        """
        Observes a step transition:
        Maps before_state -> S_src, after_state -> S_target,
        and transactionally records the action transition and validation attempt.
        """
        from browser_use.exploration.views import ValidationOutcome

        _, src_page_state = self.state_engine.observe(before_state, environment=self.config.environment)
        self._discovered_state_ids.add(src_page_state.id)
        src_cid = src_page_state.canonical_id or src_page_state.structural_hash
        if src_cid:
            if src_cid in self._unique_canonical_ids:
                self._duplicate_observations_count += 1
            self._unique_canonical_ids.add(src_cid)

        self._total_steps += 1
        self._total_action_attempts += 1

        tgt_page_state = None
        if after_state is not None and is_success:
            tgt_site, tgt_page_state = self.state_engine.observe(after_state, environment=self.config.environment)
            # If target belongs to an unauthorized different website origin, quarantine target
            if self._current_website and tgt_site.id != self._current_website.id:
                target_domain = getattr(tgt_site, 'domain', '')
                allowed_hosts = getattr(self.config, 'authorized_hostnames', []) or getattr(self.config, 'allowed_domains', [])
                if not any(target_domain.endswith(h) for h in allowed_hosts):
                    logger.warning(
                        f"[ExplorationRunner] Cross-origin navigation to unauthorized website '{target_domain}'. "
                        f"Quarantining target state."
                    )
                    tgt_page_state = None
            if tgt_page_state:
                self._discovered_state_ids.add(tgt_page_state.id)
                tgt_cid = tgt_page_state.canonical_id or tgt_page_state.structural_hash
                if tgt_cid:
                    if tgt_cid in self._unique_canonical_ids:
                        self._duplicate_observations_count += 1
                    self._unique_canonical_ids.add(tgt_cid)

        if not is_success:
            self._failed_actions_count += 1
            self._browser_execution_failures_count += 1

        # Determine transition validation status from validation_result
        transition_val_status = None
        if validation_result is not None:
            # Set target state id on validation_result if not present
            if not getattr(validation_result, 'target_state_id', None) and tgt_page_state:
                validation_result.target_state_id = tgt_page_state.id
            if not getattr(validation_result, 'source_state_id', None):
                validation_result.source_state_id = src_page_state.id
            if not getattr(validation_result, 'run_id', None) and self._active_run_id:
                validation_result.run_id = self._active_run_id

            outcome = getattr(validation_result, 'outcome', None)
            if outcome == ValidationOutcome.OUTCOME_SUPPORTED:
                transition_val_status = ValidationStatus.VALIDATED
                self._verified_outcomes_count += 1
            elif outcome in (ValidationOutcome.EXECUTION_FAILED, ValidationOutcome.OUTCOME_CONTRADICTED):
                transition_val_status = ValidationStatus.FAILED
                if outcome == ValidationOutcome.OUTCOME_CONTRADICTED:
                    self._contradicted_outcomes_count += 1
            elif outcome == ValidationOutcome.STATE_CHANGED:
                transition_val_status = ValidationStatus.UNCERTAIN
                self._observed_state_changes_count += 1
            elif outcome == ValidationOutcome.EXECUTED_UNVERIFIED:
                transition_val_status = ValidationStatus.UNCERTAIN
                self._unverified_actions_count += 1
            elif outcome == ValidationOutcome.VALIDATION_INCONCLUSIVE:
                transition_val_status = ValidationStatus.UNCERTAIN
                self._inconclusive_validations_count += 1
            elif outcome == ValidationOutcome.NOT_ATTEMPTED:
                transition_val_status = ValidationStatus.UNCERTAIN
                self._blocked_actions_count += 1
        else:
            # Default fallback when no validator was passed
            transition_val_status = ValidationStatus.VALIDATED if is_success else ValidationStatus.FAILED

        # Phase 6: Grounded Replay Preconditions
        from browser_use.exploration.preconditions import extract_preconditions_from_source
        from browser_use.exploration.state_identity import CanonicalStateIdentityBuilder

        src_url = getattr(before_state, 'url', None) or (before_state.get('url') if isinstance(before_state, dict) else '') or ''
        src_title = getattr(before_state, 'title', None) or (before_state.get('title') if isinstance(before_state, dict) else '') or ''
        src_elems = self.state_engine.extract_interactive_elements(before_state)
        src_landmarks = self.state_engine.extract_landmarks(getattr(before_state, 'dom_state', None))
        src_canonical = CanonicalStateIdentityBuilder.build(
            url=src_url,
            title=src_title,
            interactive_elements=src_elems,
            landmarks=src_landmarks,
        )

        target_resolution_status = "resolved"
        target_resolution_diagnostic: str | None = None

        resolved_target_meta = dict(target_metadata) if target_metadata else {}
        if not resolved_target_meta:
            if 'index' in action_params:
                target_idx = action_params.get('index')
                matches = [e for e in src_elems if e.get('index') == target_idx]
                if len(matches) == 1:
                    resolved_target_meta = matches[0]
                elif len(matches) > 1:
                    target_resolution_status = "target_ambiguous"
                    target_resolution_diagnostic = f"Multiple elements ({len(matches)}) matched index {target_idx}"
                else:
                    target_resolution_status = "target_not_found"
                    target_resolution_diagnostic = f"Element index {target_idx} not found in live page state (stale index)"
            elif 'selector' in action_params or 'ax_name' in action_params:
                target_sel = action_params.get('selector')
                target_ax = (action_params.get('ax_name') or '').strip().lower()
                matches = []
                for elem in src_elems:
                    if target_sel and target_sel in elem.get('selector_candidates', []):
                        matches.append(elem)
                    elif target_ax and (elem.get('ax_name') or '').strip().lower() == target_ax:
                        matches.append(elem)
                if len(matches) == 1:
                    resolved_target_meta = matches[0]
                elif len(matches) > 1:
                    target_resolution_status = "target_ambiguous"
                    target_resolution_diagnostic = f"Multiple elements ({len(matches)}) matched selector '{target_sel}' / ax_name '{target_ax}'"
                else:
                    target_resolution_status = "target_not_found"
                    target_resolution_diagnostic = f"No element matched selector '{target_sel}' or ax_name '{target_ax}'"
            elif action_type in ('click', 'input', 'input_text', 'select_option'):
                target_resolution_status = "missing_target_metadata"
                target_resolution_diagnostic = f"Action '{action_type}' requires target element but neither index nor selector was provided"

        # Context-aware sanitization of action_params using target metadata
        from browser_use.knowledge.snapshot import sanitize_action_params
        action_params = sanitize_action_params(action_params, target_metadata=resolved_target_meta)

        precond = extract_preconditions_from_source(
            source_canonical=src_canonical,
            action_type=action_type,
            action_params=action_params,
            target_meta=resolved_target_meta,
            source_route=src_page_state.url_route,
        )

        target_elem_id = None
        logical_elem_id = None
        if resolved_target_meta:
            candidate_eids = []
            if resolved_target_meta.get('id'):
                raw_eid = str(resolved_target_meta['id'])
                candidate_eids.append(raw_eid if raw_eid.startswith(src_page_state.id) else f"{src_page_state.id}_{raw_eid}")
            if resolved_target_meta.get('index') is not None:
                candidate_eids.append(f"{src_page_state.id}_elem_{resolved_target_meta['index']}")

            try:
                with self.knowledge_store.db_manager.connection() as conn:
                    cur = conn.execute("PRAGMA table_info(elements);")
                    cols = {r[1] for r in cur.fetchall()}
                    for cid in candidate_eids:
                        cur = conn.execute("SELECT id" + (", logical_element_id" if "logical_element_id" in cols else "") + " FROM elements WHERE id = ?;", (cid,))
                        row = cur.fetchone()
                        if row:
                            target_elem_id = cid
                            if "logical_element_id" in cols and row["logical_element_id"]:
                                logical_elem_id = row["logical_element_id"]
                            break
                    if not target_elem_id and candidate_eids:
                        target_resolution_status = "target_not_persisted"
                        target_resolution_diagnostic = f"Element {candidate_eids} not found in elements table"
            except Exception as e:
                target_elem_id = None
                logical_elem_id = None
                target_resolution_status = "target_resolution_error"
                target_resolution_diagnostic = str(e)
        elif not target_resolution_diagnostic and action_type in ('click', 'input', 'input_text', 'select_option'):
            target_resolution_status = "target_not_found"
            target_resolution_diagnostic = "Target element could not be resolved from action parameters"

        # Determine locator candidate ID if dispatched via known candidate
        locator_cand_id = (
            action_params.get('locator_candidate_id')
            or action_params.get('candidate_id')
            or (resolved_target_meta.get('locator_candidate_id') if isinstance(resolved_target_meta, dict) else None)
        )

        # Determine precondition_status based on resolution and execution status
        if target_resolution_status != "resolved" and action_type in ('click', 'input', 'input_text', 'select_option'):
            effective_precondition_status = target_resolution_status
        elif not is_success:
            effective_precondition_status = 'execution_failed'
        else:
            effective_precondition_status = 'preconditions_satisfied'

        precond_dict = precond.model_dump()
        precond_dict['target_resolution_status'] = target_resolution_status
        if target_resolution_diagnostic:
            precond_dict['target_resolution_diagnostic'] = target_resolution_diagnostic
        precond_dict['logical_element_id'] = logical_elem_id
        precond_dict['element_fingerprint'] = resolved_target_meta.get('element_fingerprint')
        precond_dict['locator_candidate_id'] = locator_cand_id
        precond_dict['action_dispatch_status'] = "dispatched_successfully" if is_success else "dispatch_failed"
        precond_dict['post_action_outcome'] = transition_val_status.value if transition_val_status else "unverified"

        try:
            transition = self.knowledge_store.record_action_transition(
                source_state_id=src_page_state.id,
                target_state_id=tgt_page_state.id if (tgt_page_state and is_success) else None,
                action_type=action_type,
                action_params=action_params,
                target_element_id=target_elem_id,
                logical_element_id=logical_elem_id,
                locator_candidate_id=locator_cand_id,
                is_success=is_success,
                error_message=error_message,
                tab_id=tab_id,
                target_tab_id=target_tab_id,
                validation_status=transition_val_status,
                preconditions=precond_dict,
                precondition_status=effective_precondition_status,
                expected_outcome=getattr(validation_result, 'expected_effect', None) if validation_result else None,
                target_metadata=resolved_target_meta,
            )

            # Persist validation attempt if available
            if validation_result is not None:
                self.knowledge_store.record_validation_attempt(
                    result=validation_result,
                    transition_id=transition.id,
                )
        except Exception as e:
            logger.error(f"[ExplorationRunner] Persistence failure after browser execution: {e}")
            self._failed_actions_count += 1
            self._persistence_failures_count += 1
            transition = ActionTransition(
                id=str(uuid4()),
                source_state_id=src_page_state.id if src_page_state else 'unknown',
                target_state_id=None,
                action_type=action_type,
                action_params=action_params or {},
                target_element_id=target_elem_id,
                logical_element_id=logical_elem_id,
                locator_candidate_id=locator_cand_id,
                validation_status=ValidationStatus.UNCERTAIN,
                success_count=0,
                failure_count=1,
                last_error=f"PERSISTENCE_FAILURE: Action executed in browser but database write failed: {e}",
            )

        self._last_state = tgt_page_state or src_page_state
        return transition

    def finish_run(self, task: str, status: str = 'completed') -> ExplorationSummary:
        if getattr(self, 'memory', None) is not None:
            self.memory.finish_run()
        if self._current_website:
            try:
                self.knowledge_store.vector_index.reindex_website(self._current_website.id)
            except Exception as e:
                logger.warning(f"[ExplorationRunner] Could not update the search index: {e}")
        """Completes the exploration run and returns the summary."""
        if not self._active_run_id or not self._current_website:
            raise ValueError("No active exploration run to finish")

        self.knowledge_store.finish_exploration_run(
            run_id=self._active_run_id,
            discovered_states=len(self._discovered_state_ids),
            reused_transitions=self._reused_transitions_count,
            failed_actions=self._failed_actions_count,
            status=status,
            total_action_attempts=self._total_action_attempts,
            blocked_actions=self._blocked_actions_count,
            browser_execution_failures=self._browser_execution_failures_count,
            unverified_actions=self._unverified_actions_count,
            observed_state_changes=self._observed_state_changes_count,
            verified_outcomes=self._verified_outcomes_count,
            contradicted_outcomes=self._contradicted_outcomes_count,
            inconclusive_validations=self._inconclusive_validations_count,
            deferred_actions=self._deferred_actions_count,
        )

        import time
        total_runtime = time.time() - self._start_time if self._start_time else 0.0

        summary = ExplorationSummary(
            run_id=self._active_run_id,
            website_id=self._current_website.id,
            task=task,
            discovered_states_count=len(self._discovered_state_ids),
            reused_transitions_count=self._reused_transitions_count,
            failed_actions_count=self._failed_actions_count,
            total_steps=self._total_steps,
            status=status,
            storage_path=str(self.knowledge_store.storage_dir),
            discovered_state_ids=list(self._discovered_state_ids),
            total_action_attempts=self._total_action_attempts,
            blocked_actions_count=self._blocked_actions_count,
            browser_execution_failures_count=self._browser_execution_failures_count,
            unverified_actions_count=self._unverified_actions_count,
            observed_state_changes_count=self._observed_state_changes_count,
            verified_outcomes_count=self._verified_outcomes_count,
            contradicted_outcomes_count=self._contradicted_outcomes_count,
            inconclusive_validations_count=self._inconclusive_validations_count,
            deferred_actions_count=self._deferred_actions_count,
            # Phase 9 Operational Metrics
            unique_canonical_states_count=len(self._unique_canonical_ids),
            duplicate_observations_count=self._duplicate_observations_count,
            replay_steps_attempted=self._replay_steps_attempted,
            replay_steps_completed=self._replay_steps_completed,
            replay_steps_rejected=self._replay_steps_rejected,
            precondition_rejections_by_reason=dict(self._precondition_rejections),
            policy_violations_count=self._policy_violations_count,
            persistence_failures_count=self._persistence_failures_count,
            total_runtime_seconds=round(total_runtime, 2),
            average_action_latency_seconds=round(total_runtime / max(1, self._total_action_attempts), 3),
        )

        logger.info(
            f"Finished Exploration Run {summary.run_id}: "
            f"discovered={summary.discovered_states_count} states, steps={summary.total_steps}, "
            f"verified={summary.verified_outcomes_count}, unverified={summary.unverified_actions_count}"
        )
        self._active_run_id = None
        return summary
