from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ValidationStatus(str, Enum):
    VALIDATED = 'validated'
    UNCERTAIN = 'uncertain'
    STALE = 'stale'
    FAILED = 'failed'


class LocatorStrategy(str, Enum):
    TEST_ID = 'test_id'
    ROLE_AND_NAME = 'role_and_name'
    LABEL = 'label'
    PLACEHOLDER = 'placeholder'
    ATTRIBUTE = 'attribute'
    CSS = 'css'
    XPATH = 'xpath'


class LocatorValidationStatus(str, Enum):
    NOT_TESTED = 'not_tested'
    VALIDATED = 'validated'
    FAILED = 'failed'
    AMBIGUOUS = 'ambiguous'
    STALE = 'stale'


class WebsiteIdentity(BaseModel):
    """Normalized website record."""
    id: str = Field(default_factory=lambda: str(uuid4()))
    domain: str
    origin: str
    environment: str = 'production'
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    model_config = ConfigDict(arbitrary_types_allowed=True)


class LogicalElement(BaseModel):
    """Normalized logical UI element potentially reusable across observations."""
    id: str = Field(default_factory=lambda: f"lelem_{uuid4()}")
    website_id: str
    element_key: str
    tag_name: str
    role: str | None = None
    ax_name: str | None = None
    route: str = ''
    component_context: str | None = None
    stable_attributes: dict[str, Any] = Field(default_factory=dict)
    first_observed_state_id: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    model_config = ConfigDict(arbitrary_types_allowed=True)


class ElementDescriptor(BaseModel):
    """Normalized DOM / accessibility element description."""
    id: str = Field(default_factory=lambda: str(uuid4()))
    state_id: str
    tag_name: str
    role: str | None = None
    ax_name: str | None = None
    text_content: str | None = None
    selector_candidates: list[str] = Field(default_factory=list)
    attributes: dict[str, Any] = Field(default_factory=dict)
    is_interactive: bool = True
    bounding_box: dict[str, float] | None = None

    # Stage 2B observation extensions
    logical_element_id: str | None = None
    is_visible: bool | None = None
    is_enabled: bool | None = None
    observed_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    model_config = ConfigDict(arbitrary_types_allowed=True)


class LocatorCandidate(BaseModel):
    """A locating strategy candidate for resolving an element in a browser."""
    id: str = Field(default_factory=lambda: f"loc_{uuid4()}")
    logical_element_id: str | None = None
    observation_id: str
    website_id: str
    strategy: LocatorStrategy
    value: str
    playwright_snippet: str | None = None
    validation_status: LocatorValidationStatus = LocatorValidationStatus.NOT_TESTED
    confidence_score: float = 0.5
    last_validated_at: datetime | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    model_config = ConfigDict(arbitrary_types_allowed=True)


class LocatorValidation(BaseModel):
    """Historical record of an explicit test/validation of a locator candidate."""
    id: str = Field(default_factory=lambda: f"lval_{uuid4()}")
    candidate_id: str
    state_id: str | None = None
    run_id: str | None = None
    status: LocatorValidationStatus
    matched_count: int = 0
    resolved_element_id: str | None = None
    execution_time_ms: float = 0.0
    evidence: dict[str, Any] = Field(default_factory=dict)
    failure_reason: str | None = None
    tested_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    model_config = ConfigDict(arbitrary_types_allowed=True)


class RuntimeValidationResult(BaseModel):
    """Immutable, typed verdict produced exclusively by approved RuntimeLocatorValidator."""
    candidate_id: str
    intended_element_id: str
    state_id: str
    website_id: str
    status: LocatorValidationStatus
    matched_count: int = 0
    resolved_element_id: str | None = None
    execution_time_ms: float = 0.0
    evidence: dict[str, Any] = Field(default_factory=dict)
    failure_reason: str | None = None
    validator_token: str = Field(default="")
    tested_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    model_config = ConfigDict(arbitrary_types_allowed=True)


