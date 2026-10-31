"""
Stage 2B Step 5 — Controlled Downstream Agent Integration Adapters.

Provides typed, read-only knowledge consumers for:
1. Automation test-development agent (workflow summarization, missing evidence identification, no script emission)
2. Manual testing agent (catalog navigation, accessibility gap detection, test idea suggestions labeled as proposals)
3. Website analyzer agent (4-tier separation: measured facts, derived stats, heuristic findings, manual recommendations)

Shared Safety Invariants:
- Strictly read-only: does not execute browser actions, navigate websites, submit forms, or write test files.
- Never interprets a successful action dispatch as proof of a successful application outcome.
- Enforces strict website_id boundary isolation across all queries.
- Preserves credential sanitization across all structured outputs.
- Gracefully handles Schema v1 legacy databases and missing/incomplete evidence with explicit uncertainty.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from browser_use.knowledge.snapshot import sanitize_dict_data
from browser_use.knowledge.views import (
    AutomationTransitionView,
    ManualLogicalElementView,
    ManualTestingCatalogView,
    ValidationStatus,
    WebsiteReliabilityReport,
)

logger = logging.getLogger(__name__)


# =============================================================================
# 1. Automation Test-Development Consumer Models
# =============================================================================

class AutomationWorkflowStepSummary(BaseModel):
    """Summarized observed step in a workflow for test specification (not an executable script)."""
    step_index: int
    transition_id: str
    source_route: str
    target_route: str | None = None
    action_type: str
    action_params: dict[str, Any] = Field(default_factory=dict)
    target_element_role: str | None = None
    target_element_name: str | None = None
    target_resolution_status: str
    recommended_locator_snippet: str | None = None
    recommended_locator_strategy: str | None = None
    action_dispatch_status: str
    post_action_outcome: str
    is_safe_for_test_generation: bool
    missing_evidence: list[str] = Field(default_factory=list)

    model_config = ConfigDict(arbitrary_types_allowed=True)


class AutomationWorkflowSummary(BaseModel):
    """Structured summary of observed workflow transitions and evidence completeness."""
    website_id: str
    run_id: str | None = None
    total_transitions: int = 0
    safe_transitions_count: int = 0
    unsafe_transitions_count: int = 0
    routes_visited: list[str] = Field(default_factory=list)
    steps: list[AutomationWorkflowStepSummary] = Field(default_factory=list)
    missing_evidence_summary: list[dict[str, Any]] = Field(default_factory=list)
    workflow_readiness: str  # "READY_FOR_SPECIFICATION" | "INCOMPLETE_EVIDENCE"
    safety_contract_note: str = (
        "Successful action dispatch does NOT guarantee a validated post-action outcome. "
        "Test generation requires verified post-action outcomes."
    )
    test_generation_policy: str = (
        "READ_ONLY_SPECIFICATION: Executable script generation is strictly prohibited in Stage 2B Step 5."
    )

    model_config = ConfigDict(arbitrary_types_allowed=True)


# =============================================================================
# 2. Manual Testing Consumer Models
# =============================================================================

class ManualTestIdea(BaseModel):
    """Proposed manual test idea. Strictly labeled as a suggestion, never an observed fact."""
    idea_id: str = Field(default_factory=lambda: f"idea_{uuid4().hex[:8]}")
    route: str
    element_tag: str
    element_name_or_role: str
    suggested_action: str
    test_objective: str
    rationale: str
    is_suggestion_not_fact: bool = True
    uncertainty_note: str

    model_config = ConfigDict(arbitrary_types_allowed=True)


class ManualTestingGuidance(BaseModel):
    """Guidance overview for manual testers highlighting testable elements, gaps, and ideas."""
    website_id: str
    domain: str
    route_filter: str | None = None
    total_elements_cataloged: int = 0
    testable_routes: list[str] = Field(default_factory=list)
    elements_with_accessibility_gaps: list[dict[str, Any]] = Field(default_factory=list)
    elements_with_flaky_or_failed_locators: list[dict[str, Any]] = Field(default_factory=list)
    unexplored_or_sparse_elements: list[dict[str, Any]] = Field(default_factory=list)
    suggested_test_ideas: list[ManualTestIdea] = Field(default_factory=list)
    guidance_disclaimer: str = (
        "Proposals in this guidance are algorithmic suggestions to assist human manual testers "
        "and must not be treated as observed ground-truth facts."
    )

    model_config = ConfigDict(arbitrary_types_allowed=True)


# =============================================================================
# 3. Website Analyzer Consumer Models (4-Tier Separation)
# =============================================================================

class AuditFact(BaseModel):
    """Tier 1: Concrete, directly measured fact from recorded exploration DOM/database."""
    fact_id: str = Field(default_factory=lambda: f"fact_{uuid4().hex[:8]}")
    category: str
    description: str
    raw_measurement: Any
    measured_from: str = "recorded_dom_snapshot"

    model_config = ConfigDict(arbitrary_types_allowed=True)


class HeuristicFinding(BaseModel):
    """Tier 3: Inferred heuristic finding that may warrant engineering attention."""
    finding_id: str = Field(default_factory=lambda: f"heuristic_{uuid4().hex[:8]}")
    category: str
    severity: str  # "low" | "medium" | "high" | "info"
    observation_summary: str
    heuristic_rule: str
    is_heuristic: bool = True

    model_config = ConfigDict(arbitrary_types_allowed=True)


class AuditRecommendation(BaseModel):
    """Tier 4: Actionable recommendation strictly requiring manual confirmation."""
    recommendation_id: str = Field(default_factory=lambda: f"rec_{uuid4().hex[:8]}")
    title: str
    description: str
    suggested_fix: str
    requires_manual_confirmation: bool = True
    confirmation_criteria: str

    model_config = ConfigDict(arbitrary_types_allowed=True)


class StructuredWebsiteAudit(BaseModel):
    """Comprehensive website health audit with strict 4-tier separation."""
    website_id: str
    domain: str
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    measured_facts: list[AuditFact] = Field(default_factory=list)
    derived_statistics: dict[str, Any] = Field(default_factory=dict)
    heuristic_findings: list[HeuristicFinding] = Field(default_factory=list)
    recommendations: list[AuditRecommendation] = Field(default_factory=list)
    coverage_scope_disclaimer: str = (
        "This audit reflects strictly measured facts from stored exploration sessions. "
        "It does NOT constitute comprehensive security penetration testing, "
        "WCAG 2.1/2.2 AA certification, or exhaustive performance coverage."
    )

    model_config = ConfigDict(arbitrary_types_allowed=True)


# =============================================================================
# 4. Automation Test-Development Consumer Adapter
# =============================================================================

class AutomationTestConsumer:
    """
    Read-only knowledge adapter for automation test-development agents.

    Responsibilities:
    - Retrieve observed state transitions, target elements, locators, and preconditions.
    - Summarize workflow execution sequences and pinpoint missing evidence.
    - Strictly refuse to emit executable test scripts or execute browser commands.
    """

    def __init__(self, store: Any) -> None:
        self.store = store

    def get_workflow_transitions(
        self,
        website_id: str,
        run_id: str | None = None,
        route: str | None = None,
        only_safe_for_test_generation: bool = False,
        limit: int = 100,
    ) -> list[AutomationTransitionView]:
        """Retrieves read-only transitions for a website and optional run/route."""
        if not website_id or not website_id.strip():
            raise ValueError("website_id is required to enforce website boundary isolation.")

        transitions = self.store.get_automation_transitions(
            website_id=website_id.strip(),
            run_id=run_id,
            route=route,
            limit=limit,
        )
        if only_safe_for_test_generation:
            return [t for t in transitions if t.is_safe_for_test_generation]
        return transitions

    def summarize_workflow(
        self,
        website_id: str,
        run_id: str | None = None,
        route: str | None = None,
    ) -> AutomationWorkflowSummary:
        """
        Produces a structured workflow summary highlighting safe vs unsafe transitions,
        target elements, ranked locators, and specific evidence gaps.
        """
        transitions = self.get_workflow_transitions(
            website_id=website_id,
            run_id=run_id,
            route=route,
        )

        steps: list[AutomationWorkflowStepSummary] = []
        routes_visited: set[str] = set()
        missing_evidence_summary: list[dict[str, Any]] = []
        safe_count = 0
        unsafe_count = 0

        for idx, tr in enumerate(transitions, start=1):
            if tr.source_route:
                routes_visited.add(tr.source_route)
            if tr.target_route:
                routes_visited.add(tr.target_route)

            missing: list[str] = []

            # 1. Missing target resolution
            if tr.target_resolution_status != "resolved":
                missing.append(f"Target element unresolved ({tr.target_resolution_status})")

            # 2. Missing or unverified recommended locator
            if tr.recommended_locator is None:
                missing.append("No high-confidence recommended locator safe for automation")
            elif not tr.recommended_locator.is_safe_for_automated_execution:
                missing.append("Recommended locator not verified safe for automated execution")

            # 3. Action dispatch failure
            if tr.action_dispatch_status != "dispatched_successfully":
                missing.append(f"Action dispatch incomplete ({tr.action_dispatch_status})")

            # 4. Missing post-action outcome validation (dispatch != outcome)
            if tr.post_action_outcome not in ("validated", ValidationStatus.VALIDATED.value, "outcome_supported"):
                missing.append(
                    f"Post-action outcome unverified ('{tr.post_action_outcome}'). "
                    "Action dispatch alone does not confirm application state change."
                )

            is_safe = tr.is_safe_for_test_generation and len(missing) == 0
            if is_safe:
                safe_count += 1
            else:
                unsafe_count += 1
                missing_evidence_summary.append({
                    "step_index": idx,
                    "transition_id": tr.transition_id,
                    "action_type": tr.action_type,
                    "source_route": tr.source_route,
                    "target_route": tr.target_route,
                    "missing_evidence": missing,
                })

            rec_snippet = tr.recommended_locator.playwright_snippet if tr.recommended_locator else None
            rec_strat = tr.recommended_locator.strategy.value if tr.recommended_locator else None
            elem_role = tr.target_element.role if tr.target_element else None
            elem_name = tr.target_element.ax_name if tr.target_element else None

            steps.append(
                AutomationWorkflowStepSummary(
                    step_index=idx,
                    transition_id=tr.transition_id,
                    source_route=tr.source_route,
                    target_route=tr.target_route,
                    action_type=tr.action_type,
                    action_params=sanitize_dict_data(tr.action_params),
                    target_element_role=elem_role,
                    target_element_name=elem_name,
                    target_resolution_status=tr.target_resolution_status,
                    recommended_locator_snippet=rec_snippet,
                    recommended_locator_strategy=rec_strat,
                    action_dispatch_status=tr.action_dispatch_status,
                    post_action_outcome=tr.post_action_outcome,
                    is_safe_for_test_generation=is_safe,
                    missing_evidence=missing,
                )
            )

        readiness = "READY_FOR_SPECIFICATION" if (safe_count > 0 and unsafe_count == 0) else "INCOMPLETE_EVIDENCE"

        return AutomationWorkflowSummary(
            website_id=website_id,
            run_id=run_id,
            total_transitions=len(transitions),
            safe_transitions_count=safe_count,
            unsafe_transitions_count=unsafe_count,
            routes_visited=sorted(list(routes_visited)),
            steps=steps,
            missing_evidence_summary=missing_evidence_summary,
            workflow_readiness=readiness,
        )

    def identify_missing_evidence(
        self,
        website_id: str,
        run_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Direct helper to extract only transitions with ungrounded evidence or missing proofs."""
        summary = self.summarize_workflow(website_id=website_id, run_id=run_id)
        return summary.missing_evidence_summary


