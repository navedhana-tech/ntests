from __future__ import annotations

import hashlib
import logging
import re
from enum import Enum
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict

from browser_use.knowledge.views import (
    LocatorCandidate,
    LocatorStrategy,
    LocatorValidationStatus,
    LogicalElement,
)

logger = logging.getLogger(__name__)

# Patterns identifying volatile text (clocks, timestamps, UUIDs, cache-busters)
VOLATILE_TEXT_PATTERNS = [
    re.compile(r'\b\d{1,2}:\d{2}(?::\d{2})?\s*(?:am|pm)?\b', re.IGNORECASE),
    re.compile(r'\b\d{4}-\d{2}-\d{2}(?:T|\s)\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?\b'),
    re.compile(r'\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b', re.IGNORECASE),
    re.compile(r'\b(?:updated|last seen|synced|ago|seconds ago|minutes ago|hours ago)\b', re.IGNORECASE),
    re.compile(r'[?&](?:utm_[a-z]+|session_id|ref|source|token|csrf|nonce|timestamp|cb|cache_bust)=[^&\s]+', re.IGNORECASE),
]


def strip_volatile_text(text: str) -> str:
    """Removes clocks, timestamps, dates, and session UUIDs from text."""
    if not text:
        return ""
    cleaned = text
    for pat in VOLATILE_TEXT_PATTERNS:
        cleaned = pat.sub("", cleaned)
    return " ".join(cleaned.split())

# Patterns identifying dynamic or unstable HTML ID attributes
DYNAMIC_ID_REGEX = re.compile(
    r'(?i)(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|'
    r'ember\d+|react-select-\d+|uid-\d+|temp_\d+|[0-9]{6,}|'
    r':r[0-9a-z]+:|ng-binding|ext-gen\d+)'
)


class MatchDecision(str, Enum):
    MATCH = 'match'
    NEW_LOGICAL_ELEMENT = 'new_logical_element'
    AMBIGUOUS = 'ambiguous'
    UNLINKED = 'unlinked'


class ElementMatchResult(BaseModel):
    """Result of evaluating an element observation against the logical element registry."""
    decision: MatchDecision
    logical_element_id: str | None = None
    element_key: str
    confidence: float = 0.0
    reason: str
    component_context: str | None = None

    @property
    def matched_logical_element_id(self) -> str | None:
        """Alias for logical_element_id."""
        return self.logical_element_id

    model_config = ConfigDict(arbitrary_types_allowed=True)


def is_attribute_stable(attr_name: str, attr_val: Any) -> bool:
    """Determine whether an HTML attribute value is stable across sessions."""
    if not isinstance(attr_val, str) or not attr_val.strip():
        return False
    val = attr_val.strip()
    if attr_name == 'id':
        return not bool(DYNAMIC_ID_REGEX.search(val))
    if attr_name in ('data-test', 'data-testid', 'data-qa', 'data-cy', 'name', 'type', 'aria-label'):
        return not bool(DYNAMIC_ID_REGEX.search(val))
    return False


def extract_stable_attributes(attributes: dict[str, Any] | None) -> dict[str, str]:
    """Extract and sort stable attributes useful for logical element identity."""
    if not attributes or not isinstance(attributes, dict):
        return {}

    stable = {}
    # Prioritize test IDs and stable names
    for key in ('data-testid', 'data-test', 'data-qa', 'data-cy', 'name', 'id', 'type', 'role'):
        val = attributes.get(key)
        if val and is_attribute_stable(key, val):
            stable[key] = str(val).strip()

    return dict(sorted(stable.items()))


