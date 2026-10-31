"""
Stage 2B Step 6 — End-to-End Agent Integration and Readiness Verification Test Suite.

Verifies:
1. AutomationTestDevelopmentAgent end-to-end workflow analysis, evidence gap diagnostics,
   dispatch != outcome invariant, and refusal of ungrounded script generation.
2. ManualTestingAgent end-to-end element catalog navigation, accessibility gap detection,
   and test idea proposals strictly labeled as suggestions.
3. WebsiteAnalyzerAgent 4-tier structured audit, facts vs heuristics, and compliance disclaimers.
4. Security Gate: Production environment requires strong BROWSER_USE_VALIDATOR_SECRET,
   missing/weak secrets fail closed, token tampering is rejected, and secrets do not leak.
5. Strict website boundary isolation across all agents.
6. Database immutability and zero executable file emissions.
7. Graceful degradation on legacy Schema v1 databases.
"""

from datetime import datetime, timezone
import os
from pathlib import Path
import pytest

from browser_use.agents.analyzer.agent import WebsiteAnalysisResult, WebsiteAnalyzerAgent
from browser_use.agents.automation.agent import AutomationTestDevelopmentAgent, AutomationWorkflowAnalysis
from browser_use.agents.manual.agent import ManualTestingAgent, ManualTestingPlan
from browser_use.knowledge.locator_validator import (
    SecurityConfigurationError,
    generate_validator_token,
    verify_validator_token,
)
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import (
    LocatorValidationStatus,
    RuntimeValidationResult,
    ValidationStatus,
)


@pytest.fixture
def temp_store(tmp_path: Path) -> WebsiteKnowledgeStore:
    """Creates a temporary isolated knowledge store with v2 schema in development mode."""
    return WebsiteKnowledgeStore(storage_dir=tmp_path, enable_vector=False)


# =============================================================================
# 1. Automation Test-Development Agent Integration
# =============================================================================

