"""
Stage 2B Step 7 — Evidence-Grounded Test Specification Generation Test Suite.

Verifies:
1. Fully validated workflow generates execution-ready test specification.
2. Missing or unverified post-action outcomes prevent step promotion to execution candidate.
3. Untested, stale, ambiguous, and failed locators are rejected with provenance intact.
4. Cross-website and cross-route transitions are rejected from specification.
5. Incomplete preconditions and unsupported expected outcomes are flagged.
6. Credential redaction in action params and preconditions (no plaintext secrets).
7. Destructive actions (payment, delete, account edit) are flagged with requires_human_approval = True.
8. Deterministic provenance and stable specification output.
9. Zero executable files (.py, .js, .ts) emitted and zero database mutations.
10. Graceful fallback on Schema v1 database.
"""

from datetime import datetime, timezone
import json
from pathlib import Path
import pytest

from browser_use.agent.downstream import (
    AutomationTestDevelopmentAgent,
    TestSpecification,
    TestStepSpecification,
)
from browser_use.knowledge.locator_validator import generate_validator_token
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import (
    AutomationTransitionView,
    LocatorValidationStatus,
    RuntimeValidationResult,
    ValidationStatus,
)


@pytest.fixture
def temp_store(tmp_path: Path) -> WebsiteKnowledgeStore:
    """Creates a temporary isolated knowledge store with v2 schema in development mode."""
    return WebsiteKnowledgeStore(storage_dir=tmp_path, enable_vector=False)


# =============================================================================
# Helper Functions
# =============================================================================

def _setup_grounded_step(temp_store: WebsiteKnowledgeStore, domain: str = "https://app.example.com"):
    """Helper to set up a fully grounded step (page states, element, validated locator, transition)."""
    site = temp_store.get_or_create_website(domain)
    state1 = temp_store.record_page_state(
        website_id=site.id,
        url=f"{domain}/dashboard",
        title="Dashboard",
        interactive_elements=[{
            "tag_name": "button",
            "role": "button",
            "ax_name": "View Profile",
            "attributes": {"data-testid": "view-profile-btn"},
        }],
    )
    state2 = temp_store.record_page_state(
        website_id=site.id,
        url=f"{domain}/profile",
        title="Profile",
        interactive_elements=[],
    )
    obs = temp_store.get_elements_for_state(state1.id)[0]
    cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]

    now = datetime.now(timezone.utc)
    token = generate_validator_token(
        candidate_id=cand.id,
        intended_element_id=obs.id,
        state_id=state1.id,
        website_id=site.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        tested_at=now,
        resolved_element_id=obs.id,
    )
    temp_store.record_locator_validation(RuntimeValidationResult(
        candidate_id=cand.id,
        intended_element_id=obs.id,
        state_id=state1.id,
        website_id=site.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        resolved_element_id=obs.id,
        evidence={"selector": cand.value},
        validator_token=token,
        tested_at=now,
    ))

    precond_data = {
        "target_resolution_status": "resolved",
        "action_dispatch_status": "dispatched_successfully",
        "post_action_outcome": "validated",
    }
    tr = temp_store.record_action_transition(
        source_state_id=state1.id,
        target_state_id=state2.id,
        action_type="click",
        action_params={"selector": cand.value},
        target_element_id=obs.id,
        locator_candidate_id=cand.id,
        is_success=True,
        validation_status=ValidationStatus.VALIDATED,
        preconditions=precond_data,
    )
    return site, state1, state2, obs, cand, tr


# =============================================================================
# 1. Test 1: Fully Validated Workflow Generates Execution-Ready Specification
# =============================================================================

