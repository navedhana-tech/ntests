"""
Stage 2B Step 4 — Security and Correctness Audit Test Suite.

Verifies:
1. HMAC validation-token security (resolved_element_id binding, tamper rejection, token secrecy).
2. Element identity verification (node_info presence, duplicate buttons, component context).
3. Locator ranking mathematics and edge cases (zero division, recency, cross-route penalties).
4. Query isolation, parameterized SQL, credential redaction, and read-only behavior.
5. Transition semantics (action dispatch vs post-action outcome distinction, accessibility facts).
"""

from datetime import datetime, timezone
import pytest

from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import (
    ContextApplicability,
    ElementDescriptor,
    LocatorCandidate,
    LocatorStrategy,
    LocatorValidation,
    LocatorValidationStatus,
    RuntimeValidationResult,
    ValidationStatus,
)
from browser_use.knowledge.locator_validator import (
    RuntimeLocatorValidator,
    generate_validator_token,
    verify_validator_token,
)
from browser_use.knowledge.query import (
    LocatorRanker,
)


@pytest.fixture
def temp_store(tmp_path):
    return WebsiteKnowledgeStore(storage_dir=tmp_path, enable_vector=False)


# =============================================================================
# 1. HMAC Validation-Token Security Audit
# =============================================================================

def test_hmac_tampered_resolved_element_id_rejected(temp_store: WebsiteKnowledgeStore):
    """Tampering with resolved_element_id invalidates the HMAC signature and prevents promotion."""
    site = temp_store.get_or_create_website("https://audit-security.com")
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://audit-security.com/page",
        title="Audit Security",
        interactive_elements=[
            {"tag_name": "button", "role": "button", "ax_name": "Submit", "selector_candidates": ["#sub1"]},
            {"tag_name": "button", "role": "button", "ax_name": "Submit", "selector_candidates": ["#sub2"]},
        ],
    )
    elements = temp_store.get_elements_for_state(state.id)
    obs1 = elements[0]
    obs2 = elements[1]

    cand = temp_store.get_locator_candidates(observation_id=obs1.id)[0]
    now = datetime.now(timezone.utc)

    # Valid token bound to obs1.id
    token = generate_validator_token(
        candidate_id=cand.id,
        intended_element_id=obs1.id,
        state_id=state.id,
        website_id=site.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        tested_at=now,
        resolved_element_id=obs1.id,
    )

    # Tampered result claiming resolved_element_id is obs2.id
    tampered_result = RuntimeValidationResult(
        candidate_id=cand.id,
        intended_element_id=obs1.id,
        state_id=state.id,
        website_id=site.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        resolved_element_id=obs2.id,  # Tampered!
        evidence={"ok": True},
        validator_token=token,
        tested_at=now,
    )

    # Cryptographic check must fail
    assert not verify_validator_token(tampered_result)

    # Store must refuse promotion to VALIDATED
    val_rec = temp_store.record_locator_validation(tampered_result)
    assert val_rec.id is not None

    # Candidate status must remain NOT_TESTED in database
    cand_after = temp_store.get_locator_candidates(observation_id=obs1.id)[0]
    assert cand_after.validation_status == LocatorValidationStatus.NOT_TESTED


def test_hmac_tampered_status_and_cross_context_rejected():
    """Tampering with status, candidate_id, or website_id rejects the HMAC token."""
    now = datetime.now(timezone.utc)
    token = generate_validator_token(
        candidate_id="cand_1",
        intended_element_id="elem_1",
        state_id="state_1",
        website_id="site_1",
        status=LocatorValidationStatus.FAILED,
        matched_count=0,
        tested_at=now,
        resolved_element_id=None,
    )

    # 1. Attempt to alter status from FAILED to VALIDATED
    altered_status = RuntimeValidationResult(
        candidate_id="cand_1",
        intended_element_id="elem_1",
        state_id="state_1",
        website_id="site_1",
        status=LocatorValidationStatus.VALIDATED,
        matched_count=0,
        resolved_element_id=None,
        validator_token=token,
        tested_at=now,
    )
    assert not verify_validator_token(altered_status)

    # 2. Attempt to reuse token on another candidate
    wrong_candidate = RuntimeValidationResult(
        candidate_id="cand_2",
        intended_element_id="elem_1",
        state_id="state_1",
        website_id="site_1",
        status=LocatorValidationStatus.FAILED,
        matched_count=0,
        resolved_element_id=None,
        validator_token=token,
        tested_at=now,
    )
    assert not verify_validator_token(wrong_candidate)

    # 3. Attempt cross-website token replay
    cross_site = RuntimeValidationResult(
        candidate_id="cand_1",
        intended_element_id="elem_1",
        state_id="state_1",
        website_id="site_2",
        status=LocatorValidationStatus.FAILED,
        matched_count=0,
        resolved_element_id=None,
        validator_token=token,
        tested_at=now,
    )
    assert not verify_validator_token(cross_site)


