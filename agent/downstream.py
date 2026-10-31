"""
Stage 2B Step 7 — Downstream Agent Entry Points & Evidence-Grounded Test Specifications.

Provides first-class, read-only agent entry points consuming the Stage 2B Step 5
knowledge consumers:
1. AutomationTestDevelopmentAgent (Workflow analysis, evidence gaps, declarative test specifications)
2. ManualTestingAgent (Catalog inspection, accessibility gaps, test ideas labeled as suggestions)
3. WebsiteAnalyzerAgent (4-tier structured audit, facts vs heuristics, strict non-compliance disclaimers)

Invariants:
- Strictly read-only: does not execute browser actions or emit executable test files (.py, .js, .ts).
- Disentangles action dispatch from application outcome: dispatch success != validated outcome.
- Enforces strict website_id boundary isolation across all agent operations.
- Preserves credential sanitization across all outputs.
- Destructive actions flagged with mandatory human-approval gates.
- Gracefully handles empty knowledge, legacy Schema v1 databases, and incomplete evidence.
"""

from __future__ import annotations

from datetime import datetime, timezone
from collections import deque
import csv
import io
import logging
import re
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from browser_use.knowledge.consumers import (
    AutomationTestConsumer,
    AutomationWorkflowStepSummary,
    AutomationWorkflowSummary,
    ManualTestIdea,
    ManualTestingConsumer,
    ManualTestingGuidance,
    StructuredWebsiteAudit,
    WebsiteAnalyzerConsumer,
)
from browser_use.knowledge.snapshot import (
    sanitize_action_params,
    sanitize_dict_data,
)
from browser_use.knowledge.views import (
    AutomationTransitionView,
    ElementDescriptor,
    ManualLogicalElementView,
    ValidationStatus,
)

logger = logging.getLogger(__name__)


# =============================================================================
# 1. Automation Test-Development Agent Models & Entry Point
# =============================================================================

class TargetElementEvidence(BaseModel):
    """Grounded evidence identifying the intended UI element."""
    tag_name: str
    role: str | None = None
    ax_name: str | None = None
    logical_element_id: str | None = None
    target_element_id: str | None = None
    selector_hint: str | None = None
    resolution_status: str  # "resolved" | "unresolved" | "ambiguous"
    resolution_diagnostic: str | None = None

    model_config = ConfigDict(arbitrary_types_allowed=True)


class LocatorProvenance(BaseModel):
    """Validation history, ranking score, and execution safety for the selected locator."""
    strategy: str
    value: str
    playwright_snippet: str | None = None
    confidence_score: float = 0.5
    reliability_score: float = 0.5
    validation_status: str  # "validated" | "not_tested" | "stale" | "ambiguous" | "failed"
    matched_count: int = 1
    is_safe_for_execution: bool = False
    context_applicability: str = "unknown"
    uncertainty_reasons: list[str] = Field(default_factory=list)
    last_validated_at: datetime | None = None

    model_config = ConfigDict(arbitrary_types_allowed=True)


class StepAssertion(BaseModel):
    """Post-action verification assertion grounded in observed outcome evidence."""
    assertion_type: str  # "url_matches" | "route_matches" | "element_visible" | "post_action_outcome_verified" | "state_reached"
    expected_value: Any
    is_grounded_in_observation: bool = True
    description: str = ""

    model_config = ConfigDict(arbitrary_types_allowed=True)


class DestructiveActionReview(BaseModel):
    """Safety classification and human-approval requirements for high-risk actions."""
    is_destructive: bool = False
    risk_level: str = "none"  # "none" | "low" | "medium" | "high"
    action_type: str
    target_label: str | None = None
    review_reason: str = ""
    review_notes: str = ""
    requires_human_approval: bool = False

    @property
    def requires_human_review(self) -> bool:
        return self.requires_human_approval

    @property
    def destructive_risk_level(self) -> str:
        return self.risk_level

    model_config = ConfigDict(arbitrary_types_allowed=True)


class RequiredPreconditions(BaseModel):
    """Preconditions required before executing a test step or workflow."""
    initial_url: str | None = None
    initial_route: str | None = None
    required_state_id: str | None = None
    precondition_status: str = "unverified"
    context_requirements: dict[str, Any] = Field(default_factory=dict)
    is_supported: bool = False

    model_config = ConfigDict(arbitrary_types_allowed=True)


class TestStepSpecification(BaseModel):
    """
    Structured declarative test step grounded in stored exploration evidence.
    Contains strictly non-executable data models (no executable script code).
    """
    __test__ = False

    step_number: int
    transition_id: str
    source_route: str
    target_route: str | None = None
    source_state_id: str
    target_state_id: str | None = None
    action_type: str
    action_params: dict[str, Any] = Field(default_factory=dict)
    target_element: TargetElementEvidence | None = None
    locator: LocatorProvenance | None = None
    expected_outcome: str | None = None
    assertions: list[StepAssertion] = Field(default_factory=list)
    destructive_review: DestructiveActionReview | None = None
    is_execution_candidate: bool = False
    is_executable: bool = False
    rejection_reasons: list[str] = Field(default_factory=list)

    @field_validator("is_executable")
    @classmethod
    def validate_step_non_executable(cls, v: bool) -> bool:
        if v is True:
            raise ValueError(
                "NON-EXECUTABLE INVARIANT VIOLATION: Individual test steps cannot be marked as executable in Stage 2B."
            )
        return False

    @property
    def requires_human_approval(self) -> bool:
        return bool(self.destructive_review and self.destructive_review.requires_human_approval)

    @property
    def requires_human_review(self) -> bool:
        return self.requires_human_approval

    def model_copy(self, *, update: dict[str, Any] | None = None, deep: bool = False) -> TestStepSpecification:
        if update and update.get("is_executable") is True:
            raise ValueError(
                "NON-EXECUTABLE INVARIANT VIOLATION: Individual test steps cannot be marked as executable in Stage 2B."
            )
        return super().model_copy(update=update, deep=deep)

    model_config = ConfigDict(arbitrary_types_allowed=True, validate_assignment=True)