def test_fully_validated_workflow_generates_execution_ready_spec(temp_store: WebsiteKnowledgeStore):
    """Fully grounded workflow produces an execution-ready, declarative test specification."""
    site, state1, state2, obs, cand, tr = _setup_grounded_step(temp_store, "https://grounded-test.com")

    agent = temp_store.get_automation_agent(website_id=site.id)
    spec: TestSpecification = agent.generate_test_specification(title="Smoke Test")

    assert isinstance(spec, TestSpecification)
    assert spec.website_id == site.id
    assert spec.title == "Smoke Test"
    assert spec.overall_readiness == "READY_FOR_SPECIFICATION"
    assert spec.execution_ready_steps_count == 1
    assert spec.incomplete_steps_count == 0
    assert spec.destructive_actions_count == 0
    assert spec.requires_human_approval is False
    assert spec.requires_human_review is False
    assert spec.script_emission_blocked is True
    assert spec.is_executable is False
    assert len(spec.rejection_summary) == 0

    # Step details
    step = spec.steps[0]
    assert step.step_number == 1
    assert step.transition_id == tr.id
    assert step.source_route == "/dashboard"
    assert step.target_route == "/profile"
    assert step.action_type == "click"
    assert step.is_execution_candidate is True
    assert len(step.rejection_reasons) == 0

    # Target evidence
    assert step.target_element is not None
    assert step.target_element.tag_name == "button"
    assert step.target_element.role == "button"
    assert step.target_element.ax_name == "View Profile"
    assert step.target_element.resolution_status == "resolved"

    # Locator provenance
    assert step.locator is not None
    assert step.locator.strategy == cand.strategy.value
    assert step.locator.value == cand.value
    assert step.locator.validation_status == "validated"
    assert step.locator.is_safe_for_execution is True

    # Grounded post-action assertions
    assert len(step.assertions) >= 3
    assertion_types = [a.assertion_type for a in step.assertions]
    assert "url_matches" in assertion_types
    assert "route_matches" in assertion_types
    assert "post_action_outcome_verified" in assertion_types
    for a in step.assertions:
        assert a.is_grounded_in_observation is True

    # Preconditions
    assert spec.preconditions.initial_route == "/dashboard"
    assert spec.preconditions.is_supported is True

    # Serialization check
    d = spec.to_dict()
    assert isinstance(d, dict)
    j = spec.to_json()
    assert isinstance(j, str)
    assert site.id in j


# =============================================================================
# 2. Test 2: Missing or Unverified Post-Action Outcomes Prevent Promotion
# =============================================================================

def test_unverified_post_action_outcome_prevents_step_promotion(temp_store: WebsiteKnowledgeStore):
    """
    Action dispatch success alone must NEVER qualify a step as an execution candidate.
    An unverified post-action outcome blocks execution candidacy and records rejection reasons.
    """
    site = temp_store.get_or_create_website("https://outcome-test.com")
    state1 = temp_store.record_page_state(
        website_id=site.id,
        url="https://outcome-test.com/login",
        title="Login",
        interactive_elements=[{
            "tag_name": "button",
            "role": "button",
            "ax_name": "Log In",
            "attributes": {"data-testid": "login-btn"},
        }],
    )
    state2 = temp_store.record_page_state(
        website_id=site.id,
        url="https://outcome-test.com/dashboard",
        title="Dashboard",
        interactive_elements=[],
    )
    obs = temp_store.get_elements_for_state(state1.id)[0]
    cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]

    now = datetime.now(timezone.utc)
    token = generate_validator_token(
        candidate_id=cand.id,
        intended_element_id=obs.id,
        state_id=state1.id,
        website_id=site.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        tested_at=now,
        resolved_element_id=obs.id,
    )
    temp_store.record_locator_validation(RuntimeValidationResult(
        candidate_id=cand.id,
        intended_element_id=obs.id,
        state_id=state1.id,
        website_id=site.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        resolved_element_id=obs.id,
        evidence={"selector": cand.value},
        validator_token=token,
        tested_at=now,
    ))

    # Action dispatch succeeded, BUT post-action application outcome was unverified
    precond_data = {
        "target_resolution_status": "resolved",
        "action_dispatch_status": "dispatched_successfully",
        "post_action_outcome": "untested",  # Not validated!
    }
    temp_store.record_action_transition(
        source_state_id=state1.id,
        target_state_id=state2.id,
        action_type="click",
        action_params={"selector": cand.value},
        target_element_id=obs.id,
        locator_candidate_id=cand.id,
        is_success=True,
        validation_status=ValidationStatus.UNCERTAIN,
        preconditions=precond_data,
    )

    agent = AutomationTestDevelopmentAgent(website_id=site.id, store=temp_store)
    spec = agent.generate_test_specification()

    assert spec.overall_readiness == "REJECTED_INCOMPLETE_EVIDENCE"
    assert spec.execution_ready_steps_count == 0
    assert spec.incomplete_steps_count == 1
    assert len(spec.steps) == 1

    step = spec.steps[0]
    assert step.is_execution_candidate is False
    assert len(step.rejection_reasons) >= 1
    rejection_text = " ".join(step.rejection_reasons)
    assert "Post-action outcome unverified" in rejection_text
    assert "dispatch does NOT guarantee" in rejection_text

    # Rejection summary in spec
    assert len(spec.rejection_summary) == 1
    assert spec.rejection_summary[0]["step_number"] == 1


# =============================================================================
# 3. Test 3: Untested, Stale, Ambiguous, and Failed Locators Rejected
# =============================================================================

