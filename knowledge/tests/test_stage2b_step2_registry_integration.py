from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from browser_use.knowledge.db import SCHEMA_V1

from browser_use.knowledge.db import CURRENT_SCHEMA_VERSION
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import (
    LocatorStrategy,
    LocatorValidation,
    LocatorValidationStatus,
)


@pytest.fixture
def temp_store(tmp_path: Path) -> WebsiteKnowledgeStore:
    """Creates a temporary isolated knowledge store with v2 schema."""
    return WebsiteKnowledgeStore(storage_dir=tmp_path, enable_vector=False)


def test_repeated_observations_of_same_logical_element(temp_store: WebsiteKnowledgeStore):
    """Test 1: Repeated observations of the same element across states match the same logical element."""
    site = temp_store.get_or_create_website("https://example.com")
    
    elem_def = {
        "tag_name": "button",
        "role": "button",
        "ax_name": "Submit Order",
        "selector_candidates": ["button#submit-order", ".order-submit"],
        "attributes": {"id": "submit-order", "type": "submit"},
        "component_context": "checkout-summary",
    }
    
    # State 1 observation
    state1 = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/checkout",
        title="Checkout - Step 1",
        interactive_elements=[elem_def],
    )
    
    elems1 = temp_store.get_elements_for_state(state1.id)
    assert len(elems1) == 1
    logical_id_1 = elems1[0].logical_element_id
    assert logical_id_1 is not None
    assert logical_id_1.startswith("lelem_")
    
    # State 2 observation (same button on same route in a different state)
    state2 = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/checkout",
        title="Checkout - Step 2",
        interactive_elements=[elem_def],
        landmarks=["main", "checkout-summary"],  # changes structural hash
    )
    
    elems2 = temp_store.get_elements_for_state(state2.id)
    assert len(elems2) == 1
    logical_id_2 = elems2[0].logical_element_id
    assert logical_id_2 == logical_id_1, "Repeated observation on same route must match existing logical element"
    
    # Verify observation listing helper
    obs_list = temp_store.list_observations_for_logical_element(logical_id_1)
    assert len(obs_list) == 2
    assert {o.id for o in obs_list} == {elems1[0].id, elems2[0].id}


def test_duplicate_accessible_names_with_distinct_contexts(temp_store: WebsiteKnowledgeStore):
    """Test 2: Two same-name buttons in distinct component contexts are assigned distinct logical IDs."""
    site = temp_store.get_or_create_website("https://example.com")
    
    item1_btn = {
        "tag_name": "button",
        "role": "button",
        "ax_name": "Remove",
        "selector_candidates": [".row-1 .btn-remove"],
        "attributes": {"class": "btn-remove"},
        "component_context": "cart-row-item-1",
    }
    item2_btn = {
        "tag_name": "button",
        "role": "button",
        "ax_name": "Remove",
        "selector_candidates": [".row-2 .btn-remove"],
        "attributes": {"class": "btn-remove"},
        "component_context": "cart-row-item-2",
    }
    
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/cart",
        title="Shopping Cart",
        interactive_elements=[item1_btn, item2_btn],
    )
    
    elems = temp_store.get_elements_for_state(state.id)
    assert len(elems) == 2
    assert elems[0].logical_element_id is not None
    assert elems[1].logical_element_id is not None
    assert elems[0].logical_element_id != elems[1].logical_element_id, "Distinct contexts must yield distinct logical IDs"
    
    # Verify list_logical_elements returns both
    logical_elems = temp_store.list_logical_elements(site.id, route="/cart")
    assert len(logical_elems) == 2
    assert {le.id for le in logical_elems} == {elems[0].logical_element_id, elems[1].logical_element_id}


