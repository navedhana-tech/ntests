from __future__ import annotations

import hashlib
import json
import logging
import re
from enum import Enum
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)

# Patterns for volatile data that do NOT represent semantic state identity
VOLATILE_REGEX_PATTERNS = [
    re.compile(r'\b\d{1,2}:\d{2}(?::\d{2})?\s*(?:am|pm)?\b', re.IGNORECASE),  # clocks e.g. 12:00 PM, 14:30:15
    re.compile(r'\b\d{4}-\d{2}-\d{2}(?:T|\s)\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?\b'), # ISO timestamps
    re.compile(r'\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b', re.IGNORECASE), # UUIDs
    re.compile(r'\b(?:updated|last seen|synced|ago|seconds ago|minutes ago|hours ago)\b', re.IGNORECASE),
    re.compile(r'[?&](?:utm_[a-z]+|session_id|ref|source|token|csrf|nonce|timestamp|cb|cache_bust)=[^&\s]+', re.IGNORECASE),
]

# Query parameters that are typically tracking/volatile non-semantic noise
VOLATILE_QUERY_PARAMS = {
    'utm_source', 'utm_medium', 'utm_campaign', 'utm_term', 'utm_content',
    'fbclid', 'gclid', 'ref', 'source', '_t', '_ts', 'timestamp', 'nonce',
    'session_id', 'session', 'csrf', 'token', 'request_id', 'cb', 'cache_bust'
}


def strip_volatile_text(text: str) -> str:
    """Removes clocks, timestamps, dates, and session UUIDs from text."""
    if not text:
        return ""
    cleaned = text
    for pat in VOLATILE_REGEX_PATTERNS:
        cleaned = pat.sub("", cleaned)
    return " ".join(cleaned.split())


def normalize_route_and_params(url: str) -> tuple[str, str, dict[str, list[str]]]:
    """
    Normalizes a URL into:
    1. domain: scheme + netloc
    2. clean_route: route path without volatile query params
    3. semantic_params: dictionary of identity-bearing query params
    """
    if not url or url.startswith('about:'):
        return 'about:blank', url or 'about:blank', {}

    parsed = urlparse(url)
    domain = f"{parsed.scheme}://{parsed.netloc}".lower()
    path = parsed.path.rstrip('/') or '/'

    # Filter query parameters
    query_dict = parse_qs(parsed.query, keep_blank_values=False)
    semantic_dict = {
        k: v for k, v in query_dict.items()
        if k.lower() not in VOLATILE_QUERY_PARAMS
    }

    clean_query = urlencode(sorted(semantic_dict.items()), doseq=True)
    clean_route = f"{path}?{clean_query}" if clean_query else path
    return domain, clean_route, semantic_dict


class UIContext(BaseModel):
    """Observable UI interaction state: open dialogs, expanded menus, selected tabs."""
    active_dialogs: list[str] = Field(default_factory=list)
    expanded_elements: list[str] = Field(default_factory=list)
    active_tabs: list[str] = Field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not (self.active_dialogs or self.expanded_elements or self.active_tabs)

    def compute_hash(self) -> str:
        raw = f"D:{','.join(sorted(self.active_dialogs))}|EXP:{','.join(sorted(self.expanded_elements))}|TAB:{','.join(sorted(self.active_tabs))}"
        return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]

    model_config = ConfigDict(arbitrary_types_allowed=True)


class CanonicalStateIdentity(BaseModel):
    """
    Stable canonical identity used to group logically equivalent observations.
    Separated from ephemeral observation evidence (timestamps, clocks, screenshot).
    """
    canonical_id: str
    domain: str
    route: str
    normalized_title: str
    landmarks: list[str] = Field(default_factory=list)
    ui_context: UIContext = Field(default_factory=UIContext)
    element_signature: str = ""
    content_fingerprint: str = ""
    canonical_fingerprint: str = ""
    interaction_state_hash: str = ""

    model_config = ConfigDict(arbitrary_types_allowed=True)


class StateEquivalenceDecisionStatus(str, Enum):
    EQUIVALENT = "equivalent"
    DISTINCT = "distinct"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