def test_validator_token_not_leaked_in_downstream_views(temp_store: WebsiteKnowledgeStore):
    """Internal HMAC tokens are never exposed in downstream query views."""
    site = temp_store.get_or_create_website("https://token-leak-test.com")
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://token-leak-test.com/home",
        title="Token Leak Test",
        interactive_elements=[
            {"tag_name": "button", "role": "button", "ax_name": "Search", "selector_candidates": ["#search"]},
        ],
    )
    obs = temp_store.get_elements_for_state(state.id)[0]
    cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]
    now = datetime.now(timezone.utc)
    token = generate_validator_token(
        candidate_id=cand.id,
        intended_element_id=obs.id,
        state_id=state.id,
        website_id=site.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        tested_at=now,
        resolved_element_id=obs.id,
    )
    temp_store.record_locator_validation(RuntimeValidationResult(
        candidate_id=cand.id,
        intended_element_id=obs.id,
        state_id=state.id,
        website_id=site.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        resolved_element_id=obs.id,
        validator_token=token,
        tested_at=now,
    ))

    # Retrieve transitions and manual catalog
    trans_views = temp_store.get_automation_transitions(website_id=site.id)
    catalog = temp_store.get_manual_testing_catalog(website_id=site.id)

    # Ensure token does not appear in serialized JSON of query views
    if trans_views:
        trans_json = trans_views[0].model_dump_json()
        assert token not in trans_json

    cat_json = catalog.model_dump_json()
    assert token not in cat_json


# =============================================================================
# 2. Element Identity & Runtime Validation Safeguards
# =============================================================================

class MockLocator:
    def __init__(self, count: int, node_info: dict | None = None):
        self._count = count
        self._node_info = node_info

    async def count(self) -> int:
        return self._count

    @property
    def first(self) -> "MockLocator":
        return self

    async def evaluate(self, js: str) -> dict | None:
        return self._node_info


class MockPlaywrightPage:
    def __init__(self, url: str, locator_obj: MockLocator):
        self._url = url
        self._locator = locator_obj

    def url(self) -> str:
        return self._url

    def locator(self, selector: str) -> MockLocator:
        return self._locator


@pytest.mark.asyncio
async def test_runtime_validator_missing_node_info_fails():
    """If locator evaluation returns node_info = None, validator produces FAILED, not VALIDATED."""
    validator = RuntimeLocatorValidator()
    cand = LocatorCandidate(
        id="cand_eval_err",
        logical_element_id="le_1",
        observation_id="elem_1",
        website_id="site_1",
        strategy=LocatorStrategy.CSS,
        value="div.broken",
        validation_status=LocatorValidationStatus.NOT_TESTED,
    )
    intended_element = ElementDescriptor(
        id="elem_1",
        state_id="state_1",
        tag_name="button",
        role="button",
        ax_name="Save",
    )
    # Match count is 1, but evaluate returns None
    page = MockPlaywrightPage(url="https://example.com/app", locator_obj=MockLocator(count=1, node_info=None))

    result = await validator.validate_candidate(
        candidate=cand,
        page=page,
        intended_element=intended_element,
        expected_url="https://example.com/app",
        state_id="state_1",
    )

    assert result.status == LocatorValidationStatus.FAILED
    assert result.resolved_element_id is None
    assert "properties" in (result.failure_reason or "").lower() or "node" in (result.failure_reason or "").lower()


