from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from pydantic import BaseModel, ConfigDict, Field


class SiteProfile(BaseModel):
    """What exploration may use and do on one site. Secrets stay in environment variables."""
    environment: str = 'test'
    # Field keyword (matched against label, name, id, placeholder) -> value to type
    field_values: dict[str, str] = Field(default_factory=dict)
    # Field keyword -> name of the environment variable holding the value
    credentials: dict[str, str] = Field(default_factory=dict)
    # Regexes of control labels that are safe here though they look consequential, e.g. "checkout"
    allowed_action_patterns: list[str] = Field(default_factory=list)

    @classmethod
    def from_file(cls, path: str | Path) -> SiteProfile:
        return cls.model_validate(json.loads(Path(path).read_text(encoding='utf-8')))

    def value_for(self, field_description: str) -> str | None:
        """The configured value for a field, or None if the profile has none."""
        text = field_description.lower()
        for keyword, env_name in self.credentials.items():
            if keyword.lower() in text and os.environ.get(env_name):
                return os.environ[env_name]
        for keyword, value in self.field_values.items():
            if keyword.lower() in text:
                return value
        return None


class ExplorationConfig(BaseModel):
    """Configuration for automated, persistent exploration."""
    environment: str = 'production'
    max_steps: int = 30
    max_states: int = 50
    max_depth: int = 5
    allowed_domains: list[str] = Field(default_factory=list)
    disallowed_actions: list[str] = Field(
        default_factory=lambda: ['purchase', 'checkout', 'pay', 'delete_account', 'order', 'buy']
    )
    pause_on_challenge: bool = True
    require_confirmation_for_consequential: bool = True
    reuse_validated_workflows: bool = True
    stop_after_replay: bool = False
    use_memory: bool = True
    incremental_exploration: bool = True
    storage_dir: str | None = None
    save_snapshots: bool = True
    similarity_threshold: float = 0.75
    enable_vector_retrieval: bool = True
    enable_vector: bool = True
    enable_planner: bool = True
    planner_use_llm: bool = True
    planner_force_llm: bool = False
    planner_ambiguity_threshold: float = 5.0
    vision_mode: str = 'adaptive'  # 'adaptive' (text-first, vision on loops/complex tasks), 'always', 'off'
    enable_precommit: bool = True
    fast_mode: bool = False
    target_section: str | None = None
    exploration_mode: str = 'hybrid'  # 'hybrid', 'llm', 'fast'

    # Phase 4 Safety Policy Fields
    target_domain: str | None = None
    authorized_hostnames: list[str] = Field(default_factory=list)
    allowed_hostnames: list[str] = Field(default_factory=list)
    authorized_subdomains: list[str] = Field(default_factory=list)
    allow_subdomains: bool = False
    allowed_schemes: list[str] = Field(default_factory=lambda: ['http', 'https'])
    defer_ambiguous_submissions: bool = True
    allow_credentials: bool = False
    max_actions_per_step: int = 1

    site_profile: SiteProfile | None = None
    capture_screenshots: bool = True
    download_start_wait: float = 0.1

    model_config = ConfigDict(arbitrary_types_allowed=True)

    def model_post_init(self, __context: Any) -> None:
        """Sync allowed_domains, allowed_hostnames, and authorized_hostnames for seamless backward compatibility."""
        hosts = self.authorized_hostnames or self.allowed_hostnames or self.allowed_domains
        if not hosts and self.target_domain:
            hosts = [self.target_domain]
        if hosts:
            self.authorized_hostnames = list(hosts)
            self.allowed_hostnames = list(hosts)
            self.allowed_domains = list(hosts)


