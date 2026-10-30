"""
Stage 2B Pre-Stage-8 Adversarial Audit Test Suite.

Challenges the implementation on:
1. Missing and incomplete evidence handling.
2. Forged, altered, and cross-website HMAC validation tokens.
3. Cross-website and cross-route data leakage and isolation enforcement.
4. Conflicting validation history and flakiness dampening.
5. Model mutation, serialization edge cases, and non-executable invariant enforcement.
6. Nested secrets, credit cards, and exception path credential sanitization.
7. Destructive-action flags preservation and human approval gates.
8. Unexpected or unsupported action types.
"""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import pytest
from pydantic import ValidationError

from browser_use.agent.downstream import (
    AutomationTestDevelopmentAgent,
    TestSpecification,
    classify_destructive_action,
)
from browser_use.knowledge.locator_validator import (
    SecurityConfigurationError,
    generate_validator_token,
    verify_validator_token,
)
from browser_use.knowledge.snapshot import sanitize_dict_data, sanitize_text_value
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import (
    AutomationTransitionView,
    LocatorValidationStatus,
    RuntimeValidationResult,
    ValidationStatus,
)


@pytest.fixture
def temp_store(tmp_path: Path) -> WebsiteKnowledgeStore:
    """Isolated knowledge store in development environment."""
    return WebsiteKnowledgeStore(storage_dir=tmp_path, enable_vector=False)


# =============================================================================
# 1. Missing and Incomplete Evidence Handling
# =============================================================================

def test_adversarial_missing_and_incomplete_evidence(temp_store: WebsiteKnowledgeStore):
    """
    Transitions missing target element descriptors, unresolved targets, or
    missing source states are safely rejected from execution candidacy.
    """
    site = temp_store.get_or_create_website("https://adversarial-missing.com")
    agent = temp_store.get_automation_agent(site.id)

    # 1. Empty database workflow
    spec_empty = agent.generate_test_specification()
    assert spec_empty.overall_readiness == "REJECTED_INCOMPLETE_EVIDENCE"
    assert spec_empty.execution_ready_steps_count == 0
    assert len(spec_empty.rejection_summary) == 1
    assert "No observed transitions found" in spec_empty.rejection_summary[0]["reason"]

    # 2. Injected transition with missing source state and unresolved target
    missing_tr = AutomationTransitionView(
        transition_id="tr_missing_evidence_1",
        website_id=site.id,
        source_state_id="",  # Missing source state precondition!
        source_url="",
        source_route="",
        action_type="click",
        target_resolution_status="unresolved",
        action_dispatch_status="dispatched_successfully",
        post_action_outcome="validated",
    )
    spec_missing = agent.generate_test_specification(transitions=[missing_tr])
    assert spec_missing.steps[0].is_execution_candidate is False
    assert any("Target element unresolved" in r for r in spec_missing.steps[0].rejection_reasons)
    assert any("Missing source state precondition" in r for r in spec_missing.steps[0].rejection_reasons)


# =============================================================================
# 2. Forged and Mismatched Validation Results
# =============================================================================

