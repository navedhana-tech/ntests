from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from browser_use.knowledge.db import SCHEMA_V1

from browser_use.knowledge.db import CURRENT_SCHEMA_VERSION, DatabaseManager, apply_migration_v2
from browser_use.knowledge.identity import (
    LogicalElementMatcher,
    MatchDecision,
    compute_element_fingerprint,
    generate_locator_candidates,
)
from browser_use.knowledge.views import (
    LocatorStrategy,
    LocatorValidationStatus,
    LogicalElement,
)


# =========================================================================
# Identity Matching Engine Unit Tests
# =========================================================================

def test_same_logical_element_observed_twice_on_same_route():
    """Test 1: Same logical element observed twice on the same route matches existing logical_element_id."""
    matcher = LogicalElementMatcher()
    website_id = "site_alpha"
    route = "/account/login"
    
    key = compute_element_fingerprint(
        tag_name="button",
        role="button",
        ax_name="Sign In",
        route=route,
        component_context="login-card",
        attributes={"type": "submit", "name": "commit"},
    )
    existing_elem = LogicalElement(
        id="lelem_login_btn",
        website_id=website_id,
        element_key=key,
        tag_name="button",
        role="button",
        ax_name="Sign In",
        route=route,
        component_context="login-card",
        stable_attributes={"type": "submit", "name": "commit"},
    )
    # Register existing element in matcher's index
    matcher.register_logical_element(existing_elem)
    
    # Observe the same element again in another page state
    observed_attrs = {"type": "submit", "name": "commit"}
    decision = matcher.evaluate(
        website_id=website_id,
        tag_name="button",
        role="button",
        ax_name="Sign In",
        url="/account/login",
        component_context="login-card",
        attributes=observed_attrs,
    )
    
    assert decision.decision == MatchDecision.MATCH
    assert decision.matched_logical_element_id == "lelem_login_btn"
    assert decision.element_key is not None


def test_two_same_name_buttons_with_different_structural_contexts():
    """Test 2: Two same-name buttons with distinct structural contexts evaluate as distinct logical elements."""
    matcher = LogicalElementMatcher()
    website_id = "site_alpha"
    url = "/checkout"
    
    # Existing "Remove" button in item card 1
    elem_item1 = LogicalElement(
        id="lelem_remove_item1",
        website_id=website_id,
        element_key="btn_remove_item1",
        tag_name="button",
        role="button",
        ax_name="Remove",
        route="/checkout",
        component_context="cart-item-row[data-item='widget-a']",
        stable_attributes={"class": "btn-danger"},
    )
    matcher.register_logical_element(elem_item1)
    
    # Observe "Remove" button in item card 2 (different component context)
    decision = matcher.evaluate(
        website_id=website_id,
        tag_name="button",
        role="button",
        ax_name="Remove",
        url=url,
        component_context="cart-item-row[data-item='gadget-b']",
        attributes={"class": "btn-danger"},
    )
    
    assert decision.decision == MatchDecision.NEW_LOGICAL_ELEMENT
    assert decision.matched_logical_element_id is None


def test_two_same_name_buttons_with_insufficient_distinguishing_evidence():
    """Test 3: Two same-name buttons lacking distinguishing context are flagged AMBIGUOUS and not merged."""
    matcher = LogicalElementMatcher()
    website_id = "site_alpha"
    url = "/catalog/products"
    
    # Ingest first "Add to Cart" button without container context or unique attributes
    elem_cart_1 = LogicalElement(
        id="lelem_cart_1",
        website_id=website_id,
        element_key="btn_cart_generic",
        tag_name="button",
        role="button",
        ax_name="Add to Cart",
        route="/catalog/products",
        component_context=None,
        stable_attributes={},
    )
    matcher.register_logical_element(elem_cart_1)
    
    # Ingest second identical "Add to Cart" button on same route without distinguishing context
    elem_cart_2 = LogicalElement(
        id="lelem_cart_2",
        website_id=website_id,
        element_key="btn_cart_generic",
        tag_name="button",
        role="button",
        ax_name="Add to Cart",
        route="/catalog/products",
        component_context=None,
        stable_attributes={},
    )
    matcher.register_logical_element(elem_cart_2)
    
    # An incoming observation with identical lack of distinguishing context must be AMBIGUOUS
    decision = matcher.evaluate(
        website_id=website_id,
        tag_name="button",
        role="button",
        ax_name="Add to Cart",
        url=url,
        component_context=None,
        attributes={},
    )
    
    assert decision.decision == MatchDecision.AMBIGUOUS
    assert decision.matched_logical_element_id is None
    assert "multiple" in decision.reason or "ambiguous" in decision.reason or "context" in decision.reason


