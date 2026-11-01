from __future__ import annotations

import asyncio
from urllib.parse import urlparse
import base64
import copy
import inspect
import logging
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from browser_use.agent.service import Agent
from browser_use.agent.views import ActionResult, AgentHistoryList, AgentOutput
from browser_use.tools.registry.views import ActionModel
from browser_use.browser.profile import BrowserProfile
from browser_use.browser.events import FileDownloadedEvent, TargetCrashedEvent
from browser_use.browser.session import BrowserSession
from browser_use.browser.views import BrowserStateSummary
from browser_use.exploration.live_page import (
    ERROR_CAPTURE_SCRIPT,
    LivePageLocators,
    collect_page_evidence,
    focused_field_holds,
)
from browser_use.exploration.planner import ExplorationPlanner
from browser_use.exploration.prompts import load_exploration_system_prompt
from browser_use.exploration.replay import WorkflowReplayService
from browser_use.exploration.runner import ExplorationRunner
from browser_use.exploration.state_engine import StateEngine
from browser_use.exploration.views import (
    ActionAttempt,
    CandidateAction,
    ExplorationConfig,
    ExplorationDecision,
    ExplorationSummary,
    ValidationOutcome,
)
from browser_use.exploration.validator import OutcomeValidator
from browser_use.exploration.precommit import PreCommitNavigationEnforcer
from browser_use.exploration.safety import (
    DomainPolicyConfig,
    ExplorationSafetyGate,
    SafetyDecisionStatus,
    extract_url_components,
)
from browser_use.knowledge.locator_validator import RuntimeLocatorValidator
from browser_use.knowledge.memory_graph import SiteMemory
from browser_use.knowledge.retriever import HybridRAGRetriever
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import ObservationDataset

logger = logging.getLogger(__name__)

# Tools that act on the page. Others (done, write_file, extract, ...) are not state transitions.
UI_ACTION_TYPES = frozenset({
    'click', 'input', 'navigate', 'go_back', 'scroll', 'send_keys',
    'select_dropdown', 'upload_file', 'switch', 'close',
})


class ExplorationInstrumentation(BaseModel):
    """
    Instrumentation tracking knowledge reuse, exploration efficiency, and staleness detection.
    """
    retrieved_knowledge_count: int = 0
    validated_knowledge_count: int = 0
    reused_transitions_count: int = 0
    newly_explored_transitions_count: int = 0
    failed_actions_count: int = 0
    stale_transitions_count: int = 0
    llm_calls_saved: int = 0
    exploration_steps_saved: int = 0
    workflow_replayed: bool = False
    retrieved_candidates: list[dict[str, Any]] = Field(default_factory=list)
    stale_transition_details: list[dict[str, Any]] = Field(default_factory=list)
    exploration_summary: ExplorationSummary | None = None

    # Phase 5 Outcome Validation & Provenance Metrics
    total_action_attempts: int = 0
    blocked_actions_count: int = 0
    browser_execution_failures_count: int = 0
    unverified_actions_count: int = 0
    observed_state_changes_count: int = 0
    verified_outcomes_count: int = 0
    contradicted_outcomes_count: int = 0
    inconclusive_validations_count: int = 0
    deferred_actions_count: int = 0

    model_config = ConfigDict(arbitrary_types_allowed=True)