class ExplorationSummary(BaseModel):
    """Report generated at the completion of an exploration run."""
    run_id: str
    website_id: str
    task: str
    discovered_states_count: int = 0
    reused_transitions_count: int = 0
    failed_actions_count: int = 0
    total_steps: int = 0
    status: str = 'completed'
    storage_path: str = ''
    discovered_state_ids: list[str] = Field(default_factory=list)

    # Phase 5 Outcome Validation & Evidence Provenance Metrics
    total_action_attempts: int = 0
    blocked_actions_count: int = 0
    browser_execution_failures_count: int = 0
    unverified_actions_count: int = 0
    observed_state_changes_count: int = 0
    verified_outcomes_count: int = 0
    contradicted_outcomes_count: int = 0
    inconclusive_validations_count: int = 0
    deferred_actions_count: int = 0

    # Phase 9 Operational Metrics
    unique_canonical_states_count: int = 0
    duplicate_observations_count: int = 0
    replay_steps_attempted: int = 0
    replay_steps_completed: int = 0
    replay_steps_rejected: int = 0
    precondition_rejections_by_reason: dict[str, int] = Field(default_factory=dict)
    policy_violations_count: int = 0
    persistence_failures_count: int = 0
    total_runtime_seconds: float = 0.0
    average_action_latency_seconds: float = 0.0

    model_config = ConfigDict(arbitrary_types_allowed=True)


# ============================================================================
# Phase 1 Target Contracts (Baseline Interface Definitions)
# ============================================================================

from datetime import datetime, timezone
from enum import Enum
from uuid import uuid4


class ValidationOutcome(str, Enum):
    """Fine-grained verification status of an action's observable effect."""
    # Phase 5 Conceptual Outcomes
    NOT_ATTEMPTED = 'not_attempted'
    EXECUTION_FAILED = 'execution_failed'
    EXECUTED_UNVERIFIED = 'executed_unverified'
    STATE_CHANGED = 'state_changed'
    OUTCOME_SUPPORTED = 'outcome_supported'
    OUTCOME_CONTRADICTED = 'outcome_contradicted'
    VALIDATION_INCONCLUSIVE = 'validation_inconclusive'

    # Backward compatibility aliases for Phase 1 contracts
    PASSED = 'passed'
    FAILED = 'failed'
    NOT_VERIFIED = 'not_verified'
    BLOCKED = 'blocked'
    SKIPPED = 'skipped'


class ExplorationRunContext(BaseModel):
    """Contextual runtime parameters and state tracking for an active exploration session."""
    run_id: str
    website_id: str
    target_domain: str
    allowed_hostnames: list[str] = Field(default_factory=list)
    environment: str = 'production'
    max_steps: int = 30
    max_states: int = 50
    steps_taken: int = 0
    discovered_states_count: int = 0
    current_state_id: str | None = None
    status: str = 'running'
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    model_config = ConfigDict(arbitrary_types_allowed=True)


class CandidateAction(BaseModel):
    """Normalized candidate interaction identified on a page state."""
    candidate_id: str = Field(default_factory=lambda: str(uuid4()))
    action_type: str = 'click'  # 'click', 'input', 'navigate', etc.
    action_params: dict[str, Any] = Field(default_factory=dict)
    target_element_id: str | None = None
    target_element_selector: str | None = None
    target_element_index: int | None = None
    element_fingerprint: str | None = None  # stable across renders, unlike target_element_index
    label: str | None = None  # visible text or ax_name
    source_state_id: str
    source_canonical_id: str | None = None
    target_metadata: dict[str, Any] = Field(default_factory=dict)
    origin: str = 'deterministic_extraction'  # 'deterministic_extraction', 'llm_suggestion'
    status: str = 'pending'  # 'pending', 'selected', 'executed', 'failed', 'skipped', 'completed'
    priority_score: float = 0.0
    score_reasons: list[str] = Field(default_factory=list)
    prerequisites: dict[str, Any] = Field(default_factory=dict)

    model_config = ConfigDict(arbitrary_types_allowed=True)