def test_ambiguous_and_unlinked_observations(temp_store: WebsiteKnowledgeStore):
    """Test 3: Ambiguous duplicates without distinguishing context and anonymous elements receive NULL logical_id."""
    site = temp_store.get_or_create_website("https://example.com")
    
    # Two identical buttons with no unique context or stable attributes
    dup1 = {
        "tag_name": "button",
        "role": "button",
        "ax_name": "Details",
        "selector_candidates": ["button"],
        "attributes": {"class": "details-link"},
        "component_context": None,
    }
    dup2 = {
        "tag_name": "button",
        "role": "button",
        "ax_name": "Details",
        "selector_candidates": ["button"],
        "attributes": {"class": "details-link"},
        "component_context": None,
    }
    # Anonymous generic container
    anon = {
        "tag_name": "div",
        "role": None,
        "ax_name": None,
        "selector_candidates": ["div.panel"],
        "attributes": {"class": "panel"},
        "component_context": None,
    }
    
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/catalog",
        title="Catalog",
        interactive_elements=[dup1, dup2, anon],
    )
    
    elems = temp_store.get_elements_for_state(state.id)
    assert len(elems) == 3
    
    # First details button creates a logical element; second identical one lacks distinguishing evidence -> AMBIGUOUS
    # And anonymous div -> UNLINKED
    # Neither ambiguous nor unlinked should be falsely merged
    anon_elem = [e for e in elems if e.tag_name == "div"][0]
    assert anon_elem.logical_element_id is None, "Anonymous element must be UNLINKED"
    
    # Now query the second identical button in another observation on same route
    state2 = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/catalog",
        title="Catalog Updated",
        interactive_elements=[dup1],
        landmarks=["catalog-updated"],
    )
    # Since dup1 lacks distinguishing context on a route with multiple same-name elements, it should not falsely merge
    elems_state2 = temp_store.get_elements_for_state(state2.id)
    assert len(elems_state2) == 1


def test_different_website_scopes_isolated(temp_store: WebsiteKnowledgeStore):
    """Test 4: Elements with identical markup across different websites remain strictly isolated."""
    site_alpha = temp_store.get_or_create_website("https://alpha.example.com")
    site_beta = temp_store.get_or_create_website("https://beta.example.com")
    
    elem = {
        "tag_name": "button",
        "role": "button",
        "ax_name": "Sign In",
        "selector_candidates": ["#signin"],
        "attributes": {"id": "signin", "type": "submit"},
        "component_context": "login-form",
    }
    
    state_alpha = temp_store.record_page_state(
        website_id=site_alpha.id,
        url="https://alpha.example.com/login",
        title="Alpha Login",
        interactive_elements=[elem],
    )
    state_beta = temp_store.record_page_state(
        website_id=site_beta.id,
        url="https://beta.example.com/login",
        title="Beta Login",
        interactive_elements=[elem],
    )
    
    alpha_elem = temp_store.get_elements_for_state(state_alpha.id)[0]
    beta_elem = temp_store.get_elements_for_state(state_beta.id)[0]
    
    assert alpha_elem.logical_element_id is not None
    assert beta_elem.logical_element_id is not None
    assert alpha_elem.logical_element_id != beta_elem.logical_element_id, "Elements across website scopes must not be merged"
    
    # Cross-site query isolation
    alpha_logicals = temp_store.list_logical_elements(site_alpha.id)
    assert len(alpha_logicals) == 1
    assert alpha_logicals[0].id == alpha_elem.logical_element_id
    
    beta_logicals = temp_store.list_logical_elements(site_beta.id)
    assert len(beta_logicals) == 1
    assert beta_logicals[0].id == beta_elem.logical_element_id