def test_untested_stale_ambiguous_failed_locators_rejected(temp_store: WebsiteKnowledgeStore):
    """Locators that are untested, ambiguous, stale, or failed are rejected with provenance intact."""
    site = temp_store.get_or_create_website("https://locators-test.com")
    state1 = temp_store.record_page_state(
        website_id=site.id,
        url="https://locators-test.com/home",
        title="Home",
        interactive_elements=[
            {"tag_name": "button", "attributes": {"data-testid": "btn1"}},
            {"tag_name": "button", "attributes": {"data-testid": "btn2"}},
            {"tag_name": "button", "attributes": {"data-testid": "btn3"}},
            {"tag_name": "button", "attributes": {"data-testid": "btn4"}},
        ],
    )
    elements = temp_store.get_elements_for_state(state1.id)
    now = datetime.now(timezone.utc)

    # 1. NOT_TESTED locator (default, no validation attempt)
    cand_untested = temp_store.get_locator_candidates(observation_id=elements[0].id)[0]

    # 2. AMBIGUOUS locator (matched 2 elements)
    cand_ambig = temp_store.get_locator_candidates(observation_id=elements[1].id)[0]
    tok_ambig = generate_validator_token(
        candidate_id=cand_ambig.id, intended_element_id=elements[1].id, state_id=state1.id,
        website_id=site.id, status=LocatorValidationStatus.AMBIGUOUS, matched_count=2, tested_at=now,
    )
    temp_store.record_locator_validation(RuntimeValidationResult(
        candidate_id=cand_ambig.id, intended_element_id=elements[1].id, state_id=state1.id,
        website_id=site.id, status=LocatorValidationStatus.AMBIGUOUS, matched_count=2,
        validator_token=tok_ambig, tested_at=now,
    ))

    # 3. FAILED locator
    cand_failed = temp_store.get_locator_candidates(observation_id=elements[2].id)[0]
    tok_failed = generate_validator_token(
        candidate_id=cand_failed.id, intended_element_id=elements[2].id, state_id=state1.id,
        website_id=site.id, status=LocatorValidationStatus.FAILED, matched_count=0, tested_at=now,
    )
    temp_store.record_locator_validation(RuntimeValidationResult(
        candidate_id=cand_failed.id, intended_element_id=elements[2].id, state_id=state1.id,
        website_id=site.id, status=LocatorValidationStatus.FAILED, matched_count=0,
        failure_reason="Element not found", validator_token=tok_failed, tested_at=now,
    ))

    # 4. STALE locator
    cand_stale = temp_store.get_locator_candidates(observation_id=elements[3].id)[0]
    tok_stale = generate_validator_token(
        candidate_id=cand_stale.id, intended_element_id=elements[3].id, state_id=state1.id,
        website_id=site.id, status=LocatorValidationStatus.STALE, matched_count=1, tested_at=now,
    )
    temp_store.record_locator_validation(RuntimeValidationResult(
        candidate_id=cand_stale.id, intended_element_id=elements[3].id, state_id=state1.id,
        website_id=site.id, status=LocatorValidationStatus.STALE, matched_count=1,
        failure_reason="DOM structure mutated", validator_token=tok_stale, tested_at=now,
    ))

    test_cases = [
        (elements[0], cand_untested, "not_tested"),
        (elements[1], cand_ambig, "ambiguous"),
        (elements[2], cand_failed, "failed"),
        (elements[3], cand_stale, "stale"),
    ]

    for elem, cand, expected_status in test_cases:
        temp_store.record_action_transition(
            source_state_id=state1.id,
            target_state_id=state1.id,
            action_type="click",
            action_params={"selector": cand.value},
            target_element_id=elem.id,
            locator_candidate_id=cand.id,
            is_success=True,
            validation_status=ValidationStatus.VALIDATED,
            preconditions={"target_resolution_status": "resolved", "action_dispatch_status": "dispatched_successfully", "post_action_outcome": "validated"},
        )

    agent = AutomationTestDevelopmentAgent(website_id=site.id, store=temp_store)
    spec = agent.generate_test_specification()

    assert spec.execution_ready_steps_count == 0
    assert spec.incomplete_steps_count == 4

    for i, (_, cand, expected_status) in enumerate(test_cases):
        step = spec.steps[i]
        assert step.is_execution_candidate is False
        assert step.locator is not None
        assert step.locator.strategy == cand.strategy.value
        assert step.locator.value == cand.value
        assert step.locator.validation_status == expected_status
        assert step.locator.is_safe_for_execution is False
        assert any("not safe for automated execution" in r for r in step.rejection_reasons)


# =============================================================================
# 4. Test 4: Cross-Website and Cross-Route Transitions Rejected
# =============================================================================

