from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from browser_use.knowledge.locator_validator import generate_validator_token
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import (
    ContextApplicability,
    LocatorStrategy,
    LocatorValidationStatus,
    RuntimeValidationResult,
    ValidationStatus,
)


@pytest.fixture
def temp_store(tmp_path: Path) -> WebsiteKnowledgeStore:
    """Creates a temporary isolated knowledge store with v2 schema."""
    return WebsiteKnowledgeStore(storage_dir=tmp_path, enable_vector=False)


# =========================================================================
# 1. Website and Route Isolation Tests
# =========================================================================

def test_query_interfaces_enforce_website_isolation(temp_store: WebsiteKnowledgeStore):
    """Actions, locators, and elements from site1 are never leaked to site2 queries."""
    site1 = temp_store.get_or_create_website("https://site1.com")
    site2 = temp_store.get_or_create_website("https://site2.com")

    # Site 1 data
    state1_1 = temp_store.record_page_state(
        website_id=site1.id,
        url="https://site1.com/home",
        title="Site1 Home",
        interactive_elements=[{
            "tag_name": "button",
            "role": "button",
            "ax_name": "Site1 Button",
            "selector_candidates": ["#btn1"],
            "attributes": {"id": "btn1", "data-testid": "site1-btn"},
        }],
    )
    elem1 = temp_store.get_elements_for_state(state1_1.id)[0]
    temp_store.record_action_transition(
        source_state_id=state1_1.id,
        action_type="click",
        action_params={"selector": "#btn1"},
        target_element_id=elem1.id,
        is_success=True,
    )

    # Site 2 data
    state2_1 = temp_store.record_page_state(
        website_id=site2.id,
        url="https://site2.com/dashboard",
        title="Site2 Dashboard",
        interactive_elements=[{
            "tag_name": "button",
            "role": "button",
            "ax_name": "Site2 Button",
            "selector_candidates": ["#btn2"],
            "attributes": {"id": "btn2"},
        }],
    )
    elem2 = temp_store.get_elements_for_state(state2_1.id)[0]
    temp_store.record_action_transition(
        source_state_id=state2_1.id,
        action_type="click",
        action_params={"selector": "#btn2"},
        target_element_id=elem2.id,
        is_success=True,
    )

    # Query automation transitions for site1
    s1_transitions = temp_store.get_automation_transitions(website_id=site1.id)
    assert len(s1_transitions) == 1
    assert s1_transitions[0].website_id == site1.id
    assert s1_transitions[0].source_url == "https://site1.com/home"

    # Query automation transitions for site2
    s2_transitions = temp_store.get_automation_transitions(website_id=site2.id)
    assert len(s2_transitions) == 1
    assert s2_transitions[0].website_id == site2.id
    assert s2_transitions[0].source_url == "https://site2.com/dashboard"

    # Manual testing catalog isolation
    cat1 = temp_store.get_manual_testing_catalog(website_id=site1.id)
    assert cat1.website_id == site1.id
    assert len(cat1.elements) == 1
    assert cat1.elements[0].ax_name == "Site1 Button"

    cat2 = temp_store.get_manual_testing_catalog(website_id=site2.id)
    assert cat2.website_id == site2.id
    assert len(cat2.elements) == 1
    assert cat2.elements[0].ax_name == "Site2 Button"

    # Cross-query boundary: asking for site1 with nonexistent website_id raises ValueError
    with pytest.raises(ValueError):
        temp_store.get_automation_transitions(website_id="")