class TestSpecification(BaseModel):
    """
    Evidence-grounded test specification generated from persistent knowledge.

    Invariants:
    - Strictly declarative and non-executable (code generation blocked).
    - Preserves website boundary isolation.
    - Credential sanitization enforced across all params and preconditions.
    - Destructive actions flagged with explicit human approval gates.
    - Steps lacking verified outcomes or safe locators are rejected as execution candidates.
    """
    __test__ = False

    specification_id: str = Field(default_factory=lambda: f"spec_{uuid4().hex[:12]}")
    website_id: str
    workflow_run_id: str | None = None
    title: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    initial_route: str | None = None
    preconditions: RequiredPreconditions = Field(default_factory=RequiredPreconditions)
    steps: list[TestStepSpecification] = Field(default_factory=list)
    execution_ready_steps_count: int = 0
    incomplete_steps_count: int = 0
    overall_readiness: str = "INCOMPLETE_EVIDENCE"  # "READY_FOR_SPECIFICATION" | "PARTIALLY_SPECIFIED" | "REJECTED_INCOMPLETE_EVIDENCE"
    destructive_actions_count: int = 0
    requires_human_approval: bool = False
    cleanup_instructions: list[str] = Field(default_factory=list)
    specification_policy_note: str = (
        "READ-ONLY SPECIFICATION: This document is a declarative specification "
        "grounded in observed browser evidence. Executable code generation (.py/.js/.ts) "
        "and autonomous browser execution are strictly disabled in Stage 2B."
    )
    historical_outcome_disclaimer: str = (
        "Historical validation of an action outcome reflects recorded browser observation "
        "and does not guarantee the same application state change on future runs. "
        "Flakiness, external dependencies, and dynamic DOM states require live runtime verification."
    )
    rejection_summary: list[dict[str, Any]] = Field(default_factory=list)
    script_emission_blocked: bool = True
    is_executable: bool = False

    @field_validator("is_executable")
    @classmethod
    def validate_spec_non_executable(cls, v: bool) -> bool:
        if v is True:
            raise ValueError(
                "NON-EXECUTABLE INVARIANT VIOLATION: Test specifications are strictly declarative in Stage 2B. "
                "is_executable cannot be set to True."
            )
        return False

    @field_validator("script_emission_blocked")
    @classmethod
    def validate_script_emission_blocked(cls, v: bool) -> bool:
        if v is False:
            raise ValueError(
                "SCRIPT EMISSION INVARIANT VIOLATION: Executable script generation is strictly blocked in Stage 2B."
            )
        return True

    @property
    def requires_human_review(self) -> bool:
        return self.requires_human_approval

    def model_copy(self, *, update: dict[str, Any] | None = None, deep: bool = False) -> TestSpecification:
        if update:
            if update.get("is_executable") is True:
                raise ValueError(
                    "NON-EXECUTABLE INVARIANT VIOLATION: Cannot set is_executable=True via model_copy."
                )
            if update.get("script_emission_blocked") is False:
                raise ValueError(
                    "SCRIPT EMISSION INVARIANT VIOLATION: Cannot set script_emission_blocked=False via model_copy."
                )
        return super().model_copy(update=update, deep=deep)

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump()

    def to_json(self, indent: int = 2) -> str:
        return self.model_dump_json(indent=indent)

    model_config = ConfigDict(arbitrary_types_allowed=True, validate_assignment=True)


def classify_destructive_action(
    action_type: str,
    action_params: dict[str, Any] | None = None,
    target_element: ElementDescriptor | TargetElementEvidence | None = None,
    target_name: str | None = None,
    locator_snippet: str | None = None,
) -> DestructiveActionReview:
    """
    Evaluates action type, parameters, target element, and selector metadata
    to identify destructive, sensitive, or high-risk operations requiring explicit human approval.
    """
    tokens_to_check: list[str] = [
        str(action_type or "").lower(),
        str(target_name or "").lower(),
        str(locator_snippet or "").lower(),
    ]
    if target_element:
        attrs = getattr(target_element, "attributes", None) or {}
        if not isinstance(attrs, dict):
            attrs = {}
        text_val = (
            getattr(target_element, "text_content", None)
            or getattr(target_element, "text_preview", None)
            or ""
        )
        tokens_to_check.extend([
            str(getattr(target_element, "ax_name", "") or "").lower(),
            str(getattr(target_element, "role", "") or "").lower(),
            str(getattr(target_element, "tag_name", "") or "").lower(),
            str(attrs.get("data-testid", "")).lower(),
            str(attrs.get("name", "")).lower(),
            str(attrs.get("id", "")).lower(),
            str(attrs.get("aria-label", "")).lower(),
            str(text_val or "").lower(),
        ])
    if action_params:
        for k, v in action_params.items():
            tokens_to_check.append(str(k).lower())
            if isinstance(v, str):
                tokens_to_check.append(v.lower())

    haystack = " ".join(tokens_to_check)
    # Normalize underscores and hyphens to spaces so snake_case (e.g. delete_user, purge_cluster_data) matches word boundaries
    normalized_haystack = re.sub(r'[\W_]+', ' ', haystack)
    target_label = target_name or (target_element.ax_name if target_element else None)

    # High-risk patterns: payments, permanent deletions, credential/privilege alterations
    high_risk_patterns = [
        (
            r"\b(?:pay|payment|purchase|buy|checkout|submit\s+order|place\s+order|charge|transfer|subscribe)\b",
            "Action initiates or executes a commercial payment or financial transaction.",
        ),
        (
            r"\b(?:delete|remove|destroy|drop|terminate|purge|wipe|cancel\s+account|close\s+account)\b",
            "Action permanently deletes or removes resources or user accounts.",
        ),
        (
            r"\b(?:reset\s+password|change\s+password|update\s+password|change\s+email|revoke|grant\s+admin)\b",
            "Action alters critical authentication credentials or administrative privileges.",
        ),
    ]

    for pattern, reason in high_risk_patterns:
        if re.search(pattern, normalized_haystack, flags=re.IGNORECASE):
            return DestructiveActionReview(
                is_destructive=True,
                risk_level="high",
                action_type=action_type,
                target_label=target_label,
                review_reason=reason,
                review_notes=(
                    f"HIGH RISK ACTION: {reason} "
                    "Automated replay is forbidden without explicit human approval."
                ),
                requires_human_approval=True,
            )

    # Medium-risk patterns: settings changes, profile updates, account unlinking
    medium_risk_patterns = [
        (
            r"\b(?:edit\s+profile|save\s+settings|update\s+profile|change\s+username|unlink|deactivate|disable)\b",
            "Action alters user profile or account configuration settings.",
        ),
    ]

    for pattern, reason in medium_risk_patterns:
        if re.search(pattern, normalized_haystack, flags=re.IGNORECASE):
            return DestructiveActionReview(
                is_destructive=True,
                risk_level="medium",
                action_type=action_type,
                target_label=target_label,
                review_reason=reason,
                review_notes=(
                    f"MEDIUM RISK ACTION: {reason} "
                    "Requires human confirmation before automated test execution."
                ),
                requires_human_approval=True,
            )

    return DestructiveActionReview(
        is_destructive=False,
        risk_level="none",
        action_type=action_type,
        target_label=target_label,
        review_reason="Standard non-destructive user interface interaction.",
        review_notes="",
        requires_human_approval=False,
    )

    return DestructiveActionReview(
        is_destructive=False,
        risk_level="none",
        action_type=action_type,
        target_label=target_label,
        review_reason="Standard non-destructive user interface interaction.",
        review_notes="",
        requires_human_approval=False,
    )


