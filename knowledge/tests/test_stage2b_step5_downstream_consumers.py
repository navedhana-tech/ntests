"""
Stage 2B Step 5 — Controlled Downstream Agent Integration Test Suite.

Verifies:
1. Each consumer uses the existing query interfaces without duplicating logic.
2. Cross-website data cannot leak between isolated tenants.
3. Missing or incomplete evidence remains explicitly uncertain; dispatch != outcome.
4. Secrets and credentials are not exposed in consumer summaries.
5. Consumers do not mutate the knowledge database (read-only invariant).
6. No browser actions or executable test files are created.
7. Manual test proposals are strictly labeled as suggestions, not observed facts.
8. Analyzer audit strictly enforces 4-tier separation and manual confirmation for recommendations.
9. Legacy Schema v1 databases degrade gracefully without errors.
"""

from datetime import datetime, timezone
from pathlib import Path
import pytest

from browser_use.knowledge.consumers import (
    AutomationTestConsumer,
    AutomationWorkflowSummary,
    ManualTestingConsumer,
    ManualTestingGuidance,
    StructuredWebsiteAudit,
    WebsiteAnalyzerConsumer,
)
from browser_use.knowledge.locator_validator import generate_validator_token
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import (
    LocatorValidationStatus,
    RuntimeValidationResult,
    ValidationStatus,
)


@pytest.fixture
def temp_store(tmp_path: Path) -> WebsiteKnowledgeStore:
    """Creates a temporary isolated knowledge store with v2 schema."""
    return WebsiteKnowledgeStore(storage_dir=tmp_path, enable_vector=False)


# =============================================================================
# 1. Query Interface Delegation Tests
# =============================================================================

def test_consumers_delegate_to_existing_query_interfaces(temp_store: WebsiteKnowledgeStore):
    """Consumers reuse existing Stage 2B query interfaces as the single source of truth."""
    site = temp_store.get_or_create_website("https://delegation-test.com")

    auto_consumer = temp_store.get_automation_consumer()
    manual_consumer = temp_store.get_manual_testing_consumer()
    analyzer_consumer = temp_store.get_analyzer_consumer()

    assert isinstance(auto_consumer, AutomationTestConsumer)
    assert isinstance(manual_consumer, ManualTestingConsumer)
    assert isinstance(analyzer_consumer, WebsiteAnalyzerConsumer)

    # Calling query methods on consumers directly routes through store query interfaces
    transitions = auto_consumer.get_workflow_transitions(site.id)
    assert isinstance(transitions, list)

    catalog = manual_consumer.get_catalog(site.id)
    assert catalog.website_id == site.id

    report = analyzer_consumer.get_reliability_report(site.id)
    assert report.website_id == site.id


# =============================================================================
# 2. Strict Website Boundary Isolation
# =============================================================================

def test_cross_website_data_isolation_in_all_consumers(temp_store: WebsiteKnowledgeStore):
    """Tenants cannot access or leak data across website boundaries in any consumer."""
    site_a = temp_store.get_or_create_website("https://tenant-alpha.com")
    site_b = temp_store.get_or_create_website("https://tenant-beta.com")

    # Site A data
    state_a = temp_store.record_page_state(
        website_id=site_a.id,
        url="https://tenant-alpha.com/dashboard",
        title="Alpha Dashboard",
        interactive_elements=[{
            "tag_name": "button",
            "role": "button",
            "ax_name": "Alpha Button",
            "attributes": {"data-testid": "alpha-btn"},
        }],
    )
    obs_a = temp_store.get_elements_for_state(state_a.id)[0]
    temp_store.record_action_transition(
        source_state_id=state_a.id,
        action_type="click",
        action_params={"selector": "#alpha-btn"},
        target_element_id=obs_a.id,
        is_success=True,
    )

    # Site B data
    state_b = temp_store.record_page_state(
        website_id=site_b.id,
        url="https://tenant-beta.com/dashboard",
        title="Beta Dashboard",
        interactive_elements=[{
            "tag_name": "button",
            "role": "button",
            "ax_name": "Beta Button",
            "attributes": {"data-testid": "beta-btn"},
        }],
    )
    obs_b = temp_store.get_elements_for_state(state_b.id)[0]
    temp_store.record_action_transition(
        source_state_id=state_b.id,
        action_type="click",
        action_params={"selector": "#beta-btn"},
        target_element_id=obs_b.id,
        is_success=True,
    )

    auto_consumer = temp_store.get_automation_consumer()
    manual_consumer = temp_store.get_manual_testing_consumer()
    analyzer_consumer = temp_store.get_analyzer_consumer()

    # 1. Automation Consumer Isolation
    summary_a = auto_consumer.summarize_workflow(site_a.id)
    summary_b = auto_consumer.summarize_workflow(site_b.id)
    assert all("tenant-alpha.com" in s.source_route or s.source_route.startswith("/") for s in summary_a.steps)
    assert all("Beta" not in (s.target_element_name or "") for s in summary_a.steps)
    assert all("Alpha" not in (s.target_element_name or "") for s in summary_b.steps)

    # 2. Manual Consumer Isolation
    guidance_a = manual_consumer.get_testing_guidance(site_a.id)
    guidance_b = manual_consumer.get_testing_guidance(site_b.id)
    assert guidance_a.domain == "tenant-alpha.com"
    assert guidance_b.domain == "tenant-beta.com"
    catalog_a = manual_consumer.get_catalog(site_a.id)
    assert all(el.ax_name != "Beta Button" for el in catalog_a.elements)

    # 3. Analyzer Consumer Isolation
    audit_a = analyzer_consumer.get_structured_audit(site_a.id)
    audit_b = analyzer_consumer.get_structured_audit(site_b.id)
    assert audit_a.domain == "tenant-alpha.com"
    assert audit_b.domain == "tenant-beta.com"

    # 4. Empty/missing website_id raises ValueError
    with pytest.raises(ValueError, match="website_id is required"):
        auto_consumer.summarize_workflow("")
    with pytest.raises(ValueError, match="website_id is required"):
        manual_consumer.get_testing_guidance("")
    with pytest.raises(ValueError, match="website_id is required"):
        analyzer_consumer.get_structured_audit("")