class PageState(BaseModel):
    """Page state record representing a unique, stable website state."""
    id: str = Field(default_factory=lambda: str(uuid4()))
    website_id: str
    url_route: str
    url_full: str
    title: str = ''
    structural_hash: str  # Hash of normalized DOM tree / landmark skeleton
    content_hash: str     # Hash of snapshot data
    snapshot_path: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    last_seen_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    visit_count: int = 1

    # Phase 6 Canonical Identity Fields
    canonical_id: str | None = None
    canonical_fingerprint: str | None = None
    ui_context_json: str | None = None

    @property
    def url(self) -> str:
        return self.url_full

    model_config = ConfigDict(arbitrary_types_allowed=True)


class ActionTransition(BaseModel):
    """Observed transition between two page states."""
    id: str = Field(default_factory=lambda: str(uuid4()))
    source_state_id: str
    target_state_id: str | None = None  # None if error or no transition
    action_type: str                   # e.g., 'click', 'input', 'navigate'
    action_params: dict[str, Any] = Field(default_factory=dict)
    target_element_id: str | None = None
    logical_element_id: str | None = None
    locator_candidate_id: str | None = None
    tab_id: str | None = None
    target_tab_id: str | None = None
    validation_status: ValidationStatus = ValidationStatus.VALIDATED
    success_count: int = 1
    failure_count: int = 0
    last_error: str | None = None
    preconditions: dict[str, Any] | None = Field(default_factory=dict)
    precondition_status: str = 'unverified'
    expected_outcome: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    last_tested_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def is_success(self) -> bool:
        return self.validation_status == ValidationStatus.VALIDATED

    model_config = ConfigDict(arbitrary_types_allowed=True)


class SnapshotData(BaseModel):
    """Detailed observation stored separately from core database rows."""
    schema_version: str = '2.0'
    state_id: str
    website_id: str
    url: str
    title: str
    structural_fingerprint: str
    landmarks: list[str] = Field(default_factory=list)
    interactive_elements: list[dict[str, Any]] = Field(default_factory=list)
    form_structures: list[dict[str, Any]] = Field(default_factory=list)
    page_info: dict[str, Any] | None = None
    browser_errors: list[str] = Field(default_factory=list)
    pending_network_requests: list[dict[str, Any]] = Field(default_factory=list)
    page_text: str = ''
    network_log: list[dict[str, Any]] = Field(default_factory=list)
    load_ms: int | None = None
    recent_events: str | None = None
    screenshot_path: str | None = None
    tabs: list[dict[str, Any]] = Field(default_factory=list)
    active_tab_id: str | None = None
    is_challenge_state: bool = False
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    content_hash: str = ''

    model_config = ConfigDict(arbitrary_types_allowed=True)


class ExplorationRun(BaseModel):
    """Metadata for an exploratory run."""
    id: str = Field(default_factory=lambda: str(uuid4()))
    website_id: str
    task: str
    start_time: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    end_time: datetime | None = None
    discovered_states_count: int = 0
    reused_transitions_count: int = 0
    failed_actions_count: int = 0
    status: str = 'running'

    model_config = ConfigDict(arbitrary_types_allowed=True)


class ObservationDataset(BaseModel):
    """Standardized, versioned observation dataset contract for downstream analysis agents."""
    schema_version: str = '2.0'
    exported_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    website: WebsiteIdentity
    runs: list[ExplorationRun] = Field(default_factory=list)
    page_states: list[PageState] = Field(default_factory=list)
    elements: list[ElementDescriptor] = Field(default_factory=list)
    transitions: list[ActionTransition] = Field(default_factory=list)
    snapshots: dict[str, SnapshotData] = Field(default_factory=dict)
    summary: dict[str, Any] = Field(default_factory=dict)

    model_config = ConfigDict(arbitrary_types_allowed=True)

    @classmethod
    def load_from_json(cls, json_str_or_path: str | Path) -> ObservationDataset:
        """Loads dataset from JSON string or file path without requiring a browser session."""
        p = Path(json_str_or_path)
        if p.exists() and p.is_file():
            with open(p, 'r', encoding='utf-8') as f:
                content = f.read()
        else:
            content = str(json_str_or_path)
        return cls.model_validate_json(content)