class AutomationWorkflowAnalysis(BaseModel):
    """End-to-end analysis of observed workflow completeness for test specification."""
    website_id: str
    run_id: str | None = None
    total_steps: int = 0
    safe_steps: int = 0
    unsafe_steps: int = 0
    specification_readiness: str  # "READY_FOR_SPECIFICATION" | "INCOMPLETE_EVIDENCE"
    observed_steps: list[AutomationWorkflowStepSummary] = Field(default_factory=list)
    evidence_gaps: list[dict[str, Any]] = Field(default_factory=list)
    grounded_transitions: list[str] = Field(default_factory=list)
    ungrounded_transitions: list[str] = Field(default_factory=list)
    provenance_records: list[dict[str, Any]] = Field(default_factory=list)
    specification_recommendation: str
    action_dispatch_vs_outcome_warning: str = (
        "Successful action dispatch does NOT guarantee a validated post-action outcome. "
        "Test generation requires verified post-action outcomes."
    )
    script_emission_blocked: bool = True
    execution_invariants_preserved: bool = True

    model_config = ConfigDict(arbitrary_types_allowed=True)


SIGN_OUT_LABEL = re.compile(r'\b(log ?out|sign ?out)\b', re.IGNORECASE)


def _control_name(tr: AutomationTransitionView) -> str:
    element = tr.target_element
    return (element.ax_name if element else None) or (element.tag_name if element else None) or 'element'


def _path_title(path: list[AutomationTransitionView]) -> str:
    last = path[-1]
    if last.action_type == 'navigate':
        return f"{last.source_route}: open {last.target_route}"
    destination = f" reaches {last.target_route}" if last.target_route and last.target_route != last.source_route else ''
    return f"{last.source_route}: {last.action_type} '{_control_name(last)}'{destination}"


def _submits_form(tr: AutomationTransitionView) -> bool:
    element = tr.target_element
    if tr.action_type != 'click' or not element:
        return False
    return element.tag_name.lower() == 'button' and str(element.attributes.get('type') or 'submit').lower() == 'submit'


def _shortest_paths(start: str, transitions: list[AutomationTransitionView]) -> dict[str, list[AutomationTransitionView]]:
    paths: dict[str, list[AutomationTransitionView]] = {start: []}
    queue = deque([start])
    while queue:
        state = queue.popleft()
        for tr in transitions:
            if tr.source_state_id == state and tr.target_state_id and tr.target_state_id not in paths:
                paths[tr.target_state_id] = [*paths[state], tr]
                queue.append(tr.target_state_id)
    return paths


def plan_test_paths(transitions: list[AutomationTransitionView]) -> list[list[AutomationTransitionView]]:
    """
    Turns verified transitions into test paths: the shortest way from the first page to each
    behaviour. Later behaviours go first because their paths also cover the earlier ones.
    Pages first reached after logging in get a path that logs in first, even if exploration
    went there by URL, since a test starts with no session.
    """
    if not transitions:
        return []
    fills = ('input', 'fill', 'type', 'select', 'select_option', 'select_dropdown')
    fills_by_route: dict[str, list[AutomationTransitionView]] = {}
    for tr in transitions:
        if tr.action_type in fills:
            known = fills_by_route.setdefault(tr.source_route, [])
            if all(t.target_element_id != tr.target_element_id for t in known):
                known.append(tr)

    def needs_login_form(tr: AutomationTransitionView) -> bool:
        return _submits_form(tr) and tr.target_route != tr.source_route and any(
            t.target_element and str(t.target_element.attributes.get('type')).lower() == 'password'
            for t in fills_by_route.get(tr.source_route, [])
        )

    login = next((tr for tr in transitions if needs_login_form(tr)), None)
    public_routes = {transitions[0].source_route}
    if login:
        for tr in transitions:
            if tr is login:
                break
            public_routes.update(r for r in (tr.source_route, tr.target_route) if r)
    is_public = lambda tr: not login or (tr.source_route in public_routes and (tr.target_route or tr.source_route) in public_routes)

    # Signing out mid-path would undo the session the rest of the path relies on
    usable = [tr for tr in transitions if not SIGN_OUT_LABEL.search(_control_name(tr))]
    public_paths = _shortest_paths(transitions[0].source_state_id, [t for t in usable if is_public(t)])
    session_paths = _shortest_paths(login.target_state_id, usable) if login and login.target_state_id else {}

    def expand(steps: list[AutomationTransitionView]) -> list[AutomationTransitionView]:
        expanded: list[AutomationTransitionView] = []
        for step in steps:
            if step.action_type in fills:
                continue  # added once, right before the control that submits them
            if _submits_form(step):
                expanded.extend(fills_by_route.get(step.source_route, []))
            expanded.append(step)
        return expanded

    paths, covered, seen = [], set(), set()
    for tr in reversed(transitions):
        behaviour = (tr.source_route, tr.action_type, tr.target_element_id or tr.target_route, tr.target_route)
        if tr.transition_id in covered or behaviour in seen:
            continue
        seen.add(behaviour)
        if is_public(tr) or tr is login:
            # A public page with no recorded path can simply be opened directly
            steps = [*public_paths.get(tr.source_state_id, []), tr]
        else:
            if tr.source_state_id not in session_paths or login.source_state_id not in public_paths:
                logger.info(f"Left out a test for {tr.source_route}: no verified path to it from a login")
                continue
            steps = [*public_paths[login.source_state_id], login, *session_paths[tr.source_state_id], tr]
        path = expand(steps)
        if tr.action_type in fills and not any(t.transition_id == tr.transition_id for t in path):
            path.append(tr)
        covered.update(t.transition_id for t in path)
        paths.append(path)
    return paths