class CandidateQueueState(BaseModel):
    """Runtime tracking status for the candidate action queue."""
    total_candidates: int = 0
    pending_count: int = 0
    completed_count: int = 0
    failed_count: int = 0
    skipped_count: int = 0
    current_source_state_id: str | None = None
    is_exhausted: bool = False

    @property
    def total_candidates_count(self) -> int:
        return self.total_candidates

    @property
    def pending_candidates_count(self) -> int:
        return self.pending_count

    @property
    def completed_candidates_count(self) -> int:
        return self.completed_count

    @property
    def failed_candidates_count(self) -> int:
        return self.failed_count

    @property
    def skipped_candidates_count(self) -> int:
        return self.skipped_count

    model_config = ConfigDict(arbitrary_types_allowed=True)


class ExplorationDecision(BaseModel):
    """Structured decision contract for next candidate exploration action."""
    decision_id: str = Field(default_factory=lambda: str(uuid4()))
    source_state_id: str
    action_type: str = 'click'  # e.g., 'click', 'input', 'navigate'
    action_params: dict[str, Any] = Field(default_factory=dict)
    target_element_id: str | None = None
    target_element_selector: str | None = None
    rationale: str = ''
    priority: str = 'medium'  # 'high', 'medium', 'low'
    risk_level: str = 'safe'  # 'safe', 'consequential', 'forbidden'
    expected_observable_effect: str | None = None
    should_stop: bool = False
    stop_reason: str | None = None
    candidate: CandidateAction | None = None
    decision_source: str = 'deterministic'  # 'deterministic', 'llm_assisted', 'none'
    requires_observation_first: bool = False

    model_config = ConfigDict(arbitrary_types_allowed=True)



class ActionAttempt(BaseModel):
    """Execution attempt record for a proposed exploration decision."""
    attempt_id: str = Field(default_factory=lambda: str(uuid4()))
    run_id: str = ''
    source_state_id: str = ''
    decision: ExplorationDecision | None = None
    action_type: str = 'click'
    action_params: dict[str, Any] = Field(default_factory=dict)
    candidate_id: str | None = None
    executed: bool = False
    blocked_by_safety: bool = False
    execution_error: str | None = None
    target_state_id: str | None = None
    resulting_observation_hash: str | None = None
    duration_ms: float = 0.0
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    model_config = ConfigDict(arbitrary_types_allowed=True)


class ValidationResult(BaseModel):
    """Verification outcome evaluating whether the application reached the intended observable state."""
    result_id: str = Field(default_factory=lambda: str(uuid4()))
    run_id: str | None = None
    attempt_id: str = Field(default_factory=lambda: str(uuid4()))
    candidate_id: str | None = None
    action_type: str = 'unknown'
    source_state_id: str = ''
    target_state_id: str | None = None
    browser_execution_success: bool = True
    browser_error: str | None = None
    outcome: ValidationOutcome = ValidationOutcome.EXECUTED_UNVERIFIED
    expected_effect: str | None = None
    observed_effect: str | None = None
    rule_name: str | None = None
    validation_rationale: str = ''
    evidence_references: dict[str, Any] = Field(default_factory=dict)
    assertion_details: dict[str, Any] = Field(default_factory=dict)
    evidence_snapshot_id: str | None = None
    validator_version: str = '1.0.0'
    validated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def timestamp(self) -> datetime:
        return self.validated_at

    model_config = ConfigDict(arbitrary_types_allowed=True)


class ExplorationReport(BaseModel):
    """Comprehensive post-run summary report."""
    run_id: str
    website_id: str
    task: str
    status: str
    total_steps: int = 0
    discovered_states_count: int = 0
    reused_transitions_count: int = 0
    failed_actions_count: int = 0
    blocked_actions_count: int = 0
    verified_transitions_count: int = 0

    # Phase 5 Outcome Validation Metrics
    total_action_attempts: int = 0
    browser_execution_failures_count: int = 0
    unverified_actions_count: int = 0
    observed_state_changes_count: int = 0
    verified_outcomes_count: int = 0
    contradicted_outcomes_count: int = 0
    inconclusive_validations_count: int = 0
    deferred_actions_count: int = 0

    coverage_summary: dict[str, Any] = Field(default_factory=dict)
    stopping_reason: str = 'budget_exhausted'

    model_config = ConfigDict(arbitrary_types_allowed=True)