# =========================================================================
# Stage 2B Step 4: Downstream Query Views and Reliability Reports
# =========================================================================

class ContextApplicability(str, Enum):
    EXACT_STATE = 'exact_state'
    SAME_ROUTE = 'same_route'
    DIFFERENT_ROUTE = 'different_route'
    UNKNOWN = 'unknown'


class RankedLocatorCandidate(BaseModel):
    """Ranked locator candidate with context applicability, reliability score, and execution safety."""
    candidate_id: str
    logical_element_id: str | None = None
    observation_id: str
    website_id: str
    strategy: LocatorStrategy
    value: str
    playwright_snippet: str | None = None
    validation_status: LocatorValidationStatus = LocatorValidationStatus.NOT_TESTED
    confidence_score: float = 0.5
    reliability_score: float = 0.5
    is_safe_for_automated_execution: bool = False
    context_applicability: ContextApplicability = ContextApplicability.UNKNOWN
    uncertainty_reasons: list[str] = Field(default_factory=list)
    validation_attempts_count: int = 0
    validation_failures_count: int = 0
    last_validated_at: datetime | None = None

    model_config = ConfigDict(arbitrary_types_allowed=True)


class AutomationTransitionView(BaseModel):
    """Rich, read-only representation of an observed state transition for test-development agents."""
    transition_id: str
    website_id: str
    source_state_id: str
    source_url: str
    source_route: str
    source_title: str = ''
    target_state_id: str | None = None
    target_url: str | None = None
    target_route: str | None = None
    action_type: str
    action_params: dict[str, Any] = Field(default_factory=dict)
    target_element_id: str | None = None
    logical_element_id: str | None = None
    target_element: ElementDescriptor | None = None
    recommended_locator: RankedLocatorCandidate | None = None
    all_locators: list[RankedLocatorCandidate] = Field(default_factory=list)
    replay_preconditions: dict[str, Any] = Field(default_factory=dict)
    precondition_status: str = 'unverified'
    target_resolution_status: str = 'unresolved'
    target_resolution_diagnostic: str | None = None
    action_dispatch_status: str = 'unknown'
    post_action_outcome: str = 'unverified'
    is_safe_for_test_generation: bool = False
    validation_history: list[dict[str, Any]] = Field(default_factory=list)

    model_config = ConfigDict(arbitrary_types_allowed=True)


class ManualLogicalElementView(BaseModel):
    """Logical element view tailored for manual testers without direct SQL access."""
    logical_element_id: str
    website_id: str
    route: str
    tag_name: str
    role: str | None = None
    ax_name: str | None = None
    component_context: str | None = None
    stable_attributes: dict[str, Any] = Field(default_factory=dict)
    observations_count: int = 0
    observed_state_ids: list[str] = Field(default_factory=list)
    observed_runs: list[str] = Field(default_factory=list)
    ranked_locators: list[RankedLocatorCandidate] = Field(default_factory=list)
    known_broken_locators: list[dict[str, Any]] = Field(default_factory=list)
    interactions_summary: list[dict[str, Any]] = Field(default_factory=list)
    uncertainty_notes: list[str] = Field(default_factory=list)

    model_config = ConfigDict(arbitrary_types_allowed=True)


class ManualTestingCatalogView(BaseModel):
    """Catalog of testable logical elements across a website and route for manual testing agents."""
    website_id: str
    domain: str
    route_filter: str | None = None
    total_logical_elements: int = 0
    elements: list[ManualLogicalElementView] = Field(default_factory=list)

    model_config = ConfigDict(arbitrary_types_allowed=True)