def test_cross_website_and_cross_route_transitions_rejected(temp_store: WebsiteKnowledgeStore):
    """Steps that violate website isolation or route filters are strictly rejected."""
    site_a = temp_store.get_or_create_website("https://site-a.com")
    site_b = temp_store.get_or_create_website("https://site-b.com")

    state_a = temp_store.record_page_state(
        website_id=site_a.id, url="https://site-a.com/page", title="Site A",
        interactive_elements=[{"tag_name": "button", "role": "button", "ax_name": "A"}],
    )
    state_b = temp_store.record_page_state(
        website_id=site_b.id, url="https://site-b.com/page", title="Site B",
        interactive_elements=[{"tag_name": "button", "role": "button", "ax_name": "B"}],
    )

    # 1. Cross-website rejection check
    # Create transition view belonging to site_b
    foreign_view = AutomationTransitionView(
        transition_id="tr_foreign_001",
        website_id=site_b.id,  # Mismatched!
        source_state_id=state_b.id,
        source_url=state_b.url_full,
        source_route=state_a.url_route,
        action_type="click",
        target_resolution_status="resolved",
        action_dispatch_status="dispatched_successfully",
        post_action_outcome="validated",
        validation_status=ValidationStatus.VALIDATED,
        is_safe_for_test_generation=True,
    )

    agent_a = AutomationTestDevelopmentAgent(website_id=site_a.id, store=temp_store)
    spec = agent_a.generate_test_specification(transitions=[foreign_view])

    assert spec.steps[0].is_execution_candidate is False
    assert any("Cross-website boundary violation" in r for r in spec.steps[0].rejection_reasons)

    # 2. Cross-route boundary mismatch check
    route_mismatch_view = AutomationTransitionView(
        transition_id="tr_mismatch_route",
        website_id=site_a.id,
        source_state_id=state_a.id,
        source_url=state_a.url_full,
        source_route="/dashboard",  # Source route is /dashboard
        action_type="click",
        target_resolution_status="resolved",
        action_dispatch_status="dispatched_successfully",
        post_action_outcome="validated",
        validation_status=ValidationStatus.VALIDATED,
        is_safe_for_test_generation=True,
    )

    # Request route="/login", but transition is on "/dashboard"
    spec_route = agent_a.generate_test_specification(route="/login", transitions=[route_mismatch_view])
    assert spec_route.steps[0].is_execution_candidate is False
    assert any("Cross-route boundary mismatch" in r for r in spec_route.steps[0].rejection_reasons)


# =============================================================================
# 5. Test 5: Incomplete Preconditions and Unsupported Expected Outcomes
# =============================================================================

def test_incomplete_preconditions_and_unsupported_outcomes(temp_store: WebsiteKnowledgeStore):
    """Unsupported preconditions or missing initial state mark steps unready and record reasons."""
    site = temp_store.get_or_create_website("https://precond-test.com")
    state1 = temp_store.record_page_state(
        website_id=site.id, url="https://precond-test.com/step1", title="Step 1",
        interactive_elements=[{"tag_name": "button", "role": "button", "ax_name": "Proceed"}],
    )
    obs = temp_store.get_elements_for_state(state1.id)[0]
    cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]

    now = datetime.now(timezone.utc)
    token = generate_validator_token(
        candidate_id=cand.id, intended_element_id=obs.id, state_id=state1.id,
        website_id=site.id, status=LocatorValidationStatus.VALIDATED, matched_count=1, tested_at=now,
    )
    temp_store.record_locator_validation(RuntimeValidationResult(
        candidate_id=cand.id, intended_element_id=obs.id, state_id=state1.id,
        website_id=site.id, status=LocatorValidationStatus.VALIDATED, matched_count=1,
        resolved_element_id=obs.id, validator_token=token, tested_at=now,
    ))

    # Precondition status explicitly set to 'unsupported'
    precond_data = {
        "target_resolution_status": "resolved",
        "action_dispatch_status": "dispatched_successfully",
        "post_action_outcome": "validated",
        "precondition_status": "unsupported",
    }
    temp_store.record_action_transition(
        source_state_id=state1.id,
        target_state_id=state1.id,
        action_type="click",
        action_params={"selector": cand.value},
        target_element_id=obs.id,
        locator_candidate_id=cand.id,
        is_success=True,
        validation_status=ValidationStatus.VALIDATED,
        preconditions=precond_data,
    )

    agent = AutomationTestDevelopmentAgent(website_id=site.id, store=temp_store)
    spec = agent.generate_test_specification()

    assert spec.steps[0].is_execution_candidate is False
    assert any("Preconditions unsupported" in r for r in spec.steps[0].rejection_reasons)


# =============================================================================
# 6. Test 6: Credential Redaction in Action Params and Preconditions
# =============================================================================