class StateEquivalenceDecision(BaseModel):
    """Explicit decision explaining why two observations are equivalent, distinct, or ambiguous."""
    status: StateEquivalenceDecisionStatus
    is_equivalent: bool
    reason_code: str
    rationale: str
    source_canonical_id: str | None = None
    target_canonical_id: str | None = None
    differing_attributes: list[str] = Field(default_factory=list)

    model_config = ConfigDict(arbitrary_types_allowed=True)


class CanonicalStateIdentityBuilder:
    """Constructs deterministic CanonicalStateIdentity models from raw observation data."""

    @classmethod
    def build(
        cls,
        url: str,
        title: str = "",
        interactive_elements: list[dict[str, Any]] | None = None,
        landmarks: list[str] | None = None,
        text_corpus: list[str] | None = None,
        dom_state: Any = None,
    ) -> CanonicalStateIdentity:
        domain, route, _ = normalize_route_and_params(url)
        clean_title = strip_volatile_text(title).strip().lower()

        # Extract landmarks
        lms = sorted(landmarks or [])

        # Extract UI context
        dialogs = []
        expanded = []
        active_tabs = []
        elem_signatures = []
        semantic_texts = []

        elements = interactive_elements or []
        for elem in elements:
            tag = str(elem.get('tag_name') or 'elem').lower()
            role = str(elem.get('role') or '').lower()
            attrs = elem.get('attributes') or {}
            raw_ax = elem.get('ax_name') or elem.get('text_content') or elem.get('text') or ''
            clean_ax = strip_volatile_text(str(raw_ax)).strip().lower()

            # Active dialog / modal detection
            if role in ('dialog', 'alertdialog') or attrs.get('aria-modal') == 'true':
                dialogs.append(f"{role}:{clean_ax[:30] or tag}")
            elif 'modal' in tag or 'modal' in str(attrs.get('class', '')).lower():
                dialogs.append(f"modal:{clean_ax[:30] or tag}")

            # Expanded element detection (e.g. open menu, open accordion, open combobox)
            if attrs.get('aria-expanded') == 'true' or attrs.get('aria-expanded') is True:
                expanded.append(f"{tag}:{role}:{clean_ax[:30]}")

            # Active tab detection
            if role == 'tab' and (attrs.get('aria-selected') == 'true' or attrs.get('aria-selected') is True):
                active_tabs.append(f"tab:{clean_ax[:30]}")

            # Build semantic element signature without transient IDs or clocks
            if clean_ax or role:
                elem_signatures.append(f"{tag}:{role}:{clean_ax[:30]}")

            if clean_ax:
                semantic_texts.append(clean_ax)

        for txt in (text_corpus or []):
            st = strip_volatile_text(txt).strip().lower()
            if st and len(st) > 2:
                semantic_texts.append(st[:50])

        ui_ctx = UIContext(
            active_dialogs=sorted(list(set(dialogs))),
            expanded_elements=sorted(list(set(expanded))),
            active_tabs=sorted(list(set(active_tabs))),
        )
        ctx_hash = ui_ctx.compute_hash()

        # Sort element signatures and text corpus for strict determinism
        elem_signatures.sort()
        elem_sig_hash = hashlib.sha256("|".join(elem_signatures).encode('utf-8')).hexdigest()[:16]

        semantic_texts.sort()
        content_hash = hashlib.sha256("|".join(semantic_texts).encode('utf-8')).hexdigest()[:16]

        # Deterministic Canonical State Identity computation:
        # Grounded in Route + Title + Landmarks + UI Context + Element Signatures
        canonical_raw = (
            f"DOMAIN:{domain}|ROUTE:{route}|TITLE:{clean_title}|"
            f"LM:{','.join(lms)}|CTX:{ctx_hash}|ELEMS:{elem_sig_hash}"
        )
        canonical_id = hashlib.sha256(canonical_raw.encode('utf-8')).hexdigest()

        return CanonicalStateIdentity(
            canonical_id=canonical_id,
            domain=domain,
            route=route,
            normalized_title=clean_title,
            landmarks=lms,
            ui_context=ui_ctx,
            element_signature=elem_sig_hash,
            content_fingerprint=content_hash,
            canonical_fingerprint=canonical_id[:16],
            interaction_state_hash=ctx_hash,
        )