@pytest.mark.asyncio
async def test_runtime_validator_duplicate_buttons_detected_as_ambiguous():
    """When a locator matches multiple elements (e.g. repeated buttons), validator marks AMBIGUOUS."""
    validator = RuntimeLocatorValidator()
    cand = LocatorCandidate(
        id="cand_ambig",
        logical_element_id="le_dup",
        observation_id="elem_dup_1",
        website_id="site_1",
        strategy=LocatorStrategy.CSS,
        value="button.delete",
        validation_status=LocatorValidationStatus.NOT_TESTED,
    )
    intended_element = ElementDescriptor(
        id="elem_dup_1",
        state_id="state_items",
        tag_name="button",
        role="button",
        ax_name="Delete",
    )
    # 2 elements matched
    page = MockPlaywrightPage(
        url="https://example.com/items",
        locator_obj=MockLocator(count=2, node_info={"tag_name": "button", "role": "button", "ax_name": "Delete"}),
    )

    result = await validator.validate_candidate(
        candidate=cand,
        page=page,
        intended_element=intended_element,
        expected_url="https://example.com/items",
        state_id="state_items",
    )

    assert result.status == LocatorValidationStatus.AMBIGUOUS
    assert result.matched_count == 2
    assert result.resolved_element_id is None


# =============================================================================
# 3. Locator Ranking Mathematics and Edge Cases
# =============================================================================

def test_locator_ranking_context_and_route_penalties():
    """Ranking correctly distinguishes EXACT_STATE, SAME_ROUTE, and DIFFERENT_ROUTE."""
    cand_exact = LocatorCandidate(
        id="cand_exact",
        observation_id="obs_1",
        website_id="site_1",
        strategy=LocatorStrategy.TEST_ID,
        value="[data-testid='btn']",
        validation_status=LocatorValidationStatus.VALIDATED,
        confidence_score=0.9,
    )
    cand_same_route = LocatorCandidate(
        id="cand_same_route",
        observation_id="obs_2",
        website_id="site_1",
        strategy=LocatorStrategy.ROLE_AND_NAME,
        value="button[name='btn']",
        validation_status=LocatorValidationStatus.VALIDATED,
        confidence_score=0.9,
    )
    cand_diff_route = LocatorCandidate(
        id="cand_diff_route",
        observation_id="obs_3",
        website_id="site_1",
        strategy=LocatorStrategy.CSS,
        value=".submit-btn",
        validation_status=LocatorValidationStatus.VALIDATED,
        confidence_score=0.9,
    )

    now = datetime.now(timezone.utc)
    validations = {
        "cand_exact": [
            LocatorValidation(
                id="v1", candidate_id="cand_exact", state_id="state_1",
                status=LocatorValidationStatus.VALIDATED, matched_count=1, tested_at=now,
            )
        ],
        "cand_same_route": [
            LocatorValidation(
                id="v2", candidate_id="cand_same_route", state_id="state_2",
                status=LocatorValidationStatus.VALIDATED, matched_count=1, tested_at=now,
            )
        ],
        "cand_diff_route": [
            LocatorValidation(
                id="v3", candidate_id="cand_diff_route", state_id="state_3",
                status=LocatorValidationStatus.VALIDATED, matched_count=1, tested_at=now,
            )
        ],
    }

    state_routes = {
        "state_1": "/checkout",
        "state_2": "/checkout",
        "state_3": "/settings",
    }

    ranked = LocatorRanker.rank_candidates(
        candidates=[cand_diff_route, cand_same_route, cand_exact],
        target_state_id="state_1",
        target_route="/checkout",
        validations_by_cand=validations,
        state_routes=state_routes,
    )

    # 1. Exact state validation must be ranked top and marked safe
    assert ranked[0].candidate_id == "cand_exact"
    assert ranked[0].context_applicability == ContextApplicability.EXACT_STATE
    assert ranked[0].is_safe_for_automated_execution is True

    # 2. Same route validation
    assert ranked[1].candidate_id == "cand_same_route"
    assert ranked[1].context_applicability == ContextApplicability.SAME_ROUTE

    # 3. Different route validation must be marked unsafe for automated execution
    assert ranked[2].candidate_id == "cand_diff_route"
    assert ranked[2].context_applicability == ContextApplicability.DIFFERENT_ROUTE
    assert ranked[2].is_safe_for_automated_execution is False
    assert any("differs from target route" in u.lower() or "different route" in u.lower() for u in ranked[2].uncertainty_reasons)