def test_credential_redaction_in_action_params_and_preconditions(temp_store: WebsiteKnowledgeStore):
    """Plaintext passwords, tokens, API keys, and credit cards are scrubbed to [REDACTED]."""
    site = temp_store.get_or_create_website("https://secure-auth.com")
    state1 = temp_store.record_page_state(
        website_id=site.id, url="https://secure-auth.com/login", title="Login",
        interactive_elements=[{
            "tag_name": "input",
            "role": "textbox",
            "ax_name": "Password",
            "attributes": {"type": "password", "name": "password"},
        }],
    )
    obs = temp_store.get_elements_for_state(state1.id)[0]
    cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]

    now = datetime.now(timezone.utc)
    token = generate_validator_token(
        candidate_id=cand.id, intended_element_id=obs.id, state_id=state1.id,
        website_id=site.id, status=LocatorValidationStatus.VALIDATED, matched_count=1, tested_at=now,
    )
    temp_store.record_locator_validation(RuntimeValidationResult(
        candidate_id=cand.id, intended_element_id=obs.id, state_id=state1.id,
        website_id=site.id, status=LocatorValidationStatus.VALIDATED, matched_count=1,
        resolved_element_id=obs.id, validator_token=token, tested_at=now,
    ))

    # Action params containing raw sensitive secrets
    sensitive_params = {
        "password": "MySuperSecretPassword99!",
        "text": "secret_sauce",
        "credit_card": "4111 2222 3333 4444",
        "api_key": "sk-12345678901234567890",
    }
    sensitive_precond = {
        "target_resolution_status": "resolved",
        "action_dispatch_status": "dispatched_successfully",
        "post_action_outcome": "validated",
        "session_token": "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgN7sP1w",
    }

    temp_store.record_action_transition(
        source_state_id=state1.id,
        target_state_id=state1.id,
        action_type="input",
        action_params=sensitive_params,
        target_element_id=obs.id,
        locator_candidate_id=cand.id,
        is_success=True,
        validation_status=ValidationStatus.VALIDATED,
        preconditions=sensitive_precond,
    )

    agent = AutomationTestDevelopmentAgent(website_id=site.id, store=temp_store)
    spec = agent.generate_test_specification()

    assert isinstance(spec.to_dict(), dict)
    spec_json = spec.to_json()

    # Verify no raw secrets leaked
    assert "MySuperSecretPassword99!" not in spec_json
    assert "secret_sauce" not in spec_json
    assert "4111 2222 3333 4444" not in spec_json
    assert "sk-12345678901234567890" not in spec_json
    assert "dozjgN7sP1w" not in spec_json

    # Verify [REDACTED] replacements
    step_params = spec.steps[0].action_params
    assert step_params.get("password") == "[REDACTED]"
    assert step_params.get("text") == "[REDACTED]"
    assert step_params.get("credit_card") == "[REDACTED]"
    assert step_params.get("api_key") == "[REDACTED]"
    assert spec.preconditions.context_requirements.get("session_token") in ("[REDACTED]", "Bearer [REDACTED]")


# =============================================================================
# 7. Test 7: Destructive Actions Flagged with Human Approval
# =============================================================================