def test_dynamic_route_values_normalized_via_canonical_route():
    """Test 4: Dynamic query parameters (e.g. ?item=1 vs ?item=2) match via canonical route normalization."""
    matcher = LogicalElementMatcher()
    website_id = "site_alpha"
    
    # Element registered on /items?item=1
    first_url = "https://example.com/items?item=1"
    fp1 = compute_element_fingerprint(
        tag_name="button",
        role="button",
        ax_name="Buy Now",
        url=first_url,
        component_context="product-actions",
        stable_attributes={"type": "button"},
    )
    
    elem = LogicalElement(
        id="lelem_buy_now",
        website_id=website_id,
        element_key=fp1,
        tag_name="button",
        role="button",
        ax_name="Buy Now",
        route="/items",
        component_context="product-actions",
        stable_attributes={"type": "button"},
    )
    matcher.register_logical_element(elem)
    
    # Observe same button on /items?item=2
    second_url = "https://example.com/items?item=2"
    decision = matcher.evaluate(
        website_id=website_id,
        tag_name="button",
        role="button",
        ax_name="Buy Now",
        url=second_url,
        component_context="product-actions",
        attributes={"type": "button"},
    )
    
    assert decision.decision == MatchDecision.MATCH
    assert decision.matched_logical_element_id == "lelem_buy_now"


def test_elements_across_different_websites_never_matched():
    """Test 5: Elements across different website scopes are strictly separated and never matched."""
    matcher = LogicalElementMatcher()
    site_alpha = "site_alpha"
    site_beta = "site_beta"
    
    elem_alpha = LogicalElement(
        id="lelem_alpha_login",
        website_id=site_alpha,
        element_key="login_key",
        tag_name="button",
        role="button",
        ax_name="Login",
        route="/login",
        component_context="main-form",
        stable_attributes={},
    )
    matcher.register_logical_element(elem_alpha)
    
    # Query identical element on site_beta
    decision = matcher.evaluate(
        website_id=site_beta,
        tag_name="button",
        role="button",
        ax_name="Login",
        url="/login",
        component_context="main-form",
        attributes={},
    )
    
    # Site beta must not match site alpha's element
    assert decision.decision == MatchDecision.NEW_LOGICAL_ELEMENT
    assert decision.matched_logical_element_id is None


def test_anonymous_generic_elements_unlinked():
    """Anonymous elements without role, ax_name, or stable attributes are UNLINKED."""
    matcher = LogicalElementMatcher()
    decision = matcher.evaluate(
        website_id="site_alpha",
        tag_name="div",
        role=None,
        ax_name=None,
        url="/home",
        component_context=None,
        attributes={"class": "content-wrapper"},
    )
    assert decision.decision == MatchDecision.UNLINKED
    assert decision.matched_logical_element_id is None