def compute_element_fingerprint(
    tag_name: str,
    role: str | None = None,
    ax_name: str | None = None,
    attributes: dict[str, Any] | None = None,
    stable_attributes: dict[str, Any] | None = None,
    route: str = '',
    url: str = '',
    component_context: str | None = None,
) -> str:
    """
    Computes a deterministic matching fingerprint for an observed element.
    Treats element_key as an evidentiary feature for candidate matching, NOT proof of identity.
    """
    clean_tag = str(tag_name or 'elem').strip().lower()
    clean_role = str(role or '').strip().lower()
    clean_ax = strip_volatile_text(str(ax_name or '')).strip().lower()

    # Route normalization: strip domain and query parameters for base canonical route
    effective_route = route or url
    if effective_route and '://' in effective_route:
        clean_route = urlparse(effective_route).path.rstrip('/') or '/'
    else:
        clean_route = (effective_route or '').split('?')[0].rstrip('/') or '/'

    attrs = attributes or stable_attributes or {}
    extracted_stable = extract_stable_attributes(attrs)
    attrs_str = ','.join(f"{k}={v}" for k, v in extracted_stable.items())
    clean_ctx = str(component_context or '').strip().lower()

    raw = f"TAG:{clean_tag}|ROLE:{clean_role}|AX:{clean_ax}|ROUTE:{clean_route}|CTX:{clean_ctx}|ATTRS:{attrs_str}"
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]


def assign_element_fingerprints(elements: list[dict[str, Any]]) -> None:
    """
    Sets 'element_fingerprint' on each element dict: identical across page renders, unlike the
    browser index. Repeated identical controls are told apart by their order on the page.
    """
    seen: dict[str, int] = {}
    for elem in elements:
        base = str(elem.get('stable_hash') or '') or compute_element_fingerprint(
            tag_name=elem.get('tag_name') or 'elem',
            role=elem.get('role'),
            ax_name=elem.get('ax_name') or elem.get('text_content'),
            attributes=elem.get('attributes'),
        )
        ordinal = seen.get(base, 0)
        seen[base] = ordinal + 1
        elem['element_fingerprint'] = f"{base}:{ordinal}"