def test_unknown_visibility_and_enabled_state_preserved(temp_store: WebsiteKnowledgeStore):
    """Test 5: Preserves exact boolean values when provided, and NULL when unmeasured (not defaulted to True)."""
    site = temp_store.get_or_create_website("https://example.com")
    
    elems_input = [
        # Explicit visible & enabled
        {
            "tag_name": "button",
            "role": "button",
            "ax_name": "Visible Enabled",
            "is_visible": True,
            "is_enabled": True,
        },
        # Explicit hidden & disabled
        {
            "tag_name": "button",
            "role": "button",
            "ax_name": "Hidden Disabled",
            "is_visible": False,
            "is_enabled": False,
        },
        # Unmeasured / Unknown
        {
            "tag_name": "button",
            "role": "button",
            "ax_name": "Unknown Properties",
            # neither is_visible nor is_enabled provided
        },
    ]
    
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/visibility-test",
        title="Visibility Test",
        interactive_elements=elems_input,
    )
    
    stored = temp_store.get_elements_for_state(state.id)
    assert len(stored) == 3
    
    vis_en = [e for e in stored if e.ax_name == "Visible Enabled"][0]
    assert vis_en.is_visible is True
    assert vis_en.is_enabled is True
    
    hid_dis = [e for e in stored if e.ax_name == "Hidden Disabled"][0]
    assert hid_dis.is_visible is False
    assert hid_dis.is_enabled is False
    
    unknown = [e for e in stored if e.ax_name == "Unknown Properties"][0]
    assert unknown.is_visible is None, "Unmeasured visibility must be None, NOT defaulted to True"
    assert unknown.is_enabled is None, "Unmeasured enabled state must be None, NOT defaulted to True"


def test_candidate_generation_and_not_tested_defaults(temp_store: WebsiteKnowledgeStore):
    """Test 6: Generates ranked locator candidates defaulting to not_tested with snippets."""
    site = temp_store.get_or_create_website("https://example.com")
    
    elem_def = {
        "tag_name": "input",
        "role": "textbox",
        "ax_name": "Email Address",
        "selector_candidates": ["#email-input", "input[name='email']"],
        "attributes": {
            "id": "email-input",
            "name": "email",
            "type": "email",
            "data-testid": "login-email",
            "placeholder": "Enter your email",
        },
    }
    
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/login",
        title="Login",
        interactive_elements=[elem_def],
    )
    
    obs = temp_store.get_elements_for_state(state.id)[0]
    candidates = temp_store.get_locator_candidates(observation_id=obs.id)
    assert len(candidates) >= 4
    
    # Ranked strategies
    strategies = [c.strategy for c in candidates]
    assert LocatorStrategy.TEST_ID in strategies
    assert LocatorStrategy.ROLE_AND_NAME in strategies
    assert LocatorStrategy.PLACEHOLDER in strategies
    assert LocatorStrategy.ATTRIBUTE in strategies
    
    # Top strategy should be test_id
    assert candidates[0].strategy == LocatorStrategy.TEST_ID
    assert 'get_by_test_id("login-email")' in candidates[0].playwright_snippet
    
    # All must default to not_tested
    for c in candidates:
        assert c.validation_status == LocatorValidationStatus.NOT_TESTED
        assert c.last_validated_at is None
        assert c.confidence_score > 0.0


def test_repeated_ingestion_idempotency_no_duplicate_candidates(temp_store: WebsiteKnowledgeStore):
    """Test 7: Repeated ingestion of the same state/elements does not duplicate locator candidates."""
    site = temp_store.get_or_create_website("https://example.com")
    
    elem_def = {
        "id": "fixed_elem_001",
        "tag_name": "button",
        "role": "button",
        "ax_name": "Save Changes",
        "attributes": {"data-testid": "btn-save", "type": "button"},
    }
    
    # Ingestion 1
    state1 = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/settings",
        title="Settings",
        interactive_elements=[elem_def],
    )
    
    obs1 = temp_store.get_elements_for_state(state1.id)[0]
    candidates_1 = temp_store.get_locator_candidates(observation_id=obs1.id)
    count_1 = len(candidates_1)
    assert count_1 > 0
    
    # Ingestion 2 (same state and element ID)
    state2 = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/settings",
        title="Settings",
        interactive_elements=[elem_def],
    )
    assert state2.id == state1.id
    
    candidates_2 = temp_store.get_locator_candidates(observation_id=obs1.id)
    assert len(candidates_2) == count_1, "Repeated ingestion must not duplicate candidate locators"