def test_historical_failures_followed_by_success():
    """A candidate with 1 failure followed by 3 successes is penalized moderately but remains safe."""
    cand = LocatorCandidate(
        id="cand_flaky_recovered",
        observation_id="obs_flaky",
        website_id="site_1",
        strategy=LocatorStrategy.TEST_ID,
        value="[data-testid='submit']",
        validation_status=LocatorValidationStatus.VALIDATED,
        confidence_score=0.9,
    )
    now = datetime.now(timezone.utc)
    # Most recent is index 0
    validations = {
        "cand_flaky_recovered": [
            LocatorValidation(id="v4", candidate_id="cand_flaky_recovered", state_id="st_1", status=LocatorValidationStatus.VALIDATED, matched_count=1, tested_at=now),
            LocatorValidation(id="v3", candidate_id="cand_flaky_recovered", state_id="st_1", status=LocatorValidationStatus.VALIDATED, matched_count=1, tested_at=now),
            LocatorValidation(id="v2", candidate_id="cand_flaky_recovered", state_id="st_1", status=LocatorValidationStatus.VALIDATED, matched_count=1, tested_at=now),
            LocatorValidation(id="v1", candidate_id="cand_flaky_recovered", state_id="st_1", status=LocatorValidationStatus.FAILED, matched_count=0, tested_at=now),
        ]
    }

    ranked = LocatorRanker.rank_candidates(
        candidates=[cand],
        target_state_id="st_1",
        target_route="/home",
        validations_by_cand=validations,
    )

    top = ranked[0]
    # Failure rate = 1 / 4 = 25% (<= 35%)
    assert top.is_safe_for_automated_execution is True
    assert top.reliability_score < 0.95  # Penalized by historical failure
    assert any("failed validation attempt" in u.lower() for u in top.uncertainty_reasons)


def test_zero_observations_and_no_validations_safe_denominators():
    """Candidates with 0 validations do not trigger division-by-zero and are marked unsafe."""
    cand = LocatorCandidate(
        id="cand_zero",
        observation_id="obs_zero",
        website_id="site_1",
        strategy=LocatorStrategy.CSS,
        value=".btn",
        validation_status=LocatorValidationStatus.NOT_TESTED,
        confidence_score=0.5,
    )

    ranked = LocatorRanker.rank_candidates(
        candidates=[cand],
        target_state_id="st_none",
        target_route="/none",
        validations_by_cand={},
    )

    assert len(ranked) == 1
    top = ranked[0]
    assert top.validation_status == LocatorValidationStatus.NOT_TESTED
    assert top.reliability_score <= 0.5
    assert top.is_safe_for_automated_execution is False


# =============================================================================
# 4. Query Isolation, SQL Parameterization, and Read-Only Behavior
# =============================================================================

def test_read_only_query_interfaces_do_not_mutate_database(temp_store: WebsiteKnowledgeStore):
    """Calling read-only query interfaces executes without inserting or modifying database rows."""
    site = temp_store.get_or_create_website("https://readonly-audit.com")
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://readonly-audit.com/page",
        title="Read Only Audit",
        interactive_elements=[
            {"tag_name": "button", "role": "button", "ax_name": "Go", "selector_candidates": ["#go"]},
        ],
    )

    def count_all_tables():
        with temp_store.db_manager.connection() as conn:
            counts = {}
            for tbl in ["websites", "page_states", "elements", "logical_elements", "locator_candidates", "locator_validations", "action_transitions"]:
                cur = conn.execute(f"SELECT COUNT(*) FROM {tbl};")
                counts[tbl] = cur.fetchone()[0]
            return counts

    before_counts = count_all_tables()

    # Invoke all query interfaces
    _ = temp_store.get_ranked_locators(website_id=site.id, target_state_id=state.id)
    _ = temp_store.get_automation_transitions(website_id=site.id)
    _ = temp_store.get_manual_testing_catalog(website_id=site.id)
    _ = temp_store.get_reliability_report(website_id=site.id)

    after_counts = count_all_tables()
    assert before_counts == after_counts, "Read-only queries must not mutate database tables"


def test_strict_website_boundary_isolation_in_queries(temp_store: WebsiteKnowledgeStore):
    """Downstream queries strictly isolate data between distinct websites."""
    site_a = temp_store.get_or_create_website("https://tenant-a.com")
    site_b = temp_store.get_or_create_website("https://tenant-b.com")

    temp_store.record_page_state(
        website_id=site_a.id,
        url="https://tenant-a.com/dashboard",
        title="Tenant A",
        interactive_elements=[{"tag_name": "button", "role": "button", "ax_name": "Action A"}],
    )
    temp_store.record_page_state(
        website_id=site_b.id,
        url="https://tenant-b.com/dashboard",
        title="Tenant B",
        interactive_elements=[{"tag_name": "button", "role": "button", "ax_name": "Action B"}],
    )

    cat_a = temp_store.get_manual_testing_catalog(website_id=site_a.id)
    cat_b = temp_store.get_manual_testing_catalog(website_id=site_b.id)

    assert all(el.website_id == site_a.id for el in cat_a.elements)
    assert all(el.website_id == site_b.id for el in cat_b.elements)
    assert all(el.ax_name != "Action B" for el in cat_a.elements)
    assert all(el.ax_name != "Action A" for el in cat_b.elements)


