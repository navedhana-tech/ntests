from __future__ import annotations

import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from browser_use.browser.views import BrowserStateSummary
from browser_use.exploration.adapter import PersistentExplorationAgent
from browser_use.exploration.planner import ExplorationDecision
from browser_use.exploration.replay import WorkflowReplayResult, WorkflowReplayService
from browser_use.exploration.runner import ExplorationRunner
from browser_use.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate, SafetyDecisionStatus
from browser_use.exploration.state_engine import StateEngine
from browser_use.exploration.validator import OutcomeValidator, sanitize_evidence_data
from browser_use.exploration.views import (
    ActionAttempt,
    CandidateAction,
    ExplorationConfig,
    ExplorationReport,
    ExplorationSummary,
    ValidationOutcome,
    ValidationResult,
)
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import ActionTransition, ValidationStatus


@pytest.fixture
def temp_store():
    with tempfile.TemporaryDirectory() as tmp_dir:
        store = WebsiteKnowledgeStore(storage_dir=tmp_dir, enable_vector=False)
        yield store


@pytest.fixture
def validator():
    return OutcomeValidator()


# ---------------------------------------------------------------------------
# Test 1: Browser action fails with an exception -> EXECUTION_FAILED
# ---------------------------------------------------------------------------
def test_1_browser_action_fails_with_exception(validator):
    attempt = ActionAttempt(
        action_type="click",
        action_params={"selector": "button#submit"},
        executed=False,
        execution_error="TimeoutError: element not found within 5000ms",
    )
    result = validator.validate_action(
        attempt=attempt,
        before_state={"url": "https://example.com/form", "title": "Form"},
        after_state=None,
    )
    assert result.outcome == ValidationOutcome.EXECUTION_FAILED
    assert result.browser_execution_success is False
    assert "TimeoutError" in (result.browser_error or "")
    assert "execution failed" in result.validation_rationale.lower()


# ---------------------------------------------------------------------------
# Test 2: Action executes without error but no meaningful state change -> EXECUTED_UNVERIFIED
# (Acceptance Criterion 1)
# ---------------------------------------------------------------------------
def test_2_action_executes_without_error_no_meaningful_change(validator):
    attempt = ActionAttempt(
        action_type="click",
        action_params={"index": 1},
        executed=True,
    )
    state = {
        "url": "https://example.com/dashboard",
        "title": "Dashboard",
        "structural_hash": "hash_identical_123",
        "interactive_elements": [{"index": 1, "role": "button", "ax_name": "Noop"}],
        "text_corpus": ["Dashboard Welcome"],
    }
    result = validator.validate_action(
        attempt=attempt,
        before_state=state,
        after_state=state,  # Exactly identical state
    )
    # MUST remain unverified, NOT marked successful!
    assert result.outcome == ValidationOutcome.EXECUTED_UNVERIFIED
    assert result.browser_execution_success is True
    assert result.outcome != ValidationOutcome.OUTCOME_SUPPORTED
    assert "no meaningful" in result.validation_rationale.lower()


# ---------------------------------------------------------------------------
# Test 3: Meaningful state change occurs without known expected outcome -> STATE_CHANGED
# ---------------------------------------------------------------------------
def test_3_meaningful_state_change_without_expected_outcome(validator):
    attempt = ActionAttempt(
        action_type="click",
        action_params={"index": 2},
        executed=True,
    )
    before_state = {
        "url": "https://example.com/page1",
        "title": "Page 1",
        "structural_hash": "hash_page1",
        "interactive_elements": [{"index": 1, "role": "button"}],
        "text_corpus": ["Hello"],
    }
    after_state = {
        "url": "https://example.com/page2",
        "title": "Page 2",
        "structural_hash": "hash_page2",
        "interactive_elements": [{"index": 1, "role": "button"}, {"index": 2, "role": "link"}],
        "text_corpus": ["Hello", "World"],
    }
    result = validator.validate_action(
        attempt=attempt,
        before_state=before_state,
        after_state=after_state,
        expected_outcome=None,  # No expected outcome rule defined
    )
    assert result.outcome == ValidationOutcome.STATE_CHANGED
    assert result.browser_execution_success is True
    assert "observable state changed" in result.validation_rationale.lower()