class AutomationTestDevelopmentAgent:
    """
    Downstream agent entry point for automation test development.

    Responsibilities:
    - Inspects persistent website intelligence and assesses workflow completeness.
    - Differentiates observed actions from grounded post-action application outcomes.
    - Identifies missing target resolution, locator validation, and post-action evidence.
    - Refuses to describe incompletely verified workflows as ready for automated execution.
    - Strictly read-only: does not generate executable test files or execute browser actions.
    """

    def __init__(
        self,
        website_id: str,
        store: Any | None = None,
        consumer: AutomationTestConsumer | None = None,
        run_id: str | None = None,
    ) -> None:
        if not website_id or not website_id.strip():
            raise ValueError("website_id is required to enforce website boundary isolation.")

        self.website_id = website_id.strip()
        self.run_id = run_id
        if consumer is not None:
            self.consumer = consumer
        elif store is not None:
            self.consumer = store.get_automation_consumer()
        else:
            raise ValueError("Either 'store' or 'consumer' must be provided.")

    def analyze_workflow(self, route: str | None = None) -> AutomationWorkflowAnalysis:
        """
        Analyzes the observed workflow for the website/run, producing structured
        specification readiness and missing-evidence diagnostics.
        """
        summary: AutomationWorkflowSummary = self.consumer.summarize_workflow(
            website_id=self.website_id,
            run_id=self.run_id,
            route=route,
        )

        grounded: list[str] = []
        ungrounded: list[str] = []
        provenance: list[dict[str, Any]] = []

        for step in summary.steps:
            prov = {
                "step_index": step.step_index,
                "transition_id": step.transition_id,
                "source_route": step.source_route,
                "target_route": step.target_route,
                "action_type": step.action_type,
                "locator_strategy": step.recommended_locator_strategy,
                "locator_snippet": step.recommended_locator_snippet,
                "target_resolution_status": step.target_resolution_status,
                "action_dispatch_status": step.action_dispatch_status,
                "post_action_outcome": step.post_action_outcome,
                "is_safe": step.is_safe_for_test_generation,
            }
            provenance.append(prov)

            if step.is_safe_for_test_generation:
                grounded.append(step.transition_id)
            else:
                ungrounded.append(step.transition_id)

        if summary.total_transitions == 0:
            rec = "No workflow transitions recorded for this website. Exploration must be executed first."
        elif summary.workflow_readiness == "READY_FOR_SPECIFICATION":
            rec = (
                f"All {summary.safe_transitions_count} step(s) are fully verified and safe for test specification. "
                "Note: Executable script generation is disabled in Stage 2B."
            )
        else:
            rec = (
                f"Workflow contains {summary.unsafe_transitions_count} unverified or incomplete step(s) out of "
                f"{summary.total_transitions} total step(s). In accordance with safety contracts, automated "
                "test specification must be refused until post-action outcomes and target locators are confirmed."
            )

        return AutomationWorkflowAnalysis(
            website_id=self.website_id,
            run_id=self.run_id,
            total_steps=summary.total_transitions,
            safe_steps=summary.safe_transitions_count,
            unsafe_steps=summary.unsafe_transitions_count,
            specification_readiness=summary.workflow_readiness,
            observed_steps=summary.steps,
            evidence_gaps=summary.missing_evidence_summary,
            grounded_transitions=grounded,
            ungrounded_transitions=ungrounded,
            provenance_records=provenance,
            specification_recommendation=rec,
        )

    def get_safe_steps_for_specification(self) -> list[AutomationWorkflowStepSummary]:
        """Convenience method returning strictly validated steps."""
        analysis = self.analyze_workflow()
        return [s for s in analysis.observed_steps if s.is_safe_for_test_generation]

    def generate_test_specification(
        self,
        route: str | None = None,
        title: str | None = None,
        transitions: list[AutomationTransitionView] | None = None,
    ) -> TestSpecification:
        """
        Generates a structured, evidence-grounded, non-executable test specification
        from validated stored workflows.

        Enforces:
        1. Target element resolved
        2. Locator safe for execution (validated, unique, safe context)
        3. Preconditions supported by evidence
        4. Post-action outcome validated (dispatch != outcome)
        5. Website and route context consistency
        6. Credential redaction across all parameters and preconditions
        7. Destructive actions flagged with explicit human approval gates
        8. Read-only specification: executable code generation is blocked.
        """
        if transitions is not None:
            observed_transitions = transitions
        else:
            observed_transitions = self.consumer.get_workflow_transitions(
                website_id=self.website_id,
                run_id=self.run_id,
                route=route,
            )

        # Retrieve broader transition catalog for inverse transition discovery
        all_transitions: list[AutomationTransitionView] = []
        try:
            all_transitions = self.consumer.get_workflow_transitions(
                website_id=self.website_id,
                limit=200,
            )
        except Exception as e:
            logger.debug(f"Could not load full transition catalog for inverse lookup: {e}")

        step_specs: list[TestStepSpecification] = []

        for idx, tr in enumerate(observed_transitions, start=1):
            rejection_reasons: list[str] = []

            # 1. Context-aware parameter and attribute sanitization
            target_meta = None
            if tr.target_element:
                target_meta = {
                    "tag_name": tr.target_element.tag_name,
                    "role": tr.target_element.role,
                    "ax_name": tr.target_element.ax_name,
                    "attributes": tr.target_element.attributes,
                }
            sanitized_params = sanitize_action_params(tr.action_params, target_metadata=target_meta)

            # 2. Target element evidence
            target_ev: TargetElementEvidence | None = None
            if tr.target_element or tr.target_element_id:
                target_ev = TargetElementEvidence(
                    tag_name=tr.target_element.tag_name if tr.target_element else "unknown",
                    role=tr.target_element.role if tr.target_element else None,
                    ax_name=tr.target_element.ax_name if tr.target_element else None,
                    logical_element_id=tr.logical_element_id or (tr.target_element.logical_element_id if tr.target_element else None),
                    target_element_id=tr.target_element_id or (tr.target_element.id if tr.target_element else None),
                    selector_hint=tr.target_element.selector_candidates[0] if (tr.target_element and tr.target_element.selector_candidates) else None,
                    resolution_status=tr.target_resolution_status,
                    resolution_diagnostic=tr.target_resolution_diagnostic,
                )

            # 3. Locator selection and provenance tracking
            chosen_locator = tr.recommended_locator
            if chosen_locator is None and tr.all_locators:
                chosen_locator = tr.all_locators[0]

            loc_prov: LocatorProvenance | None = None
            if chosen_locator:
                rec = chosen_locator
                strat_val = rec.strategy.value if hasattr(rec.strategy, 'value') else str(rec.strategy)
                val_status_val = rec.validation_status.value if hasattr(rec.validation_status, 'value') else str(rec.validation_status)
                ctx_app_val = rec.context_applicability.value if hasattr(rec.context_applicability, 'value') else str(rec.context_applicability)

                matched_cnt = 1
                if tr.validation_history:
                    matched_cnt = tr.validation_history[0].get("matched_count", 1)

                loc_prov = LocatorProvenance(
                    strategy=strat_val,
                    value=rec.value,
                    playwright_snippet=rec.playwright_snippet,
                    confidence_score=rec.confidence_score,
                    reliability_score=rec.reliability_score,
                    validation_status=val_status_val,
                    matched_count=matched_cnt,
                    is_safe_for_execution=rec.is_safe_for_automated_execution,
                    context_applicability=ctx_app_val,
                    uncertainty_reasons=list(rec.uncertainty_reasons),
                    last_validated_at=rec.last_validated_at,
                )

            # 4. Destructive action review
            destructive_rev = classify_destructive_action(
                action_type=tr.action_type,
                action_params=sanitized_params,
                target_element=tr.target_element,
                target_name=tr.target_element.ax_name if tr.target_element else None,
                locator_snippet=tr.recommended_locator.playwright_snippet if tr.recommended_locator else None,
            )

            # 5. Check 5 Safety Conditions for Execution Readiness
            needs_target_element = tr.action_type not in ("navigate", "goto")

            # Condition 1: Target element resolved
            target_resolved = False
            if not needs_target_element:
                target_resolved = True
            elif tr.target_resolution_status == "resolved" and (tr.target_element is not None or tr.target_element_id is not None):
                target_resolved = True
            else:
                rejection_reasons.append(f"Target element unresolved ({tr.target_resolution_status})")

            # Condition 2: Chosen locator meets safety contract
            locator_safe = False
            if not needs_target_element:
                locator_safe = True
            elif tr.recommended_locator is not None:
                if tr.recommended_locator.is_safe_for_automated_execution:
                    locator_safe = True
                else:
                    strat_name = tr.recommended_locator.strategy.value if hasattr(tr.recommended_locator.strategy, 'value') else tr.recommended_locator.strategy
                    val_name = tr.recommended_locator.validation_status.value if hasattr(tr.recommended_locator.validation_status, 'value') else tr.recommended_locator.validation_status
                    unc = tr.recommended_locator.uncertainty_reasons
                    unc_str = f": {', '.join(unc)}" if unc else f" (status: {val_name})"
                    rejection_reasons.append(f"Recommended locator '{strat_name}' not safe for automated execution{unc_str}")
            elif loc_prov is not None:
                unc = loc_prov.uncertainty_reasons
                unc_str = f": {', '.join(unc)}" if unc else f" (status: {loc_prov.validation_status})"
                rejection_reasons.append(f"Locator candidate '{loc_prov.strategy}' not safe for automated execution{unc_str}")
            else:
                rejection_reasons.append("No recommended locator available safe for automated execution")

            # Condition 3: Preconditions supported by evidence
            preconditions_supported = False
            precond_dict = tr.replay_preconditions or {}
            precond_status = tr.precondition_status
            inner_status = precond_dict.get("precondition_status")
            if precond_status in ("unsupported", "failed", "invalid") or inner_status in ("unsupported", "failed", "invalid"):
                rejection_reasons.append(f"Preconditions unsupported or unverified ({precond_status or inner_status})")
            elif not tr.source_state_id:
                rejection_reasons.append("Missing source state precondition")
            else:
                preconditions_supported = True

            # A plain click and URL assertion would check the old tab; generating this needs popup handling
            target_attrs = (tr.target_element.attributes if tr.target_element else None) or {}
            opens_new_tab = target_attrs.get('target') == '_blank'
            if opens_new_tab:
                rejection_reasons.append("Action opens a new tab, which test generation does not handle yet")

            # Condition 4: Observed post-action outcome is validated
            outcome_validated = False
            if tr.action_dispatch_status != "dispatched_successfully":
                rejection_reasons.append(
                    f"Action dispatch incomplete ({tr.action_dispatch_status}). "
                    "Action must be successfully dispatched before validating application outcome."
                )
            elif tr.post_action_outcome not in ("validated", "outcome_supported", ValidationStatus.VALIDATED.value):
                rejection_reasons.append(
                    f"Post-action outcome unverified ('{tr.post_action_outcome}'). "
                    "Successful action dispatch does NOT guarantee a validated post-action application state change."
                )
            else:
                outcome_validated = True

            # Condition 5: Website and route context consistency
            context_matches = True
            if tr.website_id != self.website_id:
                rejection_reasons.append(
                    f"Cross-website boundary violation: transition website_id '{tr.website_id}' does not match '{self.website_id}'."
                )
                context_matches = False

            if route is not None and route.strip():
                req_route = route.strip()
                if tr.source_route != req_route:
                    rejection_reasons.append(
                        f"Cross-route boundary mismatch: transition source_route '{tr.source_route}' does not match requested route '{req_route}'."
                    )
                    context_matches = False

            is_candidate = bool(
                target_resolved
                and locator_safe
                and preconditions_supported
                and outcome_validated
                and context_matches
                and not opens_new_tab
            )

            # Assertions grounded strictly in observation
            assertions: list[StepAssertion] = []
            if outcome_validated:
                if tr.target_url:
                    assertions.append(StepAssertion(
                        assertion_type="url_matches",
                        expected_value=tr.target_url,
                        is_grounded_in_observation=True,
                        description=f"Verify target URL matches observed URL: {tr.target_url}",
                    ))
                if tr.target_route:
                    assertions.append(StepAssertion(
                        assertion_type="route_matches",
                        expected_value=tr.target_route,
                        is_grounded_in_observation=True,
                        description=f"Verify target route matches observed route: {tr.target_route}",
                    ))
                if tr.target_state_id:
                    assertions.append(StepAssertion(
                        assertion_type="state_reached",
                        expected_value=tr.target_state_id,
                        is_grounded_in_observation=True,
                        description=f"Verify reached target state {tr.target_state_id}",
                    ))
                assertions.append(StepAssertion(
                    assertion_type="post_action_outcome_verified",
                    expected_value=tr.post_action_outcome,
                    is_grounded_in_observation=True,
                    description=f"Verify post-action application outcome is '{tr.post_action_outcome}'",
                ))
            else:
                # Never fabricate expected outcomes
                unverified_expected = tr.replay_preconditions.get("expected_outcome") if isinstance(tr.replay_preconditions, dict) else None
                if unverified_expected:
                    assertions.append(StepAssertion(
                        assertion_type="expected_outcome_unverified",
                        expected_value=unverified_expected,
                        is_grounded_in_observation=False,
                        description=f"Expected outcome '{unverified_expected}' is ungrounded in stored observation.",
                    ))

            step_specs.append(
                TestStepSpecification(
                    step_number=idx,
                    transition_id=tr.transition_id,
                    source_route=tr.source_route,
                    target_route=tr.target_route,
                    source_state_id=tr.source_state_id,
                    target_state_id=tr.target_state_id,
                    action_type=tr.action_type,
                    action_params=sanitized_params,
                    target_element=target_ev,
                    locator=loc_prov,
                    expected_outcome=tr.post_action_outcome if outcome_validated else None,
                    assertions=assertions,
                    destructive_review=destructive_rev,
                    is_execution_candidate=is_candidate,
                    rejection_reasons=rejection_reasons,
                )
            )

        # Cleanup instructions derived strictly from observed inverse transitions or marked manual
        cleanup_instructions: list[str] = []
        for s in step_specs:
            if s.target_state_id and s.source_state_id:
                inverse_tr = next((
                    t for t in all_transitions
                    if t.source_state_id == s.target_state_id and t.target_state_id == s.source_state_id
                ), None)
                if inverse_tr:
                    cleanup_instructions.append(
                        f"Observed rollback for step {s.step_number}: perform '{inverse_tr.action_type}' "
                        f"from {inverse_tr.source_route} to restore {inverse_tr.target_route}."
                    )
            if s.destructive_review and s.destructive_review.is_destructive:
                cleanup_instructions.append(
                    f"Manual cleanup required for destructive action step {s.step_number} ({s.action_type}): "
                    "Verify and restore modified account, transaction, or persistent resources manually."
                )

        if not cleanup_instructions:
            cleanup_instructions.append(
                "No automated inverse transitions observed in knowledge store. Manual cleanup of test state required."
            )

        # Preconditions for the specification
        spec_precond = RequiredPreconditions()
        if step_specs:
            first_tr = observed_transitions[0]
            spec_precond = RequiredPreconditions(
                initial_url=first_tr.source_url,
                initial_route=first_tr.source_route,
                required_state_id=first_tr.source_state_id,
                precondition_status=first_tr.precondition_status,
                context_requirements=sanitize_dict_data(first_tr.replay_preconditions),
                is_supported=first_tr.precondition_status not in ("unsupported", "failed", "invalid"),
            )

        ready_count = sum(1 for s in step_specs if s.is_execution_candidate)
        incomplete_count = len(step_specs) - ready_count
        destr_count = sum(1 for s in step_specs if s.destructive_review and s.destructive_review.is_destructive)
        requires_approval = any(s.requires_human_approval for s in step_specs)

        if not step_specs:
            readiness = "REJECTED_INCOMPLETE_EVIDENCE"
        elif ready_count == len(step_specs):
            readiness = "READY_FOR_SPECIFICATION"
        elif ready_count > 0:
            readiness = "PARTIALLY_SPECIFIED"
        else:
            readiness = "REJECTED_INCOMPLETE_EVIDENCE"

        rejection_summary = [
            {
                "step_number": s.step_number,
                "transition_id": s.transition_id,
                "action_type": s.action_type,
                "rejection_reasons": s.rejection_reasons,
            }
            for s in step_specs
            if not s.is_execution_candidate
        ]
        if not step_specs:
            rejection_summary.append({
                "reason": "No observed transitions found for the specified website/route."
            })

        spec_title = title or f"Test Specification for {self.website_id}" + (f" [{route}]" if route else "")

        return TestSpecification(
            specification_id=f"spec_{uuid4().hex[:12]}",
            website_id=self.website_id,
            workflow_run_id=self.run_id,
            title=spec_title,
            initial_route=spec_precond.initial_route or route,
            preconditions=spec_precond,
            steps=step_specs,
            execution_ready_steps_count=ready_count,
            incomplete_steps_count=incomplete_count,
            overall_readiness=readiness,
            destructive_actions_count=destr_count,
            requires_human_approval=requires_approval,
            cleanup_instructions=cleanup_instructions,
            rejection_summary=rejection_summary,
        )

    def generate_test_suite(self) -> list[TestSpecification]:
        """One short, independent specification per verified behaviour, instead of one replay of the whole run."""
        transitions = self.consumer.get_workflow_transitions(
            website_id=self.website_id,
            run_id=self.run_id,
            only_safe_for_test_generation=True,
            limit=5000,
        )
        suite = []
        for path in plan_test_paths(transitions):
            spec = self.generate_test_specification(title=_path_title(path), transitions=path)
            if spec.execution_ready_steps_count == len(spec.steps):
                suite.append(spec)
            else:
                logger.info(f"Left out test '{spec.title}': {spec.incomplete_steps_count} step(s) not execution ready")
        return suite

    def refuse_unvalidated_script_generation(self) -> str:
        """Returns explicit refusal message if evidence is incomplete."""
        analysis = self.analyze_workflow()
        if analysis.specification_readiness != "READY_FOR_SPECIFICATION":
            return (
                f"REFUSAL: Automated test script generation blocked for website '{self.website_id}'. "
                f"Reason: {len(analysis.ungrounded_transitions)} step(s) lack complete validation or target resolution. "
                "Action dispatch success cannot substitute for verified application state changes."
            )
        return "READY: Workflow is fully grounded, but script emission is disabled in Stage 2B."

    def compile_test_specification(
        self,
        specification: TestSpecification | None = None,
        base_url: str | None = None,
    ) -> Any:
        """
        Stage 8A: Statically compiles a TestSpecification into Playwright TypeScript source.
        Preserves the hard static boundary (no browser launch, no execution, no subprocesses).
        """
        from browser_use.agent.compiler import PlaywrightTypeScriptCompiler
        spec = specification or self.generate_test_specification()
        compiler = PlaywrightTypeScriptCompiler()
        return compiler.compile(spec, base_url=base_url)