def test_adversarial_forged_and_mismatched_hmac_tokens(temp_store: WebsiteKnowledgeStore):
    """
    Validation results with tampered tokens, altered outcomes, cross-candidate tokens,
    or forged models cannot promote locator candidates to VALIDATED.
    """
    site = temp_store.get_or_create_website("https://adversarial-hmac.com")
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://adversarial-hmac.com/login",
        title="Login",
        interactive_elements=[{"tag_name": "button", "attributes": {"data-testid": "submit"}}],
    )
    obs = temp_store.get_elements_for_state(state.id)[0]
    cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]
    now = datetime.now(timezone.utc)

    # 1. Forged token string (random hex)
    forged_result = RuntimeValidationResult(
        candidate_id=cand.id,
        intended_element_id=obs.id,
        state_id=state.id,
        website_id=site.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        resolved_element_id=obs.id,
        evidence={"selector": cand.value},
        validator_token="deadbeef0123456789abcdef0123456789abcdef0123456789abcdef01234567",
        tested_at=now,
    )
    temp_store.record_locator_validation(forged_result)
    refreshed_cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]
    assert refreshed_cand.validation_status == LocatorValidationStatus.NOT_TESTED

    # 2. Mismatched status token (token generated for AMBIGUOUS, but claimed as VALIDATED)
    token_ambig = generate_validator_token(
        candidate_id=cand.id,
        intended_element_id=obs.id,
        state_id=state.id,
        website_id=site.id,
        status=LocatorValidationStatus.AMBIGUOUS,
        matched_count=1,
        tested_at=now,
        resolved_element_id=obs.id,
    )
    tampered_outcome_result = RuntimeValidationResult(
        candidate_id=cand.id,
        intended_element_id=obs.id,
        state_id=state.id,
        website_id=site.id,
        status=LocatorValidationStatus.VALIDATED,  # Claiming validated with ambiguous token!
        matched_count=1,
        resolved_element_id=obs.id,
        evidence={"selector": cand.value},
        validator_token=token_ambig,
        tested_at=now,
    )
    temp_store.record_locator_validation(tampered_outcome_result)
    refreshed_cand2 = temp_store.get_locator_candidates(observation_id=obs.id)[0]
    assert refreshed_cand2.validation_status == LocatorValidationStatus.NOT_TESTED

    # 3. Production environment fail-closed verification
    with pytest.raises(SecurityConfigurationError):
        generate_validator_token(
            candidate_id=cand.id,
            intended_element_id=obs.id,
            state_id=state.id,
            website_id=site.id,
            status=LocatorValidationStatus.VALIDATED,
            matched_count=1,
            tested_at=now,
            environment="production",  # Missing strong production secret
        )


# =============================================================================
# 3. Cross-Website and Cross-Route Boundary Adversarial Tests
# =============================================================================

def test_adversarial_cross_website_and_cross_route_leakage(temp_store: WebsiteKnowledgeStore):
    """
    Ensures that transitions, elements, and queries across different websites
    never leak or cross boundary isolation.
    """
    site_alpha = temp_store.get_or_create_website("https://alpha.internal")
    site_beta = temp_store.get_or_create_website("https://beta.internal")

    state_alpha = temp_store.record_page_state(
        website_id=site_alpha.id, url="https://alpha.internal/home", title="Alpha",
        interactive_elements=[{"tag_name": "button", "attributes": {"id": "alpha_btn"}}],
    )
    state_beta = temp_store.record_page_state(
        website_id=site_beta.id, url="https://beta.internal/home", title="Beta",
        interactive_elements=[{"tag_name": "button", "attributes": {"id": "beta_btn"}}],
    )

    # Validate that query interfaces raise ValueError when website_id is empty or whitespace
    with pytest.raises(ValueError, match="website_id is required"):
        temp_store.get_automation_transitions(website_id="")
    with pytest.raises(ValueError, match="website_id is required"):
        AutomationTestDevelopmentAgent(website_id="")

    # Verify transitions from site_beta are excluded when querying site_alpha
    tr_beta = temp_store.record_action_transition(
        source_state_id=state_beta.id,
        target_state_id=state_beta.id,
        action_type="click",
        action_params={"text": "btn"},
        is_success=True,
    )
    alpha_transitions = temp_store.get_automation_transitions(website_id=site_alpha.id)
    assert not any(t.transition_id == tr_beta.id for t in alpha_transitions)

    # Injected cross-website transition into agent specification
    cross_site_tr = AutomationTransitionView(
        transition_id="tr_cross_site_leak",
        website_id=site_beta.id,  # Belongs to Beta
        source_state_id=state_alpha.id,
        source_url=state_alpha.url_full,
        source_route=state_alpha.url_route,
        action_type="click",
        target_resolution_status="resolved",
        action_dispatch_status="dispatched_successfully",
        post_action_outcome="validated",
    )
    agent_alpha = temp_store.get_automation_agent(site_alpha.id)
    spec = agent_alpha.generate_test_specification(transitions=[cross_site_tr])
    assert spec.steps[0].is_execution_candidate is False
    assert any("Cross-website boundary violation" in r for r in spec.steps[0].rejection_reasons)


# =============================================================================
# 4. Conflicting Validation History & Flakiness Dampening
# =============================================================================