# ---------------------------------------------------------------------------
# Test 4: Expected navigation outcome is supported by observed URL -> OUTCOME_SUPPORTED
# (Acceptance Criterion 2)
# ---------------------------------------------------------------------------
def test_4_expected_navigation_supported_by_observed_url(validator):
    attempt = ActionAttempt(
        action_type="navigate",
        action_params={"url": "https://example.com/settings"},
        executed=True,
    )
    before_state = {"url": "https://example.com/home", "title": "Home"}
    after_state = {"url": "https://example.com/settings", "title": "Settings"}

    result = validator.validate_action(
        attempt=attempt,
        before_state=before_state,
        after_state=after_state,
        expected_outcome="Navigate to https://example.com/settings",
    )
    assert result.outcome == ValidationOutcome.OUTCOME_SUPPORTED
    assert result.browser_execution_success is True
    assert result.evidence_references["target_url"] == "https://example.com/settings"
    assert "confirms expected navigation" in result.validation_rationale.lower()


# ---------------------------------------------------------------------------
# Test 5: Expected outcome is contradicted by observed evidence -> OUTCOME_CONTRADICTED
# ---------------------------------------------------------------------------
def test_5_expected_outcome_contradicted_by_observed_evidence(validator):
    attempt = ActionAttempt(
        action_type="navigate",
        action_params={"url": "https://example.com/profile"},
        executed=True,
    )
    before_state = {"url": "https://example.com/home", "title": "Home"}
    # Landed on 404 error page instead of expected profile
    after_state = {"url": "https://example.com/error-404", "title": "Not Found"}

    result = validator.validate_action(
        attempt=attempt,
        before_state=before_state,
        after_state=after_state,
        expected_outcome="https://example.com/profile",
    )
    assert result.outcome == ValidationOutcome.OUTCOME_CONTRADICTED
    assert "instead of expected" in result.observed_effect.lower()
    assert "landed on" in result.validation_rationale.lower()


# ---------------------------------------------------------------------------
# Test 6: Dialog appears after click -> OUTCOME_SUPPORTED
# ---------------------------------------------------------------------------
def test_6_dialog_appears_after_click(validator):
    attempt = ActionAttempt(
        action_type="click",
        action_params={"index": 5},
        executed=True,
    )
    before_state = {
        "url": "https://example.com/app",
        "title": "App",
        "interactive_elements": [{"index": 5, "role": "button", "attributes": {"aria-haspopup": "dialog"}}],
        "text_corpus": ["Open Dialog"],
    }
    after_state = {
        "url": "https://example.com/app",
        "title": "App",
        "interactive_elements": [
            {"index": 5, "role": "button"},
            {"index": 10, "role": "dialog", "ax_name": "Confirm Delete", "attributes": {"aria-modal": "true"}},
            {"index": 11, "role": "button", "ax_name": "Yes, Delete"},
        ],
        "text_corpus": ["Open Dialog", "Confirm Delete", "Are you sure?"],
    }
    result = validator.validate_action(
        attempt=attempt,
        before_state=before_state,
        after_state=after_state,
        expected_outcome="dialog",
    )
    assert result.outcome == ValidationOutcome.OUTCOME_SUPPORTED
    assert result.evidence_references["dialogs_after"] >= 1
    assert "dialog element appeared" in result.observed_effect.lower()