class AccessibilityIssueReport(BaseModel):
    """Measured accessibility or naming characteristic for an element (facts only, no compliance labels)."""
    element_id: str
    state_id: str
    route: str
    tag_name: str
    role: str | None = None
    ax_name: str | None = None
    issue_type: str
    measured_fact: str
    heuristic_suggestion: str | None = None
    selector_hint: str | None = None

    model_config = ConfigDict(arbitrary_types_allowed=True)


class LocatorHealthReport(BaseModel):
    """Aggregate health and quality metrics across locator candidates."""
    total_candidates: int = 0
    validated_count: int = 0
    not_tested_count: int = 0
    failed_count: int = 0
    ambiguous_count: int = 0
    stale_count: int = 0
    failure_rate: float = 0.0
    ambiguity_rate: float = 0.0
    flaky_candidates: list[dict[str, Any]] = Field(default_factory=list)
    ambiguous_candidates: list[dict[str, Any]] = Field(default_factory=list)

    model_config = ConfigDict(arbitrary_types_allowed=True)


class LogicalIdentityHealthReport(BaseModel):
    """Health metrics for logical element deduplication and measurement completeness."""
    total_observations: int = 0
    linked_observations: int = 0
    unlinked_observations: int = 0
    total_logical_elements: int = 0
    unlinked_element_ids: list[str] = Field(default_factory=list)
    observations_missing_visibility: int = 0
    observations_missing_enabled: int = 0
    observations_missing_bounding_box: int = 0

    model_config = ConfigDict(arbitrary_types_allowed=True)


class WebsiteReliabilityReport(BaseModel):
    """Comprehensive read-only health and reliability report for an analyzer agent."""
    website_id: str
    domain: str
    generated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    accessibility_gaps: list[AccessibilityIssueReport] = Field(default_factory=list)
    locator_health: LocatorHealthReport = Field(default_factory=LocatorHealthReport)
    identity_health: LogicalIdentityHealthReport = Field(default_factory=LogicalIdentityHealthReport)
    measured_facts_summary: dict[str, Any] = Field(default_factory=dict)

    model_config = ConfigDict(arbitrary_types_allowed=True)


# =============================================================================
# Stage 8B.1 — Persistence Contracts & Execution-State Models
# =============================================================================

class CompilationStatus(str, Enum):
    """Lifecycle status of a static test compilation."""
    COMPILED = "compiled"
    FAILED = "failed"
    HELD_FOR_REVIEW = "held_for_review"


class ExecutionLifecycleStatus(str, Enum):
    """State-machine lifecycle statuses for test execution attempts."""
    PENDING = "pending"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    IN_PROGRESS = "in_progress"
    PASSED = "passed"
    FAILED = "failed"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class FailureClassification(str, Enum):
    """Structured root-cause classification for an execution attempt failure."""
    NONE = "none"
    PRECONDITION_FAILED = "precondition_failed"
    LOCATOR_NOT_FOUND = "locator_not_found"
    ACTION_EXECUTION_ERROR = "action_execution_error"
    OUTCOME_MISMATCHED = "outcome_mismatched"
    TIMEOUT = "timeout"
    DESTRUCTIVE_APPROVAL_REQUIRED = "destructive_approval_required"
    SYSTEM_INTERRUPTED = "system_interrupted"


class PreconditionEvaluationStatus(str, Enum):
    """Evaluation status for a single test step replay precondition."""
    SATISFIED = "satisfied"
    VIOLATED = "violated"
    UNVERIFIED = "unverified"
    STALE = "stale"
    DIVERGED = "diverged"


class OutcomeVerificationStatus(str, Enum):
    """Observed outcome verification status for an attempted action."""
    UNVERIFIED = "unverified"
    VERIFIED_MATCH = "verified_match"
    CONTRADICTED = "contradicted"
    INCONCLUSIVE = "inconclusive"
    EXECUTION_FAILED = "execution_failed"


class VerificationMethod(str, Enum):
    """Evidence verification method used to assess post-action application state."""
    URL_ASSERTION = "url_assertion"
    STATE_FINGERPRINT = "state_fingerprint"
    ELEMENT_VISIBILITY = "element_visibility"
    DOM_MUTATION = "dom_mutation"
    MANUAL_OBSERVATION = "manual_observation"