def test_destructive_actions_flagged_with_human_approval(temp_store: WebsiteKnowledgeStore):
    """Actions involving payment, deletion, or credential modification require explicit human approval."""
    site = temp_store.get_or_create_website("https://shop.example.com")
    state1 = temp_store.record_page_state(
        website_id=site.id,
        url="https://shop.example.com/checkout",
        title="Checkout",
        interactive_elements=[
            {"tag_name": "button", "role": "button", "ax_name": "Pay Now", "attributes": {"id": "pay"}},
            {"tag_name": "button", "role": "button", "ax_name": "Delete Account", "attributes": {"id": "del"}},
            {"tag_name": "button", "role": "button", "ax_name": "Reset Password", "attributes": {"id": "reset"}},
        ],
    )
    elements = temp_store.get_elements_for_state(state1.id)
    now = datetime.now(timezone.utc)

    # Validate all 3 locators
    for el in elements:
        cand = temp_store.get_locator_candidates(observation_id=el.id)[0]
        tok = generate_validator_token(
            candidate_id=cand.id, intended_element_id=el.id, state_id=state1.id,
            website_id=site.id, status=LocatorValidationStatus.VALIDATED, matched_count=1, tested_at=now,
        )
        temp_store.record_locator_validation(RuntimeValidationResult(
            candidate_id=cand.id, intended_element_id=el.id, state_id=state1.id,
            website_id=site.id, status=LocatorValidationStatus.VALIDATED, matched_count=1,
            resolved_element_id=el.id, validator_token=tok, tested_at=now,
        ))

    # 1. Payment step
    cand0 = temp_store.get_locator_candidates(observation_id=elements[0].id)[0]
    temp_store.record_action_transition(
        source_state_id=state1.id, target_state_id=state1.id,
        action_type="click", action_params={"selector": cand0.value},
        target_element_id=elements[0].id, locator_candidate_id=cand0.id,
        is_success=True, validation_status=ValidationStatus.VALIDATED,
        preconditions={"target_resolution_status": "resolved", "action_dispatch_status": "dispatched_successfully", "post_action_outcome": "validated"},
    )

    # 2. Deletion step
    cand1 = temp_store.get_locator_candidates(observation_id=elements[1].id)[0]
    temp_store.record_action_transition(
        source_state_id=state1.id, target_state_id=state1.id,
        action_type="delete", action_params={"selector": cand1.value},
        target_element_id=elements[1].id, locator_candidate_id=cand1.id,
        is_success=True, validation_status=ValidationStatus.VALIDATED,
        preconditions={"target_resolution_status": "resolved", "action_dispatch_status": "dispatched_successfully", "post_action_outcome": "validated"},
    )

    # 3. Password reset step
    cand2 = temp_store.get_locator_candidates(observation_id=elements[2].id)[0]
    temp_store.record_action_transition(
        source_state_id=state1.id, target_state_id=state1.id,
        action_type="reset_password", action_params={"selector": cand2.value},
        target_element_id=elements[2].id, locator_candidate_id=cand2.id,
        is_success=True, validation_status=ValidationStatus.VALIDATED,
        preconditions={"target_resolution_status": "resolved", "action_dispatch_status": "dispatched_successfully", "post_action_outcome": "validated"},
    )

    agent = AutomationTestDevelopmentAgent(website_id=site.id, store=temp_store)
    spec = agent.generate_test_specification()

    # Specification-level human approval gates
    assert spec.requires_human_approval is True
    assert spec.requires_human_review is True
    assert spec.destructive_actions_count == 3

    # Step-level verification
    for step in spec.steps:
        assert step.destructive_review is not None
        assert step.destructive_review.is_destructive is True
        assert step.destructive_review.risk_level == "high"
        assert step.destructive_review.requires_human_approval is True
        assert step.requires_human_approval is True
        assert step.requires_human_review is True

    # Cleanup instructions note manual review requirements
    assert any("Manual cleanup required" in instr for instr in spec.cleanup_instructions)


# =============================================================================
# 8. Test 8: Deterministic Provenance and Stable Output
# =============================================================================

def test_deterministic_provenance_and_stable_output(temp_store: WebsiteKnowledgeStore):
    """Multiple generation passes on unchanged storage yield identical specifications."""
    site, state1, state2, obs, cand, tr = _setup_grounded_step(temp_store, "https://stable-test.com")

    agent = AutomationTestDevelopmentAgent(website_id=site.id, store=temp_store)

    spec1 = agent.generate_test_specification(title="Stable Pass")
    spec2 = agent.generate_test_specification(title="Stable Pass")

    assert spec1.website_id == spec2.website_id
    assert spec1.overall_readiness == spec2.overall_readiness
    assert spec1.execution_ready_steps_count == spec2.execution_ready_steps_count
    assert spec1.incomplete_steps_count == spec2.incomplete_steps_count
    assert len(spec1.steps) == len(spec2.steps)

    s1 = spec1.steps[0]
    s2 = spec2.steps[0]
    assert s1.transition_id == s2.transition_id
    assert s1.action_type == s2.action_type
    assert s1.locator.value == s2.locator.value
    assert s1.locator.confidence_score == s2.locator.confidence_score
    assert len(s1.assertions) == len(s2.assertions)
    for a1, a2 in zip(s1.assertions, s2.assertions):
        assert a1.assertion_type == a2.assertion_type
        assert a1.expected_value == a2.expected_value

    assert spec1.cleanup_instructions == spec2.cleanup_instructions


# =============================================================================
# 9. Test 9: Zero Executable Files Emitted and DB Immutability
# =============================================================================