class PersistentExplorationAgent:
    """
    Backward-compatible orchestration adapter integrating Browser Use Agent with
    the persistent exploration subsystem (Hybrid Vector RAG + Graph RAG + StateEngine + Replay).

    Flow:
    1. Agent receives task & observes initial browser state.
    2. StateEngine extracts canonical PageState and structural fingerprint.
    3. WebsiteKnowledgeStore + HybridRAGRetriever retrieves candidate workflows.
    4. If validated path exists: WorkflowReplayService reuses known transitions (saving LLM calls).
    5. If unknown or stale mismatch detected: falls back seamlessly to LLM exploration.
    6. All observed actions, transitions, and snapshots are persisted into the knowledge store.
    """

    def __init__(
        self,
        task: str,
        llm: Any = None,
        browser_session: BrowserSession | None = None,
        browser_profile: BrowserProfile | None = None,
        knowledge_store: WebsiteKnowledgeStore | None = None,
        config: ExplorationConfig | None = None,
        environment: str = 'production',
        enable_replay: bool = True,
        agent_kwargs: dict[str, Any] | None = None,
        **extra_kwargs: Any,
    ):
        self.task = task
        self.llm = llm
        self.enable_replay = enable_replay
        self.config = config or ExplorationConfig(environment=environment)
        self.environment = self.config.environment
        self.knowledge_store = knowledge_store or WebsiteKnowledgeStore(
            storage_dir=self.config.storage_dir,
            enable_vector=getattr(self.config, 'enable_vector_retrieval', getattr(self.config, 'enable_vector', True)),
        )

        # Phase 4 Safety Gate
        self.domain_policy = DomainPolicyConfig(
            authorized_hostnames=self.config.authorized_hostnames or self.config.allowed_domains,
            authorized_subdomains=self.config.authorized_subdomains,
            allow_all_subdomains=self.config.allow_subdomains,
            allowed_schemes=self.config.allowed_schemes,
            defer_ambiguous_submissions=self.config.defer_ambiguous_submissions,
        )
        # Profile allowances only ever apply away from production
        profile = self.config.site_profile
        if profile and self.environment != 'production':
            self.domain_policy.allowed_action_patterns = list(profile.allowed_action_patterns)
        self.safety_gate = ExplorationSafetyGate(policy=self.domain_policy)

        # Core Subsystems
        self.state_engine = StateEngine(self.knowledge_store)
        self.memory: SiteMemory | None = None
        self._last_action_meta: dict[str, Any] | None = None
        self._last_text_route = ''
        self._last_text_lines: set[str] = set()
        self._api_calls_seen: set[tuple] = set()
        self.retriever = HybridRAGRetriever(self.knowledge_store)
        self.replay_service = WorkflowReplayService(
            self.knowledge_store,
            self.state_engine,
            safety_gate=self.safety_gate,
        )
        self.runner = ExplorationRunner(self.knowledge_store, self.config)
        self.planner = ExplorationPlanner(
            knowledge_store=self.knowledge_store,
            llm=self.llm,
            config=self.config,
            state_engine=self.state_engine,
            safety_gate=self.safety_gate,
            task=self.task,
            target_section=getattr(self.config, 'target_section', None),
        )
        self.candidate_queue = self.planner.queue

        # Browser Session
        if browser_session is not None:
            self.browser_session = browser_session
        else:
            profile = browser_profile or BrowserProfile()
            self.browser_session = BrowserSession(browser_profile=profile)

        # Pre-commit navigation enforcer (Phase 4.1)
        self.precommit_enforcer = PreCommitNavigationEnforcer(
            browser_session=self.browser_session,
            safety_gate=self.safety_gate,
        )

        # Outcome Validator (Phase 5)
        self.validator = OutcomeValidator()
        self.locator_validator = RuntimeLocatorValidator(self.knowledge_store)
        self._tabs_capturing_errors: set[str] = set()
        self._unrecorded_events: list[str] = []
        self._downloaded_this_step = False
        self._popup_messages_recorded = 0
        self._input_value_confirmed = False

        # Instrumentation
        self.instrumentation = ExplorationInstrumentation()

        # Internal state tracking for LLM step exploration
        self._last_step_state: BrowserStateSummary | None = None
        self._acted_state: BrowserStateSummary | None = None  # page the current step's action runs on
        self._current_decision: ExplorationDecision | None = None
        self._extra_agent_kwargs = agent_kwargs or {}
        self._extra_agent_kwargs.update(extra_kwargs)

        self._agent: Agent | None = None

    def _wire_state_capture(self, agent: Agent) -> None:
        """Records the browser state the agent decides on, so its action is attributed to that page."""
        inner_get_next_action = agent._get_next_action

        async def capturing_get_next_action(browser_state_summary: BrowserStateSummary) -> None:
            # The session clears its selector map in place on navigation, so keep our own copy
            acted_state = copy.copy(browser_state_summary)
            if acted_state.dom_state is not None:
                acted_state.dom_state = copy.copy(acted_state.dom_state)
                acted_state.dom_state.selector_map = dict(acted_state.dom_state.selector_map)
            self._acted_state = acted_state
            self._last_step_state = browser_state_summary
            await self._record_page_evidence(acted_state)
            await inner_get_next_action(browser_state_summary)

        agent._get_next_action = capturing_get_next_action

    def _plan_and_expectation(
        self,
        action_type: str,
        elem_index: int | None,
        target_metadata: dict[str, Any],
        source_url: str,
    ) -> tuple[ExplorationDecision | None, str | None]:
        """The planner decision behind this action, if any, and what the action should visibly do."""
        decision = self._current_decision
        if decision is not None:
            planned = (
                decision.candidate.target_element_index == elem_index
                if decision.candidate
                else decision.action_type == action_type
            )
            if planned:
                return decision, decision.expected_observable_effect
        # Chosen by the LLM rather than the planner: the element can still say what to expect
        candidate = CandidateAction(action_type=action_type, source_state_id='', target_metadata=target_metadata)
        return None, self.planner._predict_effect(candidate, source_url)

    def _learn_from_step(self, meta: dict[str, Any] | None, action_type: str, before: Any, after: Any, succeeded: bool) -> None:
        """Compares the page before and after an action, so the graph learns what it did. Must never stop exploration."""
        if self.memory is None or not meta or action_type not in ('click', 'input', 'input_text', 'select_dropdown', 'select_option'):
            return
        try:
            learned = self.memory.record_action(
                meta,
                getattr(before, 'url', '') or '',
                getattr(after, 'url', None),
                self.state_engine.extract_interactive_elements(before),
                self.state_engine.extract_interactive_elements(after) if after is not None else [],
                succeeded,
                action_type,
            )
            self._last_action_meta = meta
            for surprise in learned.surprises:
                logger.info(f'[PersistentExplorationAgent] Surprise: {surprise}')
        except Exception as e:
            logger.warning(f'[PersistentExplorationAgent] Could not learn from this step: {e}')

    def _learn_from_evidence(self, url: str, evidence: dict[str, Any]) -> None:
        """Text and API calls that appeared after an action belong to that action."""
        if self.memory is None:
            return
        try:
            lines = [line.strip() for line in str(evidence.get('text') or '').splitlines() if line.strip()]
            for secret in self._profile_secrets():
                lines = [line.replace(secret, '[REDACTED]') for line in lines]
            route = urlparse(url).path
            meta = self._last_action_meta
            if meta and route == self._last_text_route:
                self.memory.see_messages(meta, [line for line in lines if line not in self._last_text_lines][:20])
            if meta:
                for call in evidence.get('calls') or []:
                    key = (call.get('method'), call.get('url'), call.get('status'))
                    same_site = '.'.join((urlparse(str(call.get('url'))).hostname or '').split('.')[-2:]) == '.'.join((urlparse(url).hostname or '').split('.')[-2:])
                    if key not in self._api_calls_seen and call.get('method') not in ('GET', 'OPTIONS') and same_site:
                        self.memory.see_api_call(meta, str(call.get('method')), str(call.get('url')), call.get('status'))
            self._api_calls_seen.update((c.get('method'), c.get('url'), c.get('status')) for c in evidence.get('calls') or [])
            self._last_text_route, self._last_text_lines = route, set(lines)
            self._last_action_meta = None
        except Exception as e:
            logger.warning(f'[PersistentExplorationAgent] Could not learn from page evidence: {e}')

    def _profile_secrets(self) -> list[str]:
        profile = self.config.site_profile
        if not profile:
            return []
        return [os.environ[name] for name in profile.credentials.values() if os.environ.get(name)]

    async def _record_page_evidence(self, state: BrowserStateSummary) -> None:
        """Saves forms, errors and a first screenshot for this state. Must never stop exploration."""
        try:
            if not state.url.startswith(('http://', 'https://')):
                return
            _, page_state = self.state_engine.observe(state, environment=self.environment)
            page = await self.browser_session.get_current_page()
            if page is None or not page_state.snapshot_path:
                return
            await self._capture_errors_in_current_tab()
            evidence = await collect_page_evidence(page)
            self._learn_from_evidence(state.url, evidence)
            if self.memory is not None:
                self.memory.name_page(state.url, evidence.get('title', ''))

            screenshot_path = None
            snapshot_file = Path(page_state.snapshot_path)
            image_file = snapshot_file.with_suffix('.png')
            if self.config.capture_screenshots and not image_file.exists():
                image_file.write_bytes(base64.b64decode(await page.screenshot()))
                screenshot_path = str(image_file)

            popups = state.closed_popup_messages[self._popup_messages_recorded:]
            events = [f'Dialog: {message}' for message in popups] + self._unrecorded_events
            self.knowledge_store.snapshot_storage.merge_evidence(
                snapshot_file, evidence['forms'], evidence['errors'] + events, screenshot_path,
                page_text=evidence.get('text', ''),
                page_title=evidence.get('title', ''),
                api_calls=evidence.get('calls'),
                load_ms=evidence.get('load_ms'),
                secrets=self._profile_secrets(),
            )
            self._popup_messages_recorded = len(state.closed_popup_messages)
            self._unrecorded_events = []
        except Exception as e:
            logger.warning(f"[PersistentExplorationAgent] Could not record page evidence: {e}")

    async def on_FileDownloadedEvent(self, event: FileDownloadedEvent) -> None:
        self._unrecorded_events.append(f'Download: {event.file_name} ({event.file_size} bytes)')
        self._downloaded_this_step = True

    async def on_TargetCrashedEvent(self, event: TargetCrashedEvent) -> None:
        self._unrecorded_events.append(f'Page crashed: {event.error}')

    def _limit_browser_to_authorized_hosts(self) -> None:
        """Second layer behind the safety gate: browser-use's own URL checks use the same hosts."""
        policy = self.safety_gate.policy
        hosts = list(policy.authorized_hostnames) + list(policy.authorized_subdomains)
        if policy.allow_all_subdomains:
            hosts += [f'*.{host}' for host in policy.authorized_hostnames]
        if hosts:
            self.browser_session.browser_profile.allowed_domains = hosts

    async def _capture_errors_in_current_tab(self) -> None:
        target_id = self.browser_session.agent_focus_target_id
        if target_id and target_id not in self._tabs_capturing_errors:
            self._tabs_capturing_errors.add(target_id)
            await self.browser_session._cdp_add_init_script(ERROR_CAPTURE_SCRIPT)

    async def _validate_target_locators(self, elem_index: int) -> None:
        """Checks the target's locators against the live page while it is still on the source state."""
        try:
            state = self._acted_state
            page = await self.browser_session.get_current_page()
            if state is None or page is None:
                return
            _, page_state = self.state_engine.observe(state, environment=self.environment)
            observation_id = f"{page_state.id}_elem_{elem_index}"
            live_page = LivePageLocators(page, state.url, state.dom_state.selector_map)
            for candidate in self.knowledge_store.get_locator_candidates(observation_id=observation_id):
                await self.locator_validator.validate_candidate(
                    candidate, live_page, expected_url=state.url, state_id=page_state.id
                )
        except Exception as e:
            logger.warning(f"[PersistentExplorationAgent] Could not validate locators: {e}")

    def _wire_planner_to_agent(self, agent: Agent) -> None:
        """Wires the ExplorationPlanner into the Agent's action selection pipeline."""
        original_get_next_action = agent._get_next_action

        async def planner_get_next_action(browser_state_summary: BrowserStateSummary) -> None:
            self._last_step_state = browser_state_summary

            # 1. StateEngine observes canonical page state
            site, current_page_state = self.state_engine.observe(browser_state_summary, environment=self.environment)

            # 2. Plan step using ExplorationPlanner
            decision = await self.planner.plan_step(current_page_state, browser_state_summary)
            self._current_decision = decision

            # 3. Handle stop / queue exhaustion OR step budget terminal step
            is_terminal_step = getattr(agent, 'AgentOutput', None) == getattr(agent, 'DoneAgentOutput', None)
            if decision.should_stop or is_terminal_step:
                stop_reason = decision.stop_reason or ('budget_exhausted' if is_terminal_step else 'completed')
                logger.info(
                    f"[PersistentExplorationAgent] Concluding exploration ({stop_reason}): {decision.rationale}"
                )
                try:
                    done_action = agent.DoneActionModel.model_validate({'done': {'text': f'Exploration stopped: {stop_reason}'}})
                    done_output = agent.DoneAgentOutput(
                        thinking=f'Stopping exploration: {decision.rationale}',
                        evaluation_previous_goal='Exploration finished',
                        memory='Exploration finished or budget reached',
                        next_goal='done',
                        action=[done_action],
                    )
                    agent.state.last_model_output = done_output
                    input_msgs = agent._message_manager.get_messages()
                    await agent._handle_post_llm_processing(browser_state_summary, input_msgs)
                except Exception as e:
                    logger.debug(f"Done output creation fallback: {e}")
                return

            # 4. Handle direct planner navigation / backtrack decisions
            if not decision.candidate and decision.action_type in ('go_back', 'navigate', 'scroll', 'close'):
                action_params = dict(decision.action_params or {})
                try:
                    action_inst = agent.ActionModel(**{decision.action_type: action_params})
                    output_cls = getattr(agent, 'AgentOutput', AgentOutput)
                    model_output = output_cls(
                        thinking=f"Planner ({decision.decision_source}): {decision.rationale}",
                        evaluation_previous_goal="Systematic website exploration",
                        memory=f"Exploration frontier: {decision.action_type} on {getattr(current_page_state, 'url_full', '')}",
                        next_goal=f"Execute {decision.action_type} to continue site exploration",
                        action=[action_inst],
                    )
                    agent.state.last_model_output = model_output
                    input_msgs = agent._message_manager.get_messages()
                    await agent._handle_post_llm_processing(browser_state_summary, input_msgs)
                    return
                except Exception as e:
                    logger.warning(
                        f"[PersistentExplorationAgent] Direct action conversion failed for {decision.action_type}: {e}. Falling back."
                    )

            # 5. If a candidate action is selected
            if decision.candidate:
                cand = decision.candidate
                # Validate candidate still refers to current observed state
                if cand.source_state_id != current_page_state.id:
                    logger.warning(
                        f"[PersistentExplorationAgent] Candidate state mismatch ({cand.source_state_id} vs {current_page_state.id}). Re-extracting."
                    )
                    decision = await self.planner.plan_step(current_page_state, browser_state_summary)
                    self._current_decision = decision
                    cand = decision.candidate

                if cand:
                    # Validate candidate against safety gate before converting to model output
                    cand_decision = self.safety_gate.evaluate_candidate(
                        cand,
                        current_url=getattr(current_page_state, 'url_full', ''),
                    )
                    if cand_decision.decision != SafetyDecisionStatus.ALLOWED:
                        logger.warning(
                            f"[PersistentExplorationAgent] Candidate {cand.candidate_id} ({cand.action_type}) "
                            f"blocked/deferred by safety gate: {cand_decision.reason_code} - {cand_decision.rationale}"
                        )
                        cand.status = 'skipped'
                        self.planner.queue.mark_skipped(cand.candidate_id, reason=cand_decision.reason_code)
                        # Fallback to standard agent action selection
                        await original_get_next_action(browser_state_summary)
                        return

                    action_params = dict(cand.action_params or {})
                    if cand.action_type == 'click' and 'index' not in action_params and cand.target_element_index is not None:
                        action_params['index'] = cand.target_element_index

                    try:
                        action_inst = agent.ActionModel(**{cand.action_type: action_params})
                        output_cls = getattr(agent, 'AgentOutput', AgentOutput)
                        model_output = output_cls(
                            thinking=f"Planner ({decision.decision_source}): {decision.rationale}",
                            evaluation_previous_goal="Systematic website exploration",
                            memory=f"Exploring candidate {cand.candidate_id} on {getattr(current_page_state, 'url_full', '')}",
                            next_goal=f"Execute {cand.action_type} on [{cand.target_element_index}] {cand.label or ''}",
                            action=[action_inst],
                        )
                        agent.state.last_model_output = model_output
                        input_msgs = agent._message_manager.get_messages()
                        await agent._handle_post_llm_processing(browser_state_summary, input_msgs)
                        return
                    except Exception as e:
                        logger.warning(
                            f"[PersistentExplorationAgent] ActionModel conversion failed for {cand.candidate_id}: {e}. Falling back to default get_next_action."
                        )

            # Fallback to standard agent action selection
            await original_get_next_action(browser_state_summary)

        agent._get_next_action = planner_get_next_action

    def _build_agent(self) -> Agent:
        """Instantiates the underlying Browser Use Agent with dedicated exploration prompt and 1-action invariant."""
        combined_kwargs = dict(self._extra_agent_kwargs)

        # 1. Enforce one action per step invariant for systematic exploration
        if 'max_actions_per_step' in combined_kwargs:
            if combined_kwargs['max_actions_per_step'] != 1:
                logger.warning(
                    f"[PersistentExplorationAgent] Requested max_actions_per_step="
                    f"{combined_kwargs['max_actions_per_step']}, but exploration requires "
                    f"exactly one action per observe-validate cycle. Enforcing max_actions_per_step=1."
                )
                combined_kwargs['max_actions_per_step'] = 1
        else:
            combined_kwargs['max_actions_per_step'] = 1

        # 2. Prompt Precedence:
        # Caller explicit override_system_message takes priority.
        # Otherwise, load and supply the dedicated exploration system prompt.
        if combined_kwargs.get('override_system_message') is None:
            base_prompt = load_exploration_system_prompt()
            target_section = getattr(self.config, 'target_section', None)
            if target_section:
                base_prompt += (
                    f"\n\n<target_section_guidance>\n"
                    f"TARGET SECTION FOCUS: '{target_section}'\n"
                    f"You must specifically prioritize navigating to and exploring the '{target_section}' section. "
                    f"Dismiss cookie consent banners on step 1, avoid carousel pagination controls and chatbot popups.\n"
                    f"Do not fill out quote inquiry or contact forms; focus on clicking categories, subcategories, filters, breadcrumbs, and product links.\n"
                    f"</target_section_guidance>"
                )
            combined_kwargs['override_system_message'] = base_prompt

        # 3. Vision Mode Policy (adaptive text-first execution by default)
        vision_mode = getattr(self.config, 'vision_mode', 'adaptive')
        if 'use_vision' not in combined_kwargs:
            combined_kwargs['use_vision'] = (vision_mode == 'always')

        if self.llm is None:
            import os
            from browser_use.llm.openai.chat import ChatOpenAI
            self.llm = ChatOpenAI(
                base_url=os.getenv('OPENAI_BASE_URL', 'http://127.0.0.1:8080/v1'),
                api_key=os.getenv('OPENAI_API_KEY', 'local'),
                model='qwen-local',
            )

        self._agent = Agent(
            task=self.task,
            llm=self.llm,
            browser_session=self.browser_session,
            **combined_kwargs,
        )

        # Wire planner into Agent execution if enabled and not pure LLM mode
        mode = getattr(self.config, 'exploration_mode', 'hybrid')
        if self.config.enable_planner and mode != 'llm':
            self._wire_planner_to_agent(self._agent)
        self._wire_state_capture(self._agent)

        # Wire execution safety boundary immediately before action dispatch
        self._wire_safety_gate_to_agent(self._agent)

        return self._agent

    def _wire_safety_gate_to_agent(self, agent: Agent) -> None:
        """Wraps agent.multi_act with a fail-closed execution safety boundary."""
        original_multi_act = agent.multi_act

        async def safe_multi_act(actions: list[ActionModel]) -> list[ActionResult]:
            curr_url = await agent.browser_session.get_current_page_url()
            results: list[ActionResult] = []

            # Invariant: exactly one action per observe-validate cycle
            if len(actions) > 1:
                logger.warning(
                    f"[PersistentExplorationAgent] multi_act received {len(actions)} actions; "
                    f"clipping to exactly 1 action per exploration cycle."
                )
                actions = actions[:1]

            for i, action in enumerate(actions):
                action_data = action.model_dump(exclude_unset=True) if hasattr(action, 'model_dump') else {}
                action_name = next(iter(action_data.keys())) if action_data else 'unknown'
                action_params = action_data.get(action_name, {}) if isinstance(action_data.get(action_name), dict) else {}

                target_meta: dict[str, Any] = {}
                selector_map = None
                try:
                    if (
                        agent.browser_session._cached_browser_state_summary is not None
                        and agent.browser_session._cached_browser_state_summary.dom_state is not None
                    ):
                        selector_map = agent.browser_session._cached_browser_state_summary.dom_state.selector_map
                        elem_idx = action_params.get('index')
                        if elem_idx is not None:
                            if selector_map is not None and elem_idx not in selector_map:
                                logger.warning(f"[PersistentExplorationAgent] Target element index {elem_idx} not in live page state")
                                return [ActionResult(error=f"STALE_TARGET: Element index {elem_idx} not found in live page state")]
                            node = selector_map.get(elem_idx)
                            if node is not None:
                                target_meta = {
                                    'tag_name': getattr(node, 'tag_name', ''),
                                    'role': getattr(node, 'role', ''),
                                    'text_content': getattr(node, 'text_content', ''),
                                    'ax_name': getattr(node, 'ax_name', ''),
                                    'attributes': getattr(node, 'attributes', {}),
                                }
                                # The real page node keeps its name and text elsewhere, and the gate must read them
                                ax_name = getattr(getattr(node, 'ax_node', None), 'name', None)
                                if isinstance(ax_name, str) and ax_name:
                                    target_meta['ax_name'] = ax_name
                                children_text = node.get_all_children_text() if hasattr(node, 'get_all_children_text') else None
                                if isinstance(children_text, str) and children_text:
                                    target_meta['text_content'] = children_text
                                # Check disabled / detached
                                if target_meta.get('attributes', {}).get('disabled') is not None or target_meta.get('attributes', {}).get('aria-disabled') == 'true':
                                    return [ActionResult(error=f"ELEMENT_DISABLED: Element index {elem_idx} is disabled")]
                except Exception as e:
                    logger.debug(f"Selector map error: {e}")

                decision = self.safety_gate.evaluate_action(
                    action_type=action_name,
                    action_params=action_params,
                    target_metadata=target_meta,
                    current_url=curr_url,
                )

                if decision.decision != SafetyDecisionStatus.ALLOWED:
                    logger.warning(
                        f"[PersistentExplorationAgent] Action '{action_name}' blocked by execution safety gate: "
                        f"{decision.reason_code} - {decision.rationale}"
                    )
                    results.append(
                        ActionResult(
                            error=f"Blocked by safety policy: {decision.reason_code} - {decision.rationale}"
                        )
                    )
                    return results

                if action_params.get('index') is not None:
                    await self._validate_target_locators(action_params['index'])

            self._input_value_confirmed = False
            action_results = await original_multi_act(actions)

            # A single-page app changes its URL a moment after the click, so give a link time to act
            clicked = selector_map.get(action_params.get('index')) if selector_map and action_name == 'click' else None
            if clicked is not None and str(getattr(clicked, 'tag_name', '')).lower() == 'a' and (getattr(clicked, 'attributes', None) or {}).get('href'):
                for _ in range(10):
                    if await agent.browser_session.get_current_page_url() != curr_url:
                        break
                    await asyncio.sleep(0.2)

            # select_dropdown already confirms the chosen option or raises
            if action_name == 'select_dropdown' and action_results and action_results[0].error is None:
                self._input_value_confirmed = True
            if action_name == 'input' and action_results and action_results[0].error is None:
                try:
                    page = await agent.browser_session.get_current_page()
                    if page is not None:
                        self._input_value_confirmed = await focused_field_holds(page, str(action_params.get('text', '')))
                except Exception as e:
                    logger.debug(f"Input value check failed: {e}")

            return action_results

        agent.multi_act = safe_multi_act

    async def run(self, max_steps: int = 100) -> AgentHistoryList:
        """
        Executes the agent task:
        1. Starts browser session & observes current state
        2. Queries HybridRAGRetriever
        3. Attempts replay if validated workflow path exists
        4. If goal not achieved, transitions seamlessly to Agent LLM exploration
        5. Persists all observed transitions and returns execution history.
        """
        # Ensure browser session is active
        await self.browser_session.start()
        # Every click would otherwise pause in case it starts a download; downloads aren't what we're mapping
        self.browser_session.browser_profile.wait_for_download_start = self.config.download_start_wait
        self.browser_session.event_bus.on(FileDownloadedEvent, self.on_FileDownloadedEvent)
        self.browser_session.event_bus.on(TargetCrashedEvent, self.on_TargetCrashedEvent)
        try:
            await self._capture_errors_in_current_tab()
        except Exception as e:
            logger.warning(f"[PersistentExplorationAgent] Console error capture unavailable: {e}")

        # Synchronize authorized hostnames with config
        if self.config.authorized_hostnames:
            self.safety_gate.policy.authorized_hostnames = list(self.config.authorized_hostnames)
        elif self.config.allowed_domains:
            self.safety_gate.policy.authorized_hostnames = list(self.config.allowed_domains)

        if hasattr(self.config, 'defer_ambiguous_submissions'):
            self.safety_gate.policy.defer_ambiguous_submissions = self.config.defer_ambiguous_submissions
        if hasattr(self.config, 'allow_credentials'):
            self.safety_gate.policy.allow_credentials = self.config.allow_credentials or bool(
                self.config.site_profile and self.config.site_profile.credentials and self.environment != 'production'
            )

        # Attach pre-commit navigation enforcement to browser session (Phase 4.1)
        if getattr(self.config, 'enable_precommit', True):
            await self.precommit_enforcer.attach()

        # If on blank page and a URL is found in task, navigate to it first
        import asyncio
        from browser_use.browser.events import NavigateToUrlEvent
        current_url = await self.browser_session.get_current_page_url()
        if not current_url or current_url.startswith('about:blank'):
            import re
            url_match = re.search(r'https?://[^\s<>"\']+', self.task)
            start_url = url_match.group(0) if url_match else None
            if start_url:
                # If no authorized hostnames are configured yet, bootstrap with start_url's hostname
                _, start_host, _, _ = extract_url_components(start_url)
                if not self.safety_gate.policy.authorized_hostnames and start_host:
                    self.safety_gate.policy.authorized_hostnames = [start_host]
                    self.config.authorized_hostnames = [start_host]
                    self.config.allowed_domains = [start_host]

                self._limit_browser_to_authorized_hosts()
                nav_decision = self.safety_gate.validate_url(start_url, action_type='initial_navigation')
                if nav_decision.decision != SafetyDecisionStatus.ALLOWED:
                    logger.warning(
                        f"[PersistentExplorationAgent] Initial auto-navigation to {start_url} blocked by safety gate: "
                        f"{nav_decision.reason_code} - {nav_decision.rationale}"
                    )
                else:
                    logger.info(f"[PersistentExplorationAgent] Initial auto-navigation to {start_url}")
                    nav_ev = self.browser_session.event_bus.dispatch(NavigateToUrlEvent(url=start_url))
                    await nav_ev
                    await nav_ev.event_result(raise_if_any=False, raise_if_none=False)
                    await asyncio.sleep(0.5)

        self.replay_service.state_engine.default_environment = self.environment

        # 1. Observe initial state
        raw_state = await self.browser_session.get_browser_state_summary(include_screenshot=False)
        site, current_page_state = self.state_engine.observe(raw_state, environment=self.environment)
        self.runner.start_run(site.origin, self.task)
        if self.config.use_memory and site.domain:
            self.memory = SiteMemory(self.knowledge_store.storage_dir, site.id)
            self.planner.memory = self.memory
            self.runner.memory = self.memory
        self._last_step_state = raw_state

        # Auto-initialize authorized_hostnames / allowed_domains to starting domain if not explicitly provided
        if not self.safety_gate.policy.authorized_hostnames and site.domain:
            self.safety_gate.policy.authorized_hostnames = [site.domain]
            self.config.authorized_hostnames = [site.domain]
            self.config.allowed_domains = [site.domain]
        self._limit_browser_to_authorized_hosts()

        # 2. Knowledge Retrieval via HybridRAG
        candidates = self.retriever.retrieve(
            task=self.task,
            current_state=current_page_state,
            top_k=5,
        )
        self.instrumentation.retrieved_knowledge_count = len(candidates)
        self.instrumentation.retrieved_candidates = [
            {'target_state_id': c.target_state_id, 'score': c.score, 'path_length': len(c.path)}
            for c in candidates
        ]
        logger.info(
            f"[PersistentExplorationAgent] Retrieved {len(candidates)} knowledge candidates for task '{self.task}'"
        )

        # 3. Knowledge Evaluation & Replay Attempt
        replay_succeeded = False
        if self.enable_replay:
            for candidate in candidates:
                if candidate.path and candidate.score >= 25.0:
                    logger.info(
                        f"[PersistentExplorationAgent] Attempting workflow replay with {len(candidate.path)} steps "
                        f"toward target state {candidate.target_state_id}"
                    )
                    replay_result = await self.replay_service.replay_workflow(
                        browser_session=self.browser_session,
                        workflow_path=candidate.path,
                        get_current_browser_state_fn=lambda: self.browser_session.get_browser_state_summary(include_screenshot=False),
                    )

                    # Track instrumentation
                    self.instrumentation.reused_transitions_count += replay_result.steps_executed
                    self.instrumentation.validated_knowledge_count += replay_result.steps_executed
                    self.instrumentation.llm_calls_saved += replay_result.steps_executed
                    self.instrumentation.exploration_steps_saved += replay_result.steps_executed

                    if replay_result.stale_transition_ids:
                        self.instrumentation.stale_transitions_count += len(replay_result.stale_transition_ids)
                        self.instrumentation.stale_transition_details.append({
                            'transition_ids': replay_result.stale_transition_ids,
                            'reason': replay_result.failure_reason,
                        })

                    if replay_result.success:
                        logger.info(
                            f"[PersistentExplorationAgent] Workflow replay succeeded! Reached state {replay_result.final_state_id} "
                            f"without LLM calls (saved {replay_result.steps_executed} steps)."
                        )
                        replay_succeeded = True
                        self.instrumentation.workflow_replayed = True
                        break
                    else:
                        logger.warning(
                            f"[PersistentExplorationAgent] Workflow replay stopped after {replay_result.steps_executed} steps: "
                            f"{replay_result.failure_reason}. Falling back to LLM exploration."
                        )
                        break

        # A replayed path is one known workflow, not the whole site, so exploration carries on from it
        if replay_succeeded and self.config.stop_after_replay:
            summary = self.runner.finish_run(self.task, status='completed')
            self.instrumentation.exploration_summary = summary
            # Create synthetic history indicating successful replay
            history = AgentHistoryList(history=[])
            return history

        # 4. Fallback: Incremental LLM Exploration with Verified Action-Observation Lifecycle
        logger.info("[PersistentExplorationAgent] Proceeding with Agent LLM exploration...")
        agent = self._build_agent()
        remaining_steps = max(1, max_steps - self.instrumentation.reused_transitions_count)

        recent_state_sigs: list[str] = []
        user_step_start = self._extra_agent_kwargs.get('on_step_start')
        user_step_end = self._extra_agent_kwargs.get('on_step_end')

        async def exploration_step_start(ag: Agent) -> None:
            nonlocal recent_state_sigs
            self._acted_state = None
            self._downloaded_this_step = False
            try:
                curr_url = await self.browser_session.get_current_page_url()
                curr_title = await self.browser_session.get_current_page_title()

                # Adaptive Vision Controller:
                # Fast text-only prompt to LLM by default.
                # Enable screenshot processing only when:
                # - State is repeating / looping (same state visited multiple times)
                # - Consecutive action failures occur
                # - Complex UI / dialog / modal overlay / canvas is present
                vision_mode = getattr(self.config, 'vision_mode', 'off')
                if vision_mode == 'adaptive' and self._last_step_state:
                    site, obs_state = self.state_engine.observe(self._last_step_state, environment=self.environment)
                    state_sig = obs_state.canonical_id or obs_state.id
                    recent_state_sigs.append(state_sig)
                    if len(recent_state_sigs) > 6:
                        recent_state_sigs.pop(0)

                    is_failing = getattr(ag.state, 'consecutive_failures', 0) > 0
                    # Only treat as loop if state repeated >= 3 times AND action failed
                    is_loop = recent_state_sigs.count(state_sig) >= 3 and is_failing
                    ui_ctx = getattr(obs_state, 'ui_context', None)
                    has_modal_failure = bool(
                        ui_ctx and (getattr(ui_ctx, 'active_dialogs', None) or getattr(ui_ctx, 'active_menus', None))
                    ) and is_failing
                    # Only real HTML5 canvas graphics, NEVER ubiquitous SVG icons
                    has_canvas = any(
                        getattr(elem, 'tag_name', '') == 'canvas'
                        for elem in getattr(obs_state, 'interactive_elements', [])
                    )

                    vision_reason = None
                    if is_loop:
                        vision_reason = f"Repeating state loop recovery ({state_sig[:8]})"
                    elif is_failing:
                        vision_reason = "Consecutive action failure recovery"
                    elif has_modal_failure:
                        vision_reason = "Active modal/dialog overlay failure disambiguation"
                    elif has_canvas:
                        vision_reason = "Visual canvas drawing element"

                    if vision_reason:
                        ag.settings.use_vision = True
                        logger.info(
                            f"[PersistentExplorationAgent] 👁️ Adaptive Vision: Enabling screenshot for step {ag.state.n_steps} ({vision_reason})"
                        )
                    else:
                        ag.settings.use_vision = False
                elif vision_mode == 'always':
                    ag.settings.use_vision = True
                elif vision_mode == 'off':
                    ag.settings.use_vision = False

                # Boundary Check 1: Challenge / Anti-bot detection
                challenge_indicators = [
                    'just a moment...', 'attention required!', 'cloudflare', 'hcaptcha',
                    'recaptcha', 'turnstile', 'verify you are human', 'bot detection',
                    'security check', 'challenge-platform'
                ]
                if any(ind in curr_title.lower() or ind in curr_url.lower() for ind in challenge_indicators):
                    if self.config.pause_on_challenge:
                        logger.warning(
                            f"[PersistentExplorationAgent] Anti-bot / CAPTCHA challenge detected on '{curr_url}'. "
                            f"Pausing exploration for human intervention."
                        )
                        ag.state.stopped = True

                # Boundary Check 2: Max States Limit
                if len(self.runner._discovered_state_ids) >= self.config.max_states:
                    logger.info(
                        f"[PersistentExplorationAgent] Max unique states limit ({self.config.max_states}) reached. Stopping exploration."
                    )
                    ag.state.stopped = True

                # Boundary Check 3: Strict Hostname Safety Gate Check
                if curr_url and not curr_url.startswith('about:blank'):
                    url_decision = self.safety_gate.validate_url(curr_url, action_type='observe')
                    if url_decision.decision != SafetyDecisionStatus.ALLOWED:
                        logger.warning(
                            f"[PersistentExplorationAgent] Off-domain boundary reached ({url_decision.normalized_hostname}). "
                            f"Safety gate: {url_decision.reason_code}. Returning to authorized scope."
                        )
                        from browser_use.browser.events import GoBackEvent
                        back_event = self.browser_session.event_bus.dispatch(GoBackEvent())
                        await back_event
                        await back_event.event_result(raise_if_any=False, raise_if_none=False)

            except Exception as e:
                logger.warning(f"Failed pre-step checks: {e}")

            if user_step_start:
                if inspect.iscoroutinefunction(user_step_start):
                    await user_step_start(ag)
                else:
                    user_step_start(ag)

        async def exploration_step_end(ag: Agent) -> None:
            step_source_state = self._acted_state
            try:
                target_state = await self.browser_session.get_browser_state_summary(include_screenshot=False)
                model_output = ag.state.last_model_output
                results = ag.state.last_result or []

                if step_source_state is not None and model_output and model_output.action:
                    actions = model_output.action
                    num_executed_results = len(results)

                    for act_idx, act in enumerate(actions):
                        # Determine actual action execution status
                        if act_idx < num_executed_results:
                            act_result = results[act_idx]
                            is_success = bool(act_result and act_result.error is None)
                            error_msg = act_result.error if act_result else None
                        else:
                            # Action was queued but never executed because prior action aborted step
                            is_success = False
                            error_msg = "Action unexecuted: prior action in multi-action step terminated execution"

                        act_dump = act.model_dump(exclude_unset=True) if hasattr(act, 'model_dump') else {}
                        action_type = next(iter(act_dump.keys()), 'action') if act_dump else 'action'
                        action_params = act_dump.get(action_type, {}) if isinstance(act_dump.get(action_type), dict) else {}

                        if action_type not in UI_ACTION_TYPES:
                            continue

                        src_tab = getattr(step_source_state, 'tabs', [None])[0] if getattr(step_source_state, 'tabs', None) else None
                        tgt_tab = getattr(target_state, 'tabs', [None])[0] if getattr(target_state, 'tabs', None) else None
                        tab_id = getattr(src_tab, 'target_id', None) or getattr(ag.browser_session, 'agent_focus_target_id', None)
                        target_tab_id = getattr(tgt_tab, 'target_id', None) or getattr(ag.browser_session, 'agent_focus_target_id', None)

                        # Determine accurate resulting state:
                        # - If action failed or was never executed: target state is None
                        # - If action succeeded:
                        #   - If this is the last executed action in the step, it reached target_state
                        #   - If this is an intermediate action in a multi-action step, it completed on step_source_state
                        if not is_success:
                            after_state_to_record = None
                        elif act_idx == num_executed_results - 1:
                            after_state_to_record = target_state
                        else:
                            after_state_to_record = step_source_state

                        # Resolve target element metadata from step_source_state
                        resolved_target_meta: dict[str, Any] = {}
                        elem_idx = action_params.get('index')
                        if elem_idx is not None and step_source_state is not None:
                            src_elems = self.state_engine.extract_interactive_elements(step_source_state)
                            for elem in src_elems:
                                if elem.get('index') == elem_idx:
                                    resolved_target_meta = elem
                                    break
                        if not resolved_target_meta and getattr(self, '_current_decision', None) and self._current_decision.candidate:
                            cand_meta = getattr(self._current_decision.candidate, 'target_metadata', {})
                            # Only trust the plan if this action is the one it planned, not an LLM fallback
                            if cand_meta and self._current_decision.candidate.target_element_index == elem_idx:
                                resolved_target_meta = dict(cand_meta)

                        # Sanitize sensitive fields (passwords, tokens) before persistence with context-aware logic
                        from browser_use.knowledge.snapshot import sanitize_action_params
                        safe_action_params = sanitize_action_params(action_params, target_metadata=resolved_target_meta)

                        planned_decision, expected_effect = self._plan_and_expectation(
                            action_type, elem_idx, resolved_target_meta, step_source_state.url
                        )
                        # A link that downloads a file stays on the page, which is not a failed navigation
                        if self._downloaded_this_step:
                            planned_decision, expected_effect = None, None

                        # Phase 5: Deterministic Outcome Validation
                        attempt = ActionAttempt(
                            run_id=self.runner._active_run_id or '',
                            source_state_id='',
                            decision=planned_decision,
                            action_type=action_type,
                            action_params=safe_action_params,
                            candidate_id=(
                                self._current_decision.candidate.candidate_id
                                if self._current_decision and self._current_decision.candidate
                                else None
                            ),
                            executed=is_success or (error_msg is not None),
                            blocked_by_safety=bool(error_msg and error_msg.startswith('Blocked by safety policy')),
                            execution_error=error_msg if not is_success else None,
                        )

                        validation_res = self.validator.validate_action(
                            attempt=attempt,
                            before_state=step_source_state,
                            after_state=after_state_to_record,
                            expected_outcome=expected_effect,
                            input_value_confirmed=action_type in ('input', 'select_dropdown') and self._input_value_confirmed,
                        )

                        self.runner.record_step_transition(
                            before_state=step_source_state,
                            action_type=action_type,
                            action_params=safe_action_params,
                            after_state=after_state_to_record,
                            is_success=is_success,
                            error_message=error_msg,
                            tab_id=str(tab_id) if tab_id else None,
                            target_tab_id=str(target_tab_id) if target_tab_id else None,
                            validation_result=validation_res,
                            target_metadata=resolved_target_meta,
                        )

                        self._learn_from_step(resolved_target_meta, action_type, step_source_state, after_state_to_record, is_success)

                        self.instrumentation.total_action_attempts += 1
                        if validation_res.outcome == ValidationOutcome.OUTCOME_SUPPORTED:
                            self.instrumentation.verified_outcomes_count += 1
                        elif validation_res.outcome == ValidationOutcome.EXECUTED_UNVERIFIED:
                            self.instrumentation.unverified_actions_count += 1
                        elif validation_res.outcome == ValidationOutcome.STATE_CHANGED:
                            self.instrumentation.observed_state_changes_count += 1
                        elif validation_res.outcome == ValidationOutcome.OUTCOME_CONTRADICTED:
                            self.instrumentation.contradicted_outcomes_count += 1
                        elif validation_res.outcome == ValidationOutcome.EXECUTION_FAILED:
                            self.instrumentation.browser_execution_failures_count += 1
                        elif validation_res.outcome == ValidationOutcome.NOT_ATTEMPTED:
                            self.instrumentation.blocked_actions_count += 1
                        elif validation_res.outcome == ValidationOutcome.VALIDATION_INCONCLUSIVE:
                            self.instrumentation.inconclusive_validations_count += 1

                        if is_success:
                            self.instrumentation.newly_explored_transitions_count += 1
                        else:
                            self.instrumentation.failed_actions_count += 1
                            self.instrumentation.stale_transitions_count += 1

                        # Update candidate queue outcome if planned candidate was executed
                        if getattr(self, '_current_decision', None) and self._current_decision.candidate:
                            cand = self._current_decision.candidate
                            is_outcome_success = is_success and validation_res.outcome not in (
                                ValidationOutcome.EXECUTION_FAILED,
                                ValidationOutcome.OUTCOME_CONTRADICTED,
                            )
                            self.planner.record_action_outcome(
                                candidate_id=cand.candidate_id,
                                success=is_outcome_success,
                                error=error_msg or (
                                    validation_res.validation_rationale
                                    if not is_outcome_success
                                    else None
                                ),
                            )
            except Exception as e:
                logger.warning(f"Failed to record post-step transition: {e}")

            if user_step_end:
                if inspect.iscoroutinefunction(user_step_end):
                    await user_step_end(ag)
                else:
                    user_step_end(ag)

        try:
            history = await agent.run(
                max_steps=remaining_steps,
                on_step_start=exploration_step_start,
                on_step_end=exploration_step_end,
            )
            is_planner_stopped = bool(
                getattr(self, '_current_decision', None)
                and self._current_decision.should_stop
            )
            is_success = is_planner_stopped or (history.is_successful() if hasattr(history, 'is_successful') else True)
            summary = self.runner.finish_run(
                self.task,
                status='completed' if is_success else 'failed',
            )
            self.instrumentation.exploration_summary = summary
            return history
        except InterruptedError:
            logger.info("[PersistentExplorationAgent] Exploration interrupted cleanly.")
            is_planned_stop = bool(
                getattr(self, '_current_decision', None)
                and self._current_decision.should_stop
            )
            summary = self.runner.finish_run(
                self.task,
                status='completed' if is_planned_stop else 'interrupted',
            )
            self.instrumentation.exploration_summary = summary
            return getattr(agent, 'history', None)
        except Exception as e:
            self.instrumentation.failed_actions_count += 1
            summary = self.runner.finish_run(self.task, status='failed')
            self.instrumentation.exploration_summary = summary
            raise e

    async def cleanup(self) -> None:
        """
        Cleans up exploration resources, pre-commit interceptors, and underlying browser sessions.
        Ensures CDP sessions and event subscriptions do not leak across runs.
        """
        if hasattr(self, 'precommit_enforcer') and self.precommit_enforcer:
            try:
                await self.precommit_enforcer.detach()
            except Exception as e:
                logger.debug(f"Precommit enforcer detach: {e}")
        if hasattr(self, 'browser_session') and self.browser_session:
            try:
                await self.browser_session.stop()
            except Exception as e:
                logger.debug(f"Browser session stop: {e}")

    def export_dataset(self, file_path: str | Path | None = None, website_id_or_domain: str | None = None) -> ObservationDataset:
        """
        Exports the collected observations for this website as an ObservationDataset.
        If file_path is provided, writes the formatted JSON to disk.
        """
        target_site = website_id_or_domain or (
            self.runner._current_website.id
            if getattr(self, 'runner', None) and getattr(self.runner, '_current_website', None)
            else None
        )
        if file_path:
            self.knowledge_store.export_observation_dataset_json(file_path=file_path, website_id_or_domain=target_site)
        return self.knowledge_store.export_observation_dataset(website_id_or_domain=target_site)


# Backward compatibility alias
ExplorationAgentAdapter = PersistentExplorationAgent