VALID_EXECUTION_STATE_TRANSITIONS: dict[ExecutionLifecycleStatus, set[ExecutionLifecycleStatus]] = {
    ExecutionLifecycleStatus.PENDING: {
        ExecutionLifecycleStatus.IN_PROGRESS,
        ExecutionLifecycleStatus.CANCELLED,
    },
    ExecutionLifecycleStatus.AWAITING_APPROVAL: {
        ExecutionLifecycleStatus.APPROVED,
        ExecutionLifecycleStatus.BLOCKED,
        ExecutionLifecycleStatus.CANCELLED,
    },
    ExecutionLifecycleStatus.APPROVED: {
        ExecutionLifecycleStatus.IN_PROGRESS,
        ExecutionLifecycleStatus.CANCELLED,
    },
    ExecutionLifecycleStatus.IN_PROGRESS: {
        ExecutionLifecycleStatus.PASSED,
        ExecutionLifecycleStatus.FAILED,
        ExecutionLifecycleStatus.BLOCKED,
        ExecutionLifecycleStatus.CANCELLED,
        ExecutionLifecycleStatus.INTERRUPTED,
    },
    ExecutionLifecycleStatus.PASSED: set(),      # Terminal
    ExecutionLifecycleStatus.FAILED: set(),      # Terminal
    ExecutionLifecycleStatus.BLOCKED: set(),     # Terminal
    ExecutionLifecycleStatus.CANCELLED: set(),   # Terminal
    ExecutionLifecycleStatus.INTERRUPTED: set(), # Terminal
}


def can_transition_execution_state(
    current: ExecutionLifecycleStatus,
    target: ExecutionLifecycleStatus,
) -> bool:
    """Verifies whether a state transition is legal according to the lifecycle model."""
    allowed = VALID_EXECUTION_STATE_TRANSITIONS.get(current, set())
    return target in allowed


class TestCompilationRecord(BaseModel):
    """
    Persistent record representing a static Playwright TypeScript compilation artifact.

    Invariants:
    - Pure static representation: is_executable is permanently False.
    - Approval does not grant autonomous browser execution capability.
    - Content hash provides cryptographic reproducibility.
    """
    __test__ = False

    compilation_id: str = Field(default_factory=lambda: str(uuid4()))
    specification_id: str
    website_id: str
    workflow_run_id: str | None = None
    compiler_version: str = "1.0.0"
    artifact_path: str | None = None
    content_hash: str
    status: CompilationStatus = CompilationStatus.COMPILED
    is_generated: bool = True
    is_reviewed: bool = False
    is_approved: bool = False
    is_executable: bool = False
    has_been_executed: bool = False
    requires_human_approval: bool = False
    is_archived: bool = False
    diagnostics: list[dict[str, Any]] = Field(default_factory=list)
    provenance: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    reviewed_at: datetime | None = None
    approved_at: datetime | None = None
    archived_at: datetime | None = None

    @field_validator("is_executable")
    @classmethod
    def enforce_non_executable(cls, v: bool) -> bool:
        if v:
            raise ValueError("Test compilation artifacts are declarative and permanently non-executable.")
        return False

    model_config = ConfigDict(arbitrary_types_allowed=True)


