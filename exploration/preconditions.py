from __future__ import annotations

import logging
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from browser_use.exploration.safety import ExplorationSafetyGate, SafetyDecisionStatus
from browser_use.exploration.state_identity import CanonicalStateIdentity, CanonicalStateIdentityBuilder, UIContext

logger = logging.getLogger(__name__)


class ElementPrecondition(BaseModel):
    """Grounded element-level preconditions required for an action to execute safely."""
    tag_name: str = 'button'
    role: str | None = None
    ax_name: str | None = None
    selector_candidates: list[str] = Field(default_factory=list)
    attributes_subset: dict[str, Any] = Field(default_factory=dict)
    stable_fingerprint: str | None = None

    model_config = ConfigDict(arbitrary_types_allowed=True)


class UIContextPrecondition(BaseModel):
    """UI state context preconditions (e.g. required open modal, expanded dropdown, active tab)."""
    required_dialog: str | None = None
    required_expanded: str | None = None
    required_tab: str | None = None
    disallowed_dialog: str | None = None

    model_config = ConfigDict(arbitrary_types_allowed=True)


class ReplayPreconditions(BaseModel):
    """Compact, grounded set of preconditions recorded with an action transition."""
    version: str = "1.0"
    source_canonical_id: str | None = None
    source_route: str = ""
    action_type: str = "click"
    target_element: ElementPrecondition | None = None
    required_ui_context: UIContextPrecondition = Field(default_factory=UIContextPrecondition)
    action_params: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    model_config = ConfigDict(arbitrary_types_allowed=True)


class PreconditionValidationStatus(str, Enum):
    PRECONDITIONS_SATISFIED = "preconditions_satisfied"
    SOURCE_STATE_MISMATCH = "source_state_mismatch"
    TARGET_NOT_FOUND = "target_not_found"
    TARGET_AMBIGUOUS = "target_ambiguous"
    UI_CONTEXT_MISMATCH = "ui_context_mismatch"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    SAFETY_BLOCKED = "safety_blocked"
    HISTORICAL_COMPATIBILITY_ALLOWED = "historical_compatibility_allowed"


class PreconditionValidationResult(BaseModel):
    """Detailed evaluation result before replaying an action transition."""
    status: PreconditionValidationStatus
    is_satisfied: bool
    reason_code: str
    rationale: str
    resolved_target_selector: str | None = None
    resolved_target_element: dict[str, Any] | None = None
    ambiguous_candidates_count: int = 0
    evaluated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    model_config = ConfigDict(arbitrary_types_allowed=True)


def extract_preconditions_from_source(
    source_canonical: CanonicalStateIdentity | None,
    action_type: str,
    action_params: dict[str, Any],
    target_meta: dict[str, Any] | None = None,
    source_route: str = "",
) -> ReplayPreconditions:
    """Extracts a compact, evidence-grounded ReplayPreconditions model from the source observation."""
    target_elem = None
    if target_meta:
        target_elem = ElementPrecondition(
            tag_name=target_meta.get('tag_name') or 'element',
            role=target_meta.get('role'),
            ax_name=target_meta.get('ax_name') or target_meta.get('text_content'),
            selector_candidates=list(target_meta.get('selector_candidates', [])),
            attributes_subset={
                k: v for k, v in (target_meta.get('attributes') or {}).items()
                if k in ('type', 'role', 'aria-expanded', 'aria-haspopup', 'aria-selected', 'name')
            },
        )
    elif 'selector' in action_params or 'selector_candidates' in action_params:
        target_elem = ElementPrecondition(
            tag_name='element',
            selector_candidates=action_params.get('selector_candidates', [action_params.get('selector')] if 'selector' in action_params else []),
            ax_name=action_params.get('ax_name'),
        )

    ui_precond = UIContextPrecondition()
    if source_canonical and source_canonical.ui_context:
        ctx = source_canonical.ui_context
        if ctx.active_dialogs:
            ui_precond.required_dialog = ctx.active_dialogs[0]
        if ctx.expanded_elements:
            ui_precond.required_expanded = ctx.expanded_elements[0]
        if ctx.active_tabs:
            ui_precond.required_tab = ctx.active_tabs[0]

    return ReplayPreconditions(
        version="1.0",
        source_canonical_id=source_canonical.canonical_id if source_canonical else None,
        source_route=source_canonical.route if source_canonical else source_route,
        action_type=action_type,
        target_element=target_elem,
        required_ui_context=ui_precond,
        action_params=dict(action_params or {}),
    )