# ---------------------------------------------------------------------------
# Test 7: Menu opens after interaction -> OUTCOME_SUPPORTED
# ---------------------------------------------------------------------------
def test_7_menu_opens_after_interaction(validator):
    attempt = ActionAttempt(
        action_type="click",
        action_params={"index": 3},
        executed=True,
    )
    before_state = {
        "url": "https://example.com/nav",
        "title": "Nav",
        "interactive_elements": [
            {"index": 3, "role": "button", "attributes": {"aria-haspopup": "true", "aria-expanded": "false"}}
        ],
        "text_corpus": ["Options"],
    }
    after_state = {
        "url": "https://example.com/nav",
        "title": "Nav",
        "interactive_elements": [
            {"index": 3, "role": "button", "attributes": {"aria-haspopup": "true", "aria-expanded": "true"}},
            {"index": 4, "role": "menuitem", "ax_name": "Profile"},
            {"index": 5, "role": "menuitem", "ax_name": "Logout"},
        ],
        "text_corpus": ["Options", "Profile", "Logout"],
    }
    result = validator.validate_action(
        attempt=attempt,
        before_state=before_state,
        after_state=after_state,
        expected_outcome="menu",
    )
    assert result.outcome == ValidationOutcome.OUTCOME_SUPPORTED
    assert "menu items increased" in result.observed_effect.lower()


# ---------------------------------------------------------------------------
# Test 8: Search results or empty-results state appears -> OUTCOME_SUPPORTED
# ---------------------------------------------------------------------------
def test_8_search_results_or_empty_state_appears(validator):
    attempt = ActionAttempt(
        action_type="input",
        action_params={"index": 1, "text": "laptop"},
        executed=True,
    )
    before_state = {
        "url": "https://example.com/shop",
        "title": "Shop",
        "interactive_elements": [{"index": 1, "role": "searchbox", "ax_name": "Search"}],
        "text_corpus": ["Welcome to shop"],
    }
    after_state = {
        "url": "https://example.com/shop?q=laptop",
        "title": "Search for laptop",
        "interactive_elements": [
            {"index": 1, "role": "searchbox"},
            {"index": 2, "role": "article", "ax_name": "Gaming Laptop 16GB"},
        ],
        "text_corpus": ["Showing results for laptop", "Found 12 results", "Gaming Laptop 16GB"],
    }
    result = validator.validate_action(
        attempt=attempt,
        before_state=before_state,
        after_state=after_state,
        expected_outcome="search",
    )
    assert result.outcome == ValidationOutcome.OUTCOME_SUPPORTED
    assert "search results container or result count" in result.observed_effect.lower()


# ---------------------------------------------------------------------------
# Test 9: Evidence missing or insufficient -> VALIDATION_INCONCLUSIVE
# ---------------------------------------------------------------------------
def test_9_evidence_missing_or_insufficient(validator):
    attempt = ActionAttempt(
        action_type="click",
        action_params={"index": 1},
        executed=True,
    )
    before_state = {"url": "https://example.com/test", "title": "Test"}
    result = validator.validate_action(
        attempt=attempt,
        before_state=before_state,
        after_state=None,  # Missing post observation
    )
    assert result.outcome == ValidationOutcome.VALIDATION_INCONCLUSIVE
    assert "missing post-action observation" in result.observed_effect.lower()


# ---------------------------------------------------------------------------
# Test 10: Incidental dynamic content changes without meaningful outcome
# ---------------------------------------------------------------------------
def test_10_incidental_dynamic_content_changes_without_meaningful_outcome(validator):
    attempt = ActionAttempt(
        action_type="click",
        action_params={"index": 1},
        executed=True,
    )
    # Only a clock timestamp changed (11:59 AM -> 12:00 PM), but DOM and elements identical
    before_state = {
        "url": "https://example.com/status",
        "title": "Status Page",
        "structural_hash": "hash_123",
        "interactive_elements": [{"index": 1, "role": "button", "ax_name": "Ping"}],
        "text_corpus": ["Current Time: 11:59 AM", "System Operational"],
    }
    after_state = {
        "url": "https://example.com/status",
        "title": "Status Page",
        "structural_hash": "hash_123_dynamic",
        "interactive_elements": [{"index": 1, "role": "button", "ax_name": "Ping"}],
        "text_corpus": ["Current Time: 12:00 PM", "System Operational"],
    }
    result = validator.validate_action(
        attempt=attempt,
        before_state=before_state,
        after_state=after_state,
    )
    # Must NOT count as a meaningful state change!
    assert result.outcome == ValidationOutcome.EXECUTED_UNVERIFIED
    assert result.evidence_references["incidental_change_detected"] is True
    assert result.evidence_references["meaningful_change_detected"] is False