class LogicalElementMatcher:
    """
    Conservative element identity matching engine.
    - Prevents accidental merging of duplicate accessible names (e.g. repeated table-row buttons).
    - Requires distinct structural or component evidence before merging.
    - Refuses to link anonymous or weakly evidenced elements.
    - Enforces website boundary isolation.
    """

    def __init__(self, existing_elements: list[LogicalElement] | None = None) -> None:
        self._existing_elements: list[LogicalElement] = list(existing_elements or [])

    def register_logical_element(self, element: LogicalElement) -> None:
        """Register an existing logical element in the matcher's index."""
        self._existing_elements.append(element)

    def evaluate(
        self,
        candidate_elem: dict[str, Any] | None = None,
        existing_logical_elements: list[LogicalElement] | None = None,
        website_id: str = '',
        url_or_route: str = '',
        url: str = '',
        component_context: str | None = None,
        tag_name: str | None = None,
        role: str | None = None,
        ax_name: str | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> ElementMatchResult:
        if candidate_elem is None:
            candidate_elem = {
                'tag_name': tag_name or 'elem',
                'role': role,
                'ax_name': ax_name,
                'attributes': attributes or {},
            }

        effective_existing = (
            existing_logical_elements
            if existing_logical_elements is not None
            else self._existing_elements
        )

        effective_route = url_or_route or url

        tag = str(candidate_elem.get('tag_name') or 'elem').strip().lower()
        role_val = candidate_elem.get('role')
        role_str = str(role_val).strip().lower() if role_val else None
        raw_ax = candidate_elem.get('ax_name') or candidate_elem.get('text_content') or candidate_elem.get('text')
        clean_ax = strip_volatile_text(str(raw_ax or '')).strip() if raw_ax else None
        attrs = candidate_elem.get('attributes') or {}
        stable_attrs = extract_stable_attributes(attrs)

        # 1. Normalize route to base canonical path (stripping query parameters)
        if effective_route and '://' in effective_route:
            clean_route = urlparse(effective_route).path.rstrip('/') or '/'
        else:
            clean_route = (effective_route or '').split('?')[0].rstrip('/') or '/'

        element_key = compute_element_fingerprint(
            tag_name=tag,
            role=role_str,
            ax_name=clean_ax,
            attributes=attrs,
            route=clean_route,
            component_context=component_context,
        )

        # 2. Rule: Anonymous / Weakly Evidenced Elements
        # Elements lacking accessible name, functional role, and stable attributes
        is_generic_tag = tag in ('div', 'span', 'p', 'section', 'article', 'li', 'td', 'tr', 'b', 'i')
        is_generic_role = role_str in (None, '', 'generic', 'none', 'presentation')
        has_stable_identifier = bool(stable_attrs.get('data-test') or stable_attrs.get('data-testid') or stable_attrs.get('id') or stable_attrs.get('name'))

        if is_generic_tag and is_generic_role and not clean_ax and not has_stable_identifier:
            return ElementMatchResult(
                decision=MatchDecision.UNLINKED,
                element_key=element_key,
                confidence=0.0,
                reason="anonymous_element_insufficient_evidence",
                component_context=component_context,
            )

        # Filter logical elements within the authorized website scope
        site_elements = [le for le in effective_existing if le.website_id == website_id]

        # 3. Candidate Key Matching
        key_matches = [le for le in site_elements if le.element_key == element_key]

        # Check for duplicate accessible names within same route
        same_name_role_matches = [
            le for le in site_elements
            if le.route == clean_route and le.role == role_str and (le.ax_name or '').lower() == (clean_ax or '').lower()
        ]

        if len(key_matches) == 1:
            matched_le = key_matches[0]
            # Verify evidence sufficiency: if duplicate names exist on this route, verify distinguishing context
            if len(same_name_role_matches) > 1 and not has_stable_identifier and not component_context:
                return ElementMatchResult(
                    decision=MatchDecision.AMBIGUOUS,
                    element_key=element_key,
                    confidence=0.3,
                    reason="duplicate_accessible_name_insufficient_structural_context",
                    component_context=component_context,
                )

            return ElementMatchResult(
                decision=MatchDecision.MATCH,
                logical_element_id=matched_le.id,
                element_key=element_key,
                confidence=0.95,
                reason="exact_fingerprint_match_with_stable_context",
                component_context=component_context,
            )

        elif len(key_matches) > 1:
            # Ambiguity: multiple logical elements share this key
            return ElementMatchResult(
                decision=MatchDecision.AMBIGUOUS,
                element_key=element_key,
                confidence=0.2,
                reason=f"multiple_logical_elements_matched_key_{len(key_matches)}",
                component_context=component_context,
            )

        # 4. If duplicate accessible names exist on the same route but have different context
        if same_name_role_matches:
            # Different structural context or attributes -> distinct logical elements
            if component_context or has_stable_identifier:
                return ElementMatchResult(
                    decision=MatchDecision.NEW_LOGICAL_ELEMENT,
                    element_key=element_key,
                    confidence=0.85,
                    reason="distinct_element_with_unique_structural_context",
                    component_context=component_context,
                )
            else:
                # Same name on same route without distinguishing structural context
                return ElementMatchResult(
                    decision=MatchDecision.AMBIGUOUS,
                    element_key=element_key,
                    confidence=0.25,
                    reason="duplicate_accessible_name_lacks_distinguishing_context",
                    component_context=component_context,
                )

        # 5. Sufficient evidence for a new logical element
        return ElementMatchResult(
            decision=MatchDecision.NEW_LOGICAL_ELEMENT,
            element_key=element_key,
            confidence=0.8,
            reason="new_logical_element_sufficient_evidence",
            component_context=component_context,
        )


def generate_locator_candidates(
    observation_id: str,
    website_id: str,
    tag_name: str,
    role: str | None = None,
    ax_name: str | None = None,
    attributes: dict[str, Any] | None = None,
    selector_candidates: list[str] | None = None,
    logical_element_id: str | None = None,
) -> list[LocatorCandidate]:
    """
    Synthesizes ranked candidate locators from observation evidence.
    Separates candidate generation from validation: all new candidates default to NOT_TESTED.
    """
    candidates: list[LocatorCandidate] = []
    seen_values: set[tuple[str, str]] = set()

    attrs = attributes or {}
    clean_ax = strip_volatile_text(str(ax_name or '')).strip() if ax_name else ''

    def add_candidate(strat: LocatorStrategy, val: str, snippet: str, conf: float):
        key = (strat.value, val)
        if key not in seen_values:
            seen_values.add(key)
            candidates.append(
                LocatorCandidate(
                    logical_element_id=logical_element_id,
                    observation_id=observation_id,
                    website_id=website_id,
                    strategy=strat,
                    value=val,
                    playwright_snippet=snippet,
                    validation_status=LocatorValidationStatus.NOT_TESTED,
                    confidence_score=conf,
                )
            )

    # 1. Test ID strategy (highest stability)
    tval = attrs.get('data-testid')
    if tval and is_attribute_stable('data-testid', tval):
        val_escaped = str(tval).replace('"', '\\"')
        add_candidate(
            LocatorStrategy.TEST_ID,
            str(tval),
            f'page.get_by_test_id("{val_escaped}")',
            0.95,
        )
    # Playwright's getByTestId reads data-testid only, so other test attributes are plain selectors
    for tid_key in ('data-test', 'data-qa', 'data-cy'):
        tval = attrs.get(tid_key)
        if tval and is_attribute_stable(tid_key, tval):
            add_candidate(
                LocatorStrategy.ATTRIBUTE,
                f'[{tid_key}="{tval}"]',
                f'page.locator(\'[{tid_key}="{tval}"]\')',
                0.92,
            )

    # 2. Role and Accessible Name strategy
    if role and clean_ax:
        r_escaped = role.replace('"', '\\"')
        ax_escaped = clean_ax.replace('"', '\\"')
        add_candidate(
            LocatorStrategy.ROLE_AND_NAME,
            f'role={role}[name="{clean_ax}"]',
            f'page.get_by_role("{r_escaped}", name="{ax_escaped}")',
            0.90,
        )

    # 3. Label strategy for input widgets
    # An accessible name that merely came from the placeholder is not a label
    is_placeholder_name = clean_ax == strip_volatile_text(str(attrs.get('placeholder') or '')).strip()
    if role in ('textbox', 'combobox', 'checkbox', 'radio', 'spinbutton') and clean_ax and not is_placeholder_name:
        ax_escaped = clean_ax.replace('"', '\\"')
        add_candidate(
            LocatorStrategy.LABEL,
            clean_ax,
            f'page.get_by_label("{ax_escaped}")',
            0.85,
        )

    # 4. Placeholder strategy
    placeholder = attrs.get('placeholder')
    if placeholder and isinstance(placeholder, str) and placeholder.strip():
        ph_clean = strip_volatile_text(placeholder).strip()
        if ph_clean:
            ph_escaped = ph_clean.replace('"', '\\"')
            add_candidate(
                LocatorStrategy.PLACEHOLDER,
                ph_clean,
                f'page.get_by_placeholder("{ph_escaped}")',
                0.80,
            )

    # 5. Stable attribute strategy (name or stable id)
    name_attr = attrs.get('name')
    if name_attr and is_attribute_stable('name', name_attr):
        add_candidate(
            LocatorStrategy.ATTRIBUTE,
            f'[name="{name_attr}"]',
            f'page.locator(\'[name="{name_attr}"]\')',
            0.75,
        )

    id_attr = attrs.get('id')
    if id_attr and is_attribute_stable('id', id_attr):
        add_candidate(
            LocatorStrategy.ATTRIBUTE,
            f'#{id_attr}',
            f'page.locator(\'#{id_attr}\')',
            0.70,
        )

    # Browser Use reports xpaths without a leading slash (html/body/...)
    def is_xpath(sel: str) -> bool:
        return sel.startswith(('/', 'xpath=', 'html/'))

    # 6. CSS selector candidates from browser inspection
    for sel in (selector_candidates or []):
        if sel and isinstance(sel, str) and not is_xpath(sel):
            add_candidate(
                LocatorStrategy.CSS,
                sel,
                f'page.locator("{sel}")',
                0.60,
            )

    # 7. XPath fallback
    for sel in (selector_candidates or []):
        if sel and isinstance(sel, str) and is_xpath(sel):
            add_candidate(
                LocatorStrategy.XPATH,
                sel,
                f'page.locator("{sel}")',
                0.40,
            )

    return candidates