class PreconditionValidator:
    """
    Validates that a live browser state satisfies recorded preconditions before replay.
    Guarantees that actions are not dispatched when:
    - Target element is missing or ambiguous
    - Source route or UI context mismatches
    - Safety gate blocks destination or consequential intent
    """

    @classmethod
    def validate(
        cls,
        preconditions_data: dict[str, Any] | ReplayPreconditions | None,
        current_live_state: dict[str, Any] | Any,
        safety_gate: ExplorationSafetyGate | None = None,
        current_elements: list[dict[str, Any]] | None = None,
        action_type: str | None = None,
        action_params: dict[str, Any] | None = None,
    ) -> PreconditionValidationResult:
        # Check current observation availability
        if current_live_state is None:
            return PreconditionValidationResult(
                status=PreconditionValidationStatus.INSUFFICIENT_EVIDENCE,
                is_satisfied=False,
                reason_code="MISSING_LIVE_STATE",
                rationale="Current live browser observation is None; cannot evaluate preconditions.",
            )

        # Extract current route and URL
        curr_url = getattr(current_live_state, 'url', None) or (
            current_live_state.get('url') if isinstance(current_live_state, dict) else ""
        ) or ""
        curr_title = getattr(current_live_state, 'title', None) or (
            current_live_state.get('title') if isinstance(current_live_state, dict) else ""
        ) or ""

        # Parse preconditions
        precond: ReplayPreconditions | None = None
        if isinstance(preconditions_data, ReplayPreconditions):
            precond = preconditions_data
        elif isinstance(preconditions_data, dict) and preconditions_data:
            try:
                precond = ReplayPreconditions.model_validate(preconditions_data)
            except Exception:
                # May be legacy unstructured dict
                precond = None

        # Build current canonical identity
        elems = current_elements or []
        if not elems:
            if hasattr(current_live_state, 'dom_state') and getattr(current_live_state, 'dom_state', None):
                # We can extract elements if passed or leave empty
                pass
            elif isinstance(current_live_state, dict):
                elems = current_live_state.get('interactive_elements') or current_live_state.get('elements') or []

        curr_canonical = CanonicalStateIdentityBuilder.build(
            url=curr_url,
            title=curr_title,
            interactive_elements=elems,
        )

        # -------------------------------------------------------------
        # 1. Historical Compatibility Policy for Transitions without Preconditions
        # -------------------------------------------------------------
        if not precond or not precond.target_element:
            return cls._validate_historical_compatibility(
                preconditions_data=preconditions_data,
                current_url=curr_url,
                current_canonical=curr_canonical,
                current_elements=elems,
                safety_gate=safety_gate,
                action_type=action_type or (precond.action_type if precond else None),
                action_params=action_params or (precond.action_params if precond else None),
            )

        # -------------------------------------------------------------
        # 2. Source Route Precondition Check
        # -------------------------------------------------------------
        if precond.source_route:
            norm_expected_route = precond.source_route.split('?')[0].rstrip('/') or '/'
            norm_actual_route = curr_canonical.route.split('?')[0].rstrip('/') or '/'
            if norm_actual_route != norm_expected_route:
                return PreconditionValidationResult(
                    status=PreconditionValidationStatus.SOURCE_STATE_MISMATCH,
                    is_satisfied=False,
                    reason_code="ROUTE_MISMATCH",
                    rationale=f"Current route '{norm_actual_route}' does not match expected source route '{norm_expected_route}'.",
                )

        # -------------------------------------------------------------
        # 3. UI Context Preconditions (Dialogs, Menus, Tabs)
        # -------------------------------------------------------------
        req_ctx = precond.required_ui_context
        if req_ctx.required_dialog:
            req_d_lower = req_ctx.required_dialog.lower()
            if not any(req_d_lower in d.lower() for d in curr_canonical.ui_context.active_dialogs):
                return PreconditionValidationResult(
                    status=PreconditionValidationStatus.UI_CONTEXT_MISMATCH,
                    is_satisfied=False,
                    reason_code="REQUIRED_DIALOG_MISSING",
                    rationale=f"Action requires active dialog '{req_ctx.required_dialog}', but none was observed.",
                )

        if req_ctx.required_expanded:
            req_exp_lower = req_ctx.required_expanded.lower()
            if not any(req_exp_lower in exp.lower() for exp in curr_canonical.ui_context.expanded_elements):
                return PreconditionValidationResult(
                    status=PreconditionValidationStatus.UI_CONTEXT_MISMATCH,
                    is_satisfied=False,
                    reason_code="REQUIRED_EXPANSION_MISSING",
                    rationale=f"Action requires expanded element '{req_ctx.required_expanded}', but element is collapsed.",
                )

        # -------------------------------------------------------------
        # 4. Target Element Resolution & Ambiguity Check
        # -------------------------------------------------------------
        target_precond = precond.target_element
        resolution = cls._resolve_target_unambiguously(target_precond, elems)

        if resolution["count"] == 0:
            return PreconditionValidationResult(
                status=PreconditionValidationStatus.TARGET_NOT_FOUND,
                is_satisfied=False,
                reason_code="TARGET_ELEMENT_NOT_FOUND",
                rationale=f"Target element ({target_precond.tag_name}, ax='{target_precond.ax_name}') could not be found in current page state.",
                ambiguous_candidates_count=0,
            )

        if resolution["count"] > 1:
            return PreconditionValidationResult(
                status=PreconditionValidationStatus.TARGET_AMBIGUOUS,
                is_satisfied=False,
                reason_code="TARGET_ELEMENT_AMBIGUOUS",
                rationale=f"Target element matches {resolution['count']} distinct elements with equal fidelity; refusing arbitrary choice.",
                ambiguous_candidates_count=resolution["count"],
            )

        resolved_elem = resolution["element"]
        resolved_selector = resolution["selector"]

        # -------------------------------------------------------------
        # 5. Phase 4 Safety Gate Check
        # -------------------------------------------------------------
        if safety_gate:
            safety_decision = safety_gate.evaluate_action(
                action_type=precond.action_type,
                action_params=precond.action_params,
                target_metadata=resolved_elem or {},
                current_url=curr_url,
            )
            if safety_decision.decision != SafetyDecisionStatus.ALLOWED:
                return PreconditionValidationResult(
                    status=PreconditionValidationStatus.SAFETY_BLOCKED,
                    is_satisfied=False,
                    reason_code=safety_decision.reason_code,
                    rationale=f"Action blocked by safety policy during precondition validation: {safety_decision.rationale}",
                    resolved_target_selector=resolved_selector,
                    resolved_target_element=resolved_elem,
                )

        # All preconditions satisfied
        return PreconditionValidationResult(
            status=PreconditionValidationStatus.PRECONDITIONS_SATISFIED,
            is_satisfied=True,
            reason_code="PRECONDITIONS_VERIFIED",
            rationale="Current live state satisfies all recorded route, UI context, and target element preconditions.",
            resolved_target_selector=resolved_selector,
            resolved_target_element=resolved_elem,
            ambiguous_candidates_count=1,
        )

    @classmethod
    def _resolve_target_unambiguously(
        cls,
        target: ElementPrecondition,
        elements: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """
        Attempts to locate the target element unambiguously.
        Scores candidate matches to detect exact matches and ambiguous multiple matches.
        """
        exact_matches = []
        high_score_matches = []

        target_cands = set(target.selector_candidates or [])
        target_ax = (target.ax_name or "").strip().lower()
        target_role = (target.role or "").strip().lower()
        target_tag = (target.tag_name or "").strip().lower()

        for elem in elements:
            score = 0
            elem_cands = set(elem.get('selector_candidates', []))
            elem_ax = (elem.get('ax_name') or elem.get('text_content') or '').strip().lower()
            elem_role = (elem.get('role') or '').strip().lower()
            elem_tag = (elem.get('tag_name') or '').strip().lower()

            # Selector intersection match
            if target_cands and target_cands & elem_cands:
                score += 5

            # Accessible name exact match
            if target_ax and elem_ax == target_ax:
                score += 4

            # Role match
            if target_role and elem_role == target_role:
                score += 2

            # Tag match
            if target_tag and elem_tag == target_tag:
                score += 1

            if score >= 9:
                exact_matches.append((score, elem))
            elif score >= 5:
                high_score_matches.append((score, elem))

        pool = exact_matches if exact_matches else high_score_matches

        if not pool:
            return {"count": 0, "element": None, "selector": None}

        # Check for ambiguity: multiple elements with the exact same highest score
        max_score = max(s for s, _ in pool)
        top_tier = [elem for s, elem in pool if s == max_score]

        if len(top_tier) > 1:
            return {"count": len(top_tier), "element": None, "selector": None}

        chosen_elem = top_tier[0]
        chosen_selector = None
        # Choose best selector
        for cand in (target.selector_candidates or []):
            if cand in chosen_elem.get('selector_candidates', []):
                chosen_selector = cand
                break
        if not chosen_selector and chosen_elem.get('selector_candidates'):
            chosen_selector = chosen_elem['selector_candidates'][0]

        return {"count": 1, "element": chosen_elem, "selector": chosen_selector}

    @classmethod
    def _validate_historical_compatibility(
        cls,
        preconditions_data: Any,
        current_url: str,
        current_canonical: CanonicalStateIdentity,
        current_elements: list[dict[str, Any]],
        safety_gate: ExplorationSafetyGate | None,
        action_type: str | None = None,
        action_params: dict[str, Any] | None = None,
    ) -> PreconditionValidationResult:
        """
        Applies documented conservative compatibility policy for historical records without preconditions.
        """
        # If preconditions_data has simple selector
        raw_dict = preconditions_data if isinstance(preconditions_data, dict) else {}
        target_selector = raw_dict.get('selector') or raw_dict.get('target_element_selector')
        ax_name = raw_dict.get('ax_name')
        act_type = action_type or raw_dict.get('action_type', 'click')
        act_params = action_params or raw_dict.get('action_params', {})

        if not target_selector and not ax_name:
            # Replay navigation or action without specific element - still run safety check!
            if safety_gate:
                sec_check = safety_gate.evaluate_action(
                    action_type=act_type,
                    action_params=act_params,
                    target_metadata={},
                    current_url=current_url,
                )
                if sec_check.decision != SafetyDecisionStatus.ALLOWED:
                    return PreconditionValidationResult(
                        status=PreconditionValidationStatus.SAFETY_BLOCKED,
                        is_satisfied=False,
                        reason_code=sec_check.reason_code,
                        rationale=f"Historical replay blocked by safety policy: {sec_check.rationale}",
                    )

            return PreconditionValidationResult(
                status=PreconditionValidationStatus.HISTORICAL_COMPATIBILITY_ALLOWED,
                is_satisfied=True,
                reason_code="HISTORICAL_DEFAULT_ALLOW",
                rationale="Historical transition has no target element requirement; permitted under compatibility policy.",
            )

        # Attempt to find element
        matched = []
        for elem in current_elements:
            cands = elem.get('selector_candidates', [])
            e_ax = (elem.get('ax_name') or '').strip().lower()
            if target_selector and target_selector in cands:
                matched.append(elem)
            elif ax_name and e_ax == str(ax_name).strip().lower():
                matched.append(elem)

        if len(matched) == 0:
            return PreconditionValidationResult(
                status=PreconditionValidationStatus.TARGET_NOT_FOUND,
                is_satisfied=False,
                reason_code="HISTORICAL_TARGET_NOT_FOUND",
                rationale=f"Historical target '{target_selector or ax_name}' is not present in live page state.",
            )

        if len(matched) > 1:
            return PreconditionValidationResult(
                status=PreconditionValidationStatus.TARGET_AMBIGUOUS,
                is_satisfied=False,
                reason_code="HISTORICAL_TARGET_AMBIGUOUS",
                rationale=f"Historical target matches {len(matched)} elements ambiguously in live page state.",
                ambiguous_candidates_count=len(matched),
            )

        resolved_elem = matched[0]
        resolved_sel = (
            target_selector if target_selector in resolved_elem.get('selector_candidates', [])
            else resolved_elem['selector_candidates'][0] if resolved_elem.get('selector_candidates')
            else None
        )

        # Run safety check
        if safety_gate:
            sec_check = safety_gate.evaluate_action(
                action_type=act_type,
                action_params=act_params,
                target_metadata=resolved_elem,
                current_url=current_url,
            )
            if sec_check.decision != SafetyDecisionStatus.ALLOWED:
                return PreconditionValidationResult(
                    status=PreconditionValidationStatus.SAFETY_BLOCKED,
                    is_satisfied=False,
                    reason_code=sec_check.reason_code,
                    rationale=f"Historical replay blocked by safety policy: {sec_check.rationale}",
                )

        return PreconditionValidationResult(
            status=PreconditionValidationStatus.HISTORICAL_COMPATIBILITY_ALLOWED,
            is_satisfied=True,
            reason_code="HISTORICAL_COMPATIBILITY_ALLOWED",
            rationale="Historical transition satisfied conservative compatibility checks.",
            resolved_target_selector=resolved_sel,
            resolved_target_element=resolved_elem,
        )