def test_query_route_filtering(temp_store: WebsiteKnowledgeStore):
    """Route filter restricts returned transitions and manual testing elements strictly to that route."""
    site = temp_store.get_or_create_website("https://example.com")

    # Route /cart
    state_cart = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/cart",
        title="Cart",
        interactive_elements=[{
            "tag_name": "button",
            "role": "button",
            "ax_name": "Checkout",
            "selector_candidates": ["#checkout-btn"],
            "attributes": {"id": "checkout-btn"},
        }],
    )
    el_cart = temp_store.get_elements_for_state(state_cart.id)[0]
    temp_store.record_action_transition(
        source_state_id=state_cart.id,
        action_type="click",
        action_params={"selector": "#checkout-btn"},
        target_element_id=el_cart.id,
    )

    # Route /settings
    state_settings = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/settings",
        title="Settings",
        interactive_elements=[{
            "tag_name": "button",
            "role": "button",
            "ax_name": "Save Settings",
            "selector_candidates": ["#save-btn"],
            "attributes": {"id": "save-btn"},
        }],
    )
    el_settings = temp_store.get_elements_for_state(state_settings.id)[0]
    temp_store.record_action_transition(
        source_state_id=state_settings.id,
        action_type="click",
        action_params={"selector": "#save-btn"},
        target_element_id=el_settings.id,
    )

    # Filter transitions by route
    cart_trans = temp_store.get_automation_transitions(website_id=site.id, route="/cart")
    assert len(cart_trans) == 1
    assert cart_trans[0].source_route == "/cart"

    settings_trans = temp_store.get_automation_transitions(website_id=site.id, route="/settings")
    assert len(settings_trans) == 1
    assert settings_trans[0].source_route == "/settings"

    # Filter manual catalog by route
    cart_cat = temp_store.get_manual_testing_catalog(website_id=site.id, route="/cart")
    assert len(cart_cat.elements) == 1
    assert cart_cat.elements[0].route == "/cart"


# =========================================================================
# 2. Locator Ranking Engine & Execution Safety Tests
# =========================================================================

def test_locator_ranking_and_not_tested_safety(temp_store: WebsiteKnowledgeStore):
    """Untested locators are never marked safe for automated execution."""
    site = temp_store.get_or_create_website("https://example.com")
    elem_def = {
        "tag_name": "button",
        "role": "button",
        "ax_name": "Sign In",
        "selector_candidates": ["button#signin", ".btn-signin"],
        "attributes": {"id": "signin", "data-testid": "login-button"},
    }
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/login",
        title="Login",
        interactive_elements=[elem_def],
    )
    obs = temp_store.get_elements_for_state(state.id)[0]

    ranked = temp_store.get_ranked_locators(
        website_id=site.id,
        target_state_id=state.id,
        observation_id=obs.id,
    )

    assert len(ranked) >= 2
    # Since none have been validated, NONE must be safe for automated execution
    for r in ranked:
        assert r.is_safe_for_automated_execution is False
        assert any("not been tested" in u for u in r.uncertainty_reasons)
        assert r.validation_status == LocatorValidationStatus.NOT_TESTED

    # Top strategy should be test_id due to data-testid attribute
    assert ranked[0].strategy == LocatorStrategy.TEST_ID


def test_locator_ranking_with_validated_candidate(temp_store: WebsiteKnowledgeStore):
    """Validated candidate in exact context is marked safe for automated execution and recommended."""
    site = temp_store.get_or_create_website("https://example.com")
    elem_def = {
        "tag_name": "button",
        "role": "button",
        "ax_name": "Pay Now",
        "selector_candidates": ["button#pay"],
        "attributes": {"id": "pay", "data-testid": "pay-btn"},
    }
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/checkout",
        title="Checkout",
        interactive_elements=[elem_def],
    )
    obs = temp_store.get_elements_for_state(state.id)[0]
    cands = temp_store.get_locator_candidates(observation_id=obs.id)
    test_id_cand = next(c for c in cands if c.strategy == LocatorStrategy.TEST_ID)

    # Legitimate runtime validation
    now = datetime.now(timezone.utc)
    token = generate_validator_token(
        candidate_id=test_id_cand.id,
        intended_element_id=obs.id,
        state_id=state.id,
        website_id=site.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        tested_at=now,
        resolved_element_id=obs.id,
    )
    val_res = RuntimeValidationResult(
        candidate_id=test_id_cand.id,
        intended_element_id=obs.id,
        state_id=state.id,
        website_id=site.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        resolved_element_id=obs.id,
        evidence={"ok": True},
        validator_token=token,
        tested_at=now,
    )
    temp_store.record_locator_validation(val_res)

    ranked = temp_store.get_ranked_locators(
        website_id=site.id,
        target_state_id=state.id,
        observation_id=obs.id,
    )

    top = ranked[0]
    assert top.candidate_id == test_id_cand.id
    assert top.validation_status == LocatorValidationStatus.VALIDATED
    assert top.is_safe_for_automated_execution is True
    assert top.context_applicability == ContextApplicability.EXACT_STATE
    assert top.reliability_score > 0.80
    assert len(top.uncertainty_reasons) == 0