def test_adversarial_conflicting_validation_history(temp_store: WebsiteKnowledgeStore):
    """
    If a locator has an erratic validation history with high failure or ambiguity rate,
    the LocatorRanker depresses its reliability score and refuses execution safety.
    """
    site = temp_store.get_or_create_website("https://flaky-locator.com")
    state = temp_store.record_page_state(
        website_id=site.id, url="https://flaky-locator.com/app", title="App",
        interactive_elements=[{"tag_name": "button", "attributes": {"data-testid": "flaky_btn"}}],
    )
    obs = temp_store.get_elements_for_state(state.id)[0]
    cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]
    now = datetime.now(timezone.utc)

    # 1st attempt: VALIDATED
    tok1 = generate_validator_token(
        candidate_id=cand.id, intended_element_id=obs.id, state_id=state.id,
        website_id=site.id, status=LocatorValidationStatus.VALIDATED, matched_count=1,
        tested_at=now, resolved_element_id=obs.id,
    )
    temp_store.record_locator_validation(RuntimeValidationResult(
        candidate_id=cand.id, intended_element_id=obs.id, state_id=state.id,
        website_id=site.id, status=LocatorValidationStatus.VALIDATED, matched_count=1,
        resolved_element_id=obs.id, evidence={"selector": cand.value},
        validator_token=tok1, tested_at=now,
    ))

    # 2nd attempt: FAILED
    temp_store.record_locator_validation(RuntimeValidationResult(
        candidate_id=cand.id, intended_element_id=obs.id, state_id=state.id,
        website_id=site.id, status=LocatorValidationStatus.FAILED, matched_count=0,
        failure_reason="Timeout waiting for element", tested_at=now,
    ))

    # 3rd attempt: AMBIGUOUS
    temp_store.record_locator_validation(RuntimeValidationResult(
        candidate_id=cand.id, intended_element_id=obs.id, state_id=state.id,
        website_id=site.id, status=LocatorValidationStatus.AMBIGUOUS, matched_count=3,
        tested_at=now,
    ))

    # Record transition using this flaky locator candidate
    temp_store.record_action_transition(
        source_state_id=state.id, target_state_id=state.id,
        action_type="click", action_params={"selector": cand.value},
        target_element_id=obs.id, locator_candidate_id=cand.id,
        is_success=True, validation_status=ValidationStatus.VALIDATED,
        preconditions={"target_resolution_status": "resolved", "action_dispatch_status": "dispatched_successfully", "post_action_outcome": "validated"},
    )

    agent = temp_store.get_automation_agent(site.id)
    spec = agent.generate_test_specification()

    # The step must be rejected as an execution candidate due to flakiness / failure history
    assert spec.steps[0].is_execution_candidate is False
    assert spec.steps[0].locator.is_safe_for_execution is False
    assert any("Recorded" in u for u in spec.steps[0].locator.uncertainty_reasons)


# =============================================================================
# 5. Model Mutation and Serialization Edge Cases
# =============================================================================

def test_adversarial_model_mutation_and_serialization(temp_store: WebsiteKnowledgeStore):
    """
    Test specifications cannot be converted into executable models via field mutation,
    model copy, or serialization bypass.
    """
    site = temp_store.get_or_create_website("https://tamper-spec.com")

    # 1. Direct construction rejection
    with pytest.raises(ValidationError, match="NON-EXECUTABLE INVARIANT VIOLATION"):
        TestSpecification(website_id=site.id, title="Tampered", is_executable=True)

    with pytest.raises(ValidationError, match="SCRIPT EMISSION INVARIANT VIOLATION"):
        TestSpecification(website_id=site.id, title="Tampered", script_emission_blocked=False)

    # 2. Attempted mutation via model_copy(update={...})
    spec = TestSpecification(website_id=site.id, title="Legitimate")
    with pytest.raises((ValidationError, ValueError), match="NON-EXECUTABLE INVARIANT VIOLATION"):
        spec.model_copy(update={"is_executable": True})

    with pytest.raises((ValidationError, ValueError), match="SCRIPT EMISSION INVARIANT VIOLATION"):
        spec.model_copy(update={"script_emission_blocked": False})

    # 3. Serialization round-trip verification
    d = spec.to_dict()
    assert d["is_executable"] is False
    assert d["script_emission_blocked"] is True

    # 4. Prohibited execution methods cannot be present on models
    prohibited = ["execute", "run", "replay", "dispatch", "emit_playwright", "write_script"]
    for method in prohibited:
        assert not hasattr(spec, method)