# =============================================================================
# 5. Manual Testing Consumer Adapter
# =============================================================================

class ManualTestingConsumer:
    """
    Read-only knowledge adapter for manual testing agents.

    Responsibilities:
    - Expose testable elements and observed routes.
    - Highlight broken/ambiguous locators, accessibility naming gaps, and sparse coverage.
    - Propose manual test ideas labeled strictly as algorithmic suggestions, not observed facts.
    """

    def __init__(self, store: Any) -> None:
        self.store = store

    def get_catalog(
        self,
        website_id: str,
        route: str | None = None,
    ) -> ManualTestingCatalogView:
        """Retrieves catalogued logical elements and observed interactions."""
        if not website_id or not website_id.strip():
            raise ValueError("website_id is required to enforce website boundary isolation.")

        return self.store.get_manual_testing_catalog(
            website_id=website_id.strip(),
            route=route,
        )

    def get_element(
        self,
        website_id: str,
        logical_element_id: str,
    ) -> ManualLogicalElementView | None:
        """Retrieves a single logical element by ID."""
        if not website_id or not website_id.strip():
            raise ValueError("website_id is required to enforce website boundary isolation.")
        if not logical_element_id:
            return None

        cat = self.get_catalog(website_id)
        for el in cat.elements:
            if el.logical_element_id == logical_element_id:
                return el
        return None

    def get_testing_guidance(
        self,
        website_id: str,
        route: str | None = None,
    ) -> ManualTestingGuidance:
        """
        Aggregates catalogued elements, accessibility gaps, broken locators,
        sparse states, and suggested manual test ideas.
        """
        catalog = self.get_catalog(website_id=website_id, route=route)

        routes_set: set[str] = set()
        a11y_gaps: list[dict[str, Any]] = []
        broken_locators: list[dict[str, Any]] = []
        sparse_elements: list[dict[str, Any]] = []
        test_ideas: list[ManualTestIdea] = []

        for el in catalog.elements:
            if el.route:
                routes_set.add(el.route)

            # 1. Missing accessibility name or non-semantic interactive element
            if not el.ax_name or not el.ax_name.strip():
                a11y_gaps.append({
                    "logical_element_id": el.logical_element_id,
                    "route": el.route,
                    "tag_name": el.tag_name,
                    "role": el.role,
                    "issue": "Missing accessible name; screen readers cannot reliably identify control",
                })
                test_ideas.append(
                    ManualTestIdea(
                        route=el.route,
                        element_tag=el.tag_name,
                        element_name_or_role=el.role or el.tag_name,
                        suggested_action=f"Verify keyboard navigation and screen-reader accessibility for <{el.tag_name}>",
                        test_objective="Validate that visually impaired users receive understandable audio announcements",
                        rationale="Element lacks accessible name in accessibility tree",
                        uncertainty_note="Derived from static accessibility tree snapshot; behavior depends on active screen-reader profile",
                    )
                )

            # 2. Known broken or ambiguous locators
            if el.known_broken_locators:
                broken_locators.append({
                    "logical_element_id": el.logical_element_id,
                    "route": el.route,
                    "tag_name": el.tag_name,
                    "ax_name": el.ax_name,
                    "broken_locators": el.known_broken_locators,
                })
                test_ideas.append(
                    ManualTestIdea(
                        route=el.route,
                        element_tag=el.tag_name,
                        element_name_or_role=el.ax_name or el.tag_name,
                        suggested_action=f"Manually interact with '{el.ax_name or el.tag_name}' to check for DOM duplication or dynamic ID changes",
                        test_objective="Diagnose whether element is flaky or dynamically reconstructed at runtime",
                        rationale=f"Automated locator validation recorded {len(el.known_broken_locators)} failure/ambiguity event(s)",
                        uncertainty_note="Locator failure may stem from network timing, dynamic rendering, or layout shifts",
                    )
                )

            # 3. Unexplored or sparse elements (observed in only 1 state or 0 interactions)
            if el.observations_count <= 1 or not el.interactions_summary:
                sparse_elements.append({
                    "logical_element_id": el.logical_element_id,
                    "route": el.route,
                    "tag_name": el.tag_name,
                    "ax_name": el.ax_name,
                    "observations_count": el.observations_count,
                    "interactions_count": len(el.interactions_summary),
                })
                test_ideas.append(
                    ManualTestIdea(
                        route=el.route,
                        element_tag=el.tag_name,
                        element_name_or_role=el.ax_name or el.tag_name,
                        suggested_action=f"Explore interactions with unexercised control '{el.ax_name or el.tag_name}'",
                        test_objective="Expand test coverage across sparsely explored application states",
                        rationale=f"Element observed only {el.observations_count} time(s) with no comprehensive recorded interaction",
                        uncertainty_note="State transitions following interaction with this element are unknown",
                    )
                )

        return ManualTestingGuidance(
            website_id=website_id,
            domain=catalog.domain,
            route_filter=route,
            total_elements_cataloged=catalog.total_logical_elements,
            testable_routes=sorted(list(routes_set)),
            elements_with_accessibility_gaps=a11y_gaps,
            elements_with_flaky_or_failed_locators=broken_locators,
            unexplored_or_sparse_elements=sparse_elements,
            suggested_test_ideas=test_ideas,
        )

    def propose_manual_test_ideas(
        self,
        website_id: str,
        route: str | None = None,
    ) -> list[ManualTestIdea]:
        """Convenience method returning suggested manual test proposals."""
        guidance = self.get_testing_guidance(website_id=website_id, route=route)
        return guidance.suggested_test_ideas