def test_sql_parameterization_handles_malicious_inputs(temp_store: WebsiteKnowledgeStore):
    """Malicious SQL injection payloads in route or IDs are safely handled as literals."""
    site = temp_store.get_or_create_website("https://injection-test.com")
    sqli_route = "'; DROP TABLE elements; --"

    # Should execute safely and return 0 elements
    catalog = temp_store.get_manual_testing_catalog(website_id=site.id, route=sqli_route)
    assert catalog.total_logical_elements == 0

    # Ensure elements table still exists and is intact
    with temp_store.db_manager.connection() as conn:
        cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='elements';")
        assert cur.fetchone() is not None


# =============================================================================
# 5. Transition Semantics & Accessibility Fact Reporting
# =============================================================================

def test_successful_dispatch_without_validated_outcome_not_safe_for_gen(temp_store: WebsiteKnowledgeStore):
    """A transition with dispatched_successfully but unvalidated post-action outcome is marked unsafe."""
    site = temp_store.get_or_create_website("https://dispatch-audit.com")
    state1 = temp_store.record_page_state(
        website_id=site.id,
        url="https://dispatch-audit.com/p1",
        title="P1",
        interactive_elements=[{"tag_name": "button", "role": "button", "ax_name": "Proceed"}],
    )
    state2 = temp_store.record_page_state(
        website_id=site.id,
        url="https://dispatch-audit.com/p2",
        title="P2",
        interactive_elements=[],
    )
    obs = temp_store.get_elements_for_state(state1.id)[0]
    cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]

    # Validate locator so candidate itself is valid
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
        evidence={"match": 1},
        validator_token=token,
        tested_at=now,
    ))

    # Action was dispatched, but post_action_outcome was UNVALIDATED
    precond_data = {
        "target_resolution_status": "resolved",
        "action_dispatch_status": "dispatched_successfully",
        "post_action_outcome": "unvalidated",  # Not validated!
    }
    temp_store.record_action_transition(
        source_state_id=state1.id,
        target_state_id=state2.id,
        action_type="click",
        action_params={"selector": cand.value},
        target_element_id=obs.id,
        locator_candidate_id=cand.id,
        is_success=True,
        validation_status=ValidationStatus.UNCERTAIN,  # Transition not validated!
        preconditions=precond_data,
    )

    views = temp_store.get_automation_transitions(website_id=site.id)
    assert len(views) == 1
    v = views[0]
    assert v.action_dispatch_status == "dispatched_successfully"
    assert v.post_action_outcome == "unvalidated"
    assert v.is_safe_for_test_generation is False, "Dispatch success without post-action outcome must not be safe for test gen"


def test_accessibility_report_states_measured_facts_without_compliance_claims(temp_store: WebsiteKnowledgeStore):
    """Reliability report states measured DOM facts and includes heuristic suggestions without false compliance claims."""
    site = temp_store.get_or_create_website("https://a11y-audit.com")
    temp_store.record_page_state(
        website_id=site.id,
        url="https://a11y-audit.com/form",
        title="Form",
        interactive_elements=[
            {"tag_name": "button", "role": "button", "ax_name": ""},  # Missing ax_name
            {"tag_name": "div", "role": None, "ax_name": "Clickable Div"},  # Non-semantic interactive
        ],
    )

    report = temp_store.get_reliability_report(website_id=site.id)
    assert len(report.accessibility_gaps) == 2

    # Issue 1
    gap1 = report.accessibility_gaps[0]
    assert gap1.issue_type == "missing_accessible_name"
    assert "empty/null accessible name" in gap1.measured_fact
    assert gap1.heuristic_suggestion is not None
    assert "aria-label" in gap1.heuristic_suggestion

    # Issue 2
    gap2 = report.accessibility_gaps[1]
    assert gap2.issue_type == "non_semantic_interactive_element"
    assert "lacks ARIA widget role" in gap2.measured_fact
    assert gap2.heuristic_suggestion is not None
    assert "native" in gap2.heuristic_suggestion

    # Scope note confirms facts are measured DOM observations, not certified WCAG
    assert "audit_scope_note" in report.measured_facts_summary
    assert "WCAG compliance certification" in report.measured_facts_summary["audit_scope_note"]