class StateEquivalenceEvaluator:
    """
    Deterministic state equivalence engine.
    Compares two observations or canonical identities and produces an explainable decision.
    """

    @classmethod
    def evaluate(
        cls,
        state_a: CanonicalStateIdentity | dict[str, Any] | None,
        state_b: CanonicalStateIdentity | dict[str, Any] | None,
    ) -> StateEquivalenceDecision:
        if state_a is None or state_b is None:
            return StateEquivalenceDecision(
                status=StateEquivalenceDecisionStatus.INSUFFICIENT_EVIDENCE,
                is_equivalent=False,
                reason_code="MISSING_OBSERVATION_DATA",
                rationale="One or both observations are None or missing; cannot determine state equivalence.",
            )

        # Convert to CanonicalStateIdentity if dicts or PageState
        id_a = state_a if isinstance(state_a, CanonicalStateIdentity) else cls._from_data(state_a)
        id_b = state_b if isinstance(state_b, CanonicalStateIdentity) else cls._from_data(state_b)

        if not id_a or not id_b:
            return StateEquivalenceDecision(
                status=StateEquivalenceDecisionStatus.INSUFFICIENT_EVIDENCE,
                is_equivalent=False,
                reason_code="MALFORMED_OBSERVATION_DATA",
                rationale="Could not construct canonical state identity from observation data.",
            )

        differing: list[str] = []

        # 1. Route match check
        if id_a.route != id_b.route:
            differing.append("route")
            return StateEquivalenceDecision(
                status=StateEquivalenceDecisionStatus.DISTINCT,
                is_equivalent=False,
                reason_code="ROUTE_MISMATCH",
                rationale=f"Routes differ: '{id_a.route}' vs '{id_b.route}'.",
                source_canonical_id=id_a.canonical_id,
                target_canonical_id=id_b.canonical_id,
                differing_attributes=["route"],
            )

        # 2. UI Context Check: Dialogs
        if id_a.ui_context.active_dialogs != id_b.ui_context.active_dialogs:
            differing.append("active_dialogs")
            return StateEquivalenceDecision(
                status=StateEquivalenceDecisionStatus.DISTINCT,
                is_equivalent=False,
                reason_code="DIALOG_STATE_DIFFERENCE",
                rationale=f"Active dialog states differ: {id_a.ui_context.active_dialogs} vs {id_b.ui_context.active_dialogs}.",
                source_canonical_id=id_a.canonical_id,
                target_canonical_id=id_b.canonical_id,
                differing_attributes=["active_dialogs"],
            )

        # 3. UI Context Check: Expanded Menus / Accordions
        if id_a.ui_context.expanded_elements != id_b.ui_context.expanded_elements:
            differing.append("expanded_elements")
            return StateEquivalenceDecision(
                status=StateEquivalenceDecisionStatus.DISTINCT,
                is_equivalent=False,
                reason_code="MENU_EXPANSION_DIFFERENCE",
                rationale=f"Expanded element states differ: {id_a.ui_context.expanded_elements} vs {id_b.ui_context.expanded_elements}.",
                source_canonical_id=id_a.canonical_id,
                target_canonical_id=id_b.canonical_id,
                differing_attributes=["expanded_elements"],
            )

        # 4. UI Context Check: Selected Tabs
        if id_a.ui_context.active_tabs != id_b.ui_context.active_tabs:
            differing.append("active_tabs")
            return StateEquivalenceDecision(
                status=StateEquivalenceDecisionStatus.DISTINCT,
                is_equivalent=False,
                reason_code="TAB_STATE_DIFFERENCE",
                rationale=f"Active tab selections differ: {id_a.ui_context.active_tabs} vs {id_b.ui_context.active_tabs}.",
                source_canonical_id=id_a.canonical_id,
                target_canonical_id=id_b.canonical_id,
                differing_attributes=["active_tabs"],
            )

        # 5. Interactive Elements Signature
        if id_a.element_signature != id_b.element_signature:
            differing.append("element_signature")
            return StateEquivalenceDecision(
                status=StateEquivalenceDecisionStatus.DISTINCT,
                is_equivalent=False,
                reason_code="INTERACTIVE_STRUCTURE_MISMATCH",
                rationale="Interactive element structures differ in count, roles, or accessible names.",
                source_canonical_id=id_a.canonical_id,
                target_canonical_id=id_b.canonical_id,
                differing_attributes=["element_signature"],
            )

        # 6. Title Check
        if id_a.normalized_title != id_b.normalized_title:
            differing.append("normalized_title")
            return StateEquivalenceDecision(
                status=StateEquivalenceDecisionStatus.DISTINCT,
                is_equivalent=False,
                reason_code="TITLE_MISMATCH",
                rationale=f"Normalized page titles differ: '{id_a.normalized_title}' vs '{id_b.normalized_title}'.",
                source_canonical_id=id_a.canonical_id,
                target_canonical_id=id_b.canonical_id,
                differing_attributes=["normalized_title"],
            )

        # If canonical IDs match
        return StateEquivalenceDecision(
            status=StateEquivalenceDecisionStatus.EQUIVALENT,
            is_equivalent=True,
            reason_code="EQUIVALENT_CANONICAL_MATCH",
            rationale="All semantic attributes (route, UI context, landmarks, and elements) are identical; observations represent the same logical canonical state.",
            source_canonical_id=id_a.canonical_id,
            target_canonical_id=id_b.canonical_id,
            differing_attributes=[],
        )

    @classmethod
    def _from_data(cls, data: Any) -> CanonicalStateIdentity | None:
        try:
            if data is None:
                return None
            if isinstance(data, CanonicalStateIdentity):
                return data

            if hasattr(data, 'model_dump'):
                data_dict = data.model_dump()
            elif isinstance(data, dict):
                data_dict = data
            else:
                data_dict = {}

            url = (
                getattr(data, 'url_full', None)
                or getattr(data, 'url', None)
                or data_dict.get('url_full')
                or data_dict.get('url')
                or ''
            )
            title = getattr(data, 'title', None) or data_dict.get('title') or ''
            elems = (
                getattr(data, 'interactive_elements', None)
                or data_dict.get('interactive_elements')
                or data_dict.get('elements')
                or []
            )
            landmarks = getattr(data, 'landmarks', None) or data_dict.get('landmarks') or []
            text_corpus = getattr(data, 'text_corpus', None) or data_dict.get('text_corpus') or []

            can_id = getattr(data, 'canonical_id', None) or data_dict.get('canonical_id')
            if can_id:
                route = getattr(data, 'url_route', None) or data_dict.get('url_route') or ''
                domain, clean_route, _ = normalize_route_and_params(url)
                ui_ctx_raw = getattr(data, 'ui_context_json', None) or data_dict.get('ui_context_json') or '{}'
                try:
                    ui_ctx_dict = json.loads(ui_ctx_raw) if isinstance(ui_ctx_raw, str) else (ui_ctx_raw or {})
                    ui_ctx = UIContext.model_validate(ui_ctx_dict)
                except Exception:
                    ui_ctx = UIContext()
                return CanonicalStateIdentity(
                    canonical_id=can_id,
                    domain=domain,
                    route=clean_route or route,
                    normalized_title=strip_volatile_text(title).strip().lower(),
                    landmarks=sorted(landmarks),
                    ui_context=ui_ctx,
                    canonical_fingerprint=can_id[:16],
                )

            return CanonicalStateIdentityBuilder.build(
                url=url,
                title=title,
                interactive_elements=elems,
                landmarks=landmarks,
                text_corpus=text_corpus,
            )
        except Exception as e:
            logger.debug(f"Failed to build canonical identity from data: {e}")
            return None

    @classmethod
    def _from_dict(cls, data: dict[str, Any]) -> CanonicalStateIdentity | None:
        return cls._from_data(data)