# =============================================================================
# 6. Website Analyzer Consumer Adapter (4-Tier Separation)
# =============================================================================

class WebsiteAnalyzerConsumer:
    """
    Read-only knowledge adapter for website analyzer agents.

    Responsibilities:
    - Expose reliability report, locator health, and accessibility gaps.
    - Enforce clean 4-tier separation: measured facts, derived stats, heuristic findings, and recommendations.
    - Explicitly require manual confirmation for all recommendations.
    - Strictly disclaim ungrounded security, accessibility, or performance claims.
    """

    def __init__(self, store: Any) -> None:
        self.store = store

    def get_reliability_report(self, website_id: str) -> WebsiteReliabilityReport:
        """Retrieves raw reliability and health report."""
        if not website_id or not website_id.strip():
            raise ValueError("website_id is required to enforce website boundary isolation.")

        return self.store.get_reliability_report(website_id=website_id.strip())

    def get_structured_audit(self, website_id: str) -> StructuredWebsiteAudit:
        """
        Builds a comprehensive audit partitioned strictly into:
        1. Directly measured facts
        2. Derived statistics
        3. Heuristic findings
        4. Recommendations requiring manual confirmation
        """
        report = self.get_reliability_report(website_id=website_id)

        measured_facts: list[AuditFact] = []
        derived_stats: dict[str, Any] = {}
        heuristic_findings: list[HeuristicFinding] = []
        recommendations: list[AuditRecommendation] = []

        # -------------------------------------------------------------
        # Tier 1: Directly Measured Facts
        # -------------------------------------------------------------
        raw_summary = report.measured_facts_summary or {}
        measured_facts.append(
            AuditFact(
                category="elements",
                description="Interactive elements observed across recorded states",
                raw_measurement=raw_summary.get("interactive_elements_audited", 0),
            )
        )
        measured_facts.append(
            AuditFact(
                category="accessibility",
                description="Measured accessibility naming gaps on interactive controls",
                raw_measurement=len(report.accessibility_gaps),
            )
        )
        measured_facts.append(
            AuditFact(
                category="locators",
                description="Total locator candidates generated across observations",
                raw_measurement=report.locator_health.total_candidates,
            )
        )
        measured_facts.append(
            AuditFact(
                category="locators",
                description="Locator candidates tested in live browser context",
                raw_measurement=raw_summary.get("tested_locators_count", 0),
            )
        )
        measured_facts.append(
            AuditFact(
                category="locators",
                description="Locator candidates with confirmed validation failure",
                raw_measurement=report.locator_health.failed_count,
            )
        )
        measured_facts.append(
            AuditFact(
                category="locators",
                description="Locator candidates matching multiple elements (ambiguous)",
                raw_measurement=report.locator_health.ambiguous_count,
            )
        )
        measured_facts.append(
            AuditFact(
                category="identity",
                description="Total element observations recorded",
                raw_measurement=report.identity_health.total_observations,
            )
        )
        measured_facts.append(
            AuditFact(
                category="identity",
                description="Observations successfully linked to logical element registry",
                raw_measurement=report.identity_health.linked_observations,
            )
        )

        # -------------------------------------------------------------
        # Tier 2: Derived Statistics
        # -------------------------------------------------------------
        total_obs = report.identity_health.total_observations
        total_elems_audited = raw_summary.get("interactive_elements_audited", 0)

        derived_stats["locator_failure_rate"] = report.locator_health.failure_rate
        derived_stats["locator_ambiguity_rate"] = report.locator_health.ambiguity_rate
        derived_stats["locator_flakiness_count"] = len(report.locator_health.flaky_candidates)
        derived_stats["unlinked_observation_rate"] = (
            round(report.identity_health.unlinked_observations / float(total_obs), 4)
            if total_obs > 0 else 0.0
        )
        derived_stats["accessibility_gap_ratio"] = (
            round(len(report.accessibility_gaps) / float(total_elems_audited), 4)
            if total_elems_audited > 0 else 0.0
        )

        # -------------------------------------------------------------
        # Tier 3: Heuristic Findings
        # -------------------------------------------------------------
        # One finding per kind of problem and tag: the same template repeats it on every page
        gap_routes: dict[tuple[str, str], list[str]] = {}
        for gap in report.accessibility_gaps:
            gap_routes.setdefault((gap.issue_type, gap.tag_name), []).append(gap.route)

        for (issue_type, tag_name), routes in gap_routes.items():
            distinct = sorted(set(routes))
            where = f"route '{distinct[0]}'" if len(distinct) == 1 else f"{len(distinct)} routes, e.g. '{distinct[0]}'"
            times = f" ({len(routes)} occurrences)" if len(routes) > 1 else ""
            if issue_type == "missing_accessible_name":
                heuristic_findings.append(
                    HeuristicFinding(
                        category="accessibility",
                        severity="medium",
                        observation_summary=f"Interactive <{tag_name}> on {where} has no accessible name{times}",
                        heuristic_rule="Interactive controls without accessible name present potential screen-reader barriers",
                    )
                )
            elif issue_type == "non_semantic_interactive_element":
                heuristic_findings.append(
                    HeuristicFinding(
                        category="accessibility",
                        severity="low",
                        observation_summary=f"Non-semantic <{tag_name}> on {where} lacks ARIA widget role{times}",
                        heuristic_rule="Native buttons/links or explicit ARIA roles preferred over generic clickable tags",
                    )
                )

        if report.locator_health.flaky_candidates:
            heuristic_findings.append(
                HeuristicFinding(
                    category="locator_reliability",
                    severity="high" if len(report.locator_health.flaky_candidates) > 3 else "medium",
                    observation_summary=f"{len(report.locator_health.flaky_candidates)} locator candidate(s) exhibited flaky behavior (passed and failed across runs)",
                    heuristic_rule="Locators with mixed historical outcomes represent unstable test dependencies",
                )
            )

        if report.identity_health.unlinked_observations > 0:
            heuristic_findings.append(
                HeuristicFinding(
                    category="identity_deduplication",
                    severity="low",
                    observation_summary=f"{report.identity_health.unlinked_observations} element observation(s) unlinked to logical elements",
                    heuristic_rule="Observations without logical element IDs cannot be cross-referenced across repeated runs",
                )
            )

        # -------------------------------------------------------------
        # Tier 4: Recommendations (Strictly Requiring Manual Confirmation)
        # -------------------------------------------------------------
        if report.accessibility_gaps:
            recommendations.append(
                AuditRecommendation(
                    title="Add Accessible Names to Interactive Controls",
                    description=f"{len(report.accessibility_gaps)} interactive element(s) lack accessible names or ARIA widget roles.",
                    suggested_fix="Audit target elements and provide aria-label, aria-labelledby, or descriptive text content.",
                    requires_manual_confirmation=True,
                    confirmation_criteria="Verify with screen-reader (NVDA/VoiceOver) and accessibility tree inspector that controls announce intent.",
                )
            )

        if report.locator_health.flaky_candidates:
            recommendations.append(
                AuditRecommendation(
                    title="Replace Flaky Locator Strategies with Stable Attributes",
                    description=f"{len(report.locator_health.flaky_candidates)} locator candidate(s) produced inconsistent validation results.",
                    suggested_fix="Adopt data-testid attributes or stable accessibility role-and-name combinations.",
                    requires_manual_confirmation=True,
                    confirmation_criteria="Verify candidate stability over 5+ consecutive page loads in changing environments.",
                )
            )

        if report.locator_health.ambiguous_count > 0:
            recommendations.append(
                AuditRecommendation(
                    title="Disambiguate Repeated UI Elements",
                    description=f"{report.locator_health.ambiguous_count} locator candidate(s) matched multiple elements in the DOM.",
                    suggested_fix="Scope locators to component containers or combine role with unique accessible text.",
                    requires_manual_confirmation=True,
                    confirmation_criteria="Inspect DOM to ensure selector matches exactly 1 node under all application states.",
                )
            )

        return StructuredWebsiteAudit(
            website_id=website_id,
            domain=report.domain,
            generated_at=datetime.now(timezone.utc),
            measured_facts=measured_facts,
            derived_statistics=derived_stats,
            heuristic_findings=heuristic_findings,
            recommendations=recommendations,
        )