# =============================================================================
# 2. Manual Testing Agent Models & Entry Point
# =============================================================================

class ManualTestingPlan(BaseModel):
    """Structured exploratory manual test plan with explicit distinction between facts and suggestions."""
    website_id: str
    domain: str
    route_filter: str | None = None
    total_elements_cataloged: int = 0
    observed_routes: list[str] = Field(default_factory=list)
    measured_accessibility_gaps: list[dict[str, Any]] = Field(default_factory=list)
    locator_stability_issues: list[dict[str, Any]] = Field(default_factory=list)
    sparsely_explored_elements: list[dict[str, Any]] = Field(default_factory=list)
    suggested_test_ideas: list[ManualTestIdea] = Field(default_factory=list)
    human_verification_checklist: list[str] = Field(default_factory=list)
    methodology_disclaimer: str = (
        "Proposals in this plan are algorithmic suggestions to assist human manual testers "
        "and must not be treated as observed ground-truth facts."
    )

    model_config = ConfigDict(arbitrary_types_allowed=True)


class ManualTestCase(BaseModel):
    """A test a person can follow. source: 'observed' was seen working, 'suggested' was never run."""
    __test__ = False

    case_id: str
    title: str
    preconditions: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    expected_result: str
    source: Literal['observed', 'suggested'] = 'observed'