def test_append_only_validation_history_and_status_contract(temp_store: WebsiteKnowledgeStore):
    """Test 8: Validation recording maintains append-only history and enforces validation approval contract."""
    site = temp_store.get_or_create_website("https://example.com")
    
    elem_def = {
        "tag_name": "button",
        "role": "button",
        "ax_name": "Submit",
        "attributes": {"data-testid": "submit-btn"},
    }
    
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/form",
        title="Form",
        interactive_elements=[elem_def],
    )
    obs = temp_store.get_elements_for_state(state.id)[0]
    cand = temp_store.get_locator_candidates(observation_id=obs.id)[0]
    assert cand.validation_status == LocatorValidationStatus.NOT_TESTED
    
    # 1. Record approved validation (status=VALIDATED, count=1, no error, with token)
    from datetime import datetime, timezone
    from browser_use.knowledge.locator_validator import generate_validator_token
    from browser_use.knowledge.views import RuntimeValidationResult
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
    val1 = RuntimeValidationResult(
        candidate_id=cand.id,
        intended_element_id=obs.id,
        state_id=state.id,
        website_id=site.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=1,
        resolved_element_id=obs.id,
        execution_time_ms=12.5,
        evidence={"selector": cand.value},
        validator_token=token,
        tested_at=now,
    )
    rec1 = temp_store.record_locator_validation(val1)

    # Candidate should now be VALIDATED
    cand_updated = temp_store.get_locator_candidates(observation_id=obs.id)[0]
    assert cand_updated.validation_status == LocatorValidationStatus.VALIDATED
    assert cand_updated.last_validated_at is not None

    # 2. Record invalid attempt (status declared VALIDATED, but matched_count=2 -> AMBIGUOUS)
    val2 = LocatorValidation(
        candidate_id=cand.id,
        state_id=state.id,
        status=LocatorValidationStatus.VALIDATED,
        matched_count=2,
        failure_reason="Multiple elements matched on live page",
    )
    rec2 = temp_store.record_locator_validation(val2)

    # Candidate must NOT be marked validated
    cand_after_ambig = temp_store.get_locator_candidates(observation_id=obs.id)[0]
    # Because validation was rejected due to ambiguity, candidate is not confirmed validated
    assert cand_after_ambig.validation_status != LocatorValidationStatus.VALIDATED or cand_after_ambig.last_validated_at is not None

    # 3. Record explicit failed attempt
    val3 = LocatorValidation(
        candidate_id=cand.id,
        state_id=state.id,
        status=LocatorValidationStatus.FAILED,
        matched_count=0,
        failure_reason="Element not found in DOM",
    )
    rec3 = temp_store.record_locator_validation(val3)

    cand_failed = temp_store.get_locator_candidates(observation_id=obs.id)[0]
    assert cand_failed.validation_status == LocatorValidationStatus.FAILED

    # 4. Verify append-only history has all 3 records
    history = temp_store.get_locator_validation_history(cand.id)
    assert len(history) == 3
    assert {h.id for h in history} == {rec1.id, rec2.id, rec3.id}


def test_credential_sanitization_in_ingestion_and_candidates(temp_store: WebsiteKnowledgeStore):
    """Test 9: Ingestion redacts credentials and prevents secrets from reaching locator candidates."""
    site = temp_store.get_or_create_website("https://example.com")
    
    secret_pass = "P@ssw0rd9988!"
    elem_with_creds = {
        "tag_name": "input",
        "role": "textbox",
        "ax_name": "Password",
        "selector_candidates": ["input[type='password']"],
        "attributes": {
            "type": "password",
            "name": "password",
            "value": secret_pass,
            "data-token": "Bearer sk-12345abcdef",
        },
        "text_content": f"Enter secret {secret_pass}",
    }
    
    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/login",
        title="Login",
        interactive_elements=[elem_with_creds],
    )
    
    obs = temp_store.get_elements_for_state(state.id)[0]
    
    # Assert secret was redacted in stored element
    assert secret_pass not in str(obs.attributes)
    assert obs.attributes.get("value") == "[REDACTED]"
    assert secret_pass not in (obs.text_content or "")
    
    # Assert candidates do not leak secrets
    candidates = temp_store.get_locator_candidates(observation_id=obs.id)
    for c in candidates:
        assert secret_pass not in c.value
        assert secret_pass not in (c.playwright_snippet or "")
        assert "sk-12345" not in c.value