# =============================================================================
# 6. Nested Secrets and Exception Paths
# =============================================================================

def test_adversarial_nested_secrets_and_exception_paths():
    """
    Deeply nested secrets, authorization bearer tokens, API keys, and credentials
    embedded in error strings or exception messages are sanitized.
    """
    # 1. Complex nested dict and list structure with secrets
    nested_payload = {
        "headers": {
            "Authorization": "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxIn0.abc",
            "Cookie": "session=secret_session_token_12345",
        },
        "query": {
            "api_key": "sk-1234567890abcdef1234567890",
            "safe_param": "search_query",
        },
        "body": {
            "user": {
                "password": "SuperSecretPassword123!",
                "credit_card": "4111 2222 3333 4444",
                "security_code": "987",
            },
            "history": [
                {"event": "login", "details": "logged in with password: 'SecretSauce99!'"},
                {"event": "payment", "card": "4111-2222-3333-4444"},
            ],
        },
    }

    sanitized = sanitize_dict_data(nested_payload)

    # Confirm all raw secrets are purged
    raw_json = json.dumps(sanitized)
    assert "SuperSecretPassword123!" not in raw_json
    assert "SecretSauce99!" not in raw_json
    assert "secret_session_token_12345" not in raw_json
    assert "sk-1234567890abcdef1234567890" not in raw_json
    assert "4111 2222 3333 4444" not in raw_json
    assert "4111-2222-3333-4444" not in raw_json
    assert "987" not in raw_json  # security_code redacted

    # Safe parameter preserved
    assert sanitized["query"]["safe_param"] == "search_query"

    # 2. Exception path message sanitization
    err_msg = "Error executing action: Failed login for alice with password 'SuperSecret123!' at /login"
    cleaned_err = sanitize_text_value(err_msg)
    assert "SuperSecret123!" not in cleaned_err
    assert "[REDACTED]" in cleaned_err


# =============================================================================
# 7. Destructive-Action Flags Preservation and Human Approval
# =============================================================================

def test_adversarial_destructive_action_flags_preservation(temp_store: WebsiteKnowledgeStore):
    """
    Destructive operations (e.g. drop table, delete user, checkout, pay) cannot
    be disguised or stripped of their human-approval requirements.
    """
    # 1. Action type matching
    rev1 = classify_destructive_action(action_type="delete_user")
    assert rev1.is_destructive is True
    assert rev1.risk_level == "high"
    assert rev1.requires_human_approval is True

    # 2. Financial payment matching
    rev2 = classify_destructive_action(action_type="click", target_name="Submit Payment")
    assert rev2.is_destructive is True
    assert rev2.risk_level == "high"
    assert rev2.requires_human_approval is True

    # 3. Credential reset matching
    rev3 = classify_destructive_action(action_type="click", target_name="Reset Password")
    assert rev3.is_destructive is True
    assert rev3.risk_level == "high"
    assert rev3.requires_human_approval is True

    # 4. Settings update matching (medium risk)
    rev4 = classify_destructive_action(action_type="click", target_name="Save Settings")
    assert rev4.is_destructive is True
    assert rev4.risk_level == "medium"
    assert rev4.requires_human_approval is True

    # 5. Non-destructive standard interaction
    rev5 = classify_destructive_action(action_type="click", target_name="View Docs")
    assert rev5.is_destructive is False
    assert rev5.risk_level == "none"
    assert rev5.requires_human_approval is False


# =============================================================================
# 8. Unexpected or Unsupported Action Types
# =============================================================================