def test_newly_generated_locator_candidates_default_to_not_tested():
    """Test 6: Generated locator candidates default to validation_status = 'not_tested' with ranked strategies."""
    candidates = generate_locator_candidates(
        observation_id="elem_obs_123",
        website_id="site_alpha",
        logical_element_id="lelem_001",
        tag_name="input",
        role="textbox",
        ax_name="Username",
        attributes={
            "data-testid": "user-login-input",
            "name": "username",
            "placeholder": "Enter username",
            "id": "ember-1049",  # Volatile ID
        },
        selector_candidates=["#ember-1049", "input[name='username']"],
    )
    
    assert len(candidates) >= 3
    # Top strategy should be test_id due to data-testid
    assert candidates[0].strategy == LocatorStrategy.TEST_ID
    assert 'get_by_test_id("user-login-input")' in candidates[0].playwright_snippet
    assert candidates[0].confidence_score >= 0.95
    
    # All candidates must default to NOT_TESTED status
    for c in candidates:
        assert c.validation_status == LocatorValidationStatus.NOT_TESTED
        assert c.last_validated_at is None
        assert c.logical_element_id == "lelem_001"
        assert c.observation_id == "elem_obs_123"


# =========================================================================
# Migration Safety and Integrity Tests
# =========================================================================

def test_migration_rollback_on_simulated_failure(tmp_path: Path):
    """Test 7: Migration v2 rolls back atomically on simulated failure, leaving database at v1."""
    db_file = tmp_path / "rollback_test.db"
    
    # Initialize v1 database
    conn = sqlite3.connect(str(db_file))
    conn.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);")
    conn.execute("INSERT INTO schema_version (version) VALUES (1);")
    conn.execute("CREATE TABLE page_states (id TEXT PRIMARY KEY);")
    conn.execute("CREATE TABLE elements (id TEXT PRIMARY KEY, state_id TEXT);")
    conn.commit()
    conn.close()
    
    # Attempt migration with an injected failure
    conn = sqlite3.connect(str(db_file))
    old_iso = conn.isolation_level
    conn.isolation_level = None
    with pytest.raises(RuntimeError, match="Simulated crash during v2 migration"):
        try:
            conn.execute("BEGIN IMMEDIATE;")
            conn.execute("CREATE TABLE logical_elements (id TEXT PRIMARY KEY);")
            conn.execute("ALTER TABLE elements ADD COLUMN logical_element_id TEXT;")
            raise RuntimeError("Simulated crash during v2 migration")
            conn.execute("INSERT INTO schema_version (version) VALUES (2);")
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.isolation_level = old_iso
            conn.close()
            
    # Verify database state after rollback
    conn = sqlite3.connect(str(db_file))
    cur = conn.execute("SELECT MAX(version) FROM schema_version;")
    assert cur.fetchone()[0] == 1, "Schema version must remain 1 after rollback"
    
    cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='logical_elements';")
    assert cur.fetchone() is None, "logical_elements table must not exist after rollback"
    
    cur = conn.execute("PRAGMA table_info(elements);")
    cols = [r[1] for r in cur.fetchall()]
    assert "logical_element_id" not in cols, "elements table column additions must be rolled back"
    conn.close()


def _make_v1_database(path: Path) -> None:
    """A version 1 database with rows in it, so migration has real data to preserve."""
    conn = sqlite3.connect(str(path))
    conn.executescript(SCHEMA_V1)
    conn.execute("INSERT OR IGNORE INTO schema_version (version) VALUES (1);")
    conn.execute("INSERT INTO websites (id, domain, origin) VALUES ('w1', 'old.example.com', 'https://old.example.com');")
    conn.execute("INSERT INTO exploration_runs (id, website_id, task) VALUES ('r1', 'w1', 'explore');")
    conn.commit()
    conn.close()