def _describe_step(tr: AutomationTransitionView) -> str:
    name = _control_name(tr)
    if tr.action_type == 'navigate':
        return f"Go to {tr.target_route}"
    if tr.action_type in ('input', 'fill', 'type'):
        text = str(tr.action_params.get('text') or '')
        return f"Enter your test value in '{name}'" if not text or 'REDACTED' in text else f"Enter '{text}' in '{name}'"
    if tr.action_type.startswith('select'):
        return f"Choose '{tr.action_params.get('text') or 'an option'}' in '{name}'"
    return f"{tr.action_type.capitalize()} '{name}'"


def manual_cases_to_markdown(cases: list[ManualTestCase]) -> str:
    lines = ['# Manual test cases', '']
    for case in cases:
        lines += [f"## {case.case_id}: {case.title}", f"Source: {case.source}", '', 'Preconditions:']
        lines += [f"- {p}" for p in case.preconditions]
        lines += ['', 'Steps:'] + [f"{i}. {s}" for i, s in enumerate(case.steps, 1)]
        lines += ['', f"Expected: {case.expected_result}", '']
    return '\n'.join(lines)


def manual_cases_to_csv(cases: list[ManualTestCase]) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(['ID', 'Title', 'Preconditions', 'Steps', 'Expected', 'Source'])
    for c in cases:
        writer.writerow([c.case_id, c.title, '; '.join(c.preconditions), ' | '.join(c.steps), c.expected_result, c.source])
    return out.getvalue()


