from __future__ import annotations

from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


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
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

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
    observed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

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
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_seen_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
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
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_tested_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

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
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    content_hash: str = ''

    model_config = ConfigDict(arbitrary_types_allowed=True)


class ExplorationRun(BaseModel):
    """Metadata for an exploratory run."""
    id: str = Field(default_factory=lambda: str(uuid4()))
    website_id: str
    task: str
    start_time: datetime = Field(default_factory=lambda: datetime.now(UTC))
    end_time: datetime | None = None
    discovered_states_count: int = 0
    reused_transitions_count: int = 0
    failed_actions_count: int = 0
    status: str = 'running'

    model_config = ConfigDict(arbitrary_types_allowed=True)


class ObservationDataset(BaseModel):
    """Standardized, versioned observation dataset contract for downstream analysis agents."""
    schema_version: str = '2.0'
    exported_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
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
            with open(p, encoding='utf-8') as f:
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


# =============================================================================
# Stage 8B.1 — Persistence Contracts & Execution-State Models
# =============================================================================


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
    evaluated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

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
    verified_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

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