def test_locator_ranking_context_decay_on_different_route(temp_store: WebsiteKnowledgeStore):
    """A validated candidate evaluated for a different route receives a penalty and is marked unsafe."""
    site = temp_store.get_or_create_website("https://example.com")
    elem_def = {
        "tag_name": "button",
        "role": "button",
        "ax_name": "Search",
        "attributes": {"data-testid": "search-btn"},
    }
    # State on /home
    state_home = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/home",
        title="Home",
        interactive_elements=[elem_def],
    )
    # State on /catalog
    state_catalog = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/catalog",
        title="Catalog",
        interactive_elements=[],
    )
    obs = temp_store.get_elements_for_state(state_home.id)[0]
    cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]

    # Validate on /home
    now = datetime.now(timezone.utc)
    token = generate_validator_token(
        candidate_id=cand.id,
        intended_element_id=obs.id,
        state_id=state_home.id,
        website_id=site.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        tested_at=now,
        resolved_element_id=obs.id,
    )
    val_res = RuntimeValidationResult(
        candidate_id=cand.id,
        intended_element_id=obs.id,
        state_id=state_home.id,
        website_id=site.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        resolved_element_id=obs.id,
        evidence={"ok": True},
        validator_token=token,
        tested_at=now,
    )
    temp_store.record_locator_validation(val_res)

    # Evaluate for target state /catalog (different route!)
    ranked = temp_store.get_ranked_locators(
        website_id=site.id,
        target_state_id=state_catalog.id,
        observation_id=obs.id,
    )

    top = ranked[0]
    assert top.context_applicability == ContextApplicability.DIFFERENT_ROUTE
    assert top.is_safe_for_automated_execution is False
    assert any("different route" in u for u in top.uncertainty_reasons)


def test_locator_ranking_penalizes_historical_failures(temp_store: WebsiteKnowledgeStore):
    """Historical failures reduce reliability score and attach explicit uncertainty."""
    site = temp_store.get_or_create_website("https://example.com")
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/form",
        title="Form",
        interactive_elements=[{"tag_name": "button", "role": "button", "ax_name": "Apply", "attributes": {"id": "apply"}}],
    )
    obs = temp_store.get_elements_for_state(state.id)[0]
    cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]

    # Record 2 failures
    temp_store.record_locator_validation({
        "candidate_id": cand.id,
        "state_id": state.id,
        "status": "failed",
        "matched_count": 0,
        "failure_reason": "Element detached",
    })
    temp_store.record_locator_validation({
        "candidate_id": cand.id,
        "state_id": state.id,
        "status": "ambiguous",
        "matched_count": 3,
        "failure_reason": "Multiple matches",
    })

    ranked = temp_store.get_ranked_locators(
        website_id=site.id,
        target_state_id=state.id,
        observation_id=obs.id,
    )
    cand_ranked = next(r for r in ranked if r.candidate_id == cand.id)
    assert cand_ranked.validation_failures_count == 1
    assert cand_ranked.validation_attempts_count == 2
    assert any("failed validation attempt" in u for u in cand_ranked.uncertainty_reasons)
    assert any("ambiguous validation attempt" in u for u in cand_ranked.uncertainty_reasons)
    assert cand_ranked.is_safe_for_automated_execution is False


# =========================================================================
# 3. Automation-Agent Query Interface Tests
# =========================================================================