# =============================================================================
# 3. Missing Evidence and Action Dispatch Invariant
# =============================================================================

def test_automation_consumer_distinguishes_dispatch_from_outcome(temp_store: WebsiteKnowledgeStore):
    """A successful browser dispatch without verified post-action outcome is flagged as missing evidence."""
    site = temp_store.get_or_create_website("https://dispatch-vs-outcome.com")
    state1 = temp_store.record_page_state(
        website_id=site.id,
        url="https://dispatch-vs-outcome.com/cart",
        title="Cart",
        interactive_elements=[{
            "tag_name": "button",
            "role": "button",
            "ax_name": "Checkout",
            "attributes": {"data-testid": "checkout-btn"},
        }],
    )
    state2 = temp_store.record_page_state(
        website_id=site.id,
        url="https://dispatch-vs-outcome.com/payment",
        title="Payment",
        interactive_elements=[],
    )
    obs = temp_store.get_elements_for_state(state1.id)[0]
    cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]

    # Validate locator candidate so the locator itself is safe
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

    # Scenario: Action was dispatched, but post_action_outcome was UNVERIFIED
    precond_data = {
        "target_resolution_status": "resolved",
        "action_dispatch_status": "dispatched_successfully",
        "post_action_outcome": "unverified",  # Outcome NOT verified!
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

    auto_consumer = temp_store.get_automation_consumer()
    summary = auto_consumer.summarize_workflow(website_id=site.id)

    assert summary.total_transitions == 1
    assert summary.safe_transitions_count == 0
    assert summary.unsafe_transitions_count == 1
    assert summary.workflow_readiness == "INCOMPLETE_EVIDENCE"

    step = summary.steps[0]
    assert step.action_dispatch_status == "dispatched_successfully"
    assert step.post_action_outcome == "unverified"
    assert step.is_safe_for_test_generation is False
    assert any("outcome unverified" in m.lower() for m in step.missing_evidence)

    # Missing evidence helper extracts this transition
    gaps = auto_consumer.identify_missing_evidence(website_id=site.id)
    assert len(gaps) == 1
    assert gaps[0]["transition_id"] == step.transition_id


def test_automation_consumer_fully_validated_workflow_marked_ready(temp_store: WebsiteKnowledgeStore):
    """A workflow with all verified locators and outcomes is marked READY_FOR_SPECIFICATION."""
    site = temp_store.get_or_create_website("https://validated-flow.com")
    state1 = temp_store.record_page_state(
        website_id=site.id,
        url="https://validated-flow.com/step1",
        title="Step 1",
        interactive_elements=[{
            "tag_name": "button",
            "role": "button",
            "ax_name": "Continue",
            "attributes": {"data-testid": "cont-btn"},
        }],
    )
    state2 = temp_store.record_page_state(
        website_id=site.id,
        url="https://validated-flow.com/step2",
        title="Step 2",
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

    auto_consumer = temp_store.get_automation_consumer()
    summary = auto_consumer.summarize_workflow(website_id=site.id)

    assert summary.total_transitions == 1
    assert summary.safe_transitions_count == 1
    assert summary.unsafe_transitions_count == 0
    assert summary.workflow_readiness == "READY_FOR_SPECIFICATION"
    assert summary.steps[0].is_safe_for_test_generation is True
    assert len(summary.missing_evidence_summary) == 0


# =============================================================================
# 4. Credential Sanitization
# =============================================================================

def test_consumer_outputs_sanitize_credentials(temp_store: WebsiteKnowledgeStore):
    """Passwords and secrets in action parameters or preconditions are redacted in consumer models."""
    site = temp_store.get_or_create_website("https://secret-test.com")
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://secret-test.com/login",
        title="Login",
        interactive_elements=[{
            "tag_name": "input",
            "role": "textbox",
            "ax_name": "Password",
            "attributes": {"type": "password"},
        }],
    )
    obs = temp_store.get_elements_for_state(state.id)[0]

    # Transition containing sensitive text in generic params
    temp_store.record_action_transition(
        source_state_id=state.id,
        action_type="input_text",
        action_params={"password": "rawSuperSecretPassword123!", "text": "secretToken456"},
        target_element_id=obs.id,
        is_success=True,
    )

    auto_consumer = temp_store.get_automation_consumer()
    summary = auto_consumer.summarize_workflow(site.id)

    # Check serialized representation
    json_dump = summary.model_dump_json()
    assert "rawSuperSecretPassword123!" not in json_dump
    assert "secretToken456" not in json_dump
    assert "[REDACTED]" in json_dump


# =============================================================================
# 5. Database Immutability & No Executable Files Created
# =============================================================================

def test_consumers_do_not_mutate_database_or_create_files(temp_store: WebsiteKnowledgeStore, tmp_path: Path):
    """Calling consumer methods is strictly read-only and emits no executable files."""
    site = temp_store.get_or_create_website("https://readonly-consumer.com")
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://readonly-consumer.com/home",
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

    def get_table_counts():
        with temp_store.db_manager.connection() as conn:
            counts = {}
            for tbl in ["websites", "page_states", "elements", "action_transitions", "locator_candidates", "locator_validations"]:
                counts[tbl] = conn.execute(f"SELECT COUNT(*) FROM {tbl};").fetchone()[0]
            return counts

    before_counts = get_table_counts()
    before_files = set(tmp_path.rglob("*"))

    auto_consumer = temp_store.get_automation_consumer()
    manual_consumer = temp_store.get_manual_testing_consumer()
    analyzer_consumer = temp_store.get_analyzer_consumer()

    # Invoke all consumer methods
    _ = auto_consumer.get_workflow_transitions(site.id)
    _ = auto_consumer.summarize_workflow(site.id)
    _ = auto_consumer.identify_missing_evidence(site.id)
    _ = manual_consumer.get_catalog(site.id)
    _ = manual_consumer.get_testing_guidance(site.id)
    _ = manual_consumer.propose_manual_test_ideas(site.id)
    _ = analyzer_consumer.get_reliability_report(site.id)
    _ = analyzer_consumer.get_structured_audit(site.id)

    after_counts = get_table_counts()
    after_files = set(tmp_path.rglob("*"))

    assert before_counts == after_counts, "Consumer methods must not insert or alter database rows"

    # Confirm no executable files (.py, .js, .ts, .sh) were created in test directory
    new_files = after_files - before_files
    for nf in new_files:
        assert nf.suffix not in (".py", ".js", ".ts", ".sh", ".spec.ts"), f"Executable file {nf} was emitted!"


# =============================================================================
# 6. Manual Testing Consumer: Suggestions vs Facts
# =============================================================================

def test_manual_testing_consumer_labels_proposals_as_suggestions(temp_store: WebsiteKnowledgeStore):
    """Manual test ideas are strictly labeled as suggestions and never as observed facts."""
    site = temp_store.get_or_create_website("https://manual-ideas.com")
    temp_store.record_page_state(
        website_id=site.id,
        url="https://manual-ideas.com/order",
        title="Order",
        interactive_elements=[
            {"tag_name": "button", "role": "button", "ax_name": ""},  # Accessibility gap
            {"tag_name": "button", "role": "button", "ax_name": "Cancel"},  # Unexplored
        ],
    )

    manual_consumer = temp_store.get_manual_testing_consumer()
    guidance = manual_consumer.get_testing_guidance(website_id=site.id)

    assert isinstance(guidance, ManualTestingGuidance)
    assert guidance.domain == "manual-ideas.com"
    assert len(guidance.suggested_test_ideas) >= 2

    # Invariant: Every proposed test idea must be explicitly marked as a suggestion
    for idea in guidance.suggested_test_ideas:
        assert idea.is_suggestion_not_fact is True
        assert idea.uncertainty_note != ""
        assert idea.suggested_action != ""

    # Guidance disclaimer must explicitly warn that ideas are algorithmic suggestions
    assert "algorithmic suggestions" in guidance.guidance_disclaimer.lower()
    assert "observed ground-truth facts" in guidance.guidance_disclaimer.lower()


# =============================================================================
# 7. Website Analyzer: 4-Tier Separation and Manual Confirmation
# =============================================================================

def test_website_analyzer_4_tier_separation_and_manual_confirmation(temp_store: WebsiteKnowledgeStore):
    """Analyzer strictly partitions findings into measured facts, derived stats, heuristics, and recommendations."""
    site = temp_store.get_or_create_website("https://analyzer-tier-test.com")
    temp_store.record_page_state(
        website_id=site.id,
        url="https://analyzer-tier-test.com/settings",
        title="Settings",
        interactive_elements=[
            {"tag_name": "button", "role": "button", "ax_name": ""},
            {"tag_name": "div", "role": None, "ax_name": "Clickable Div"},
        ],
    )

    analyzer = temp_store.get_analyzer_consumer()
    audit = analyzer.get_structured_audit(website_id=site.id)

    assert isinstance(audit, StructuredWebsiteAudit)
    assert audit.domain == "analyzer-tier-test.com"

    # Tier 1: Directly Measured Facts
    assert len(audit.measured_facts) > 0
    fact_categories = {f.category for f in audit.measured_facts}
    assert "elements" in fact_categories
    assert "accessibility" in fact_categories
    assert all(f.measured_from == "recorded_dom_snapshot" for f in audit.measured_facts)

    # Tier 2: Derived Statistics
    assert "accessibility_gap_ratio" in audit.derived_statistics
    assert "locator_failure_rate" in audit.derived_statistics
    assert isinstance(audit.derived_statistics["accessibility_gap_ratio"], float)

    # Tier 3: Heuristic Findings
    assert len(audit.heuristic_findings) > 0
    for hf in audit.heuristic_findings:
        assert hf.is_heuristic is True
        assert hf.severity in ("low", "medium", "high", "info")
        assert hf.heuristic_rule != ""

    # Tier 4: Recommendations Requiring Manual Confirmation
    assert len(audit.recommendations) > 0
    for rec in audit.recommendations:
        assert rec.requires_manual_confirmation is True, "All recommendations must require manual confirmation"
        assert rec.confirmation_criteria != "", "Confirmation criteria must be explicitly defined"

    # Invariant: Coverage disclaimer must not claim certified compliance
    assert "WCAG 2.1/2.2 AA certification" in audit.coverage_scope_disclaimer
    assert "security penetration testing" in audit.coverage_scope_disclaimer


# =============================================================================
# 8. Schema v1 Graceful Degradation
# =============================================================================

def test_consumers_degrade_gracefully_on_schema_v1_database(tmp_path: Path):
    """When pointed to a legacy Schema v1 database, consumers operate safely without failing."""
    # auto_migrate=False keeps database strictly on Schema v1
    legacy_store = WebsiteKnowledgeStore(storage_dir=tmp_path, auto_migrate=False, enable_vector=False)
    site = legacy_store.get_or_create_website("https://legacy-v1.com")

    auto_consumer = legacy_store.get_automation_consumer()
    manual_consumer = legacy_store.get_manual_testing_consumer()
    analyzer_consumer = legacy_store.get_analyzer_consumer()

    # 1. Automation summary returns empty steps with incomplete evidence
    summary = auto_consumer.summarize_workflow(site.id)
    assert isinstance(summary, AutomationWorkflowSummary)
    assert summary.total_transitions == 0

    # 2. Manual catalog returns 0 logical elements safely
    guidance = manual_consumer.get_testing_guidance(site.id)
    assert isinstance(guidance, ManualTestingGuidance)
    assert guidance.total_elements_cataloged == 0

    # 3. Analyzer structured audit returns gracefully
    audit = analyzer_consumer.get_structured_audit(site.id)
    assert isinstance(audit, StructuredWebsiteAudit)
    assert audit.domain == "legacy-v1.com"