# ---------------------------------------------------------------------------
# Test 11: Blocked action is never reported as executed successfully -> NOT_ATTEMPTED
# ---------------------------------------------------------------------------
def test_11_blocked_action_is_never_reported_as_executed(validator):
    attempt = ActionAttempt(
        action_type="click",
        action_params={"selector": "button#purchase"},
        executed=False,
        blocked_by_safety=True,
    )
    result = validator.validate_action(
        attempt=attempt,
        before_state={"url": "https://example.com/checkout"},
        after_state=None,
        is_safety_blocked=True,
    )
    assert result.outcome == ValidationOutcome.NOT_ATTEMPTED
    assert result.browser_execution_success is False
    assert "blocked by safety" in result.validation_rationale.lower()


# ---------------------------------------------------------------------------
# Test 12: Unverified transition does not become a validated business outcome
# ---------------------------------------------------------------------------
def test_12_unverified_transition_does_not_become_validated(temp_store):
    runner = ExplorationRunner(knowledge_store=temp_store)
    runner.start_run("https://example.com", "Test Unverified Transition")

    before_state = {"url": "https://example.com/dashboard", "title": "Dashboard", "structural_hash": "h1"}
    after_state = {"url": "https://example.com/dashboard", "title": "Dashboard", "structural_hash": "h1"}

    attempt = ActionAttempt(action_type="click", action_params={"index": 1}, executed=True)
    val_res = ValidationResult(
        attempt_id=attempt.attempt_id,
        action_type="click",
        browser_execution_success=True,
        outcome=ValidationOutcome.EXECUTED_UNVERIFIED,
        validation_rationale="Action executed without meaningful evidence",
    )

    transition = runner.record_step_transition(
        before_state=before_state,
        action_type="click",
        action_params={"index": 1},
        after_state=after_state,
        is_success=True,
        validation_result=val_res,
    )

    # Acceptance Criterion: Transition validation_status must NOT be VALIDATED
    assert transition.validation_status == ValidationStatus.UNCERTAIN
    assert transition.is_success is False  # Only VALIDATED is considered is_success in business sense


# ---------------------------------------------------------------------------
# Test 13: Validation evidence is persisted and traceable to source state and action
# (Acceptance Criterion 2)
# ---------------------------------------------------------------------------
def test_13_validation_evidence_persisted_and_traceable(temp_store):
    site = temp_store.get_or_create_website("https://example.com")
    run = temp_store.start_exploration_run(site.id, "Provenance Traceability Test")

    s1 = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/home",
        title="Home",
        interactive_elements=[{"tag_name": "a", "selector_candidates": ["a#about"]}],
    )
    s2 = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/about",
        title="About",
        interactive_elements=[],
    )

    trans = temp_store.record_action_transition(
        source_state_id=s1.id,
        target_state_id=s2.id,
        action_type="click",
        action_params={"selector": "a#about"},
        is_success=True,
        validation_status=ValidationStatus.VALIDATED,
    )

    val_result = ValidationResult(
        run_id=run.id,
        action_type="click",
        source_state_id=s1.id,
        target_state_id=s2.id,
        browser_execution_success=True,
        outcome=ValidationOutcome.OUTCOME_SUPPORTED,
        rule_name="navigation_rule",
        validation_rationale="URL transitioned to /about as expected",
        evidence_references={
            "source_url": "https://example.com/home",
            "target_url": "https://example.com/about",
            "element_clicked": "a#about",
        },
    )

    val_id = temp_store.record_validation_attempt(val_result, transition_id=trans.id)

    # Trace back from database
    attempts = temp_store.get_validation_attempts(transition_id=trans.id)
    assert len(attempts) == 1
    att = attempts[0]
    assert att["id"] == val_id
    assert att["transition_id"] == trans.id
    assert att["run_id"] == run.id
    assert att["source_state_id"] == s1.id
    assert att["target_state_id"] == s2.id
    assert att["outcome"] == ValidationOutcome.OUTCOME_SUPPORTED.value
    assert att["evidence"]["target_url"] == "https://example.com/about"


