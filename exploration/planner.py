from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any
from urllib.parse import urldefrag, urljoin, urlparse
from uuid import uuid4

from browser_use.browser.views import BrowserStateSummary
from browser_use.exploration.safety import ExplorationSafetyGate, SafetyDecisionStatus
from browser_use.exploration.state_engine import StateEngine
from browser_use.exploration.views import (
    CandidateAction,
    CandidateQueueState,
    ExplorationConfig,
    ExplorationDecision,
)
from pydantic import BaseModel

from browser_use.knowledge.flows import default_order, known_flows, mark_flow_done, planning_prompt, possible_flows
from browser_use.knowledge.memory_graph import component_id, page_type_of
from browser_use.llm.messages import UserMessage
from browser_use.knowledge.identity import assign_element_fingerprints
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import ActionTransition, ElementDescriptor, PageState

logger = logging.getLogger(__name__)

# Whole words only ("display" is not "pay"). The safety gate covers phrases like "place order".
CONSEQUENTIAL_LABEL = re.compile(
    r'\b(purchase|checkout|pay|payment|delete|remove|buy|billing|terminate)\b|delete_account|credit_card'
)
REAL_CONTROL_TAGS = {'a', 'button', 'input', 'select', 'textarea', 'summary', 'label', 'details', 'option'}
REAL_CONTROL_ROLES = {'button', 'link', 'tab', 'checkbox', 'radio', 'switch', 'combobox', 'menuitem', 'option', 'searchbox', 'textbox', 'slider'}
MAX_OPTIONAL_CONTROLS_PER_ROUTE = 6
MAX_RETURNS_TO_STATE = 1
MAX_ATTEMPTS_PER_CONTROL = 1
MAX_SCROLLS_PER_ROUTE = 5
# Following these ends the logged-in session and with it everything reachable behind login
SESSION_ENDING_LABEL = re.compile(r'\b(log ?out|sign ?out)\b')
MAX_FRONTIER_URLS_PER_TEMPLATE = 3
_URL_ID_SEGMENT = re.compile(r'^(\d+|[0-9a-f]{8,}|[0-9a-f-]{36}|(?=.*\d)[0-9a-z]{16,})$', re.IGNORECASE)


class CandidateActionQueue:
    """
    In-memory candidate action queue for systematic website exploration.
    Maintains prioritization, deduplication, and execution tracking across page states.
    """

    def __init__(self):
        self._queue: list[CandidateAction] = []
        self._by_id: dict[str, CandidateAction] = {}
        self._seen_signatures: dict[str, CandidateAction] = {}
        self._current_state_id: str | None = None
        self._state_history: list[str] = []

    def set_state(self, state_id: str) -> None:
        """Sets the current state context for the queue."""
        self._current_state_id = state_id
        if state_id and (not self._state_history or self._state_history[-1] != state_id):
            self._state_history.append(state_id)

    def _compute_signature(self, candidate: CandidateAction) -> str:
        """Computes a stable deduplication signature for an action."""
        target_ref = (
            candidate.element_fingerprint
            or (str(candidate.target_element_id) if candidate.target_element_id else str(candidate.target_element_index))
        )
        norm_label = (candidate.label or '').strip().lower()
        state_key = candidate.source_canonical_id or candidate.source_state_id
        return f"{state_key}:{candidate.action_type}:{target_ref}:{norm_label}"

    def enqueue(self, candidates: list[CandidateAction]) -> int:
        """
        Enqueues candidate actions, skipping duplicates.
        Returns the number of newly added candidates.
        """
        added_count = 0
        for cand in candidates:
            sig = self._compute_signature(cand)
            known = self._seen_signatures.get(sig) or self._by_id.get(cand.candidate_id)
            if known:
                # Same control on a new render: a pending candidate must act on the live index
                if known.status == 'pending':
                    known.target_element_index = cand.target_element_index
                    known.target_element_id = cand.target_element_id
                    known.action_params = cand.action_params
                    known.target_metadata = cand.target_metadata
                    known.source_state_id = cand.source_state_id
                continue

            self._seen_signatures[sig] = cand
            self._by_id[cand.candidate_id] = cand
            self._queue.append(cand)
            added_count += 1

        self._sort_queue()
        return added_count

    def _sort_queue(self) -> None:
        """Sorts queue by priority_score descending, with deterministic tie-breaking."""
        self._queue.sort(
            key=lambda c: (
                c.priority_score,
                -(c.target_element_index if c.target_element_index is not None else 999999),
                c.candidate_id,
            ),
            reverse=True,
        )

    def get_next_candidate(self, state_id: str | None = None) -> CandidateAction | None:
        """Returns the highest priority pending candidate, optionally filtered by state."""
        for cand in self._queue:
            if cand.status == 'pending':
                if state_id is None or cand.source_state_id == state_id:
                    return cand
        return None

    def mark_selected(self, candidate_id: str) -> None:
        """Marks a candidate as selected for execution."""
        if candidate_id in self._by_id:
            self._by_id[candidate_id].status = 'selected'

    def mark_executed(self, candidate_id: str, success: bool, error: str | None = None) -> None:
        """Updates candidate status after execution."""
        if candidate_id in self._by_id:
            cand = self._by_id[candidate_id]
            cand.status = 'completed' if success else 'failed'
            if error:
                cand.score_reasons.append(f"Execution error: {error}")

    def mark_skipped(self, candidate_id: str, reason: str | None = None) -> None:
        """Marks a candidate as skipped or deferred."""
        if candidate_id in self._by_id:
            cand = self._by_id[candidate_id]
            cand.status = 'skipped'
            if reason:
                cand.score_reasons.append(f"Skipped: {reason}")

    def get_pending_candidates(self, state_id: str | None = None) -> list[CandidateAction]:
        """Returns all pending candidates, optionally filtered by state."""
        return [
            c for c in self._queue
            if c.status == 'pending' and (state_id is None or c.source_state_id == state_id)
        ]

    def is_exhausted(self, state_id: str | None = None) -> bool:
        """Checks if there are no remaining pending candidates."""
        return len(self.get_pending_candidates(state_id)) == 0

    def get_state(self, state_id: str | None = None) -> CandidateQueueState:
        """Summarizes queue status metrics, optionally filtered by state_id."""
        cands = [c for c in self._queue if state_id is None or c.source_state_id == state_id]
        pending = sum(1 for c in cands if c.status == 'pending')
        completed = sum(1 for c in cands if c.status == 'completed')
        failed = sum(1 for c in cands if c.status == 'failed')
        skipped = sum(1 for c in cands if c.status == 'skipped')
        return CandidateQueueState(
            total_candidates=len(cands),
            pending_count=pending,
            completed_count=completed,
            failed_count=failed,
            skipped_count=skipped,
            current_source_state_id=state_id or self._current_state_id,
            is_exhausted=pending == 0,
        )

    get_queue_state = get_state

    def clear(self) -> None:
        """Resets the queue completely."""
        self._queue.clear()
        self._by_id.clear()
        self._seen_signatures.clear()
        self._current_state_id = None
        self._state_history.clear()


class FlowChoice(BaseModel):
    purpose: str
    main_flows: list[str]
    best_flows: list[str]