def test_automation_transition_query_details(temp_store: WebsiteKnowledgeStore):
    """Automation transition view exposes states, locators, preconditions, and safety flags."""
    site = temp_store.get_or_create_website("https://example.com")
    elem_def = {
        "tag_name": "button",
        "role": "button",
        "ax_name": "Add to Bag",
        "attributes": {"data-testid": "add-to-bag"},
    }
    state1 = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/product",
        title="Product",
        interactive_elements=[elem_def],
    )
    state2 = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/bag",
        title="Bag",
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

    precond_data = {
        "target_resolution_status": "resolved",
        "action_dispatch_status": "dispatched_successfully",
        "post_action_outcome": "validated",
    }
    trans = temp_store.record_action_transition(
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

    views = temp_store.get_automation_transitions(website_id=site.id)
    assert len(views) == 1
    v = views[0]
    assert v.transition_id == trans.id
    assert v.source_route == "/product"
    assert v.target_route == "/bag"
    assert v.target_element_id == obs.id
    assert v.target_element is not None
    assert v.target_element.ax_name == "Add to Bag"
    assert v.recommended_locator is not None
    assert v.recommended_locator.candidate_id == cand.id
    assert v.recommended_locator.is_safe_for_automated_execution is True
    assert v.is_safe_for_test_generation is True
    assert len(v.validation_history) == 1


def test_automation_transition_no_fallback_to_unvalidated(temp_store: WebsiteKnowledgeStore):
    """When no safe locator exists, recommended_locator is None and is_safe_for_test_generation is False."""
    site = temp_store.get_or_create_website("https://example.com")
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/untested",
        title="Untested Page",
        interactive_elements=[{"tag_name": "button", "role": "button", "ax_name": "Submit"}],
    )
    obs = temp_store.get_elements_for_state(state.id)[0]

    # Action recorded without prior locator validation
    temp_store.record_action_transition(
        source_state_id=state.id,
        action_type="click",
        action_params={"index": 0},
        target_element_id=obs.id,
        is_success=True,
    )

    views = temp_store.get_automation_transitions(website_id=site.id)
    assert len(views) == 1
    v = views[0]
    assert v.recommended_locator is None
    assert v.is_safe_for_test_generation is False


# =========================================================================
# 4. Manual-Testing Query Interface Tests
# =========================================================================

def test_manual_testing_catalog_and_uncertainty_notes(temp_store: WebsiteKnowledgeStore):
    """Manual catalog groups elements and notes broken locators and naming uncertainties."""
    site = temp_store.get_or_create_website("https://example.com")
    elem_def = {
        "tag_name": "button",
        "role": "button",
        "ax_name": "",  # Missing accessible name!
        "attributes": {"id": "anonymous-btn"},
    }
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/portal",
        title="Portal",
        interactive_elements=[elem_def],
    )
    obs = temp_store.get_elements_for_state(state.id)[0]
    cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]

    # Record a failed validation
    temp_store.record_locator_validation({
        "candidate_id": cand.id,
        "state_id": state.id,
        "status": "failed",
        "matched_count": 0,
        "failure_reason": "Button not visible in viewport",
    })

    catalog = temp_store.get_manual_testing_catalog(website_id=site.id)
    assert catalog.total_logical_elements == 1
    elem_view = catalog.elements[0]
    assert elem_view.route == "/portal"
    assert len(elem_view.known_broken_locators) == 1
    assert "Button not visible" in elem_view.known_broken_locators[0]["failure_reason"]

    # Uncertainty notes should flag missing accessible name and failure
    assert any("no accessible name" in note.lower() for note in elem_view.uncertainty_notes)
    assert any("failure" in note.lower() for note in elem_view.uncertainty_notes)


# =========================================================================
# 5. Analyzer Query Interface Tests
# =========================================================================

