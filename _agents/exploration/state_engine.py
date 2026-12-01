from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from browser_use.browser.views import BrowserStateSummary
from browser_use.knowledge.identity import assign_element_fingerprints, is_attribute_stable
if TYPE_CHECKING:
    from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import PageState, WebsiteIdentity

logger = logging.getLogger(__name__)


def _bounds_of(node: Any) -> dict[str, float] | None:
    box = getattr(node, 'absolute_position', None)
    if box is None or not isinstance(getattr(box, 'x', None), (int, float)):
        return None
    return {'x': box.x, 'y': box.y, 'width': box.width, 'height': box.height}


class StateEngine:
    """
    Transforms live browser observations into normalized, persistent PageState models:
    - Normalizes URLs, origin, and routes
    - Extracts interactive DOM elements and locator candidates
    - Identifies accessibility landmarks and form widgets
    - Cleanses sensitive parameters
    - Compares current live state against stored historical states
    """
    default_environment = 'production'

    def __init__(self, knowledge_store: WebsiteKnowledgeStore):
        self.knowledge_store = knowledge_store

    def extract_interactive_elements(self, browser_state: BrowserStateSummary | dict[str, Any]) -> list[dict[str, Any]]:
        """Convenience helper extracting interactive elements from BrowserStateSummary or dict."""
        if hasattr(browser_state, 'dom_state'):
            return self.extract_elements_from_dom_state(getattr(browser_state, 'dom_state', None))
        elif isinstance(browser_state, dict):
            if 'dom_state' in browser_state:
                return self.extract_elements_from_dom_state(browser_state['dom_state'])
            return browser_state.get('interactive_elements', [])
        return []

    def extract_elements_from_dom_state(self, dom_state: Any) -> list[dict[str, Any]]:
        """Extracts normalized element dictionaries from SerializedDOMState or selector_map."""
        elements = []
        if not dom_state:
            return elements

        selector_map = getattr(dom_state, 'selector_map', None)
        if isinstance(selector_map, dict):
            for idx, node in selector_map.items():
                tag_name = getattr(node, 'tag_name', None) or getattr(node, 'node_name', 'element') or 'element'
                tag_name = str(tag_name).lower()

                # Extract attributes
                attrs = getattr(node, 'attributes', {}) or {}
                if not isinstance(attrs, dict):
                    attrs = {}

                role = getattr(node, 'role', None)
                if not role and hasattr(node, 'ax_node') and getattr(node, 'ax_node', None):
                    role = getattr(node.ax_node, 'role', None)
                if not role:
                    role = attrs.get('role')
                if not role and tag_name == 'button':
                    role = 'button'

                ax_name = getattr(node, 'ax_name', None) or getattr(node, 'name', None)
                if not ax_name and hasattr(node, 'ax_node') and getattr(node, 'ax_node', None):
                    ax_name = getattr(node.ax_node, 'name', None)
                if not ax_name:
                    ax_name = attrs.get('aria-label') or attrs.get('title')

                text = getattr(node, 'text', '') or getattr(node, 'text_content', '') or getattr(node, 'node_value', '')
                if not text and ax_name:
                    text = ax_name

                # Build locator candidates
                candidates = []
                elem_id = attrs.get('id')
                if elem_id and is_attribute_stable('id', elem_id):
                    candidates.append(f'#{elem_id}')

                name_attr = attrs.get('name')
                if name_attr:
                    candidates.append(f'{tag_name}[name="{name_attr}"]')

                for testid_attr in ('data-testid', 'data-test-id', 'data-test', 'data-qa', 'data-cy'):
                    if attrs.get(testid_attr):
                        candidates.append(f'[{testid_attr}="{attrs[testid_attr]}"]')

                # ax_name is computed by the browser, so only the real attribute can back this selector
                aria_label = attrs.get('aria-label')
                if isinstance(aria_label, str) and aria_label.strip():
                    candidates.append(f'{tag_name}[aria-label="{aria_label.strip()}"]')

                xpath = getattr(node, 'xpath', None)
                if xpath:
                    candidates.append(xpath)

                compute_stable_hash = getattr(node, 'compute_stable_hash', None)
                stable_hash = compute_stable_hash() if callable(compute_stable_hash) else None

                elements.append(
                    {
                        'stable_hash': stable_hash if isinstance(stable_hash, int) else None,
                        'options': self._select_options(node) if tag_name == 'select' else None,
                        'id': f'elem_{idx}',
                        'index': idx,
                        'tag_name': tag_name,
                        'role': role,
                        'ax_name': ax_name,
                        'bounds': _bounds_of(node),
                        'text_content': text[:200] if text else '',
                        'selector_candidates': candidates,
                        'attributes': attrs,
                        'is_interactive': True,
                        'in_form': self._is_inside_form(node),
                    }
                )
        assign_element_fingerprints(elements)
        return elements

    @staticmethod
    def _select_options(node: Any) -> list[dict[str, Any]]:
        """The options of a native select, including those inside optgroups."""
        options: list[dict[str, Any]] = []
        pending = list(getattr(node, 'children', None) or [])
        while pending:
            child = pending.pop(0)
            if str(getattr(child, 'tag_name', '') or '').lower() == 'option':
                options.append({
                    'text': child.get_all_children_text().strip(),
                    'selected': 'selected' in (child.attributes or {}),
                })
            else:
                pending.extend(getattr(child, 'children', None) or [])
        return options

    @staticmethod
    def _is_inside_form(node: Any) -> bool:
        parent = getattr(node, 'parent_node', None)
        for _ in range(50):
            if parent is None:
                return False
            if str(getattr(parent, 'tag_name', '') or '').lower() == 'form':
                return True
            parent = getattr(parent, 'parent_node', None)
        return False

    def extract_landmarks(self, dom_state: Any) -> list[str]:
        """Extracts landmark roles present in the DOM tree."""
        landmarks = set()
        if not dom_state:
            return []

        selector_map = getattr(dom_state, 'selector_map', None)
        if isinstance(selector_map, dict):
            for node in selector_map.values():
                tag = getattr(node, 'tag_name', '').lower()
                role = (getattr(node, 'role', '') or '').lower()
                if tag in {'nav', 'header', 'footer', 'main', 'form', 'aside', 'dialog'}:
                    landmarks.add(tag)
                if role in {'navigation', 'banner', 'contentinfo', 'main', 'form', 'search', 'dialog'}:
                    landmarks.add(role)

        return sorted(list(landmarks))

    def observe(
        self,
        browser_state: BrowserStateSummary | dict[str, Any],
        environment: str | None = None,
        website_id: str | None = None,
    ) -> tuple[WebsiteIdentity, PageState]:
        """
        Processes a live browser observation, identifies the website,
        and records/retrieves the canonical PageState in the knowledge store.
        """
        if isinstance(browser_state, dict):
            url = browser_state.get('url', 'about:blank')
            title = browser_state.get('title', '')
            dom_state = browser_state.get('dom_state')
            raw_elements = browser_state.get('interactive_elements')
            raw_landmarks = browser_state.get('landmarks')
        else:
            url = browser_state.url
            title = browser_state.title
            dom_state = browser_state.dom_state
            raw_elements = None
            raw_landmarks = None

        # Extract runtime context where available
        page_info_dict = None
        browser_errors = []
        pending_requests = []
        recent_events = None

        if hasattr(browser_state, 'page_info') and getattr(browser_state, 'page_info', None):
            pi = getattr(browser_state, 'page_info')
            page_info_dict = pi.model_dump() if hasattr(pi, 'model_dump') else dict(pi) if isinstance(pi, dict) else None
        elif isinstance(browser_state, dict) and 'page_info' in browser_state:
            page_info_dict = browser_state['page_info']

        if hasattr(browser_state, 'browser_errors'):
            browser_errors = list(getattr(browser_state, 'browser_errors', []))
        elif isinstance(browser_state, dict):
            browser_errors = list(browser_state.get('browser_errors', []))

        if hasattr(browser_state, 'pending_network_requests'):
            reqs = getattr(browser_state, 'pending_network_requests', [])
            for req in reqs:
                if hasattr(req, '__dict__'):
                    pending_requests.append(req.__dict__)
                elif isinstance(req, dict):
                    pending_requests.append(req)
        elif isinstance(browser_state, dict):
            pending_requests = list(browser_state.get('pending_network_requests', []))

        if hasattr(browser_state, 'recent_events'):
            recent_events = getattr(browser_state, 'recent_events', None)
        elif isinstance(browser_state, dict):
            recent_events = browser_state.get('recent_events')

        # Extract multi-tab context
        tabs_list = []
        active_tab_id = None
        if hasattr(browser_state, 'tabs') and getattr(browser_state, 'tabs', None):
            for t in getattr(browser_state, 'tabs'):
                tabs_list.append(
                    t.model_dump() if hasattr(t, 'model_dump')
                    else dict(t) if isinstance(t, dict)
                    else {'url': getattr(t, 'url', ''), 'title': getattr(t, 'title', ''), 'target_id': getattr(t, 'target_id', None)}
                )
            if tabs_list:
                active_tab_id = str(tabs_list[0].get('target_id') or tabs_list[0].get('tab_id') or '')
        elif isinstance(browser_state, dict) and 'tabs' in browser_state:
            tabs_list = list(browser_state.get('tabs', []))
            active_tab_id = browser_state.get('active_tab_id')

        # Detect challenge / anti-bot / CAPTCHA state
        is_challenge = False
        challenge_indicators = [
            'just a moment...', 'attention required!', 'cloudflare', 'hcaptcha',
            'recaptcha', 'turnstile', 'verify you are human', 'bot detection',
            'security check', 'challenge-platform'
        ]
        title_lower = title.lower()
        url_lower = url.lower()
        if any(ind in title_lower or ind in url_lower for ind in challenge_indicators):
            is_challenge = True

        # 1. Identify Website
        website = self.knowledge_store.get_or_create_website(url, environment=environment or self.default_environment)

        # 2. Extract DOM features
        interactive_elements = raw_elements or self.extract_elements_from_dom_state(dom_state)
        landmarks = raw_landmarks or self.extract_landmarks(dom_state)

        # 3. Persist / match PageState
        page_state = self.knowledge_store.record_page_state(
            website_id=website.id,
            url=url,
            title=title,
            interactive_elements=interactive_elements,
            landmarks=landmarks,
            page_info=page_info_dict,
            browser_errors=browser_errors,
            pending_network_requests=pending_requests,
            recent_events=recent_events,
            tabs=tabs_list,
            active_tab_id=active_tab_id,
            is_challenge_state=is_challenge,
        )

        return website, page_state

    def compare_states(self, stored_state_id: str, current_elements: list[dict[str, Any]]) -> dict[str, Any]:
        """
        Compares live element observations against a stored historical PageState.
        Detects missing controls, changed labels, and locator drift.
        """
        stored_elements = self.knowledge_store.get_elements_for_state(stored_state_id)
        stored_ax_names = {e.ax_name.lower() for e in stored_elements if e.ax_name}
        current_ax_names = {e.get('ax_name', '').lower() for e in current_elements if e.get('ax_name')}

        missing_names = stored_ax_names - current_ax_names
        added_names = current_ax_names - stored_ax_names

        is_consistent = len(missing_names) == 0
        similarity_ratio = 1.0
        if stored_ax_names:
            overlap = len(stored_ax_names & current_ax_names)
            similarity_ratio = overlap / max(len(stored_ax_names), len(current_ax_names))

        return {
            'is_consistent': is_consistent,
            'similarity_ratio': similarity_ratio,
            'missing_elements': list(missing_names),
            'added_elements': list(added_names),
            'stored_count': len(stored_elements),
            'current_count': len(current_elements),
        }

    def evaluate_state_equivalence(
        self,
        obs_a: Any,
        obs_b: Any,
    ) -> Any:
        """
        Evaluates whether two observations represent the same logical canonical state.
        Produces typed StateEquivalenceDecision with explainable reason codes.
        """
        from browser_use.exploration.state_identity import StateEquivalenceEvaluator
        return StateEquivalenceEvaluator.evaluate(obs_a, obs_b)
