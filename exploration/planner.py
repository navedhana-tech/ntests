from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any
from urllib.parse import urlparse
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
from browser_use.knowledge.identity import assign_element_fingerprints
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import ActionTransition, ElementDescriptor, PageState

logger = logging.getLogger(__name__)

# Whole words only ("display" is not "pay"). The safety gate covers phrases like "place order".
CONSEQUENTIAL_LABEL = re.compile(
    r'\b(purchase|checkout|pay|payment|delete|remove|buy|billing|terminate)\b|delete_account|credit_card'
)
MAX_RETURNS_TO_STATE = 2
MAX_ATTEMPTS_PER_CONTROL = 2
MAX_FRONTIER_URLS_PER_TEMPLATE = 3
_URL_ID_SEGMENT = re.compile(r'^(\d+|[0-9a-f]{8,}|[0-9a-f-]{36})$', re.IGNORECASE)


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
        self.frontier_template_counts: dict[str, int] = {}
        self.control_attempts: dict[tuple[str, str], int] = {}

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
        if tag_name == 'select':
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

        # 2. Consequential / Destructive Action Guard (Safety Gate + Keywords)
        safety_decision = None
        if self.safety_gate:
            safety_decision = self.safety_gate.evaluate_action(
                action_type=candidate.action_type,
                action_params=candidate.action_params,
                target_metadata=candidate.target_metadata,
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
        elif CONSEQUENTIAL_LABEL.search(label) and not (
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

        # Build candidate reference mapping
        candidate_map = {c.candidate_id: c for c in candidates}

        # Compact structured prompt
        candidate_descriptions = "\n".join(
            f"- ID: {c.candidate_id} | Action: {c.action_type} | Target: [{c.target_element_index}] \"{c.label}\" | Role: {c.target_metadata.get('role')} | Score: {c.priority_score}"
            for c in candidates[:8]
        )

        section_info = f"\nFocus Target Section: {self.target_section}\nPrioritize navigation links, categories, products, and user flows specifically related to '{self.target_section}'." if self.target_section else ""
        task_info = f"\nOverall Task: {self.task}" if self.task else ""

        prompt = (
            f"You are an intelligent website exploration decision layer on webpage '{current_title}' ({current_url})."
            f"{task_info}{section_info}\n\n"
            f"Candidate Actions:\n{candidate_descriptions}\n\n"
            f"Exploration Guidelines:\n"
            f"1. Dismiss cookie banners if present (prefer 'Accept All' or 'Reject All').\n"
            f"2. Avoid carousel/slider next/prev controls, cookie settings dialogs, and floating chatbot windows.\n"
            f"3. Select the single most valuable action that discovers new products, categories, navigation routes, or user flows.\n\n"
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
                return candidate_map[selected_id]
            else:
                logger.warning(
                    f"[ExplorationPlanner] LLM output could not be mapped to candidates (content: {clean_content[:120]}). "
                    f"Falling back to deterministic prioritization."
                )
                return None
        except Exception as e:
            logger.warning(f"[ExplorationPlanner] LLM-assisted selection failed: {e}. Falling back.")
            return None

    def _discover_frontier_urls(self, browser_state: Any, page_state: PageState) -> None:
        """Discovers internal links on the page and enqueues them to url_frontier."""
        curr_url = getattr(browser_state, 'url', '') or page_state.url_full or ''
        if not curr_url:
            return
        from urllib.parse import urlparse, urljoin
        base_parsed = urlparse(curr_url)
        base_domain = base_parsed.netloc.split(':')[0].lower() if base_parsed.netloc else ''

        norm_curr = f"{base_parsed.scheme}://{base_parsed.netloc}{base_parsed.path}".rstrip('/')
        self.visited_urls.add(norm_curr)
        self.visited_urls.add(curr_url)

        dom_state = getattr(browser_state, 'dom_state', None)
        if not dom_state or not hasattr(dom_state, 'selector_map'):
            return

        selector_map = dom_state.selector_map or {}
        for node in selector_map.values():
            tag = (getattr(node, 'tag_name', '') or '').lower()
            if tag == 'a':
                attrs = getattr(node, 'attributes', {}) or {}
                href = attrs.get('href')
                if href and isinstance(href, str) and not href.startswith(('javascript:', '#', 'mailto:', 'tel:')):
                    resolved = urljoin(curr_url, href)
                    r_parsed = urlparse(resolved)
                    r_domain = r_parsed.netloc.split(':')[0].lower() if r_parsed.netloc else ''

                    authorized = False
                    if self.safety_gate and self.safety_gate.policy.authorized_hostnames:
                        authorized = self.safety_gate.validate_url(resolved, action_type='frontier').decision == SafetyDecisionStatus.ALLOWED
                    elif base_domain and (r_domain == base_domain or r_domain.endswith(f'.{base_domain}')):
                        authorized = True

                    if authorized and r_parsed.scheme in ('http', 'https'):
                        norm_resolved = f"{r_parsed.scheme}://{r_parsed.netloc}{r_parsed.path}".rstrip('/')
                        if norm_resolved not in self.visited_urls and resolved not in self.visited_urls:
                            if resolved not in self.url_frontier:
                                # /product/1, /product/2... are one page design: a few samples are enough
                                template = '/'.join(':id' if _URL_ID_SEGMENT.match(s) else s for s in r_parsed.path.split('/'))
                                seen = self.frontier_template_counts.get(template, 0)
                                if seen < MAX_FRONTIER_URLS_PER_TEMPLATE:
                                    self.frontier_template_counts[template] = seen + 1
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
        if is_link and isinstance(href, str) and current_url and attrs.get('target') != '_blank':
            if href and not href.startswith(('#', 'javascript:', 'mailto:', 'tel:')):
                from urllib.parse import urldefrag, urljoin
                destination = urljoin(current_url, href)
                if urldefrag(destination).url != urldefrag(current_url).url:
                    return f'Navigation to {destination}'
        return None

    def _control_key(self, candidate: CandidateAction) -> tuple[str, str]:
        route = urlparse(self.state_urls.get(candidate.source_state_id, '')).path
        return route, candidate.element_fingerprint or candidate.candidate_id

    def _next_state_with_pending_work(self, current_state_id: str) -> str | None:
        """The best other state worth returning to; states we can't get back to are given up on."""
        while True:
            waiting = [
                c for c in self.queue._queue
                if c.status == 'pending' and c.priority_score >= 0
                and c.source_state_id != current_state_id and c.source_state_id in self.state_urls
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
        # A negative score means a known trap (carousel, chat widget, layout container)
        pending = [c for c in candidates if c.status == 'pending' and c.priority_score >= 0]
        for cand in pending:
            if self.control_attempts.get(self._control_key(cand), 0) >= MAX_ATTEMPTS_PER_CONTROL:
                self.queue.mark_skipped(cand.candidate_id, reason='control_attempt_limit')
        pending = [c for c in pending if c.status == 'pending']

        if not pending:
            curr_state = candidates[0].source_state_id if candidates else (self.queue._current_state_id or '')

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
                if next_url not in self.visited_urls:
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
        needs_llm = is_ambiguous or force_llm or (has_section and len(pending) > 1)
        if allow_llm and needs_llm and self.llm is not None:
            llm_choice = await self.select_with_llm(pending[:8], current_url, current_title)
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
        control = self._control_key(chosen_candidate)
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
        self.queue.set_state(page_state.id)
        state_url = getattr(browser_state, 'url', '') or page_state.url_full
        if state_url:
            self.state_urls[page_state.id] = state_url

        # 1. Discover frontier links on this page
        self._discover_frontier_urls(browser_state, page_state)

        # 2. Extract interactive elements
        raw_elements = self.state_engine.extract_interactive_elements(browser_state)

        # 3. Extract and score candidates
        canonical_id = page_state.canonical_id or page_state.structural_hash
        candidates = self.extract_candidates(page_state.id, raw_elements, source_canonical_id=canonical_id)
        scored_candidates = self.score_candidates(page_state.id, candidates)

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