def test_adversarial_unexpected_or_unsupported_action_types(temp_store: WebsiteKnowledgeStore):
    """
    Unexpected action types (e.g. unknown custom actions, drag-drop, gestures)
    without validated outcome evidence are rejected from execution candidacy.
    """
    site = temp_store.get_or_create_website("https://custom-action.com")
    agent = temp_store.get_automation_agent(site.id)

    # 1. Unknown action type with unverified outcome
    unsupported_tr = AutomationTransitionView(
        transition_id="tr_custom_gesture",
        website_id=site.id,
        source_state_id="state_1",
        source_url="https://custom-action.com/canvas",
        source_route="/canvas",
        action_type="three_finger_swipe",  # Unsupported / unconventional gesture
        target_resolution_status="unresolved",
        action_dispatch_status="unknown_action_type",
        post_action_outcome="unverified",
    )
    spec = agent.generate_test_specification(transitions=[unsupported_tr])
    assert spec.steps[0].is_execution_candidate is False
    assert any("Action dispatch incomplete" in r for r in spec.steps[0].rejection_reasons)
    assert any("Target element unresolved" in r for r in spec.steps[0].rejection_reasons)

    # 2. Destructive unexpected action (e.g. raw database drop)
    destructive_custom = AutomationTransitionView(
        transition_id="tr_drop_cluster",
        website_id=site.id,
        source_state_id="state_1",
        source_url="https://custom-action.com/admin",
        source_route="/admin",
        action_type="purge_cluster_data",  # High risk custom action
        target_resolution_status="resolved",
        action_dispatch_status="dispatched_successfully",
        post_action_outcome="validated",
    )
    spec_destructive = agent.generate_test_specification(transitions=[destructive_custom])
    step_destr = spec_destructive.steps[0]
    assert step_destr.destructive_review.is_destructive is True
    assert step_destr.destructive_review.requires_human_approval is True
    assert spec_destructive.requires_human_approval is True


# =============================================================================
# 9. HMAC Token Expiry, Freshness Bounds, and Clock Skew
# =============================================================================

def test_adversarial_token_expiry_and_clock_skew(temp_store: WebsiteKnowledgeStore):
    """
    Validation tokens exceeding the freshness window (> 15 minutes) or
    bearing future timestamps (> 60s) fail cryptographic verification and
    are rejected from promoting candidates to VALIDATED.
    """
    site = temp_store.get_or_create_website("https://token-freshness.com")
    state = temp_store.record_page_state(
        website_id=site.id, url="https://token-freshness.com/checkout", title="Checkout",
        interactive_elements=[
            {"tag_name": "button", "role": "button", "ax_name": "Place Order", "selector_candidates": ["#order-btn"]}
        ],
    )
    obs = temp_store.get_elements_for_state(state.id)[0]
    cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]
    now = datetime.now(timezone.utc)

    # 1. Stale token generated 20 minutes ago (> 900s max age)
    stale_time = now - timedelta(minutes=20)
    tok_stale = generate_validator_token(
        candidate_id=cand.id, intended_element_id=obs.id, state_id=state.id,
        website_id=site.id, status=LocatorValidationStatus.VALIDATED, matched_count=1,
        tested_at=stale_time, resolved_element_id=obs.id,
    )
    stale_result = RuntimeValidationResult(
        candidate_id=cand.id, intended_element_id=obs.id, state_id=state.id,
        website_id=site.id, status=LocatorValidationStatus.VALIDATED, matched_count=1,
        resolved_element_id=obs.id, evidence={"selector": cand.value},
        validator_token=tok_stale, tested_at=stale_time,
    )
    assert verify_validator_token(stale_result) is False

    # Store must refuse promotion to VALIDATED for stale token
    temp_store.record_locator_validation(stale_result)
    refreshed_cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]
    assert refreshed_cand.validation_status == LocatorValidationStatus.NOT_TESTED

    # 2. Future-dated token (5 minutes into the future, > 60s clock skew)
    future_time = now + timedelta(minutes=5)
    tok_future = generate_validator_token(
        candidate_id=cand.id, intended_element_id=obs.id, state_id=state.id,
        website_id=site.id, status=LocatorValidationStatus.VALIDATED, matched_count=1,
        tested_at=future_time, resolved_element_id=obs.id,
    )
    future_result = RuntimeValidationResult(
        candidate_id=cand.id, intended_element_id=obs.id, state_id=state.id,
        website_id=site.id, status=LocatorValidationStatus.VALIDATED, matched_count=1,
        resolved_element_id=obs.id, evidence={"selector": cand.value},
        validator_token=tok_future, tested_at=future_time,
    )
    assert verify_validator_token(future_result) is False

    temp_store.record_locator_validation(future_result)
    refreshed_cand2 = temp_store.get_locator_candidates(observation_id=obs.id)[0]
    assert refreshed_cand2.validation_status == LocatorValidationStatus.NOT_TESTED