class ExecutionAttemptRecord(BaseModel):
    """
    Persistent record of a single execution attempt of a compiled test specification.

    Invariants:
    - attempt_number increments per retry; previous attempts are immutable terminal history.
    - Cannot enter IN_PROGRESS if compilation requires_human_approval and is_approved is False.
    """
    attempt_id: str = Field(default_factory=lambda: str(uuid4()))
    compilation_id: str
    specification_id: str
    website_id: str
    environment: str = "production"
    attempt_number: int = 1
    correlation_id: str = Field(default_factory=lambda: str(uuid4()))
    lifecycle_status: ExecutionLifecycleStatus = ExecutionLifecycleStatus.PENDING
    failure_classification: FailureClassification = FailureClassification.NONE
    failure_details: dict[str, Any] = Field(default_factory=dict)
    started_at: datetime | None = None
    ended_at: datetime | None = None
    duration_ms: float = 0.0
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    def can_transition_to(self, next_status: ExecutionLifecycleStatus) -> bool:
        return can_transition_execution_state(self.lifecycle_status, next_status)

    @field_validator("attempt_number")
    @classmethod
    def enforce_positive_attempt(cls, v: int) -> int:
        if v < 1:
            raise ValueError(f"Attempt number must be >= 1, got {v}")
        return v

    @field_validator("duration_ms")
    @classmethod
    def enforce_non_negative_duration(cls, v: float) -> float:
        if v < 0.0:
            raise ValueError(f"Duration cannot be negative, got {v}")
        return v

    model_config = ConfigDict(arbitrary_types_allowed=True)


class ReplayPreconditionEvaluationRecord(BaseModel):
    """
    Persistent record of evaluating preconditions before executing an individual test step.

    Invariants:
    - Immutable ledger entry.
    - is_satisfied is strictly False if evaluation_status != SATISFIED.
    """
    evaluation_id: str = Field(default_factory=lambda: str(uuid4()))
    execution_attempt_id: str
    step_number: int
    transition_id: str | None = None
    expected_canonical_id: str | None = None
    observed_canonical_id: str | None = None
    expected_url_or_route: str | None = None
    observed_url_or_route: str | None = None
    locator_candidate_id: str | None = None
    locator_strategy: str | None = None
    locator_value: str | None = None
    evaluation_status: PreconditionEvaluationStatus = PreconditionEvaluationStatus.UNVERIFIED
    is_satisfied: bool = False
    failure_reason_code: str | None = None
    failure_rationale: str | None = None
    validation_provenance: dict[str, Any] = Field(default_factory=dict)
    evaluated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @model_validator(mode="after")
    def validate_satisfaction_consistency(self) -> ReplayPreconditionEvaluationRecord:
        if self.is_satisfied and self.evaluation_status != PreconditionEvaluationStatus.SATISFIED:
            raise ValueError(
                f"is_satisfied cannot be True when evaluation_status is '{self.evaluation_status.value}' (must be SATISFIED)."
            )
        return self

    model_config = ConfigDict(arbitrary_types_allowed=True)


class OutcomeVerificationRecord(BaseModel):
    """
    Persistent record verifying the observed post-action state of an application step.

    Invariants:
    - Strictly distinguishes action attempted, action succeeded, and outcome verified.
    - An outcome cannot be verified if action_succeeded is False.
    - outcome_verified cannot be True if verification_status != VERIFIED_MATCH.
    """
    verification_id: str = Field(default_factory=lambda: str(uuid4()))
    execution_attempt_id: str
    step_number: int
    transition_id: str | None = None
    action_type: str
    action_attempted: bool = False
    action_succeeded: bool = False
    outcome_verified: bool = False
    verification_status: OutcomeVerificationStatus = OutcomeVerificationStatus.UNVERIFIED
    expected_outcome: str
    observed_outcome: str | None = None
    verification_method: VerificationMethod = VerificationMethod.URL_ASSERTION
    evidence_reference: str | None = None
    evidence_payload: dict[str, Any] = Field(default_factory=dict)
    failure_reason: str | None = None
    verified_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @model_validator(mode="after")
    def validate_outcome_consistency(self) -> OutcomeVerificationRecord:
        if self.outcome_verified and not self.action_succeeded:
            raise ValueError("outcome_verified cannot be True when action_succeeded is False.")
        if self.outcome_verified and self.verification_status != OutcomeVerificationStatus.VERIFIED_MATCH:
            raise ValueError(
                f"outcome_verified cannot be True when verification_status is '{self.verification_status.value}' (must be VERIFIED_MATCH)."
            )
        return self

    model_config = ConfigDict(arbitrary_types_allowed=True)