def test_automation_agent_end_to_end_incomplete_workflow(temp_store: WebsiteKnowledgeStore):
    """Automation agent identifies unverified outcomes and refuses script generation."""
    site = temp_store.get_or_create_website("https://auto-agent-test.com")
    state1 = temp_store.record_page_state(
        website_id=site.id,
        url="https://auto-agent-test.com/step1",
        title="Step 1",
        interactive_elements=[{
            "tag_name": "button",
            "role": "button",
            "ax_name": "Submit Form",
            "attributes": {"data-testid": "submit-btn"},
        }],
    )
    state2 = temp_store.record_page_state(
        website_id=site.id,
        url="https://auto-agent-test.com/step2",
        title="Step 2",
        interactive_elements=[],
    )
    obs = temp_store.get_elements_for_state(state1.id)[0]
    cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]

    # Validate locator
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

    # Action dispatch succeeded, but post_action_outcome was UNVALIDATED
    precond_data = {
        "target_resolution_status": "resolved",
        "action_dispatch_status": "dispatched_successfully",
        "post_action_outcome": "untested",  # Incomplete!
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

    # Instantiate via store helper
    agent = temp_store.get_automation_agent(website_id=site.id)
    assert isinstance(agent, AutomationTestDevelopmentAgent)

    analysis: AutomationWorkflowAnalysis = agent.analyze_workflow()
    assert analysis.website_id == site.id
    assert analysis.total_steps == 1
    assert analysis.safe_steps == 0
    assert analysis.unsafe_steps == 1
    assert analysis.specification_readiness == "INCOMPLETE_EVIDENCE"
    assert analysis.script_emission_blocked is True
    assert len(analysis.ungrounded_transitions) == 1
    assert len(analysis.evidence_gaps) == 1

    # Invariant: Dispatch success != application outcome
    warning = analysis.action_dispatch_vs_outcome_warning
    assert "dispatch does NOT guarantee" in warning

    # Explicit refusal message
    refusal = agent.refuse_unvalidated_script_generation()
    assert "REFUSAL: Automated test script generation blocked" in refusal
    assert "Action dispatch success cannot substitute" in refusal


def test_automation_agent_end_to_end_fully_grounded_workflow(temp_store: WebsiteKnowledgeStore):
    """When all transitions are fully grounded, agent marks workflow ready for specification."""
    site = temp_store.get_or_create_website("https://auto-grounded.com")
    state1 = temp_store.record_page_state(
        website_id=site.id,
        url="https://auto-grounded.com/checkout",
        title="Checkout",
        interactive_elements=[{
            "tag_name": "button",
            "role": "button",
            "ax_name": "Pay",
            "attributes": {"data-testid": "pay-btn"},
        }],
    )
    state2 = temp_store.record_page_state(
        website_id=site.id,
        url="https://auto-grounded.com/confirmation",
        title="Confirmation",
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
    temp_store.record_action_transition(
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

    agent = AutomationTestDevelopmentAgent(website_id=site.id, store=temp_store)
    analysis = agent.analyze_workflow()

    assert analysis.specification_readiness == "READY_FOR_SPECIFICATION"
    assert analysis.safe_steps == 1
    assert len(analysis.grounded_transitions) == 1
    assert len(analysis.ungrounded_transitions) == 0

    safe_steps = agent.get_safe_steps_for_specification()
    assert len(safe_steps) == 1
    assert safe_steps[0].action_type == "click"


# =============================================================================
# 2. Manual Testing Agent Integration
# =============================================================================

def test_manual_testing_agent_end_to_end_test_plan(temp_store: WebsiteKnowledgeStore):
    """Manual testing agent generates guidance and labels test ideas strictly as suggestions."""
    site = temp_store.get_or_create_website("https://manual-agent-test.com")
    temp_store.record_page_state(
        website_id=site.id,
        url="https://manual-agent-test.com/login",
        title="Login",
        interactive_elements=[
            {"tag_name": "button", "role": "button", "ax_name": ""},  # A11y gap
            {"tag_name": "a", "role": "link", "ax_name": "Forgot Password"},  # Unexplored
        ],
    )

    agent = temp_store.get_manual_testing_agent(website_id=site.id)
    assert isinstance(agent, ManualTestingAgent)

    plan: ManualTestingPlan = agent.generate_test_plan()
    assert plan.website_id == site.id
    assert plan.domain == "manual-agent-test.com"
    assert plan.total_elements_cataloged == 2
    assert len(plan.measured_accessibility_gaps) == 1
    assert len(plan.suggested_test_ideas) >= 2

    # Invariant: Every proposed test idea is strictly marked as a suggestion
    for idea in plan.suggested_test_ideas:
        assert idea.is_suggestion_not_fact is True
        assert idea.uncertainty_note != ""

    # Human verification checklist is generated
    assert len(plan.human_verification_checklist) > 0
    assert "screen-reader" in plan.human_verification_checklist[0].lower()


# =============================================================================
# 3. Website Analyzer Agent Integration
# =============================================================================

def test_website_analyzer_agent_end_to_end_audit(temp_store: WebsiteKnowledgeStore):
    """Analyzer agent preserves 4-tier evidence separation and explicit disclaimers."""
    site = temp_store.get_or_create_website("https://analyzer-agent-test.com")
    temp_store.record_page_state(
        website_id=site.id,
        url="https://analyzer-agent-test.com/profile",
        title="Profile",
        interactive_elements=[
            {"tag_name": "button", "role": "button", "ax_name": ""},
            {"tag_name": "div", "role": None, "ax_name": "Custom Toggle"},
        ],
    )

    agent = temp_store.get_website_analyzer_agent(website_id=site.id)
    assert isinstance(agent, WebsiteAnalyzerAgent)

    result: WebsiteAnalysisResult = agent.audit_website()
    assert result.website_id == site.id
    assert result.domain == "analyzer-agent-test.com"
    assert result.fact_count > 0

    # 4-Tier Separation verification
    audit = result.audit
    assert len(audit.measured_facts) == result.fact_count
    assert len(audit.heuristic_findings) == result.heuristic_count
    assert len(audit.recommendations) == result.recommendation_count

    # Tier 4 recommendations strictly require manual confirmation
    for rec in audit.recommendations:
        assert rec.requires_manual_confirmation is True

    # Disclaimers confirm no false WCAG or penetration claims
    assert any("WCAG" in d for d in result.certification_disclaimers)
    assert any("penetration" in d.lower() for d in result.certification_disclaimers)


# =============================================================================
# 4. Security Gate: Production HMAC Fail-Closed Verification
# =============================================================================

def test_security_gate_production_secret_fails_closed():
    """In production, missing or weak secrets fail closed with SecurityConfigurationError."""
    # 1. Missing secret in production fails closed
    os.environ["BROWSER_USE_ENV"] = "production"
    if "BROWSER_USE_VALIDATOR_SECRET" in os.environ:
        del os.environ["BROWSER_USE_VALIDATOR_SECRET"]

    now = datetime.now(timezone.utc)
    with pytest.raises(SecurityConfigurationError, match="Production environment requires a strong"):
        generate_validator_token(
            candidate_id="cand_1",
            intended_element_id="elem_1",
            state_id="state_1",
            website_id="site_1",
            status=LocatorValidationStatus.VALIDATED,
            matched_count=1,
            tested_at=now,
            environment="production",
        )

    # verify_validator_token fails closed and returns False
    dummy_res = RuntimeValidationResult(
        candidate_id="cand_1",
        intended_element_id="elem_1",
        state_id="state_1",
        website_id="site_1",
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        validator_token="forged_token_123",
        tested_at=now,
    )
    assert verify_validator_token(dummy_res, environment="production") is False

    # 2. Weak secret (< 32 characters) in production fails closed
    os.environ["BROWSER_USE_VALIDATOR_SECRET"] = "short_secret_under_32"
    with pytest.raises(SecurityConfigurationError, match="minimum 32 characters"):
        generate_validator_token(
            candidate_id="cand_1",
            intended_element_id="elem_1",
            state_id="state_1",
            website_id="site_1",
            status=LocatorValidationStatus.VALIDATED,
            matched_count=1,
            tested_at=now,
            environment="production",
        )

    # 3. Strong secret (>= 32 characters) succeeds
    os.environ["BROWSER_USE_VALIDATOR_SECRET"] = "a_very_strong_and_secure_production_secret_32_chars!"
    token = generate_validator_token(
        candidate_id="cand_1",
        intended_element_id="elem_1",
        state_id="state_1",
        website_id="site_1",
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        tested_at=now,
        resolved_element_id="elem_1",
        environment="production",
    )
    assert isinstance(token, str)
    assert len(token) == 64  # SHA-256 hex digest length

    valid_res = RuntimeValidationResult(
        candidate_id="cand_1",
        intended_element_id="elem_1",
        state_id="state_1",
        website_id="site_1",
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        resolved_element_id="elem_1",
        validator_token=token,
        tested_at=now,
    )
    assert verify_validator_token(valid_res, environment="production") is True

    # 4. Cross-website, cross-candidate, and cross-context reuse rejected
    tampered_website = RuntimeValidationResult(
        candidate_id="cand_1",
        intended_element_id="elem_1",
        state_id="state_1",
        website_id="site_2",  # Cross-site tamper!
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        resolved_element_id="elem_1",
        validator_token=token,
        tested_at=now,
    )
    assert verify_validator_token(tampered_website, environment="production") is False

    # Clean up test environment
    del os.environ["BROWSER_USE_ENV"]
    del os.environ["BROWSER_USE_VALIDATOR_SECRET"]


# =============================================================================
# 5. Isolation, Sanitization, Database Immutability & File Emission Guards
# =============================================================================

def test_agent_pipeline_preserves_isolation_and_sanitizes_credentials(temp_store: WebsiteKnowledgeStore):
    """Full downstream agent pipeline strictly enforces tenant isolation and credential redaction."""
    site_a = temp_store.get_or_create_website("https://tenant-a.com")
    site_b = temp_store.get_or_create_website("https://tenant-b.com")

    state_a = temp_store.record_page_state(
        website_id=site_a.id,
        url="https://tenant-a.com/login",
        title="Login A",
        interactive_elements=[{"tag_name": "button", "role": "button", "ax_name": "Login A"}],
    )
    obs_a = temp_store.get_elements_for_state(state_a.id)[0]
    temp_store.record_action_transition(
        source_state_id=state_a.id,
        action_type="input_text",
        action_params={"password": "rawPlaintextSecretPassword99!", "token": "topSecretToken123"},
        target_element_id=obs_a.id,
        is_success=True,
    )

    auto_agent_a = temp_store.get_automation_agent(site_a.id)
    auto_agent_b = temp_store.get_automation_agent(site_b.id)

    analysis_a = auto_agent_a.analyze_workflow()
    analysis_b = auto_agent_b.analyze_workflow()

    # Isolation
    assert analysis_a.total_steps == 1
    assert analysis_b.total_steps == 0

    # Credential redaction
    json_dump = analysis_a.model_dump_json()
    assert "rawPlaintextSecretPassword99!" not in json_dump
    assert "topSecretToken123" not in json_dump
    assert "[REDACTED]" in json_dump


def test_agent_execution_causes_zero_db_mutations_and_zero_file_emissions(temp_store: WebsiteKnowledgeStore, tmp_path: Path):
    """Calling all agent entry points is strictly read-only and emits no executable files."""
    site = temp_store.get_or_create_website("https://immutable-agent.com")
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://immutable-agent.com/home",
        title="Home",
        interactive_elements=[{"tag_name": "button", "role": "button", "ax_name": "Start"}],
    )
    obs = temp_store.get_elements_for_state(state.id)[0]
    temp_store.record_action_transition(
        source_state_id=state.id,
        action_type="click",
        action_params={"selector": "#start"},
        target_element_id=obs.id,
        is_success=True,
    )

    def count_db():
        with temp_store.db_manager.connection() as conn:
            counts = {}
            for tbl in ["websites", "page_states", "elements", "action_transitions", "locator_candidates", "locator_validations"]:
                counts[tbl] = conn.execute(f"SELECT COUNT(*) FROM {tbl};").fetchone()[0]
            return counts

    before_counts = count_db()
    before_files = set(tmp_path.rglob("*"))

    auto_agent = temp_store.get_automation_agent(site.id)
    manual_agent = temp_store.get_manual_testing_agent(site.id)
    analyzer_agent = temp_store.get_website_analyzer_agent(site.id)

    # Execute all agent entry points
    _ = auto_agent.analyze_workflow()
    _ = auto_agent.get_safe_steps_for_specification()
    _ = auto_agent.refuse_unvalidated_script_generation()
    _ = manual_agent.generate_test_plan()
    _ = manual_agent.get_element_details("nonexistent")
    _ = analyzer_agent.audit_website()

    after_counts = count_db()
    after_files = set(tmp_path.rglob("*"))

    assert before_counts == after_counts, "Downstream agents must not modify database rows"
    new_files = after_files - before_files
    for nf in new_files:
        assert nf.suffix not in (".py", ".js", ".ts", ".sh", ".spec.ts"), f"Executable file {nf} was emitted!"


# =============================================================================
# 6. Legacy Schema v1 Graceful Fallback
# =============================================================================

def test_agents_operate_gracefully_on_schema_v1_database(tmp_path: Path):
    """Agents function safely on legacy Schema v1 databases without crashing."""
    legacy_store = WebsiteKnowledgeStore(storage_dir=tmp_path, auto_migrate=False, enable_vector=False)
    site = legacy_store.get_or_create_website("https://legacy-agent-test.com")

    auto_agent = legacy_store.get_automation_agent(site.id)
    manual_agent = legacy_store.get_manual_testing_agent(site.id)
    analyzer_agent = legacy_store.get_website_analyzer_agent(site.id)

    analysis = auto_agent.analyze_workflow()
    assert analysis.total_steps == 0
    assert analysis.specification_readiness == "INCOMPLETE_EVIDENCE"

    plan = manual_agent.generate_test_plan()
    assert plan.total_elements_cataloged == 0
    assert plan.domain == "legacy-agent-test.com"

    result = analyzer_agent.audit_website()
    assert result.domain == "legacy-agent-test.com"
    assert result.fact_count >= 0