def test_zero_executable_files_emitted_and_db_immutability(temp_store: WebsiteKnowledgeStore):
    """Test specification generation produces zero script files and leaves DB unchanged."""
    site, state1, state2, obs, cand, tr = _setup_grounded_step(temp_store, "https://immutability-test.com")

    # Snapshot workspace executable files count
    workspace_root = Path(__file__).resolve().parent.parent.parent
    py_files_before = set(workspace_root.glob("**/*.py"))
    js_files_before = set(workspace_root.glob("**/*.js"))
    ts_files_before = set(workspace_root.glob("**/*.ts"))

    # Snapshot DB row counts
    with temp_store.db_manager.connection() as conn:
        counts_before = {
            "websites": conn.execute("SELECT COUNT(*) FROM websites;").fetchone()[0],
            "page_states": conn.execute("SELECT COUNT(*) FROM page_states;").fetchone()[0],
            "elements": conn.execute("SELECT COUNT(*) FROM elements;").fetchone()[0],
            "action_transitions": conn.execute("SELECT COUNT(*) FROM action_transitions;").fetchone()[0],
            "locator_candidates": conn.execute("SELECT COUNT(*) FROM locator_candidates;").fetchone()[0],
            "locator_validations": conn.execute("SELECT COUNT(*) FROM locator_validations;").fetchone()[0],
        }

    # Generate specification
    agent = AutomationTestDevelopmentAgent(website_id=site.id, store=temp_store)
    spec = agent.generate_test_specification()
    assert spec.overall_readiness == "READY_FOR_SPECIFICATION"

    # Verify no new executable files created
    py_files_after = set(workspace_root.glob("**/*.py"))
    js_files_after = set(workspace_root.glob("**/*.js"))
    ts_files_after = set(workspace_root.glob("**/*.ts"))

    assert py_files_after == py_files_before, f"New .py files detected: {py_files_after - py_files_before}"
    assert js_files_after == js_files_before, f"New .js files detected: {js_files_after - js_files_before}"
    assert ts_files_after == ts_files_before, f"New .ts files detected: {ts_files_after - ts_files_before}"

    # Verify DB row counts unchanged
    with temp_store.db_manager.connection() as conn:
        counts_after = {
            "websites": conn.execute("SELECT COUNT(*) FROM websites;").fetchone()[0],
            "page_states": conn.execute("SELECT COUNT(*) FROM page_states;").fetchone()[0],
            "elements": conn.execute("SELECT COUNT(*) FROM elements;").fetchone()[0],
            "action_transitions": conn.execute("SELECT COUNT(*) FROM action_transitions;").fetchone()[0],
            "locator_candidates": conn.execute("SELECT COUNT(*) FROM locator_candidates;").fetchone()[0],
            "locator_validations": conn.execute("SELECT COUNT(*) FROM locator_validations;").fetchone()[0],
        }
        integrity = conn.execute("PRAGMA integrity_check;").fetchone()[0]

    assert counts_after == counts_before
    assert integrity == "ok"


# =============================================================================
# 10. Test 10: Graceful Fallback on Schema v1 Database
# =============================================================================

def test_graceful_fallback_on_schema_v1_database(tmp_path: Path):
    """Legacy Schema v1 database degrades gracefully without SQL syntax or missing-table errors."""
    v1_store = WebsiteKnowledgeStore(storage_dir=tmp_path, auto_migrate=False, enable_vector=False)

    # Verify schema version is 1
    with v1_store.db_manager.connection() as conn:
        ver = conn.execute("SELECT MAX(version) FROM schema_version;").fetchone()[0]
        assert ver == 1
        cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='logical_elements';")
        assert cur.fetchone() is None

    agent = v1_store.get_automation_agent(website_id="legacy_v1_site")
    spec: TestSpecification = agent.generate_test_specification()

    assert isinstance(spec, TestSpecification)
    assert spec.website_id == "legacy_v1_site"
    assert spec.steps == []
    assert spec.execution_ready_steps_count == 0
    assert spec.incomplete_steps_count == 0
    assert spec.overall_readiness == "REJECTED_INCOMPLETE_EVIDENCE"
    assert len(spec.rejection_summary) == 1
    assert "No observed transitions found" in spec.rejection_summary[0]["reason"]


# =============================================================================
# 11. Test 11: Non-Executable Specification Invariants & Serialization
# =============================================================================