# ---------------------------------------------------------------------------
# Test 14: Validation records are associated with the correct run and website
# ---------------------------------------------------------------------------
def test_14_validation_records_associated_with_run_and_website(temp_store):
    runner = ExplorationRunner(knowledge_store=temp_store)
    run_id = runner.start_run("https://mysite.org", "Run Attribution Check")

    before = {"url": "https://mysite.org/start", "structural_hash": "hs"}
    after = {"url": "https://mysite.org/end", "structural_hash": "he"}

    val_res = ValidationResult(
        action_type="navigate",
        browser_execution_success=True,
        outcome=ValidationOutcome.OUTCOME_SUPPORTED,
        evidence_references={"target_url": "https://mysite.org/end"},
    )

    runner.record_step_transition(
        before_state=before,
        action_type="navigate",
        action_params={"url": "https://mysite.org/end"},
        after_state=after,
        is_success=True,
        validation_result=val_res,
    )

    summary = runner.finish_run("Run Attribution Check")
    assert summary.run_id == run_id

    # Verify database run record has the validation attempt attached
    attempts = temp_store.get_validation_attempts(run_id=run_id)
    assert len(attempts) == 1
    assert attempts[0]["run_id"] == run_id
    assert attempts[0]["outcome"] == ValidationOutcome.OUTCOME_SUPPORTED.value


# ---------------------------------------------------------------------------
# Test 15: Replay validates current evidence instead of trusting historical success
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_15_replay_validates_current_evidence(temp_store):
    state_engine = StateEngine(temp_store)
    replay = WorkflowReplayService(knowledge_store=temp_store, state_engine=state_engine)

    site = temp_store.get_or_create_website("https://example.com")
    s1 = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/login",
        title="Login",
        interactive_elements=[{"tag_name": "button", "selector_candidates": ["button#login"]}],
    )
    s2 = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/dashboard",
        title="Dashboard",
        interactive_elements=[],
    )

    # Historical transition was marked VALIDATED in the past
    trans = temp_store.record_action_transition(
        source_state_id=s1.id,
        target_state_id=s2.id,
        action_type="click",
        action_params={"selector": "button#login"},
        expected_outcome="https://example.com/dashboard",
        validation_status=ValidationStatus.VALIDATED,
    )

    # During live replay: action executes, but destination is an error page!
    mock_session = MagicMock()
    mock_session.execute_action = AsyncMock(return_value=True)

    live_state_calls = [
        {"url": "https://example.com/login", "structural_hash": "hash_login"},    # before step
        {"url": "https://example.com/login_failed", "structural_hash": "hash_err"}, # after step (contradicted)
    ]
    call_idx = 0
    async def mock_get_state():
        nonlocal call_idx
        state = live_state_calls[min(call_idx, len(live_state_calls) - 1)]
        call_idx += 1
        return state

    res = await replay.replay_workflow(
        browser_session=mock_session,
        workflow_path=[trans],
        get_current_browser_state_fn=mock_get_state,
    )

    # Replay MUST NOT blindly trust historical VALIDATED status!
    assert res.success is False
    assert "contradicted" in (res.failure_reason or "").lower()
    assert trans.id in res.stale_transition_ids


# ---------------------------------------------------------------------------
# Test 16: Sensitive data is excluded from evidence summaries
# ---------------------------------------------------------------------------
def test_16_sensitive_data_excluded_from_evidence(validator):
    raw_evidence = {
        "user_email": "test@example.com",
        "user_password": "superSecretPassword123!",
        "auth_token": "bearer eyJhbGciOi...",
        "credit_card": "4111222233334444",
        "nested": {
            "api_key": "sk-12345",
            "safe_counter": 42,
        },
    }
    sanitized = sanitize_evidence_data(raw_evidence)
    assert sanitized["user_email"] == "test@example.com"
    assert sanitized["user_password"] == "[REDACTED]"
    assert sanitized["auth_token"] == "[REDACTED]"
    assert sanitized["credit_card"] == "[REDACTED]"
    assert sanitized["nested"]["api_key"] == "[REDACTED]"
    assert sanitized["nested"]["safe_counter"] == 42