class ManualTestingAgent:
    """
    Downstream agent entry point for manual QA engineers and exploratory testers.

    Responsibilities:
    - Retrieves testable element catalog across observed routes.
    - Pinpoints ambiguous locators, broken selectors, and missing accessibility names.
    - Proposes exploratory test ideas labeled strictly as suggestions, not observed facts.
    - Highlights unexercised or sparsely observed UI controls.
    - Strictly read-only: does not execute browser actions.
    """

    def __init__(
        self,
        website_id: str,
        store: Any | None = None,
        consumer: ManualTestingConsumer | None = None,
    ) -> None:
        if not website_id or not website_id.strip():
            raise ValueError("website_id is required to enforce website boundary isolation.")

        self.website_id = website_id.strip()
        self.store = store
        if consumer is not None:
            self.consumer = consumer
        elif store is not None:
            self.consumer = store.get_manual_testing_consumer()
        else:
            raise ValueError("Either 'store' or 'consumer' must be provided.")

    def generate_test_plan(self, route: str | None = None) -> ManualTestingPlan:
        """Generates a structured exploratory test plan from persistent catalog observations."""
        guidance: ManualTestingGuidance = self.consumer.get_testing_guidance(
            website_id=self.website_id,
            route=route,
        )

        checklist: list[str] = []
        if guidance.elements_with_accessibility_gaps:
            checklist.append(
                f"Verify screen-reader support and audio announcements on {len(guidance.elements_with_accessibility_gaps)} element(s) with missing accessible names."
            )
        if guidance.elements_with_flaky_or_failed_locators:
            checklist.append(
                f"Manually inspect {len(guidance.elements_with_flaky_or_failed_locators)} element(s) with broken or ambiguous locators for dynamic DOM changes."
            )
        if guidance.unexplored_or_sparse_elements:
            checklist.append(
                f"Perform manual boundary and edge-case testing on {len(guidance.unexplored_or_sparse_elements)} sparsely explored control(s)."
            )

        return ManualTestingPlan(
            website_id=self.website_id,
            domain=guidance.domain,
            route_filter=route,
            total_elements_cataloged=guidance.total_elements_cataloged,
            observed_routes=guidance.testable_routes,
            measured_accessibility_gaps=guidance.elements_with_accessibility_gaps,
            locator_stability_issues=guidance.elements_with_flaky_or_failed_locators,
            sparsely_explored_elements=guidance.unexplored_or_sparse_elements,
            suggested_test_ideas=guidance.suggested_test_ideas,
            human_verification_checklist=checklist,
        )

    def generate_test_cases(self) -> list[ManualTestCase]:
        """Test cases a person can follow: verified paths first, then form checks to try."""
        if self.store is None:
            raise ValueError("Test cases need the knowledge store, not only a consumer.")
        transitions = self.store.get_automation_consumer().get_workflow_transitions(
            website_id=self.website_id, only_safe_for_test_generation=True, limit=5000,
        )
        cases = []
        for path in plan_test_paths(transitions):
            last = path[-1]
            expected = (
                f"The page {last.target_route} opens." if last.target_route != last.source_route
                else f"The action completes and the page stays on {last.source_route}."
            )
            cases.append(ManualTestCase(
                case_id=f"TC-{len(cases) + 1:03d}",
                title=_path_title(path),
                preconditions=[f"Open {path[0].source_route}"],
                steps=[_describe_step(tr) for tr in path],
                expected_result=expected,
                source='observed',
            ))

        dataset = self.store.export_observation_dataset(self.website_id)
        seen_forms = set()
        for snapshot in dataset.snapshots.values():
            route = urlsplit(snapshot.url).path or '/'
            for form in snapshot.form_structures:
                key = (route, form.get('id'), form.get('name'))
                if key in seen_forms:
                    continue
                seen_forms.add(key)
                for field in form.get('fields') or []:
                    name = field.get('label') or field.get('name') or field.get('id') or field.get('tag')
                    if field.get('required'):
                        check, expected = f"Leave '{name}' empty and submit", f"The form is not submitted and '{name}' is reported as required."
                    elif field.get('type') == 'email':
                        check, expected = f"Enter 'not-an-email' in '{name}' and submit", f"The form rejects the value in '{name}'."
                    else:
                        continue
                    cases.append(ManualTestCase(
                        case_id=f"TC-{len(cases) + 1:03d}",
                        title=f"{route}: {check}",
                        preconditions=[f"Open {route}"],
                        steps=[check],
                        expected_result=expected,
                        source='suggested',
                    ))
        return cases

    def get_element_details(self, logical_element_id: str) -> ManualLogicalElementView | None:
        """Retrieves in-depth details for a specific logical element."""
        return self.consumer.get_element(
            website_id=self.website_id,
            logical_element_id=logical_element_id,
        )


