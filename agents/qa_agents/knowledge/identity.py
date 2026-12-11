from __future__ import annotations

import hashlib
import logging
import re
from enum import Enum
from typing import Any
from urllib.parse import urlparse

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