# ---------------------------------------------------------------------------
# Test 17: Run-level counters correctly distinguish execution and validation outcomes
# (Acceptance Criterion 3)
# ---------------------------------------------------------------------------
def test_17_run_level_counters_distinguish_execution_and_validation(temp_store):
    runner = ExplorationRunner(knowledge_store=temp_store)
    run_id = runner.start_run("https://example.com", "Metrics Separation Test")

    # Action 1: Executed without error, but unverified (e.g. no state change)
    runner.record_step_transition(
        before_state={"url": "https://example.com/p1", "structural_hash": "h1"},
        action_type="click",
        action_params={"index": 1},
        after_state={"url": "https://example.com/p1", "structural_hash": "h1"},
        is_success=True,
        validation_result=ValidationResult(
            action_type="click",
            browser_execution_success=True,
            outcome=ValidationOutcome.EXECUTED_UNVERIFIED,
        ),
    )

    # Action 2: Executed without error, and supported by evidence
    runner.record_step_transition(
        before_state={"url": "https://example.com/p1", "structural_hash": "h1"},
        action_type="click",
        action_params={"index": 2},
        after_state={"url": "https://example.com/p2", "structural_hash": "h2"},
        is_success=True,
        validation_result=ValidationResult(
            action_type="click",
            browser_execution_success=True,
            outcome=ValidationOutcome.OUTCOME_SUPPORTED,
        ),
    )

    # Action 3: Browser execution failure (exception)
    runner.record_step_transition(
        before_state={"url": "https://example.com/p2", "structural_hash": "h2"},
        action_type="click",
        action_params={"index": 3},
        after_state=None,
        is_success=False,
        error_message="Element click intercepted",
        validation_result=ValidationResult(
            action_type="click",
            browser_execution_success=False,
            outcome=ValidationOutcome.EXECUTION_FAILED,
        ),
    )

    summary = runner.finish_run("Metrics Separation Test")

    # Total action attempts = 3
    assert summary.total_action_attempts == 3
    # Browser execution failures = 1
    assert summary.browser_execution_failures_count == 1
    # Executed but unverified = 1
    assert summary.unverified_actions_count == 1
    # Verified outcomes supported by evidence = 1
    assert summary.verified_outcomes_count == 1

    # Separation test: Browser succeeded 2 times, but only 1 business outcome was validated!
    browser_successes = summary.total_action_attempts - summary.browser_execution_failures_count
    assert browser_successes == 2
    assert summary.verified_outcomes_count == 1
    assert summary.unverified_actions_count == 1


# ---------------------------------------------------------------------------
# Test 18: One-action-per-observation-cycle invariant remains intact
# ---------------------------------------------------------------------------
def test_18_one_action_invariant_remains_intact():
    agent = PersistentExplorationAgent(
        task="Test Invariant",
        agent_kwargs={"max_actions_per_step": 5},
    )
    underlying = agent._build_agent()
    assert underlying.settings.max_actions_per_step == 1


# ---------------------------------------------------------------------------
# Test 19: Full Phase 1–4.1 backwards compatibility
# ---------------------------------------------------------------------------
def test_19_full_phase_compatibility(temp_store):
    # Verify ValidationOutcome enum has legacy members
    assert ValidationOutcome.PASSED == 'passed'
    assert ValidationOutcome.FAILED == 'failed'
    assert ValidationOutcome.NOT_VERIFIED == 'not_verified'
    assert ValidationOutcome.BLOCKED == 'blocked'
    assert ValidationOutcome.SKIPPED == 'skipped'

    # Verify ExplorationReport has both legacy and Phase 5 fields
    report = ExplorationReport(
        run_id="run-1",
        website_id="site-1",
        task="Regression check",
        status="completed",
        total_steps=10,
        verified_transitions_count=5,
        total_action_attempts=12,
        verified_outcomes_count=5,
        unverified_actions_count=7,
    )
    assert report.total_steps == 10
    assert report.verified_transitions_count == 5
    assert report.verified_outcomes_count == 5
    assert report.unverified_actions_count == 7