# =============================================================================
# 3. Website Analyzer Agent Models & Entry Point
# =============================================================================

class WebsiteAnalysisResult(BaseModel):
    """Audit analysis result strictly enforcing 4-tier separation and scope disclaimers."""
    website_id: str
    domain: str
    audit: StructuredWebsiteAudit
    fact_count: int
    heuristic_count: int
    recommendation_count: int
    evidence_scope_summary: str
    certification_disclaimers: list[str] = Field(
        default_factory=lambda: [
            "This report reflects strictly measured facts from stored exploration sessions.",
            "It does NOT constitute comprehensive security penetration testing.",
            "It does NOT constitute formal WCAG 2.1/2.2 AA accessibility certification.",
            "It does NOT constitute exhaustive performance load benchmarking.",
        ]
    )

    model_config = ConfigDict(arbitrary_types_allowed=True)


class WebsiteAnalyzerAgent:
    """
    Downstream agent entry point for website reliability and health audits.

    Responsibilities:
    - Retrieves structured reliability report from stored DOM evidence.
    - Partitions findings strictly into:
      1. Directly measured facts
      2. Derived statistics
      3. Heuristic findings
      4. Recommendations requiring manual confirmation
    - Explicitly bounds evidence scope and disclaims uncertified compliance claims.
    - Strictly read-only: does not execute browser actions.
    """

    def __init__(
        self,
        website_id: str,
        store: Any | None = None,
        consumer: WebsiteAnalyzerConsumer | None = None,
    ) -> None:
        if not website_id or not website_id.strip():
            raise ValueError("website_id is required to enforce website boundary isolation.")

        self.website_id = website_id.strip()
        if consumer is not None:
            self.consumer = consumer
        elif store is not None:
            self.consumer = store.get_analyzer_consumer()
        else:
            raise ValueError("Either 'store' or 'consumer' must be provided.")

    def audit_website(self) -> WebsiteAnalysisResult:
        """Produces a 4-tier structured website audit."""
        audit: StructuredWebsiteAudit = self.consumer.get_structured_audit(website_id=self.website_id)

        fact_count = len(audit.measured_facts)
        heuristic_count = len(audit.heuristic_findings)
        rec_count = len(audit.recommendations)

        scope_summary = (
            f"Audit based on {fact_count} measured DOM fact(s) recorded across stored exploration states "
            f"for domain '{audit.domain}'. Produced {heuristic_count} heuristic observation(s) and {rec_count} "
            "recommendation(s) strictly requiring human confirmation."
        )

        return WebsiteAnalysisResult(
            website_id=self.website_id,
            domain=audit.domain,
            audit=audit,
            fact_count=fact_count,
            heuristic_count=heuristic_count,
            recommendation_count=rec_count,
            evidence_scope_summary=scope_summary,
        )


# =============================================================================
# 4. Functional Bug Finding Agent
# =============================================================================

class BugFinding(BaseModel):
    """A problem seen while using the site. Evidence is what was observed, not a judgment of intent."""
    kind: str  # 'js_error' | 'failed_request' | 'crash' | 'wrong_outcome' | 'action_failed' | 'test_failed'
    severity: Literal['high', 'medium', 'low']
    title: str
    routes: list[str] = Field(default_factory=list)
    occurrences: int = 1
    evidence: list[str] = Field(default_factory=list)


def _classify_browser_error(text: str) -> tuple[str, str] | None:
    if text.startswith(('Download:', 'Dialog:')):
        return None
    if text.startswith('Page crashed'):
        return 'crash', 'high'
    if text.startswith('HTTP 5'):
        return 'failed_request', 'high'
    if text.startswith('HTTP '):
        return 'failed_request', 'medium'
    if text.startswith(('Uncaught error', 'Unhandled rejection')):
        return 'js_error', 'high'
    return 'js_error', 'medium'


class FunctionalBugAgent:
    """Finds functional problems in stored exploration evidence and test results. Read-only."""

    def __init__(self, website_id: str, store: Any) -> None:
        if not website_id or not website_id.strip():
            raise ValueError("website_id is required to enforce website boundary isolation.")
        self.website_id = website_id.strip()
        self.store = store

    def find_bugs(self, test_results: list[Any] | None = None) -> list[BugFinding]:
        dataset = self.store.export_observation_dataset(self.website_id)
        findings: dict[tuple[str, str], BugFinding] = {}

        def add(kind: str, severity: str, title: str, route: str, evidence: str) -> None:
            # Numbers are usually ids, so the same fault on /product/1 and /product/2 is one finding
            finding = findings.setdefault(
                (kind, re.sub(r'\d+', '#', title)),
                BugFinding(kind=kind, severity=severity, title=title, occurrences=0),
            )
            finding.occurrences += 1
            if route not in finding.routes:
                finding.routes.append(route)
            if evidence not in finding.evidence and len(finding.evidence) < 5:
                finding.evidence.append(evidence)

        for snapshot in dataset.snapshots.values():
            route = urlsplit(snapshot.url).path or '/'
            for error in snapshot.browser_errors:
                classified = _classify_browser_error(error)
                if classified:
                    add(classified[0], classified[1], error, route, f"state {snapshot.state_id}")

        route_of = {s.id: s.url_route for s in dataset.page_states}
        for run in dataset.runs:
            for attempt in self.store.get_validation_attempts(run_id=run.id):
                route = route_of.get(attempt.get('source_state_id'), 'unknown')
                if attempt.get('outcome') == 'outcome_contradicted':
                    add('wrong_outcome', 'high', 'Action did not have its expected effect', route, f"transition {attempt.get('transition_id')}")
                elif attempt.get('outcome') == 'execution_failed':
                    add('action_failed', 'medium', 'Action could not be performed on the page', route, f"transition {attempt.get('transition_id')}")

        for result in test_results or []:
            if result.status not in ('passed', 'skipped'):
                add('test_failed', 'high', f"Generated test failed: {result.title}", result.title.split(':')[0], (result.error or result.status)[:500])

        order = {'high': 0, 'medium': 1, 'low': 2}
        return sorted(findings.values(), key=lambda f: (order[f.severity], -f.occurrences))