def test_analyzer_reliability_report_measured_facts_only(temp_store: WebsiteKnowledgeStore):
    """Analyzer reports measured facts without unfounded compliance or certification labels."""
    site = temp_store.get_or_create_website("https://example.com")

    # 1. Button missing ax_name
    # 2. Clickable div without ARIA widget role
    # 3. Good button with complete properties
    elems = [
        {"tag_name": "button", "role": "button", "ax_name": None, "attributes": {"id": "no-name-btn"}},
        {"tag_name": "div", "role": None, "ax_name": "Fake Button", "is_interactive": True, "attributes": {"onclick": "doSomething()"}},
        {"tag_name": "button", "role": "button", "ax_name": "Valid Button", "is_visible": True, "is_enabled": True, "attributes": {"id": "good-btn"}},
    ]
    temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/accessibility-test",
        title="Audit",
        interactive_elements=elems,
    )

    report = temp_store.get_reliability_report(website_id=site.id)
    assert report.website_id == site.id
    assert report.domain == "example.com"

    # Accessibility gaps: exactly 2 issues measured
    gap_types = [g.issue_type for g in report.accessibility_gaps]
    assert "missing_accessible_name" in gap_types
    assert "non_semantic_interactive_element" in gap_types

    for gap in report.accessibility_gaps:
        # Check that measured_fact contains strictly factual wording
        assert "has empty/null accessible name" in gap.measured_fact or "Non-semantic <div" in gap.measured_fact
        # Confirm no compliance claims
        assert "WCAG" not in gap.measured_fact
        assert "compliant" not in gap.measured_fact.lower()

    # Locator health metrics
    assert report.locator_health.total_candidates > 0
    assert report.locator_health.not_tested_count > 0

    # Logical identity metrics
    assert report.identity_health.total_observations == 3
    assert report.identity_health.linked_observations == 3


# =========================================================================
# 6. Security and Credential Redaction Tests
# =========================================================================

def test_query_views_sanitize_sensitive_credentials(temp_store: WebsiteKnowledgeStore):
    """Passwords and tokens are strictly sanitized in automation transitions and query views."""
    site = temp_store.get_or_create_website("https://example.com")
    pwd_elem = {
        "tag_name": "input",
        "role": "textbox",
        "ax_name": "Password",
        "attributes": {"type": "password", "id": "pwd-field"},
    }
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/login",
        title="Login",
        interactive_elements=[pwd_elem],
    )
    obs = temp_store.get_elements_for_state(state.id)[0]

    raw_secret = "TopSecretPassword!987"
    temp_store.record_action_transition(
        source_state_id=state.id,
        action_type="input_text",
        action_params={"text": raw_secret, "field": "password"},
        target_element_id=obs.id,
        error_message=f"Failed entering {raw_secret} into password input",
        preconditions={"password_input": raw_secret},
    )

    views = temp_store.get_automation_transitions(website_id=site.id)
    assert len(views) == 1
    v = views[0]

    # Check that secret is redacted everywhere in the view
    assert raw_secret not in str(v.action_params)
    assert v.action_params["text"] == "[REDACTED]"
    assert raw_secret not in str(v.replay_preconditions)
    assert v.replay_preconditions["password_input"] == "[REDACTED]"

    # Internal validator tokens are not exposed
    for h in v.validation_history:
        assert "validator_token" not in h


# =========================================================================
# 7. Legacy Schema v1 Compatibility Tests
# =========================================================================

def test_query_interfaces_degrade_gracefully_on_v1_database(tmp_path: Path):
    """On an unmigrated Schema v1 database, all downstream query interfaces execute safely without crashing."""
    v1_store = WebsiteKnowledgeStore(storage_dir=tmp_path, enable_vector=False, auto_migrate=False)

    site = v1_store.get_or_create_website("https://v1site.com")
    state = v1_store.record_page_state(
        website_id=site.id,
        url="https://v1site.com/v1home",
        title="V1 Home",
        interactive_elements=[{"tag_name": "button", "role": "button", "ax_name": "V1 Button"}],
    )
    elem = v1_store.get_elements_for_state(state.id)[0]

    v1_store.record_action_transition(
        source_state_id=state.id,
        action_type="click",
        action_params={"selector": "button"},
        target_element_id=elem.id,
        is_success=True,
    )

    # 1. Automation query executes without column errors
    trans_views = v1_store.get_automation_transitions(website_id=site.id)
    assert len(trans_views) == 1
    assert trans_views[0].target_element_id == elem.id
    assert trans_views[0].recommended_locator is None
    assert trans_views[0].all_locators == []

    # 2. Manual catalog executes gracefully
    catalog = v1_store.get_manual_testing_catalog(website_id=site.id)
    assert catalog.total_logical_elements == 0
    assert catalog.elements == []

    # 3. Reliability report executes gracefully
    report = v1_store.get_reliability_report(website_id=site.id)
    assert report.website_id == site.id
    assert report.locator_health.total_candidates == 0