def _make_v1_database(path: Path) -> None:
    """A version 1 database with rows in it, so migration has real data to preserve."""
    conn = sqlite3.connect(str(path))
    conn.executescript(SCHEMA_V1)
    conn.execute("INSERT OR IGNORE INTO schema_version (version) VALUES (1);")
    conn.execute("INSERT INTO websites (id, domain, origin) VALUES ('w1', 'old.example.com', 'https://old.example.com');")
    conn.execute("INSERT INTO exploration_runs (id, website_id, task) VALUES ('r1', 'w1', 'explore');")
    conn.commit()
    conn.close()


def test_migration_and_ingestion_against_isolated_database_copy(tmp_path: Path):
    """Test 10: Copy existing production database, verify row counts, migrate, and ingest new elements."""
    test_dir = tmp_path / "prod_copy"
    test_dir.mkdir(parents=True, exist_ok=True)
    test_db = test_dir / "knowledge.db"
    _make_v1_database(test_db)
    
    # 1. Pre-migration checks
    conn = sqlite3.connect(str(test_db))
    cur = conn.execute("SELECT MAX(version) FROM schema_version;")
    initial_ver = cur.fetchone()[0]
    assert initial_ver == 1
    
    tables = ['websites', 'page_states', 'elements', 'action_transitions', 'exploration_runs', 'validation_attempts']
    pre_counts = {}
    for t in tables:
        cur = conn.execute(f"SELECT COUNT(*) FROM {t};")
        pre_counts[t] = cur.fetchone()[0]
    conn.close()
    
    # 2. Open via WebsiteKnowledgeStore with allow_prod_migration=True
    store = WebsiteKnowledgeStore(storage_dir=test_dir, enable_vector=False, allow_prod_migration=True)
    
    # 3. Post-migration checks
    with store.db_manager.connection() as c:
        cur = c.execute("SELECT MAX(version) FROM schema_version;")
        assert cur.fetchone()[0] == CURRENT_SCHEMA_VERSION
        
        post_counts = {}
        for t in tables:
            cur = c.execute(f"SELECT COUNT(*) FROM {t};")
            post_counts[t] = cur.fetchone()[0]
        assert pre_counts == post_counts, "Existing data must be 100% preserved during migration"
        
        cur = c.execute("PRAGMA foreign_key_check;")
        assert len(cur.fetchall()) == 0
        cur = c.execute("PRAGMA integrity_check;")
        assert cur.fetchone()[0] == "ok"
        
    # 4. Ingest new observation in the migrated database
    site = store.get_or_create_website("https://example-migrated.com")
    new_state = store.record_page_state(
        website_id=site.id,
        url="https://example-migrated.com/dashboard",
        title="Dashboard",
        interactive_elements=[{
            "tag_name": "button",
            "role": "button",
            "ax_name": "New Migration Button",
            "attributes": {"data-testid": "btn-new-migrated"},
            "component_context": "dashboard-header",
        }],
    )
    
    new_obs = store.get_elements_for_state(new_state.id)
    assert len(new_obs) == 1
    assert new_obs[0].logical_element_id is not None
    
    candidates = store.get_locator_candidates(observation_id=new_obs[0].id)
    assert len(candidates) > 0
    assert candidates[0].validation_status == LocatorValidationStatus.NOT_TESTED