def test_non_executable_specification_invariants_and_serialization(temp_store: WebsiteKnowledgeStore):
    """
    Enforces that specifications are strictly non-executable data models:
    - is_executable is unconditionally False and cannot be set to True.
    - script_emission_blocked is unconditionally True and cannot be set to False.
    - to_dict() and to_json() preserve these invariants.
    - No execution or script-emission methods exist on the models.
    """
    site, state1, state2, obs, cand, tr = _setup_grounded_step(temp_store, "https://non-exec-test.com")
    agent = temp_store.get_automation_agent(website_id=site.id)
    spec = agent.generate_test_specification()

    # Invariants on model
    assert spec.is_executable is False
    assert spec.script_emission_blocked is True
    assert spec.steps[0].is_executable is False

    # Invariants in to_dict() and to_json()
    d = spec.to_dict()
    assert d["is_executable"] is False
    assert d["script_emission_blocked"] is True
    assert d["steps"][0]["is_executable"] is False

    j = spec.to_json()
    parsed = json.loads(j)
    assert parsed["is_executable"] is False
    assert parsed["script_emission_blocked"] is True
    assert parsed["steps"][0]["is_executable"] is False

    # Historical outcome disclaimer is present
    assert "Historical validation of an action outcome reflects recorded browser observation" in spec.historical_outcome_disclaimer
    assert "does not guarantee the same application state change on future runs" in spec.historical_outcome_disclaimer

    # Prohibited execution methods check
    prohibited_methods = ["execute", "run", "replay", "dispatch", "to_playwright_script", "write_script", "emit_code"]
    for m in prohibited_methods:
        assert not hasattr(spec, m), f"Prohibited execution method '{m}' found on TestSpecification"
        assert not hasattr(spec.steps[0], m), f"Prohibited execution method '{m}' found on TestStepSpecification"

    # Field validators prevent violating the non-executable invariant
    with pytest.raises(ValueError, match="NON-EXECUTABLE INVARIANT VIOLATION"):
        TestSpecification(website_id=site.id, title="Test", is_executable=True)

    with pytest.raises(ValueError, match="SCRIPT EMISSION INVARIANT VIOLATION"):
        TestSpecification(website_id=site.id, title="Test", script_emission_blocked=False)

    with pytest.raises(ValueError, match="NON-EXECUTABLE INVARIANT VIOLATION"):
        TestStepSpecification(
            step_number=1,
            transition_id="tr1",
            source_route="/",
            source_state_id="s1",
            action_type="click",
            is_executable=True,
        )


# =============================================================================
# 12. Test 12: Execution Candidacy Does NOT Grant Execution Authorization
# =============================================================================

def test_execution_candidacy_does_not_grant_execution_authorization(temp_store: WebsiteKnowledgeStore):
    """
    Distinguishes evidence criteria satisfaction from execution authorization:
    - is_execution_candidate=True indicates the step satisfied the 5 evidence criteria.
    - is_executable remains strictly False regardless of candidate status.
    - Consequential/destructive steps still mandate explicit human approval.
    """
    site, state1, state2, obs, cand, tr = _setup_grounded_step(temp_store, "https://auth-test.com")
    agent = temp_store.get_automation_agent(website_id=site.id)
    spec = agent.generate_test_specification()

    step = spec.steps[0]
    assert step.is_execution_candidate is True
    assert step.is_executable is False
    assert spec.is_executable is False
    assert spec.script_emission_blocked is True


# =============================================================================
# 13. Test 13: Recursive Credential Redaction in Arbitrary Nested Structures
# =============================================================================

def test_recursive_credential_redaction_in_arbitrary_nested_structures(temp_store: WebsiteKnowledgeStore):
    """Deeply nested dictionaries and lists undergo recursive credential redaction."""
    site = temp_store.get_or_create_website("https://deep-redact.com")
    state1 = temp_store.record_page_state(
        website_id=site.id, url="https://deep-redact.com/nested", title="Nested",
        interactive_elements=[{"tag_name": "button", "attributes": {"data-testid": "btn"}}],
    )
    obs = temp_store.get_elements_for_state(state1.id)[0]
    cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]

    deep_nested_params = {
        "outer": {
            "inner_list": [
                {"secret_token": "tok_12345", "safe_val": 42},
                {"user_input": "normal text with password: 'SuperSecret123!' embedded"},
            ],
            "api_config": {
                "private_key": "-----BEGIN PRIVATE KEY-----MIIEvgIBADANBgk...-----END PRIVATE KEY-----",
                "nested_card": "4111 2222 3333 4444",
            },
        }
    }
    temp_store.record_action_transition(
        source_state_id=state1.id,
        target_state_id=state1.id,
        action_type="custom_action",
        action_params=deep_nested_params,
        target_element_id=obs.id,
        locator_candidate_id=cand.id,
        is_success=True,
        validation_status=ValidationStatus.VALIDATED,
        preconditions={"target_resolution_status": "resolved", "action_dispatch_status": "dispatched_successfully", "post_action_outcome": "validated"},
    )

    agent = AutomationTestDevelopmentAgent(website_id=site.id, store=temp_store)
    spec = agent.generate_test_specification()
    spec_json = spec.to_json()

    assert "tok_12345" not in spec_json
    assert "SuperSecret123!" not in spec_json
    assert "BEGIN PRIVATE KEY" not in spec_json
    assert "4111 2222 3333 4444" not in spec_json
    assert "[REDACTED]" in spec_json