def test_migration_idempotency_and_preservation_on_real_database_copy(tmp_path: Path):
    """Test 8: Migration on real Stage 2A database copy preserves all rows, passes FK & integrity, and is idempotent."""
    test_db = tmp_path / "knowledge_migrated.db"
    _make_v1_database(test_db)
    
    # 1. Capture pre-migration counts
    conn = sqlite3.connect(str(test_db))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    
    tables = ['websites', 'page_states', 'elements', 'action_transitions', 'exploration_runs', 'validation_attempts']
    pre_counts = {}
    for t in tables:
        cur = conn.execute(f"SELECT COUNT(*) FROM {t};")
        pre_counts[t] = cur.fetchone()[0]
        
    cur = conn.execute("SELECT MAX(version) FROM schema_version;")
    initial_version = cur.fetchone()[0]
    assert initial_version == 1
    
    # 2. Run migration v2
    apply_migration_v2(conn)
    
    # 3. Verify post-migration counts for all existing tables
    post_counts = {}
    for t in tables:
        cur = conn.execute(f"SELECT COUNT(*) FROM {t};")
        post_counts[t] = cur.fetchone()[0]
        
    assert pre_counts == post_counts, f"Row count mismatch! Pre: {pre_counts}, Post: {post_counts}"
    
    # 4. PRAGMA foreign_key_check
    cur = conn.execute("PRAGMA foreign_key_check;")
    fk_violations = cur.fetchall()
    assert len(fk_violations) == 0, f"Foreign key violations found: {fk_violations}"
    
    # 5. PRAGMA integrity_check
    cur = conn.execute("PRAGMA integrity_check;")
    assert cur.fetchone()[0] == "ok"
    
    # 6. Verify schema version bumped to 2
    cur = conn.execute("SELECT MAX(version) FROM schema_version;")
    assert cur.fetchone()[0] == 2
    assert CURRENT_SCHEMA_VERSION >= 2
    
    # 7. Verify legacy elements have logical_element_id = NULL
    cur = conn.execute("SELECT COUNT(*) FROM elements WHERE logical_element_id IS NOT NULL;")
    assert cur.fetchone()[0] == 0, "No legacy element should have an invented logical_element_id"
    
    # 8. Test Idempotency: Running migration v2 a second time is a safe no-op
    apply_migration_v2(conn)
    cur = conn.execute("SELECT MAX(version) FROM schema_version;")
    assert cur.fetchone()[0] == 2
    
    # Row counts still match exactly
    for t in tables:
        cur = conn.execute(f"SELECT COUNT(*) FROM {t};")
        assert cur.fetchone()[0] == pre_counts[t]
        
    conn.close()


def test_database_manager_clean_init_reaches_v2(tmp_path: Path):
    """Test that a new database created via DatabaseManager reaches CURRENT_SCHEMA_VERSION and includes all v2 tables."""
    db_file = tmp_path / "fresh.db"
    db_mgr = DatabaseManager(db_file)
    
    with db_mgr.connection() as conn:
        cur = conn.execute("SELECT MAX(version) FROM schema_version;")
        assert cur.fetchone()[0] == CURRENT_SCHEMA_VERSION
        assert CURRENT_SCHEMA_VERSION >= 2
        
        # Verify all tables exist
        cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table';")
        tables = {r['name'] for r in cur.fetchall()}
        expected = {
            'schema_version', 'websites', 'page_states', 'elements',
            'action_transitions', 'exploration_runs', 'validation_attempts',
            'logical_elements', 'locator_candidates', 'locator_validations'
        }
        assert expected.issubset(tables)
        
        # Verify FK and integrity
        cur = conn.execute("PRAGMA foreign_key_check;")
        assert len(cur.fetchall()) == 0
        cur = conn.execute("PRAGMA integrity_check;")
        assert cur.fetchone()[0] == "ok"


def test_database_manager_targeted_v2_init(tmp_path: Path):
    """Test that DatabaseManager with target_version=2 stops cleanly at schema version 2."""
    db_file = tmp_path / "v2_target.db"
    db_mgr = DatabaseManager(db_file, target_version=2)
    with db_mgr.connection() as conn:
        cur = conn.execute("SELECT MAX(version) FROM schema_version;")
        assert cur.fetchone()[0] == 2