class ExplorationPlanner:
    """
    Deterministic-first, LLM-assisted exploration planner.
    Extracts candidate actions from page state, deduplicates against history,
    scores candidates deterministically, and uses LLM assistance for ambiguous choices.
    """

    def __init__(
        self,
        knowledge_store: WebsiteKnowledgeStore,
        llm: Any = None,
        config: ExplorationConfig | None = None,
        state_engine: StateEngine | None = None,
        safety_gate: ExplorationSafetyGate | None = None,
        task: str = '',
        target_section: str | None = None,
    ):
        self.knowledge_store = knowledge_store
        self.llm = llm
        self.config = config or ExplorationConfig()
        self.state_engine = state_engine or StateEngine(self.knowledge_store)
        self.safety_gate = safety_gate or ExplorationSafetyGate()
        self.queue = CandidateActionQueue()
        self.url_frontier: list[str] = []
        self.visited_urls: set[str] = set()
        self.task = task or getattr(self.config, 'task', '')
        self.target_section = target_section or getattr(self.config, 'target_section', None)
        self.cookie_action_taken: bool = False
        self.state_urls: dict[str, str] = {}
        self.returns_to_state: dict[str, int] = {}
        self.template_samples: dict[str, set[str]] = {}
        self.scrolls_on_route: dict[str, int] = {}
        self.pixels_below: int = 0
        self.llm_consulted_routes: set[str] = set()
        self.steps_planned: int = 0
        self.closable_tab_id: str | None = None
        self.llm_answers: dict[tuple[str, tuple[str, ...]], str] = {}
        self.control_attempts: dict[tuple[str, str], int] = {}
        self.memory: Any = None
        self.used_this_run: set[str | None] = set()
        self.missions: list[Any] = []
        self.active_mission: Any = None
        self.mission_step = 0
        self.mission_navigated = False
        self.memory_seeded = False
        self.deferred_noise: dict[str, CandidateAction] = {}
        self.optional_controls_used: dict[str, int] = {}
        self.scroll_controls: dict[str, int] = {}
        self.fruitless_scrolls: dict[str, int] = {}
        self.noise_given_a_turn: set[str] = set()

    def generate_candidate_id(
        self,
        source_state_id: str,
        action_type: str,
        element_key: str,
        label: str = '',
    ) -> str:
        """Generates a stable, reproducible candidate ID."""
        norm_label = (label or '').strip().lower()
        key = f"{source_state_id}:{action_type}:{element_key}:{norm_label}".encode('utf-8')
        digest = hashlib.sha256(key).hexdigest()[:12]
        return f"cand_{digest}"

    _generate_candidate_id = generate_candidate_id

    def extract_candidates(
        self,
        source_state_id: str,
        elements: list[dict[str, Any]] | list[ElementDescriptor],
        source_canonical_id: str | None = None,
    ) -> list[CandidateAction]:
        """
        Extracts candidate actions from a list of interactive element descriptors.
        Assigns stable candidate IDs and extracts target metadata.
        """
        candidates: list[CandidateAction] = []
        elem_dicts: list[dict[str, Any]] = []

        for elem in elements:
            if isinstance(elem, ElementDescriptor):
                elem_dict = {
                    'id': elem.id,
                    'tag_name': elem.tag_name,
                    'role': elem.role,
                    'ax_name': elem.ax_name,
                    'text_content': elem.text_content,
                    'selector_candidates': elem.selector_candidates,
                    'attributes': elem.attributes,
                    'is_interactive': elem.is_interactive,
                }
            else:
                elem_dict = dict(elem)
            elem_dicts.append(elem_dict)

        if any('element_fingerprint' not in e for e in elem_dicts):
            assign_element_fingerprints(elem_dicts)

        for idx, elem_dict in enumerate(elem_dicts):
            if not elem_dict.get('is_interactive', True):
                continue

            elem_id = elem_dict.get('id') or f"elem_{idx}"
            tag_name = (elem_dict.get('tag_name') or '').lower()
            role = (elem_dict.get('role') or '').lower()
            ax_name = elem_dict.get('ax_name') or ''
            text_content = elem_dict.get('text_content') or ''
            label = ax_name.strip() or text_content.strip() or elem_id
            attrs = elem_dict.get('attributes') or {}
            if tag_name in ('html', 'body'):
                continue

            # Determine action type
            input_type = str(attrs.get('type') or '').lower()
            action_type = 'click'
            if (
                tag_name in ('input', 'textarea') or role in ('textbox', 'searchbox')
            ) and input_type not in ('submit', 'button', 'reset', 'image', 'checkbox', 'radio'):
                action_type = 'input'
            elif role in ('combobox', 'dropdown') or tag_name == 'select':
                action_type = 'click'
            unselected = [o['text'] for o in (elem_dict.get('options') or []) if o['text'] and not o['selected']]
            if tag_name == 'select' and unselected:
                action_type = 'select_dropdown'

            # Parse index if available
            element_index = None
            if 'index' in elem_dict and isinstance(elem_dict['index'], int):
                element_index = elem_dict['index']
            else:
                # Try parsing from id like elem_5
                idx_match = re.search(r'(\d+)$', str(elem_id))
                if idx_match:
                    try:
                        element_index = int(idx_match.group(1))
                    except ValueError:
                        element_index = idx
                else:
                    element_index = idx

            # Primary selector candidate
            selector_candidates = elem_dict.get('selector_candidates') or []
            primary_selector = selector_candidates[0] if selector_candidates else None

            candidate_id = self._generate_candidate_id(
                source_state_id=source_state_id,
                action_type=action_type,
                element_key=elem_dict['element_fingerprint'],
            )

            action_params: dict[str, Any] = {}
            if action_type == 'select_dropdown':
                action_params['text'] = unselected[0]
            if action_type == 'input':
                lbl_lower = (label or '').lower()
                placeholder = str(attrs.get('placeholder', '')).lower()
                name_attr = str(attrs.get('name', '')).lower()
                id_attr = str(attrs.get('id', '')).lower()
                combined_meta = f"{lbl_lower} {placeholder} {name_attr} {id_attr}"

                profile = self.config.site_profile
                profile_value = profile.value_for(combined_meta) if profile else None

                if profile_value is not None:
                    action_params['text'] = profile_value
                elif input_type == 'password' or 'password' in combined_meta or 'secret' in combined_meta:
                    # Never guess a credential on someone's site; a site profile can supply one
                    continue
                elif input_type == 'email' or 'email' in combined_meta:
                    action_params['text'] = 'testuser@example.com'
                elif 'phone' in combined_meta or 'tel' in combined_meta or input_type == 'tel':
                    action_params['text'] = '1234567890'
                elif 'user' in combined_meta or 'username' in combined_meta:
                    action_params['text'] = 'testuser'
                elif 'search' in combined_meta or elem_dict.get('role') == 'searchbox':
                    action_params['text'] = 'test search'
                elif input_type == 'number' or 'age' in combined_meta or 'quantity' in combined_meta:
                    action_params['text'] = '1'
                elif input_type == 'date' or 'date' in combined_meta:
                    action_params['text'] = '2026-01-01'
                elif input_type == 'url' or 'website' in combined_meta:
                    action_params['text'] = 'https://example.com'
                else:
                    action_params['text'] = 'test input'
            if element_index is not None:
                action_params['index'] = element_index

            cand = CandidateAction(
                candidate_id=candidate_id,
                action_type=action_type,
                action_params=action_params,
                target_element_id=str(elem_id),
                target_element_selector=primary_selector,
                target_element_index=element_index,
                element_fingerprint=elem_dict['element_fingerprint'],
                label=label[:150] if label else None,
                source_state_id=source_state_id,
                source_canonical_id=source_canonical_id,
                target_metadata=elem_dict,
                origin='deterministic_extraction',
                status='pending',
            )
            candidates.append(cand)

        return candidates

    def score_candidate(
        self,
        candidate: CandidateAction,
        past_transitions: list[ActionTransition],
    ) -> float:
        """
        Calculates a deterministic priority score and explains the scoring factors.
        """
        score = 30.0
        reasons: list[str] = []

        tag_name = (candidate.target_metadata.get('tag_name') or '').lower()
        role = (candidate.target_metadata.get('role') or '').lower()
        label = (candidate.label or '').lower()
        attrs = candidate.target_metadata.get('attributes') or {}
        attr_class = str(attrs.get('class') or '').lower()

        # 1. Base Category Scoring
        input_type = str(attrs.get('type') or '').lower()
        if role in ('navigation', 'menu', 'menubar', 'tab') or tag_name in ('nav', 'menu') or 'nav' in attr_class:
            score = 90.0
            reasons.append("Tier 1: Primary navigation or menu structure (+90)")
        elif role in ('search', 'searchbox') or 'search' in label or 'filter' in label:
            score = 80.0
            reasons.append("Tier 2: Search or filtering control (+80)")
        elif role in ('button', 'link') or tag_name in ('button', 'a') or input_type in ('submit', 'button'):
            score = 70.0
            reasons.append("Tier 3: Primary interactive button or link (+70)")
        elif tag_name in ('input', 'textarea', 'form') or role in ('textbox', 'checkbox', 'radio'):
            score = 60.0
            reasons.append("Tier 4: Form input or data entry field (+60)")
        elif tag_name == 'footer' or any(k in label for k in ('privacy', 'terms', 'copyright', 'contact')):
            score = 40.0
            reasons.append("Tier 5: Secondary/footer navigation (+40)")
        else:
            score = 30.0
            reasons.append("Tier 6: General interactive element (+30)")

        # Penalize non-interactive container elements (e.g. root div, body wrappers)
        elem_raw_id = str(attrs.get('id') or candidate.target_metadata.get('id') or '').lower()
        if tag_name in ('div', 'section', 'article', 'main', 'header', 'footer', 'body') and role not in (
            'button', 'link', 'menuitem', 'tab', 'checkbox', 'radio', 'combobox', 'option'
        ):
            if elem_raw_id in ('root', 'app', '__next') or len(candidate.target_metadata.get('text_content') or '') > 100:
                score -= 80.0
                reasons.append("Penalty: High-level layout container / root element (-80)")
            else:
                score -= 40.0
                reasons.append("Penalty: Non-semantic container element (-40)")

        # Penalize clicking native <select> directly to avoid Playwright click crashes
        if tag_name == 'select' and candidate.action_type == 'click':
            score -= 30.0
            reasons.append("Penalty: Native select element container (-30)")

        # Penalize carousel / slider controls (prevent alternating next/previous slide loops)
        is_carousel = any(kw in label for kw in (
            'next slide', 'previous slide', 'show slide', 'slide 1 of', 'slide 2 of',
            'next item', 'previous item', 'carousel', 'swiper'
        )) or (
            label in ('next', 'prev', 'previous', '‹', '›', '«', '»') and any(
                k in attr_class or k in elem_raw_id for k in ('slider', 'carousel', 'swiper', 'slick', 'splide', 'banner', 'slides')
            )
        ) or any(k in attr_class for k in ('swiper-button', 'slick-arrow', 'carousel-control', 'splide__arrow'))
        if is_carousel:
            score -= 60.0
            reasons.append("Penalty: Carousel/slider pagination trap (-60)")

        # Penalize floating chatbot / support widgets (prevent getting stuck in floating dialogs)
        is_chatbot = any(kw in label for kw in (
            'open chatbot', 'chat window', 'live chat', 'chat with us', 'start chat',
            'help widget', 'message us', 'ask a question'
        )) or any(
            kw in attr_class or kw in elem_raw_id for k in (
                'tidio', 'intercom', 'zendesk', 'crisp', 'chatbot', 'livechat', 'chat-widget'
            ) for kw in (k,)
        )
        if is_chatbot:
            score -= 60.0
            reasons.append("Penalty: Floating chatbot / widget trap (-60)")

        # Cookie banner and consent modal management
        cookie_keywords = ('cookie', 'consent', 'preferences', 'gdpr', 'privacy policy')
        is_cookie_related = any(kw in label for kw in cookie_keywords) or any(
            kw in attr_class or kw in elem_raw_id for kw in ('cookie', 'consent', 'onetrust', 'cc-banner', 'cookie-banner')
        )
        if is_cookie_related:
            if self.cookie_action_taken:
                score -= 90.0
                reasons.append("Penalty: Cookie banner already resolved (-90)")
            else:
                if any(kw in label for kw in ('accept all', 'accept cookies', 'allow all', 'agree', 'reject all', 'accept')):
                    score = 95.0
                    reasons.append("High Priority: Dismiss initial cookie consent banner (+95)")
                elif any(kw in label for kw in ('customize', 'preferences', 'consent preferences', 'cookie settings', 'manage')):
                    score -= 70.0
                    reasons.append("Penalty: Secondary cookie settings modal trap (-70)")

        # Catalog & primary navigation routes
        href = str(attrs.get('href') or '').lower()
        if (tag_name == 'a' or role in ('link', 'menuitem', 'tab')) and not is_carousel and not is_chatbot and not is_cookie_related:
            catalog_indicators = (
                '/collection', '/category', '/product', '/shop', '/catalog',
                '/item', '/pages/', '/tiles', '/wall', '/floor', '/department'
            )
            catalog_labels = (
                'shop', 'catalog', 'collection', 'category', 'tiles', 'wall',
                'floor', 'bathroom', 'kitchen', 'outdoor', 'products', 'browse', 'range'
            )
            if any(ind in href for ind in catalog_indicators) or any(lbl in label for lbl in catalog_labels):
                score = max(score, 90.0)
                reasons.append("Tier 1: Key catalog/navigation route (+90)")

        # Target Section Specific Boosting
        if self.target_section:
            section_clean = self.target_section.lower().strip()
            section_tokens = [tok for tok in re.split(r'[\s,_-]+', section_clean) if len(tok) >= 3]
            matches_section = any(tok in label or tok in href for tok in section_tokens)
            if matches_section:
                score += 85.0
                reasons.append(f"Target Section Match: '{self.target_section}' (+85)")
            elif href and any(kw in href for kw in ('/collection', '/category', '/product', '/shop', '/catalog')):
                pass
            else:
                score -= 30.0
                reasons.append(f"Deprioritized: Outside target section '{self.target_section}' (-30)")

        if candidate.target_metadata.get('is_next_page'):
            score = max(score, 88.0)
            reasons.append("Detected next-page control (+88)")

        if SESSION_ENDING_LABEL.search(label):
            score -= 200.0
            reasons.append("Penalty: Ends the logged-in session (-200)")

        # 2. Consequential / Destructive Action Guard (Safety Gate + Keywords)
        safety_decision = None
        if self.safety_gate:
            safety_decision = self.safety_gate.evaluate_action(
                action_type=candidate.action_type,
                action_params=candidate.action_params,
                target_metadata=candidate.target_metadata,
                current_url=self.state_urls.get(candidate.source_state_id),
                candidate_id=candidate.candidate_id,
            )

        if safety_decision and safety_decision.decision == SafetyDecisionStatus.BLOCKED:
            score -= 100.0
            candidate.status = 'skipped'
            reasons.append(f"Penalty: Matches consequential keyword or safety gate blocked ({safety_decision.reason_code}) (-100, deferred)")
        elif safety_decision and safety_decision.decision == SafetyDecisionStatus.DEFERRED:
            score -= 60.0
            candidate.status = 'deferred'
            reasons.append(f"Penalty: Safety gate deferred ({safety_decision.reason_code}) (-60, deferred)")
        elif CONSEQUENTIAL_LABEL.search(f"{label} {str((candidate.target_metadata.get('attributes') or {}).get('href') or '').lower()}".replace('-', ' ').replace('_', ' ')) and not (
            self.safety_gate and any(re.search(p, label, re.IGNORECASE) for p in self.safety_gate.policy.allowed_action_patterns)
        ):
            score -= 100.0
            candidate.status = 'skipped'
            reasons.append("Penalty: Matches consequential keyword (-100, deferred)")

        # 3. Exploration History Penalties (Previously Attempted/Executed Interactions)
        matching_transitions = [
            t for t in past_transitions
            if (
                t.action_type == candidate.action_type
                and (
                    t.preconditions.get('element_fingerprint') == candidate.element_fingerprint
                    if t.preconditions.get('element_fingerprint') and candidate.element_fingerprint
                    else (candidate.target_element_id is not None and t.target_element_id == candidate.target_element_id)
                    or (candidate.target_element_index is not None and t.action_params.get('index') == candidate.target_element_index)
                    or (candidate.target_element_selector is not None and t.action_params.get('selector') == candidate.target_element_selector)
                )
            )
        ]

        if matching_transitions:
            for t in matching_transitions:
                if t.success_count > 0:
                    score -= 50.0
                    reasons.append(f"Penalty: Previously attempted/executed interaction ({t.success_count} time(s)) (-50)")
                if t.failure_count > 0:
                    penalty = 20.0 * min(t.failure_count, 3)
                    score -= penalty
                    reasons.append(f"Penalty: Previously failed {t.failure_count} time(s) (-{penalty})")
            if candidate.action_type == 'input':
                score -= 50.0
                reasons.append("Penalty: Redundant text input on already populated field (-50)")

        # 4. Inaccessible / Empty Label Penalty
        if not candidate.label or candidate.label.startswith('elem_'):
            score -= 20.0
            reasons.append("Penalty: Missing descriptive label or accessible name (-20)")

        candidate.priority_score = round(score, 3)
        candidate.score_reasons = reasons
        return candidate.priority_score

    def score_candidates(
        self,
        source_state_id: str,
        candidates: list[CandidateAction],
    ) -> list[CandidateAction]:
        """Scores all candidates and sorts them deterministically."""
        past_transitions = self.knowledge_store.get_transitions_from_state(source_state_id)
        for cand in candidates:
            self.score_candidate(cand, past_transitions)
        self._defer_noise(candidates)

        # Sort descending by priority_score, then index ascending, then candidate_id
        candidates.sort(
            key=lambda c: (
                c.priority_score,
                -(c.target_element_index if c.target_element_index is not None else 999999),
                c.candidate_id,
            ),
            reverse=True,
        )
        return candidates

    async def _plan_missions(self) -> None:
        """
        From run 2 on: turn what's known into flows, let the model say which teach the most, and try those first.
        Without a model the order is rule-based. What a flow does is still checked at every step by the safety rules.
        """
        if self.memory_seeded:
            return
        self._start_from_gaps()
        if self.memory.run < 2:
            return
        known, possible = known_flows(self.memory), possible_flows(self.memory)
        allowed = [f for f in possible if f.url and self._is_safe_link({'ax_name': f.text}, f.url)]
        ordered = default_order(allowed)
        if self.llm is not None and allowed and not getattr(self.config, 'fast_mode', False):
            try:
                reply = await self.llm.ainvoke([UserMessage(content=planning_prompt(self.memory, known, allowed))], output_format=FlowChoice)
                by_id = {f.id: f for f in allowed}
                chosen = [by_id[i] for i in reply.completion.best_flows if i in by_id]
                ordered = chosen + [f for f in ordered if f not in chosen]
                self.memory.remember_understanding(reply.completion.purpose, reply.completion.main_flows)
            except Exception as e:
                logger.warning(f'[ExplorationPlanner] Model could not choose flows, using the default order: {e}')
        self.missions = ordered
        logger.info(f'[ExplorationPlanner] Run {self.memory.run} has {len(known)} known flows and {len(ordered)} flows to try.')

    def _next_mission_step(self, candidates: list[CandidateAction], current_url: str) -> ExplorationDecision | CandidateAction | None:
        """The next thing the current flow needs: open its page, or use its next control."""
        while self.active_mission or self.missions:
            if self.active_mission is None:
                self.active_mission = self.missions.pop(0)
                self.mission_step = 0
                self.mission_navigated = False
            mission = self.active_mission
            if page_type_of(current_url) != mission.page and self.mission_step == 0:
                if self.mission_navigated:
                    self.active_mission = None  # the page didn't open, or redirects: move on
                    continue
                self.mission_navigated = True
                return ExplorationDecision(
                    source_state_id=candidates[0].source_state_id if candidates else (self.queue._current_state_id or ''),
                    action_type='navigate',
                    action_params={'url': mission.url},
                    rationale=f'Flow: {mission.text}',
                    priority='high',
                    decision_source='flow_mission',
                    expected_observable_effect=f'Navigation to {mission.url}',
                )
            if self.mission_step >= len(mission.controls):
                mark_flow_done(self.memory, mission.controls)
                self.active_mission = None
                continue
            wanted = mission.controls[self.mission_step]
            match = next((c for c in candidates if component_id(c.target_metadata) == wanted and c.priority_score >= 0 and c.status == 'pending'), None)
            if match is None:
                mark_flow_done(self.memory, mission.controls)
                self.active_mission = None
                continue
            self.mission_step += 1
            self.control_attempts.pop(self._control_key(match), None)
            return match
        return None

    def _start_from_gaps(self) -> None:
        """A later run goes first to what isn't known yet, instead of walking the site again from the top."""
        if self.memory_seeded:
            return
        self.memory_seeded = True
        if self.memory.run < 2:
            return
        gaps = self.memory.gaps()
        allowed = []
        for gap in gaps['unopened_pages']:
            if gap['url'] and self._is_safe_link({'ax_name': gap['label']}, gap['url']):
                allowed.append(gap['url'])
            else:
                self.memory.mark_blocked(f"page:{gap['page']}")
        allowed += [g['url'] for g in gaps['untested_pages'] if g['url'] and self._is_safe_link({}, g['url'])]
        self.url_frontier[:0] = allowed
        logger.info(f'[ExplorationPlanner] Run {self.memory.run} starts from {len(self.url_frontier)} known gaps.')

    def _apply_memory(self, candidates: list[CandidateAction]) -> None:
        """
        Spends effort where knowledge is missing. This only reorders work that is already allowed: anything
        the safety rules scored negative stays out of reach, whatever is remembered about it.
        """
        gaps = self.memory.gaps()
        pages_with_work = {g['page'] for g in gaps['untested_pages']}
        # Controls a chosen flow needs stay available, known or not
        flow_controls = {c for flow in [*self.missions, *([self.active_mission] if self.active_mission else [])] for c in flow.controls}
        for cand in candidates:
            meta = cand.target_metadata
            if component_id(meta) in flow_controls and cand.priority_score >= 0:
                continue
            if cand.priority_score < 0 or cand.status != 'pending':
                # Refused or a known trap, so it isn't knowledge still to gain
                component = component_id(meta)
                if component:
                    self.memory.mark_blocked(component)
                continue
            known = self.memory.known_effects(meta)
            firm = {e['relation']: e for e in known['effects'] if e['confidence'] >= 0.6}
            if known.get('blocked'):
                cand.priority_score = -1
                cand.score_reasons.append('Memory: changes the whole page, so not repeated')
            elif self.memory.opens_unseen_page(meta):
                cand.priority_score += 60
                cand.score_reasons.append('Memory: opens a page never seen (+60)')
            elif 'NO_EFFECT' in firm and known['tried']:
                cand.priority_score = -1
                cand.score_reasons.append('Memory: did nothing when tried before')
            elif any(e['relation'] == 'REVEALS' for e in known['effects']) and self._reveals_untried(known) and component_id(meta) not in self.used_this_run:
                cand.priority_score += 40
                cand.score_reasons.append('Memory: reveals controls not tried yet (+40)')
            elif known['tried'] and self.memory.run > 1 and cand.action_type != 'input':
                cand.priority_score = -1
                cand.score_reasons.append('Memory: its effect is already known, so not repeated')
            elif known['tried']:
                cand.priority_score -= 30
                cand.score_reasons.append('Memory: already known (-30)')
            elif self.memory.run > 1 and self._leads_to_finished_page(meta, pages_with_work):
                cand.priority_score = -1
                cand.score_reasons.append('Memory: leads to a page with nothing left to learn')
            elif not known['tried']:
                cand.priority_score += 20
                cand.score_reasons.append('Memory: never tried (+20)')

    def _reveals_untried(self, known: dict[str, Any]) -> bool:
        for effect in known['effects']:
            target = self.memory.node(effect['target_id']) if effect['relation'] == 'REVEALS' else None
            if target and not target['props'].get('tried'):
                return True
        return False

    def _leads_to_finished_page(self, meta: dict[str, Any], pages_with_work: set[str]) -> bool:
        href = (meta.get('attributes') or {}).get('href')
        if (meta.get('tag_name') or '').lower() != 'a' or not isinstance(href, str) or not href:
            return False
        return page_type_of(href) not in pages_with_work

    def _defer_noise(self, candidates: list[CandidateAction]) -> None:
        """
        Icons, headings and wrappers around real links look clickable but rarely do anything. They wait
        behind all real work instead of being dropped, since some sites do put handlers on plain elements.
        """
        real_names = {
            str(c.label or c.target_metadata.get('ax_name') or '').strip().lower()
            for c in candidates if (c.target_metadata.get('tag_name') or '').lower() in ('a', 'button')
        }
        for cand in candidates:
            meta = cand.target_metadata
            tag = (meta.get('tag_name') or '').lower()
            attrs = meta.get('attributes') or {}
            if cand.candidate_id in self.noise_given_a_turn:
                continue
            name = str(cand.label or meta.get('ax_name') or '').strip().lower()
            is_file_input = tag == 'input' and str(attrs.get('type') or '').lower() == 'file'
            plain = bool(tag) and tag not in REAL_CONTROL_TAGS and str(meta.get('role') or '').lower() not in REAL_CONTROL_ROLES and 'onclick' not in attrs
            wrapper = bool(tag) and tag not in REAL_CONTROL_TAGS and bool(name) and name in real_names
            if is_file_input or plain or wrapper:
                # Only something with its own harmless name may get a turn later. A click on a nameless icon
                # or a container lands on whatever is inside it, which the safety gate can't read, and
                # anything already scored negative is a known trap or a blocked action.
                if name and not is_file_input and cand.priority_score >= 0:
                    self.deferred_noise[cand.candidate_id] = cand
                cand.priority_score = min(cand.priority_score, -1)
                cand.score_reasons.append('Deferred: not a real control')

    async def select_with_llm(
        self,
        candidates: list[CandidateAction],
        current_url: str,
        current_title: str,
    ) -> CandidateAction | None:
        """
        Uses configured LLM to select among a bounded set of candidate actions.
        Validates that the returned candidate ID exists in the supplied list.
        Falls back to None on failure or hallucination.
        """
        if not self.llm or not candidates:
            return None

        # Same page and same choices means the same answer; a local model call can take 30 s
        cache_key = (
            urlparse(current_url).path,
            tuple(sorted(c.element_fingerprint or c.candidate_id for c in candidates[:8])),
        )
        remembered = self.llm_answers.get(cache_key)
        # Across runs the same question is only the same if what's known about the options hasn't changed either
        lasting_key = None
        if self.memory is not None:
            lasting_key = hashlib.sha256(
                repr((cache_key, [self.memory.describe_option(c.target_metadata) for c in candidates[:8]])).encode()
            ).hexdigest()
            remembered = remembered or self.memory.recall_answer(lasting_key)
        if remembered:
            for cand in candidates:
                if (cand.element_fingerprint or cand.candidate_id) == remembered:
                    return cand

        # Build candidate reference mapping
        candidate_map = {c.candidate_id: c for c in candidates}

        # Compact structured prompt
        known_about = (lambda c: f" | Known: {self.memory.describe_option(c.target_metadata)}") if self.memory is not None else (lambda c: '')
        briefing = f"\nWhat is known so far:\n{self.memory.context_for(current_url, [])}\n" if self.memory is not None else ''
        candidate_descriptions = "\n".join(
            f"- ID: {c.candidate_id} | Action: {c.action_type} | Target: [{c.target_element_index}] \"{c.label}\" | Role: {c.target_metadata.get('role')} | Score: {c.priority_score}{known_about(c)}"
            for c in candidates[:8]
        )

        section_info = f"\nFocus Target Section: {self.target_section}\nPrioritize navigation links, categories, products, and user flows specifically related to '{self.target_section}'." if self.target_section else ""
        task_info = f"\nOverall Task: {self.task}" if self.task else ""

        prompt = (
            f"You are an intelligent website exploration decision layer on webpage '{current_title}' ({current_url})."
            f"{task_info}{section_info}\n{briefing}\n"
            f"Candidate Actions:\n{candidate_descriptions}\n\n"
            f"Exploration Guidelines:\n"
            f"1. Dismiss cookie banners if present (prefer 'Accept All' or 'Reject All').\n"
            f"2. Avoid carousel/slider next/prev controls, cookie settings dialogs, and floating chatbot windows.\n"
            f"3. Select the action that would teach the most about this site: a page not seen yet, or a control whose effect isn't known. Avoid repeating what is already known.\n\n"
            f"Respond strictly in valid JSON format:\n"
            f'{{"selected_candidate_id": "<ID_from_above_list>", "rationale": "<concise_reason>"}}'
        )

        try:
            from browser_use.llm.messages import UserMessage

            messages = [UserMessage(content=prompt)]
            response = await self.llm.ainvoke(messages)
            content = response.completion if hasattr(response, 'completion') else str(response)

            # Extract JSON object (support multi-line, markdown code fences, and natural text)
            clean_content = str(content).strip()
            # Remove markdown code fences if present
            clean_content = re.sub(r'^```(?:json)?\s*', '', clean_content, flags=re.MULTILINE)
            clean_content = re.sub(r'\s*```$', '', clean_content, flags=re.MULTILINE)

            selected_id: str | None = None
            json_match = re.search(r'\{.*\}', clean_content, re.DOTALL)
            if json_match:
                try:
                    data = json.loads(json_match.group(0))
                    selected_id = data.get('selected_candidate_id')
                except Exception:
                    pass

            # Fallback: scan text for candidate ID directly if JSON parsing was incomplete
            if not selected_id:
                for cand_id in candidate_map:
                    if cand_id in clean_content:
                        selected_id = cand_id
                        break

            # Validation: LLM must not invent actions
            if selected_id and selected_id in candidate_map:
                logger.info(f"[ExplorationPlanner] LLM successfully selected candidate {selected_id}")
                chosen = candidate_map[selected_id]
                self.llm_answers[cache_key] = chosen.element_fingerprint or chosen.candidate_id
                return chosen
            else:
                logger.warning(
                    f"[ExplorationPlanner] LLM output could not be mapped to candidates (content: {clean_content[:120]}). "
                    f"Falling back to deterministic prioritization."
                )
                return None
        except Exception as e:
            logger.warning(f"[ExplorationPlanner] LLM-assisted selection failed: {e}. Falling back.")
            return None

    @staticmethod
    def _normalize_url(url: str) -> str:
        return urldefrag(url).url.rstrip('/')

    def _claim_destination(self, url: str) -> bool:
        """Whether this URL is still worth visiting: new, and within the sample for its page design."""
        normalized = self._normalize_url(url)
        if normalized in self.visited_urls:
            return False
        parsed = urlparse(normalized)
        template = '/'.join(':id' if _URL_ID_SEGMENT.match(s) else s for s in parsed.path.split('/'))
        sampled = self.template_samples.setdefault(template, set())
        if normalized not in sampled and len(sampled) >= MAX_FRONTIER_URLS_PER_TEMPLATE:
            return False
        sampled.add(normalized)
        return True

    def _is_safe_link(self, elem: dict[str, Any], url: str) -> bool:
        """The same judgement a click gets: a direct visit must not sidestep the label checks."""
        label = str(elem.get('ax_name') or elem.get('text_content') or '').lower()
        path = urlparse(url).path.lower()
        allowed = self.safety_gate.policy.allowed_action_patterns if self.safety_gate else []
        if not any(re.search(p, label, re.IGNORECASE) for p in allowed):
            if CONSEQUENTIAL_LABEL.search(label) or CONSEQUENTIAL_LABEL.search(path):
                return False
        if SESSION_ENDING_LABEL.search(label) or SESSION_ENDING_LABEL.search(path):
            return False
        decision = self.safety_gate.evaluate_action(
            action_type='click', action_params={}, target_metadata=elem, current_url=url,
        )
        return decision.decision == SafetyDecisionStatus.ALLOWED

    def _discover_frontier_urls(self, browser_state: Any, page_state: PageState) -> None:
        """Discovers internal links on the page and enqueues them to url_frontier."""
        curr_url = getattr(browser_state, 'url', '') or page_state.url_full or ''
        if not curr_url:
            return
        base_parsed = urlparse(curr_url)
        base_domain = base_parsed.netloc.split(':')[0].lower() if base_parsed.netloc else ''
        self.visited_urls.add(self._normalize_url(curr_url))

        for elem in self.state_engine.extract_interactive_elements(browser_state):
            attrs = elem.get('attributes') or {}
            href = attrs.get('href')
            if elem.get('tag_name') != 'a' or not isinstance(href, str) or not href:
                continue
            if href.startswith(('javascript:', '#', 'mailto:', 'tel:')):
                continue
            resolved = urljoin(curr_url, href)
            parsed = urlparse(resolved)
            domain = parsed.netloc.split(':')[0].lower() if parsed.netloc else ''

            if self.safety_gate and self.safety_gate.policy.authorized_hostnames:
                authorized = self.safety_gate.validate_url(resolved, action_type='frontier').decision == SafetyDecisionStatus.ALLOWED
            else:
                authorized = bool(base_domain) and (domain == base_domain or domain.endswith(f'.{base_domain}'))

            if authorized and parsed.scheme in ('http', 'https') and self._is_safe_link(elem, resolved):
                if resolved not in self.url_frontier and self._normalize_url(resolved) not in self.visited_urls:
                    if self._claim_destination(resolved):
                        self.url_frontier.append(resolved)

    def _predict_effect(self, candidate: CandidateAction, current_url: str) -> str | None:
        """What this action should visibly do, when the element says so. None means unknown."""
        if candidate.action_type != 'click':
            return None
        attrs = candidate.target_metadata.get('attributes') or {}
        popup = str(attrs.get('aria-haspopup') or '').lower()
        if popup == 'dialog':
            return 'Dialog opens'
        if popup in ('menu', 'true'):
            return None if str(attrs.get('aria-expanded')).lower() == 'true' else 'Menu expands'
        href = attrs.get('href')
        is_link = (candidate.target_metadata.get('tag_name') or '').lower() == 'a'
        if is_link and isinstance(href, str) and current_url:
            if href and not href.startswith(('#', 'javascript:', 'mailto:', 'tel:')):
                destination = urljoin(current_url, href)
                if urldefrag(destination).url != urldefrag(current_url).url:
                    return f'Navigation to {destination}'
        return None

    def _distinct_work_waiting(self) -> int:
        """Steps of work left. The same nav link pending on ten page states is one step, not ten."""
        work = {self._normalize_url(url) for url in self.url_frontier}
        for cand in self.queue._queue:
            if cand.status != 'pending' or cand.priority_score < 0:
                continue
            href = (cand.target_metadata.get('attributes') or {}).get('href')
            if (cand.target_metadata.get('tag_name') or '').lower() == 'a' and isinstance(href, str) and href:
                destination = self._normalize_url(urljoin(self.state_urls.get(cand.source_state_id, ''), href))
                if destination not in self.visited_urls:
                    work.add(destination)
            elif self.control_attempts.get(self._control_key(cand), 0) < MAX_ATTEMPTS_PER_CONTROL:
                work.add(self._control_key(cand))
        return len(work)

    def _link_still_useful(self, candidate: CandidateAction) -> bool:
        attrs = candidate.target_metadata.get('attributes') or {}
        href = attrs.get('href')
        if (candidate.target_metadata.get('tag_name') or '').lower() != 'a' or not isinstance(href, str) or not href:
            return True
        if href.startswith(('#', 'javascript:', 'mailto:', 'tel:')):
            return True
        destination = urljoin(self.state_urls.get(candidate.source_state_id, ''), href)
        if self._normalize_url(destination) in self.visited_urls:
            self.queue.mark_skipped(candidate.candidate_id, reason='destination_already_visited')
            return False
        sampled = self.template_samples.get(self._page_type(destination))
        if sampled and self._normalize_url(destination) not in sampled:
            self.queue.mark_skipped(candidate.candidate_id, reason='page_design_already_sampled')
            return False
        return True

    @staticmethod
    def _is_submit_control(candidate: CandidateAction) -> bool:
        meta = candidate.target_metadata
        tag = (meta.get('tag_name') or '').lower()
        kind = str((meta.get('attributes') or {}).get('type') or '').lower()
        if tag == 'input':
            return kind in ('submit', 'image')
        return tag == 'button' and (kind == 'submit' or (bool(meta.get('in_form')) and kind not in ('button', 'reset')))

    def _page_type(self, url: str) -> str:
        return '/'.join(':id' if _URL_ID_SEGMENT.match(s) else s for s in urlparse(self._normalize_url(url)).path.split('/'))

    def _opens_new_page_type(self, candidate: CandidateAction) -> bool:
        href = (candidate.target_metadata.get('attributes') or {}).get('href')
        if (candidate.target_metadata.get('tag_name') or '').lower() != 'a' or not isinstance(href, str) or href.startswith(('#', 'javascript:', 'mailto:', 'tel:')):
            return False
        destination = self._page_type(urljoin(self.state_urls.get(candidate.source_state_id, ''), href))
        return destination not in {self._page_type(u) for u in self.visited_urls}

    def _work_order(self, candidate: CandidateAction) -> int:
        """Required fields, then what submits them, before leaving. Then new kinds of page, which beat optional controls."""
        meta = candidate.target_metadata
        attrs = meta.get('attributes') or {}
        # Every field of a form comes before leaving, in page order, or the form's real behaviour is never seen
        if candidate.action_type == 'input' and (meta.get('in_form') or 'required' in attrs or str(attrs.get('type') or '').lower() in ('password', 'email')):
            return 0
        # A button only counts as a submit once something was filled in: sites often wrap whole pages in a form
        section = self._control_key(candidate)[0].split(':')[0]
        if self._is_submit_control(candidate) and self.control_attempts.get((section, 'filled'), 0):
            return 1
        if self.memory is not None:
            known = self.memory.known_effects(candidate.target_metadata)
            if self.memory.opens_unseen_page(candidate.target_metadata) or (self._reveals_untried(known) and component_id(candidate.target_metadata) not in self.used_this_run):
                return 2
            if self.memory.run > 1:
                return 3
        if self._opens_new_page_type(candidate):
            return 2
        return 3

    def _control_key(self, candidate: CandidateAction) -> tuple[str, str]:
        path = urlparse(self.state_urls.get(candidate.source_state_id, '')).path
        section = path.strip('/').split('/')[0]
        meta = candidate.target_metadata
        label = str(candidate.label or meta.get('ax_name') or '').strip().lower()
        if label and (meta.get('tag_name') or '').lower() == 'button':
            # The same button repeated down a page is one behaviour, however many there are
            return f'{section}:{candidate.action_type}', f'label:{label}'
        return f'{section}:{candidate.action_type}', candidate.element_fingerprint or candidate.candidate_id

    def _next_state_with_pending_work(self, current_state_id: str) -> str | None:
        """The best other page worth returning to; states we can't get back to are given up on."""
        current_route = urlparse(self.state_urls.get(current_state_id, '')).path
        while True:
            waiting = [
                c for c in self.queue._queue
                if c.status == 'pending' and c.priority_score >= 0
                and c.source_state_id != current_state_id and c.source_state_id in self.state_urls
                and urlparse(self.state_urls[c.source_state_id]).path != current_route
                and self.control_attempts.get(self._control_key(c), 0) < MAX_ATTEMPTS_PER_CONTROL
            ]
            if not waiting:
                return None
            state_id = waiting[0].source_state_id
            if self.returns_to_state.get(state_id, 0) < MAX_RETURNS_TO_STATE:
                return state_id
            # Going back by URL doesn't reproduce this state (e.g. an open menu)
            for cand in waiting:
                if cand.source_state_id == state_id:
                    self.queue.mark_skipped(cand.candidate_id, reason='state_not_reachable')

    async def select_candidate(
        self,
        candidates: list[CandidateAction],
        current_url: str = '',
        current_title: str = '',
        force_llm: bool = False,
    ) -> ExplorationDecision:
        """
        Selects one candidate action using deterministic priorities or LLM assistance.
        """
        # A flow chosen from what's known comes first. A control the safety rules refused can't match it.
        if self.memory is not None:
            step = self._next_mission_step(candidates, current_url)
            if isinstance(step, ExplorationDecision):
                return step
            if step is not None:
                candidates = [step]

        # A negative score means a known trap (carousel, chat widget, layout container)
        pending = [c for c in candidates if c.status == 'pending' and c.priority_score >= 0]
        for cand in pending:
            if self.control_attempts.get(self._control_key(cand), 0) >= MAX_ATTEMPTS_PER_CONTROL:
                self.queue.mark_skipped(cand.candidate_id, reason='control_attempt_limit')
        pending = [c for c in pending if c.status == 'pending' and self._link_still_useful(c)]
        pending.sort(key=lambda c: (self._work_order(c), c.target_element_index if self._work_order(c) == 0 and c.target_element_index is not None else 0))
        # Trying a few filters shows how they behave. Trying all of them starves the rest of the site.
        route_now = urlparse(current_url).path
        used = self.optional_controls_used.get(route_now, 0)
        first_look = self.memory is None or self.memory.run < 2
        if used >= MAX_OPTIONAL_CONTROLS_PER_ROUTE and first_look:
            over_limit = [c for c in pending if self._work_order(c) == 3]
            for cand in over_limit:
                self.queue.mark_skipped(cand.candidate_id, reason='optional_control_limit')
            pending = [c for c in pending if c not in over_limit]

        if not pending:
            curr_state = candidates[0].source_state_id if candidates else (self.queue._current_state_id or '')

            # 0. Lazy content only appears on scroll, so try that before leaving the page
            route = urlparse(self.state_urls.get(curr_state, '')).path
            # Two scrolls in a row that reveal nothing mean the page has nothing lazy left to show
            controls_seen = len(candidates)
            if controls_seen > self.scroll_controls.get(route, -1):
                self.fruitless_scrolls[route] = 0
            else:
                self.fruitless_scrolls[route] = self.fruitless_scrolls.get(route, 0) + 1
            self.scroll_controls[route] = max(controls_seen, self.scroll_controls.get(route, 0))
            if (
                self.pixels_below > 0 and route and self.scrolls_on_route.get(route, 0) < MAX_SCROLLS_PER_ROUTE
                and self.fruitless_scrolls.get(route, 0) < 2
            ):
                self.scrolls_on_route[route] = self.scrolls_on_route.get(route, 0) + 1
                return ExplorationDecision(
                    source_state_id=curr_state,
                    action_type='scroll',
                    action_params={'down': True, 'pages': 1},
                    rationale='Current view exhausted; scrolling for more content',
                    priority='medium',
                    candidate=None,
                    decision_source='scroll',
                    should_stop=False,
                )

            # 0b. Finished with a tab that a link opened: close it to get back to where it came from
            if self.closable_tab_id:
                tab_id, self.closable_tab_id = self.closable_tab_id, None
                return ExplorationDecision(
                    source_state_id=curr_state,
                    action_type='close',
                    action_params={'tab_id': tab_id},
                    rationale='Finished exploring this tab; returning to the tab that opened it',
                    priority='medium',
                    candidate=None,
                    decision_source='close_tab',
                    should_stop=False,
                )

            # 1. Return directly to a state that still has work; history may not lead there
            return_state = self._next_state_with_pending_work(curr_state)
            if return_state:
                self.returns_to_state[return_state] = self.returns_to_state.get(return_state, 0) + 1
                return_url = self.state_urls[return_state]
                logger.info(f"[ExplorationPlanner] Current state exhausted; returning to {return_url}.")
                return ExplorationDecision(
                    source_state_id=curr_state,
                    action_type='navigate',
                    action_params={'url': return_url},
                    rationale=f"Current state exhausted; returning to {return_url} for its pending candidates",
                    priority='medium',
                    candidate=None,
                    decision_source='backtrack',
                    expected_observable_effect=f"Navigation to {return_url}",
                    should_stop=False,
                )

            # 2. Check if domain URL frontier has unexplored routes
            while self.url_frontier:
                next_url = self.url_frontier.pop(0)
                if self._normalize_url(next_url) not in self.visited_urls:
                    logger.info(f"[ExplorationPlanner] Exploring next frontier route: {next_url}")
                    return ExplorationDecision(
                        source_state_id=curr_state,
                        action_type='navigate',
                        action_params={'url': next_url},
                        rationale=f"Current state exhausted; navigating to unexplored domain route: {next_url}",
                        priority='high',
                        candidate=None,
                        decision_source='frontier_navigation',
                        expected_observable_effect=f"Navigation to {next_url}",
                        should_stop=False,
                    )

            # 3. Everything real is done, so what looked decorative on this page gets its turn
            for cand in candidates:
                if cand.candidate_id in self.deferred_noise and cand.status == 'pending' and cand.candidate_id not in self.noise_given_a_turn:
                    self.noise_given_a_turn.add(cand.candidate_id)
                    cand.priority_score = 1.0
                    return await self.select_candidate(candidates, current_url, current_title, force_llm)

            return ExplorationDecision(
                source_state_id=curr_state,
                should_stop=True,
                stop_reason='queue_exhausted',
                rationale='All exploration candidates across all visited states and frontier URLs have been exhausted',
                decision_source='none',
            )

        # Ambiguity detection: if top 2 candidates have identical or near-identical high scores
        is_ambiguous = (
            len(pending) >= 2
            and pending[0].priority_score > 0
            and abs(pending[0].priority_score - pending[1].priority_score) <= 5.0
        )

        chosen_candidate: CandidateAction | None = None
        decision_source = 'deterministic'
        rationale = ''

        # Use LLM reasoning when ambiguous, forced, or when focusing on a specific target section
        has_section = bool(self.target_section)
        allow_llm = not getattr(self.config, 'fast_mode', False) or force_llm
        route = urlparse(current_url).path
        # Order only matters when the budget can't cover everything that's waiting
        budget_is_short = self._distinct_work_waiting() > self.config.max_steps - self.steps_planned
        worth_asking = (
            is_ambiguous and budget_is_short and pending[0].action_type != 'input' and route not in self.llm_consulted_routes
        )
        # With a graph to brief it, the model weighs what to learn next whenever there's a real choice
        informed_choice = self.memory is not None and len(pending) > 1 and pending[0].action_type != 'input'
        needs_llm = worth_asking or force_llm or (has_section and len(pending) > 1) or informed_choice
        if allow_llm and needs_llm and self.llm is not None:
            self.llm_consulted_routes.add(route)
            same_tier = [c for c in pending if self._work_order(c) == self._work_order(pending[0])]
            llm_choice = await self.select_with_llm(same_tier[:8], current_url, current_title)
            if llm_choice is not None:
                chosen_candidate = llm_choice
                decision_source = 'llm_assisted'
                rationale = f"LLM selected {chosen_candidate.candidate_id} for systematic exploration ({chosen_candidate.label or 'unlabeled'})"

        # Deterministic fallback or default
        if chosen_candidate is None:
            chosen_candidate = pending[0]
            decision_source = 'deterministic'
            rationale = (
                f"Deterministically selected highest priority candidate "
                f"(score={chosen_candidate.priority_score}: {', '.join(chosen_candidate.score_reasons[:2])})"
            )

        # Track cookie dismissal actions so we never repeat or open cookie dialogs
        cand_label_lower = (chosen_candidate.label or '').lower()
        if any(kw in cand_label_lower for kw in ('accept all', 'accept cookies', 'allow all', 'agree', 'reject all', 'accept')):
            self.cookie_action_taken = True

        action_params: dict[str, Any] = {}
        if chosen_candidate.target_element_index is not None:
            action_params['index'] = chosen_candidate.target_element_index
        elif chosen_candidate.target_element_selector:
            action_params['selector'] = chosen_candidate.target_element_selector

        decision = ExplorationDecision(
            source_state_id=chosen_candidate.source_state_id,
            action_type=chosen_candidate.action_type,
            action_params=action_params,
            target_element_id=chosen_candidate.target_element_id,
            target_element_selector=chosen_candidate.target_element_selector,
            rationale=rationale,
            priority='high' if chosen_candidate.priority_score >= 70 else 'medium',
            candidate=chosen_candidate,
            decision_source=decision_source,
            expected_observable_effect=self._predict_effect(chosen_candidate, current_url),
            should_stop=False,
        )

        self.queue.mark_selected(chosen_candidate.candidate_id)
        # The URL queue must not fetch this again, even if the click doesn't change the URL (a download)
        chosen_href = (chosen_candidate.target_metadata.get('attributes') or {}).get('href')
        if (chosen_candidate.target_metadata.get('tag_name') or '').lower() == 'a' and isinstance(chosen_href, str) and chosen_href:
            if not chosen_href.startswith(('#', 'javascript:', 'mailto:', 'tel:')):
                self.visited_urls.add(self._normalize_url(urljoin(current_url, chosen_href)))
        if self._work_order(chosen_candidate) == 3:
            route_key = urlparse(current_url).path
            self.optional_controls_used[route_key] = self.optional_controls_used.get(route_key, 0) + 1
        self.used_this_run.add(component_id(chosen_candidate.target_metadata))
        control = self._control_key(chosen_candidate)
        if chosen_candidate.action_type == 'input':
            self.control_attempts[(control[0].split(':')[0], 'filled')] = 1
        self.control_attempts[control] = self.control_attempts.get(control, 0) + 1
        return decision

    async def plan_step(
        self,
        page_state: PageState,
        browser_state: BrowserStateSummary | dict[str, Any],
    ) -> ExplorationDecision:
        """
        Orchestrates step planning:
        1. Sets active state in queue.
        2. Discovers frontier links on page.
        3. Extracts interactive elements and candidate actions.
        4. Scores candidates against history.
        5. Enqueues into CandidateActionQueue.
        6. Selects next candidate.
        """
        self.steps_planned += 1
        self.queue.set_state(page_state.id)
        state_url = getattr(browser_state, 'url', '') or page_state.url_full
        if state_url:
            self.state_urls[page_state.id] = state_url
        tabs = getattr(browser_state, 'tabs', None) or []
        self.closable_tab_id = next(
            (str(t.target_id)[-4:] for t in tabs[1:] if getattr(t, 'url', None) == state_url), None
        )
        page_info = getattr(browser_state, 'page_info', None)
        self.pixels_below = getattr(page_info, 'pixels_below', 0) or getattr(browser_state, 'pixels_below', 0) or 0

        # 1. Discover frontier links on this page
        self._discover_frontier_urls(browser_state, page_state)

        # 2. Extract interactive elements
        raw_elements = self.state_engine.extract_interactive_elements(browser_state)
        if self.memory is not None and state_url.startswith(('http://', 'https://')):
            self.memory.see_page(state_url, getattr(browser_state, 'title', '') or page_state.title, raw_elements)
            await self._plan_missions()
        next_pages = {
            b.backend_node_id for b in getattr(browser_state, 'pagination_buttons', None) or []
            if b.button_type == 'next' and not b.is_disabled
        }
        for elem in raw_elements:
            elem['is_next_page'] = elem.get('index') in next_pages

        # 3. Extract and score candidates
        canonical_id = page_state.canonical_id or page_state.structural_hash
        candidates = self.extract_candidates(page_state.id, raw_elements, source_canonical_id=canonical_id)
        scored_candidates = self.score_candidates(page_state.id, candidates)
        if self.memory is not None:
            self._apply_memory(scored_candidates)

        # 4. Enqueue
        self.queue.enqueue(scored_candidates)

        # 5. Select candidate
        url = getattr(browser_state, 'url', '') or page_state.url_full or ''
        title = getattr(browser_state, 'title', '') or page_state.title or ''
        pending_candidates = self.queue.get_pending_candidates(page_state.id)
        force_llm = getattr(self.config, 'planner_force_llm', False) if self.config else False

        decision = await self.select_candidate(
            candidates=pending_candidates,
            current_url=url,
            current_title=title,
            force_llm=force_llm,
        )
        return decision

    def record_action_outcome(
        self,
        candidate_id: str,
        success: bool,
        error: str | None = None,
    ) -> None:
        """Records execution outcome on the candidate action queue."""
        self.queue.mark_executed(candidate_id, success=success, error=error)


# Alias for backward compatibility and hybrid design contract
HybridExplorationPlanner = ExplorationPlanner