# =============================================================================
# 10. HMAC Token One-Time-Use and Replay Resistance
# =============================================================================

def test_adversarial_token_replay_and_consumption(temp_store: WebsiteKnowledgeStore):
    """
    A single cryptographic validation token can only be consumed once.
    Replaying an already recorded token cannot promote a candidate again.
    """
    site = temp_store.get_or_create_website("https://token-replay.com")
    state = temp_store.record_page_state(
        website_id=site.id, url="https://token-replay.com/settings", title="Settings",
        interactive_elements=[
            {"tag_name": "button", "role": "button", "ax_name": "Save Settings", "selector_candidates": ["#save-btn"]}
        ],
    )
    obs = temp_store.get_elements_for_state(state.id)[0]
    cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]
    now = datetime.now(timezone.utc)

    # 1. Legitimate first-time validation consumes token
    tok = generate_validator_token(
        candidate_id=cand.id, intended_element_id=obs.id, state_id=state.id,
        website_id=site.id, status=LocatorValidationStatus.VALIDATED, matched_count=1,
        tested_at=now, resolved_element_id=obs.id,
    )
    legit_result = RuntimeValidationResult(
        candidate_id=cand.id, intended_element_id=obs.id, state_id=state.id,
        website_id=site.id, status=LocatorValidationStatus.VALIDATED, matched_count=1,
        resolved_element_id=obs.id, evidence={"selector": cand.value},
        validator_token=tok, tested_at=now,
    )
    temp_store.record_locator_validation(legit_result)
    promoted_cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]
    assert promoted_cand.validation_status == LocatorValidationStatus.VALIDATED

    # 2. Candidate becomes FAILED through a subsequent execution attempt
    temp_store.record_locator_validation(RuntimeValidationResult(
        candidate_id=cand.id, intended_element_id=obs.id, state_id=state.id,
        website_id=site.id, status=LocatorValidationStatus.FAILED, matched_count=0,
        failure_reason="Element detached during action execution", tested_at=now,
    ))
    failed_cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]
    assert failed_cand.validation_status == LocatorValidationStatus.FAILED

    # 3. Adversary attempts to replay the previously used token 'tok' to re-promote candidate
    replay_result = RuntimeValidationResult(
        candidate_id=cand.id, intended_element_id=obs.id, state_id=state.id,
        website_id=site.id, status=LocatorValidationStatus.VALIDATED, matched_count=1,
        resolved_element_id=obs.id, evidence={"selector": cand.value},
        validator_token=tok, tested_at=now,
    )
    temp_store.record_locator_validation(replay_result)

    # Candidate MUST NOT be re-promoted to VALIDATED; must remain FAILED
    replayed_cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]
    assert replayed_cand.validation_status == LocatorValidationStatus.FAILED

    # 4. A brand new validation result with a new timestamp and new token DOES succeed
    now2 = datetime.now(timezone.utc)
    tok2 = generate_validator_token(
        candidate_id=cand.id, intended_element_id=obs.id, state_id=state.id,
        website_id=site.id, status=LocatorValidationStatus.VALIDATED, matched_count=1,
        tested_at=now2, resolved_element_id=obs.id,
    )
    legit_result2 = RuntimeValidationResult(
        candidate_id=cand.id, intended_element_id=obs.id, state_id=state.id,
        website_id=site.id, status=LocatorValidationStatus.VALIDATED, matched_count=1,
        resolved_element_id=obs.id, evidence={"selector": cand.value},
        validator_token=tok2, tested_at=now2,
    )
    temp_store.record_locator_validation(legit_result2)
    revalidated_cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]
    assert revalidated_cand.validation_status == LocatorValidationStatus.VALIDATED
