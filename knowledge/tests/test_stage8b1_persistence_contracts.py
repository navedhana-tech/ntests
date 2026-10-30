"""
Stage 8B.1 — Persistence Contracts, Migration Design, and Execution-State Models Test Suite.

Verifies:
1. Model validation: required fields, non-executable invariants, and consistency rules.
2. Lifecycle state transitions: legal paths succeed; illegal transitions are strictly rejected.
3. Additive SQLite Migration v3: idempotency, reversibility, and referential integrity.
4. Unique constraints: prevents duplicate attempt numbers and step records.
5. Foreign key cascading and website isolation.
6. Interrupted execution recovery sweep.
7. Outcome verification strict separation (action attempted, action succeeded, outcome verified).
8. Production database integrity: Schema Version 1 preserved; zero mutations.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from browser_use.knowledge.db import (
    STAGE8B_SCHEMA_VERSION,
    DatabaseManager,
    apply_migration_v2,
    apply_migration_v3,
    rollback_migration_v3,
)
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import (
    CompilationStatus,
    ExecutionAttemptRecord,
    ExecutionLifecycleStatus,
    FailureClassification,
    OutcomeVerificationRecord,
    OutcomeVerificationStatus,
    PreconditionEvaluationStatus,
    ReplayPreconditionEvaluationRecord,
    TestCompilationRecord,
    can_transition_execution_state,
)


@pytest.fixture
def temp_store(tmp_path: Path) -> WebsiteKnowledgeStore:
    """Creates a temporary isolated knowledge store with v3 schema in development mode."""
    return WebsiteKnowledgeStore(
        storage_dir=tmp_path,
        enable_vector=False,
        target_schema_version=STAGE8B_SCHEMA_VERSION,
    )


# =============================================================================
# 1. Model Validation & Non-Executable Invariant Tests
# =============================================================================

def test_test_compilation_record_validation():
    """TestCompilationRecord enforces non-executable invariant and default fields."""
    # 1. Default valid record
    record = TestCompilationRecord(
        specification_id="spec_100",
        website_id="site_1",
        content_hash="abc123hash",
    )
    assert record.is_executable is False
    assert record.status == CompilationStatus.COMPILED
    assert record.is_generated is True
    assert record.is_approved is False

    # 2. Rejection of is_executable=True
    with pytest.raises(ValueError) as exc_info:
        TestCompilationRecord(
            specification_id="spec_101",
            website_id="site_1",
            content_hash="def456hash",
            is_executable=True,
        )
    assert "non-executable" in str(exc_info.value).lower()


def test_execution_attempt_record_validation():
    """ExecutionAttemptRecord enforces positive attempt numbers and non-negative duration."""
    # 1. Valid record
    attempt = ExecutionAttemptRecord(
        compilation_id="comp_1",
        specification_id="spec_1",
        website_id="site_1",
        attempt_number=1,
        duration_ms=150.5,
    )
    assert attempt.attempt_number == 1
    assert attempt.lifecycle_status == ExecutionLifecycleStatus.PENDING

    # 2. Reject attempt_number < 1
    with pytest.raises(ValueError):
        ExecutionAttemptRecord(
            compilation_id="comp_1",
            specification_id="spec_1",
            website_id="site_1",
            attempt_number=0,
        )

    # 3. Reject duration_ms < 0.0
    with pytest.raises(ValueError):
        ExecutionAttemptRecord(
            compilation_id="comp_1",
            specification_id="spec_1",
            website_id="site_1",
            duration_ms=-10.0,
        )


def test_replay_precondition_evaluation_consistency():
    """Precondition evaluation enforces consistency between status and is_satisfied."""
    # 1. Satisfied condition
    eval_ok = ReplayPreconditionEvaluationRecord(
        execution_attempt_id="att_1",
        step_number=1,
        evaluation_status=PreconditionEvaluationStatus.SATISFIED,
        is_satisfied=True,
    )
    assert eval_ok.is_satisfied is True

    # 2. Violated condition cannot have is_satisfied=True
    with pytest.raises(ValueError) as exc_info:
        ReplayPreconditionEvaluationRecord(
            execution_attempt_id="att_1",
            step_number=1,
            evaluation_status=PreconditionEvaluationStatus.VIOLATED,
            is_satisfied=True,
        )
    assert "is_satisfied cannot be True" in str(exc_info.value)

    # 3. Unverified condition cannot have is_satisfied=True
    with pytest.raises(ValueError):
        ReplayPreconditionEvaluationRecord(
            execution_attempt_id="att_1",
            step_number=1,
            evaluation_status=PreconditionEvaluationStatus.UNVERIFIED,
            is_satisfied=True,
        )


def test_outcome_verification_record_strict_separation():
    """OutcomeVerificationRecord strictly separates action attempted, action succeeded, and outcome verified."""
    # 1. Valid verified match
    rec = OutcomeVerificationRecord(
        execution_attempt_id="att_1",
        step_number=1,
        action_type="click",
        action_attempted=True,
        action_succeeded=True,
        outcome_verified=True,
        verification_status=OutcomeVerificationStatus.VERIFIED_MATCH,
        expected_outcome="https://example.com/profile",
        observed_outcome="https://example.com/profile",
    )
    assert rec.outcome_verified is True

    # 2. Cannot verify outcome if action failed
    with pytest.raises(ValueError) as exc_info_action:
        OutcomeVerificationRecord(
            execution_attempt_id="att_1",
            step_number=1,
            action_type="click",
            action_attempted=True,
            action_succeeded=False,  # Action failed
            outcome_verified=True,   # Attempting to claim outcome verified
            verification_status=OutcomeVerificationStatus.VERIFIED_MATCH,
            expected_outcome="https://example.com/profile",
        )
    assert "outcome_verified cannot be True when action_succeeded is False" in str(exc_info_action.value)

    # 3. Cannot claim outcome_verified if status != VERIFIED_MATCH
    with pytest.raises(ValueError) as exc_info_stat:
        OutcomeVerificationRecord(
            execution_attempt_id="att_1",
            step_number=1,
            action_type="click",
            action_attempted=True,
            action_succeeded=True,
            outcome_verified=True,
            verification_status=OutcomeVerificationStatus.CONTRADICTED,
            expected_outcome="https://example.com/profile",
        )
    assert "outcome_verified cannot be True when verification_status is 'contradicted'" in str(exc_info_stat.value)


# =============================================================================
# 2. Lifecycle State-Transition Matrix Tests
# =============================================================================

@pytest.mark.parametrize(
    "current,target",
    [
        (ExecutionLifecycleStatus.PENDING, ExecutionLifecycleStatus.IN_PROGRESS),
        (ExecutionLifecycleStatus.PENDING, ExecutionLifecycleStatus.CANCELLED),
        (ExecutionLifecycleStatus.AWAITING_APPROVAL, ExecutionLifecycleStatus.APPROVED),
        (ExecutionLifecycleStatus.AWAITING_APPROVAL, ExecutionLifecycleStatus.BLOCKED),
        (ExecutionLifecycleStatus.AWAITING_APPROVAL, ExecutionLifecycleStatus.CANCELLED),
        (ExecutionLifecycleStatus.APPROVED, ExecutionLifecycleStatus.IN_PROGRESS),
        (ExecutionLifecycleStatus.APPROVED, ExecutionLifecycleStatus.CANCELLED),
        (ExecutionLifecycleStatus.IN_PROGRESS, ExecutionLifecycleStatus.PASSED),
        (ExecutionLifecycleStatus.IN_PROGRESS, ExecutionLifecycleStatus.FAILED),
        (ExecutionLifecycleStatus.IN_PROGRESS, ExecutionLifecycleStatus.BLOCKED),
        (ExecutionLifecycleStatus.IN_PROGRESS, ExecutionLifecycleStatus.CANCELLED),
        (ExecutionLifecycleStatus.IN_PROGRESS, ExecutionLifecycleStatus.INTERRUPTED),
    ],
)
def test_legal_lifecycle_transitions(current: ExecutionLifecycleStatus, target: ExecutionLifecycleStatus):
    """Legal lifecycle transitions evaluate to True in state machine."""
    assert can_transition_execution_state(current, target) is True


@pytest.mark.parametrize(
    "current,target",
    [
        (ExecutionLifecycleStatus.PENDING, ExecutionLifecycleStatus.PASSED),       # Cannot skip IN_PROGRESS
        (ExecutionLifecycleStatus.AWAITING_APPROVAL, ExecutionLifecycleStatus.IN_PROGRESS), # Must approve first
        (ExecutionLifecycleStatus.PASSED, ExecutionLifecycleStatus.IN_PROGRESS),   # Terminal
        (ExecutionLifecycleStatus.FAILED, ExecutionLifecycleStatus.APPROVED),      # Terminal
        (ExecutionLifecycleStatus.CANCELLED, ExecutionLifecycleStatus.PASSED),     # Terminal
        (ExecutionLifecycleStatus.INTERRUPTED, ExecutionLifecycleStatus.PASSED),   # Terminal
        (ExecutionLifecycleStatus.BLOCKED, ExecutionLifecycleStatus.IN_PROGRESS),  # Terminal
    ],
)
def test_illegal_lifecycle_transitions_rejected(current: ExecutionLifecycleStatus, target: ExecutionLifecycleStatus):
    """Illegal transitions evaluate to False in state machine."""
    assert can_transition_execution_state(current, target) is False


# =============================================================================
# 3. Additive SQLite Migration v3, Idempotency, and Reversibility
# =============================================================================

def test_migration_v3_application_and_idempotency(tmp_path: Path):
    """Migration v3 applies atomically, creates all 4 tables, and is idempotent."""
    db_file = tmp_path / "migration_test.db"
    db_mgr = DatabaseManager(db_file, auto_migrate=False)

    with db_mgr.connection() as conn:
        # 1. Start from v1
        cur = conn.execute("SELECT MAX(version) FROM schema_version;")
        assert cur.fetchone()[0] == 1

        # 2. Migrate to v2
        apply_migration_v2(conn)
        cur = conn.execute("SELECT MAX(version) FROM schema_version;")
        assert cur.fetchone()[0] == 2

        # 3. Migrate to v3
        apply_migration_v3(conn)
        cur = conn.execute("SELECT MAX(version) FROM schema_version;")
        assert cur.fetchone()[0] == 3

        # Verify all 4 tables exist
        tables = {
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "test_compilations" in tables
        assert "execution_attempts" in tables
        assert "replay_precondition_evaluations" in tables
        assert "outcome_verification_records" in tables

        # 4. Idempotency: re-running v3 does not fail or duplicate
        apply_migration_v3(conn)
        cur = conn.execute("SELECT MAX(version) FROM schema_version;")
        assert cur.fetchone()[0] == 3


def test_migration_v3_reversibility(tmp_path: Path):
    """Migration v3 can be safely rolled back to v2 without data loss on prior tables when empty."""
    db_file = tmp_path / "rollback_test.db"
    db_mgr = DatabaseManager(db_file, auto_migrate=False)

    with db_mgr.connection() as conn:
        apply_migration_v2(conn)
        apply_migration_v3(conn)

        # Confirm v3
        cur = conn.execute("SELECT MAX(version) FROM schema_version;")
        assert cur.fetchone()[0] == 3

        # Rollback v3 when empty
        rollback_migration_v3(conn)

        cur = conn.execute("SELECT MAX(version) FROM schema_version;")
        assert cur.fetchone()[0] == 2

        tables = {
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "test_compilations" not in tables
        assert "execution_attempts" not in tables
        # Prior v2 tables must remain intact
        assert "logical_elements" in tables
        assert "locator_candidates" in tables
        assert "websites" in tables


def test_migration_v3_rollback_refuses_when_records_exist(tmp_path: Path):
    """Rollback v3 refuses to drop tables when active compilation records exist unless forced."""
    store = WebsiteKnowledgeStore(storage_dir=tmp_path, enable_vector=False)
    site = store.get_or_create_website("https://example.com")
    store.record_test_compilation(TestCompilationRecord(
        compilation_id="comp_guard_test",
        specification_id="spec_guard",
        website_id=site.id,
        content_hash="hash_guard",
    ))

    with store.db.connection() as conn:
        with pytest.raises(RuntimeError, match="Cannot rollback migration v3: active persisted records exist"):
            rollback_migration_v3(conn, force=False)

        # Tables and records must remain intact
        cur = conn.execute("SELECT MAX(version) FROM schema_version;")
        assert cur.fetchone()[0] == 3
        assert conn.execute("SELECT COUNT(*) FROM test_compilations;").fetchone()[0] == 1


def test_migration_v3_rollback_with_force_override(tmp_path: Path):
    """Rollback v3 succeeds when explicitly confirmed with force=True."""
    store = WebsiteKnowledgeStore(storage_dir=tmp_path, enable_vector=False)
    site = store.get_or_create_website("https://example.com")
    store.record_test_compilation(TestCompilationRecord(
        compilation_id="comp_force_test",
        specification_id="spec_force",
        website_id=site.id,
        content_hash="hash_force",
    ))

    with store.db.connection() as conn:
        rollback_migration_v3(conn, force=True)

        cur = conn.execute("SELECT MAX(version) FROM schema_version;")
        assert cur.fetchone()[0] == 2
        tables = {
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert "test_compilations" not in tables


# =============================================================================
# 4. Referential Integrity, Foreign Keys, and Restrictive Deletion
# =============================================================================

def test_foreign_key_restrict_prevents_audit_deletion(temp_store: WebsiteKnowledgeStore):
    """Deleting a test compilation with dependent attempts is blocked by ON DELETE RESTRICT."""
    site = temp_store.get_or_create_website("https://example.com")

    # 1. Create compilation
    comp = temp_store.record_test_compilation(TestCompilationRecord(
        compilation_id="comp_restrict_test",
        specification_id="spec_restrict",
        website_id=site.id,
        content_hash="hash123",
    ))

    # 2. Create attempt
    att = temp_store.record_execution_attempt(ExecutionAttemptRecord(
        attempt_id="att_restrict_test",
        compilation_id=comp.compilation_id,
        specification_id=comp.specification_id,
        website_id=site.id,
        attempt_number=1,
    ))

    # 3. Create precondition evaluation and outcome verification
    temp_store.record_precondition_evaluation(ReplayPreconditionEvaluationRecord(
        evaluation_id="eval_restrict_test",
        execution_attempt_id=att.attempt_id,
        step_number=1,
        evaluation_status=PreconditionEvaluationStatus.SATISFIED,
        is_satisfied=True,
    ))
    temp_store.record_outcome_verification(OutcomeVerificationRecord(
        verification_id="out_restrict_test",
        execution_attempt_id=att.attempt_id,
        step_number=1,
        action_type="click",
        action_attempted=True,
        action_succeeded=True,
        outcome_verified=True,
        verification_status=OutcomeVerificationStatus.VERIFIED_MATCH,
        expected_outcome="/profile",
    ))

    # Confirm records exist
    assert temp_store.get_execution_attempt(att.attempt_id) is not None
    assert len(temp_store.get_precondition_evaluations(att.attempt_id)) == 1
    assert len(temp_store.get_outcome_verifications(att.attempt_id)) == 1

    # 4. Deleting compilation with foreign keys enabled is REJECTED by ON DELETE RESTRICT
    with temp_store.db.connection() as conn:
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
            conn.execute("DELETE FROM test_compilations WHERE id = ?", (comp.compilation_id,))

    # Confirm audit records remain 100% intact after rejected deletion
    assert temp_store.get_test_compilation(comp.compilation_id) is not None
    assert temp_store.get_execution_attempt(att.attempt_id) is not None
    assert len(temp_store.get_precondition_evaluations(att.attempt_id)) == 1
    assert len(temp_store.get_outcome_verifications(att.attempt_id)) == 1

    # 5. Soft-archival succeeds without data loss
    archived = temp_store.archive_test_compilation(comp.compilation_id)
    assert archived.is_archived is True
    assert archived.archived_at is not None
    assert temp_store.get_test_compilation(comp.compilation_id).is_archived is True


def test_unique_constraints_prevent_duplicate_submissions(temp_store: WebsiteKnowledgeStore):
    """Unique constraints reject duplicate attempt numbers and duplicate step records."""
    site = temp_store.get_or_create_website("https://example.com")
    comp = temp_store.record_test_compilation(TestCompilationRecord(
        compilation_id="comp_uniq_test",
        specification_id="spec_uniq",
        website_id=site.id,
        content_hash="hash_uniq",
    ))

    # 1. Attempt 1 succeeds
    att1 = temp_store.record_execution_attempt(ExecutionAttemptRecord(
        attempt_id="att_1",
        compilation_id=comp.compilation_id,
        specification_id=comp.specification_id,
        website_id=site.id,
        attempt_number=1,
    ))

    # 2. Duplicate attempt_number=1 for same compilation raises IntegrityError
    with pytest.raises(sqlite3.IntegrityError):
        temp_store.record_execution_attempt(ExecutionAttemptRecord(
            attempt_id="att_duplicate_attempt_number",
            compilation_id=comp.compilation_id,
            specification_id=comp.specification_id,
            website_id=site.id,
            attempt_number=1,  # Duplicate!
        ))

    # 3. Step 1 precondition evaluation succeeds
    temp_store.record_precondition_evaluation(ReplayPreconditionEvaluationRecord(
        evaluation_id="eval_step1",
        execution_attempt_id=att1.attempt_id,
        step_number=1,
        evaluation_status=PreconditionEvaluationStatus.SATISFIED,
        is_satisfied=True,
    ))

    # 4. Duplicate step_number=1 for same attempt raises IntegrityError
    with pytest.raises(sqlite3.IntegrityError):
        temp_store.record_precondition_evaluation(ReplayPreconditionEvaluationRecord(
            evaluation_id="eval_step1_duplicate",
            execution_attempt_id=att1.attempt_id,
            step_number=1,  # Duplicate!
            evaluation_status=PreconditionEvaluationStatus.SATISFIED,
            is_satisfied=True,
        ))


# =============================================================================
# 5. Store Operations, Status Transitions, and Recovery Sweep
# =============================================================================

def test_store_execution_attempt_lifecycle_transitions(temp_store: WebsiteKnowledgeStore):
    """update_execution_attempt_status enforces valid state machine progression."""
    site = temp_store.get_or_create_website("https://example.com")
    comp = temp_store.record_test_compilation(TestCompilationRecord(
        compilation_id="comp_trans_test",
        specification_id="spec_trans",
        website_id=site.id,
        content_hash="hash_trans",
    ))

    att = temp_store.record_execution_attempt(ExecutionAttemptRecord(
        attempt_id="att_trans",
        compilation_id=comp.compilation_id,
        specification_id=comp.specification_id,
        website_id=site.id,
        attempt_number=1,
        lifecycle_status=ExecutionLifecycleStatus.PENDING,
    ))

    # 1. PENDING -> IN_PROGRESS succeeds
    updated = temp_store.update_execution_attempt_status(
        attempt_id=att.attempt_id,
        new_status=ExecutionLifecycleStatus.IN_PROGRESS,
    )
    assert updated.lifecycle_status == ExecutionLifecycleStatus.IN_PROGRESS

    # 2. IN_PROGRESS -> PASSED succeeds
    final = temp_store.update_execution_attempt_status(
        attempt_id=att.attempt_id,
        new_status=ExecutionLifecycleStatus.PASSED,
        duration_ms=450.0,
    )
    assert final.lifecycle_status == ExecutionLifecycleStatus.PASSED
    assert final.ended_at is not None
    assert final.duration_ms == 450.0

    # 3. Terminal state mutation: PASSED -> IN_PROGRESS raises ValueError
    with pytest.raises(ValueError) as exc_info:
        temp_store.update_execution_attempt_status(
            attempt_id=att.attempt_id,
            new_status=ExecutionLifecycleStatus.IN_PROGRESS,
        )
    assert "Illegal execution lifecycle transition" in str(exc_info.value)


def test_recover_interrupted_attempts_sweep(temp_store: WebsiteKnowledgeStore):
    """recover_interrupted_attempts sweeps orphaned IN_PROGRESS runs into INTERRUPTED."""
    site = temp_store.get_or_create_website("https://example.com")
    comp = temp_store.record_test_compilation(TestCompilationRecord(
        compilation_id="comp_recov",
        specification_id="spec_recov",
        website_id=site.id,
        content_hash="hash_recov",
    ))

    # Create 2 running attempts and 1 passed attempt
    att1 = temp_store.record_execution_attempt(ExecutionAttemptRecord(
        attempt_id="att_orphaned_1",
        compilation_id=comp.compilation_id,
        specification_id=comp.specification_id,
        website_id=site.id,
        attempt_number=1,
        lifecycle_status=ExecutionLifecycleStatus.IN_PROGRESS,
    ))
    att2 = temp_store.record_execution_attempt(ExecutionAttemptRecord(
        attempt_id="att_orphaned_2",
        compilation_id=comp.compilation_id,
        specification_id=comp.specification_id,
        website_id=site.id,
        attempt_number=2,
        lifecycle_status=ExecutionLifecycleStatus.IN_PROGRESS,
    ))
    att3 = temp_store.record_execution_attempt(ExecutionAttemptRecord(
        attempt_id="att_finished",
        compilation_id=comp.compilation_id,
        specification_id=comp.specification_id,
        website_id=site.id,
        attempt_number=3,
        lifecycle_status=ExecutionLifecycleStatus.PASSED,
    ))

    # Run recovery sweep
    recovered_count = temp_store.recover_interrupted_attempts(website_id=site.id)
    assert recovered_count == 2

    # Check updated statuses
    r1 = temp_store.get_execution_attempt(att1.attempt_id)
    r2 = temp_store.get_execution_attempt(att2.attempt_id)
    r3 = temp_store.get_execution_attempt(att3.attempt_id)

    assert r1 is not None and r1.lifecycle_status == ExecutionLifecycleStatus.INTERRUPTED
    assert r1.failure_classification == FailureClassification.SYSTEM_INTERRUPTED
    assert r1.ended_at is not None

    assert r2 is not None and r2.lifecycle_status == ExecutionLifecycleStatus.INTERRUPTED
    assert r2.failure_classification == FailureClassification.SYSTEM_INTERRUPTED

    # Finished attempt remains unaffected
    assert r3 is not None and r3.lifecycle_status == ExecutionLifecycleStatus.PASSED


# =============================================================================
# 6. Approval Enforcement and Artifact Integrity Tests (Fix 1)
# =============================================================================

def test_record_execution_attempt_rejects_missing_compilation(temp_store: WebsiteKnowledgeStore):
    """Attempt with non-existent compilation_id is strictly rejected."""
    site = temp_store.get_or_create_website("https://example.com")
    with pytest.raises(ValueError, match="does not exist"):
        temp_store.record_execution_attempt(ExecutionAttemptRecord(
            attempt_id="att_missing_comp",
            compilation_id="non_existent_comp_id",
            specification_id="spec_1",
            website_id=site.id,
            attempt_number=1,
        ))


def test_record_execution_attempt_mismatched_specification(temp_store: WebsiteKnowledgeStore):
    """Attempt with mismatched specification_id is strictly rejected."""
    site = temp_store.get_or_create_website("https://example.com")
    comp = temp_store.record_test_compilation(TestCompilationRecord(
        compilation_id="comp_spec_match",
        specification_id="spec_correct",
        website_id=site.id,
        content_hash="hash1",
    ))
    with pytest.raises(ValueError, match="Specification ID mismatch"):
        temp_store.record_execution_attempt(ExecutionAttemptRecord(
            attempt_id="att_spec_mismatch",
            compilation_id=comp.compilation_id,
            specification_id="spec_WRONG",
            website_id=site.id,
            attempt_number=1,
        ))


def test_approval_enforcement_on_direct_creation_and_update(temp_store: WebsiteKnowledgeStore, tmp_path: Path):
    """Unapproved compilation cannot enter IN_PROGRESS either via direct creation or status update."""
    site = temp_store.get_or_create_website("https://example.com")
    artifact_file = tmp_path / "test_spec.spec.ts"
    artifact_file.write_text("// Test Playwright Spec", encoding="utf-8")
    import hashlib
    content_hash = hashlib.sha256(artifact_file.read_bytes()).hexdigest()

    comp = temp_store.record_test_compilation(TestCompilationRecord(
        compilation_id="comp_approval_needed",
        specification_id="spec_approval",
        website_id=site.id,
        artifact_path=str(artifact_file),
        content_hash=content_hash,
        requires_human_approval=True,
        is_approved=False,
    ))

    # 1. Direct IN_PROGRESS creation bypass is REJECTED
    with pytest.raises(ValueError, match="requires human approval before execution"):
        temp_store.record_execution_attempt(ExecutionAttemptRecord(
            attempt_id="att_bypass_attempt",
            compilation_id=comp.compilation_id,
            specification_id=comp.specification_id,
            website_id=site.id,
            attempt_number=1,
            lifecycle_status=ExecutionLifecycleStatus.IN_PROGRESS,
        ))

    # 2. PENDING is safely deferred to AWAITING_APPROVAL
    att = temp_store.record_execution_attempt(ExecutionAttemptRecord(
        attempt_id="att_deferred",
        compilation_id=comp.compilation_id,
        specification_id=comp.specification_id,
        website_id=site.id,
        attempt_number=1,
        lifecycle_status=ExecutionLifecycleStatus.PENDING,
    ))
    assert att.lifecycle_status == ExecutionLifecycleStatus.AWAITING_APPROVAL

    # 3. Status update bypass is REJECTED while unapproved
    # 3a. State machine rejects skipping directly to IN_PROGRESS from AWAITING_APPROVAL
    with pytest.raises(ValueError, match="cannot transition from 'awaiting_approval' to 'in_progress'"):
        temp_store.update_execution_attempt_status(
            attempt_id=att.attempt_id,
            new_status=ExecutionLifecycleStatus.IN_PROGRESS,
        )

    # 3b. Transition to APPROVED is rejected because compilation has not been approved
    with pytest.raises(ValueError, match="requires human approval before execution"):
        temp_store.update_execution_attempt_status(
            attempt_id=att.attempt_id,
            new_status=ExecutionLifecycleStatus.APPROVED,
        )

    # 4. Explicit approval flow succeeds
    approved_comp = temp_store.approve_test_compilation(comp.compilation_id, approved_by="qa_lead@test.com")
    assert approved_comp.is_approved is True
    assert approved_comp.is_executable is False  # Permanently non-executable invariant preserved!
    assert approved_comp.approved_at is not None

    # 5. Transition to APPROVED, then IN_PROGRESS now succeeds
    att_approved = temp_store.update_execution_attempt_status(
        attempt_id=att.attempt_id,
        new_status=ExecutionLifecycleStatus.APPROVED,
    )
    assert att_approved.lifecycle_status == ExecutionLifecycleStatus.APPROVED

    att_in_progress = temp_store.update_execution_attempt_status(
        attempt_id=att.attempt_id,
        new_status=ExecutionLifecycleStatus.IN_PROGRESS,
    )
    assert att_in_progress.lifecycle_status == ExecutionLifecycleStatus.IN_PROGRESS


def test_approval_invalidated_by_tampered_artifact_file(temp_store: WebsiteKnowledgeStore, tmp_path: Path):
    """Modifying the compilation artifact file on disk invalidates previous approval."""
    site = temp_store.get_or_create_website("https://example.com")
    art_file = tmp_path / "original.spec.ts"
    art_file.write_text("// Original Content", encoding="utf-8")
    import hashlib
    content_hash = hashlib.sha256(art_file.read_bytes()).hexdigest()

    comp = temp_store.record_test_compilation(TestCompilationRecord(
        compilation_id="comp_tamper_test",
        specification_id="spec_tamper",
        website_id=site.id,
        artifact_path=str(art_file),
        content_hash=content_hash,
        requires_human_approval=True,
        is_approved=False,
    ))
    temp_store.approve_test_compilation(comp.compilation_id)

    # Tamper with file on disk
    art_file.write_text("// Tampered Malicious Content", encoding="utf-8")

    # Creating attempt against tampered approved artifact fails
    with pytest.raises(ValueError, match="Approval invalidated: Artifact content hash on disk"):
        temp_store.record_execution_attempt(ExecutionAttemptRecord(
            attempt_id="att_tampered",
            compilation_id=comp.compilation_id,
            specification_id=comp.specification_id,
            website_id=site.id,
            attempt_number=1,
            lifecycle_status=ExecutionLifecycleStatus.APPROVED,
        ))


# =============================================================================
# 7. Concurrency Safety Tests (Fix 5)
# =============================================================================

def test_concurrent_execution_attempt_status_updates(temp_store: WebsiteKnowledgeStore):
    """Concurrent updates to execution attempt status use atomic CAS and serialize safely."""
    import threading

    site = temp_store.get_or_create_website("https://example.com")
    comp = temp_store.record_test_compilation(TestCompilationRecord(
        compilation_id="comp_concur_test",
        specification_id="spec_concur",
        website_id=site.id,
        content_hash="h_concur",
    ))
    att = temp_store.record_execution_attempt(ExecutionAttemptRecord(
        attempt_id="att_concur",
        compilation_id=comp.compilation_id,
        specification_id=comp.specification_id,
        website_id=site.id,
        attempt_number=1,
        lifecycle_status=ExecutionLifecycleStatus.PENDING,
    ))

    errors = []
    successes = []

    def worker_action(target_status):
        try:
            temp_store.update_execution_attempt_status(att.attempt_id, target_status)
            successes.append(target_status)
        except Exception as e:
            errors.append((target_status, type(e), str(e)))

    t1 = threading.Thread(target=worker_action, args=(ExecutionLifecycleStatus.CANCELLED,))
    t2 = threading.Thread(target=worker_action, args=(ExecutionLifecycleStatus.IN_PROGRESS,))

    t1.start()
    t2.start()
    t1.join()
    t2.join()

    # Exactly one transition wins; the other is rejected
    assert len(successes) == 1
    assert len(errors) == 1
    final_att = temp_store.get_execution_attempt(att.attempt_id)
    assert final_att.lifecycle_status == successes[0]


# =============================================================================
# 8. Raw Connection and Default Store Tests (Fix 2 & Fix 6)
# =============================================================================

def test_apply_migration_v2_raw_connection_tuple_rows(tmp_path: Path):
    """apply_migration_v2 works with default sqlite3 connection where row_factory is None."""
    db_file = tmp_path / "raw_conn.db"
    conn = sqlite3.connect(str(db_file))
    assert conn.row_factory is None  # Raw tuple rows

    conn.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);")
    conn.execute("INSERT INTO schema_version (version) VALUES (1);")
    conn.execute("CREATE TABLE page_states (id TEXT PRIMARY KEY);")
    conn.execute("CREATE TABLE elements (id TEXT PRIMARY KEY, state_id TEXT);")
    conn.execute("CREATE TABLE action_transitions (id TEXT PRIMARY KEY, source_state_id TEXT);")
    conn.commit()

    # Must succeed without TypeError: tuple indices must be integers or slices, not str
    apply_migration_v2(conn)
    cur = conn.execute("SELECT MAX(version) FROM schema_version;")
    assert cur.fetchone()[0] == 2
    conn.close()


def test_default_website_knowledge_store_initializes_v3_tables(tmp_path: Path):
    """Default WebsiteKnowledgeStore() reaches CURRENT_SCHEMA_VERSION (3) and supports all v3 methods."""
    store = WebsiteKnowledgeStore(storage_dir=tmp_path, enable_vector=False)
    with store.db.connection() as conn:
        cur = conn.execute("SELECT MAX(version) FROM schema_version;")
        assert cur.fetchone()[0] == 3
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "test_compilations" in tables
        assert "execution_attempts" in tables
        assert "replay_precondition_evaluations" in tables
        assert "outcome_verification_records" in tables

    # Recording a compilation succeeds immediately on default store
    site = store.get_or_create_website("https://example.com")
    comp = store.record_test_compilation(TestCompilationRecord(
        compilation_id="comp_default_store",
        specification_id="spec_default",
        website_id=site.id,
        content_hash="hash_def",
    ))
    assert comp.compilation_id == "comp_default_store"


# =============================================================================
# 9. Production Database Integrity Test
# =============================================================================

def test_production_database_remains_v1_and_unmutated():
    """Confirms production knowledge.db is permanently isolated at Schema Version 1 with exact row counts."""
    prod_db = Path("../browser_use_data/knowledge/knowledge.db").resolve()
    assert prod_db.exists(), "Production database must exist"

    conn = sqlite3.connect(str(prod_db))
    try:
        cur = conn.cursor()
        # Verify schema version
        ver = cur.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
        assert ver == 1, f"Production database must remain at version 1, found {ver}"

        # Verify exact baseline row counts
        expected_counts = {
            "schema_version": 1,
            "websites": 6,
            "page_states": 74,
            "elements": 3884,
            "action_transitions": 119,
            "exploration_runs": 27,
            "validation_attempts": 115,
            "state_embeddings": 0,
        }

        tables = [
            r[0] for r in cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]

        actual_counts = {
            t: cur.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in tables
        }

        assert actual_counts == expected_counts, f"Production counts diverged: {actual_counts}"
    finally:
        conn.close()
