import json
import sqlite3
import pytest
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from browser_use.browser.session import BrowserSession
from browser_use.exploration.planner import CandidateActionQueue, HybridExplorationPlanner
from browser_use.exploration.preconditions import (
    ElementPrecondition,
    PreconditionValidationResult,
    PreconditionValidationStatus,
    PreconditionValidator,
    ReplayPreconditions,
    UIContextPrecondition,
    extract_preconditions_from_source,
)
from browser_use.exploration.replay import WorkflowReplayResult, WorkflowReplayService
from browser_use.exploration.safety import ExplorationSafetyGate, SafetyDecisionStatus
from browser_use.exploration.state_engine import StateEngine
from browser_use.exploration.state_identity import (
    CanonicalStateIdentity,
    CanonicalStateIdentityBuilder,
    StateEquivalenceDecisionStatus,
    StateEquivalenceEvaluator,
    strip_volatile_text,
)
from browser_use.exploration.validator import OutcomeValidator
from browser_use.exploration.views import CandidateAction, ValidationOutcome
from browser_use.knowledge.db import DatabaseManager
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import ActionTransition, PageState, ValidationStatus


# ============================================================================
# Fixtures
# ============================================================================

@pytest.fixture
def temp_store(tmp_path):
    return WebsiteKnowledgeStore(storage_dir=tmp_path / "knowledge_phase6", enable_vector=False)


@pytest.fixture
def state_engine(temp_store):
    return StateEngine(knowledge_store=temp_store)


@pytest.fixture
def replay_service(temp_store, state_engine):
    from browser_use.exploration.safety import DomainPolicyConfig
    policy = DomainPolicyConfig(
        authorized_hostnames=["example.com"],
        block_consequential_actions=True,
    )
    safety = ExplorationSafetyGate(policy=policy)
    return WorkflowReplayService(
        knowledge_store=temp_store,
        state_engine=state_engine,
        safety_gate=safety,
    )


# ============================================================================
# Test Cases 1-20
# ============================================================================

def test_1_equivalent_observations_produce_same_canonical_identity():
    """Requirement 1: Equivalent observations produce the same canonical identity."""
    obs1 = {
        "url": "https://example.com/products?sort=name",
        "title": "Products Catalog",
        "interactive_elements": [
            {"tag_name": "button", "role": "button", "ax_name": "Filter by Price", "selector_candidates": ["button#filter"]},
            {"tag_name": "a", "role": "link", "ax_name": "Next Page", "selector_candidates": ["a.next"]},
        ],
        "landmarks": ["main", "nav"],
    }
    obs2 = {
        "url": "https://example.com/products?sort=name",
        "title": "Products Catalog",
        "interactive_elements": [
            {"tag_name": "button", "role": "button", "ax_name": "Filter by Price", "selector_candidates": ["button#filter"]},
            {"tag_name": "a", "role": "link", "ax_name": "Next Page", "selector_candidates": ["a.next"]},
        ],
        "landmarks": ["main", "nav"],
    }
    id1 = CanonicalStateIdentityBuilder.build(**obs1)
    id2 = CanonicalStateIdentityBuilder.build(**obs2)

    assert id1.canonical_id == id2.canonical_id
    assert id1.canonical_fingerprint == id2.canonical_fingerprint
    decision = StateEquivalenceEvaluator.evaluate(id1, id2)
    assert decision.status == StateEquivalenceDecisionStatus.EQUIVALENT
    assert decision.is_equivalent is True


def test_2_clock_or_timestamp_changes_do_not_create_duplicate_logical_states():
    """Requirement 2: Clock or timestamp changes do not create duplicate logical states."""
    obs_morning = {
        "url": "https://example.com/dashboard?utm_source=newsletter&_t=1690000000",
        "title": "Dashboard - Last updated at 09:30 AM",
        "interactive_elements": [
            {"tag_name": "button", "role": "button", "ax_name": "Refresh Data", "text_content": "Refresh Data (10:15:30 AM)", "selector_candidates": ["button#refresh"]},
        ],
        "text_corpus": ["Current server time: 2026-10-25T09:30:00Z", "Session: 123e4567-e89b-12d3-a456-426614174000"],
    }
    obs_afternoon = {
        "url": "https://example.com/dashboard?utm_source=twitter&_t=1690050000",
        "title": "Dashboard - Last updated at 02:45 PM",
        "interactive_elements": [
            {"tag_name": "button", "role": "button", "ax_name": "Refresh Data", "text_content": "Refresh Data (03:22:15 PM)", "selector_candidates": ["button#refresh"]},
        ],
        "text_corpus": ["Current server time: 2026-10-25T14:45:00Z", "Session: 987fcdeb-51a2-43f7-9abc-def012345678"],
    }

    id_morning = CanonicalStateIdentityBuilder.build(**obs_morning)
    id_afternoon = CanonicalStateIdentityBuilder.build(**obs_afternoon)

    assert id_morning.canonical_id == id_afternoon.canonical_id
    decision = StateEquivalenceEvaluator.evaluate(id_morning, id_afternoon)
    assert decision.is_equivalent is True
    assert decision.reason_code == "EQUIVALENT_CANONICAL_MATCH"


def test_3_open_and_closed_menu_states_are_distinct():
    """Requirement 3: Open and closed menu states on the same URL are distinct."""
    obs_closed = {
        "url": "https://example.com/app",
        "title": "Main Application",
        "interactive_elements": [
            {"tag_name": "button", "role": "button", "ax_name": "User Profile Menu", "attributes": {"aria-expanded": "false"}, "selector_candidates": ["button#profile"]},
        ],
    }
    obs_open = {
        "url": "https://example.com/app",
        "title": "Main Application",
        "interactive_elements": [
            {"tag_name": "button", "role": "button", "ax_name": "User Profile Menu", "attributes": {"aria-expanded": "true"}, "selector_candidates": ["button#profile"]},
            {"tag_name": "a", "role": "menuitem", "ax_name": "Account Settings", "selector_candidates": ["a#settings"]},
            {"tag_name": "a", "role": "menuitem", "ax_name": "Sign Out", "selector_candidates": ["a#signout"]},
        ],
    }

    id_closed = CanonicalStateIdentityBuilder.build(**obs_closed)
    id_open = CanonicalStateIdentityBuilder.build(**obs_open)

    assert id_closed.canonical_id != id_open.canonical_id
    decision = StateEquivalenceEvaluator.evaluate(id_closed, id_open)
    assert decision.is_equivalent is False
    assert decision.status == StateEquivalenceDecisionStatus.DISTINCT
    assert "expanded_elements" in decision.differing_attributes or "element_signature" in decision.differing_attributes


def test_4_different_dialogs_or_tabs_are_represented_distinctly():
    """Requirement 4: Different dialogs or tabs are represented distinctly."""
    obs_tab_a = {
        "url": "https://example.com/settings",
        "title": "Settings",
        "interactive_elements": [
            {"tag_name": "button", "role": "tab", "ax_name": "Profile Tab", "attributes": {"aria-selected": "true"}, "selector_candidates": ["button#tab-profile"]},
            {"tag_name": "button", "role": "tab", "ax_name": "Security Tab", "attributes": {"aria-selected": "false"}, "selector_candidates": ["button#tab-sec"]},
        ],
    }
    obs_tab_b = {
        "url": "https://example.com/settings",
        "title": "Settings",
        "interactive_elements": [
            {"tag_name": "button", "role": "tab", "ax_name": "Profile Tab", "attributes": {"aria-selected": "false"}, "selector_candidates": ["button#tab-profile"]},
            {"tag_name": "button", "role": "tab", "ax_name": "Security Tab", "attributes": {"aria-selected": "true"}, "selector_candidates": ["button#tab-sec"]},
        ],
    }

    id_a = CanonicalStateIdentityBuilder.build(**obs_tab_a)
    id_b = CanonicalStateIdentityBuilder.build(**obs_tab_b)

    assert id_a.canonical_id != id_b.canonical_id
    decision = StateEquivalenceEvaluator.evaluate(id_a, id_b)
    assert decision.is_equivalent is False
    assert decision.reason_code == "TAB_STATE_DIFFERENCE"


def test_5_same_url_different_meaningful_content_not_merged():
    """Requirement 5: Same URL with different meaningful content is not automatically merged."""
    obs_feed_a = {
        "url": "https://example.com/news",
        "title": "Breaking News - Morning Edition",
        "interactive_elements": [
            {"tag_name": "a", "role": "link", "ax_name": "Space Mission Launched", "selector_candidates": ["a#article-1"]},
        ],
    }
    obs_feed_b = {
        "url": "https://example.com/news",
        "title": "Breaking News - Evening Edition",
        "interactive_elements": [
            {"tag_name": "a", "role": "link", "ax_name": "Global Climate Accord Signed", "selector_candidates": ["a#article-2"]},
        ],
    }

    id_a = CanonicalStateIdentityBuilder.build(**obs_feed_a)
    id_b = CanonicalStateIdentityBuilder.build(**obs_feed_b)

    assert id_a.canonical_id != id_b.canonical_id
    decision = StateEquivalenceEvaluator.evaluate(id_a, id_b)
    assert decision.is_equivalent is False
    assert decision.status == StateEquivalenceDecisionStatus.DISTINCT


def test_6_missing_evidence_produces_ambiguous_decision():
    """Requirement 6: Missing evidence produces an ambiguous identity decision."""
    obs_valid = {
        "url": "https://example.com/home",
        "title": "Home",
        "interactive_elements": [{"tag_name": "button", "ax_name": "Start"}],
    }
    id_valid = CanonicalStateIdentityBuilder.build(**obs_valid)

    # Empty observation or dict missing required fields
    decision = StateEquivalenceEvaluator.evaluate(id_valid, None)
    assert decision.status == StateEquivalenceDecisionStatus.INSUFFICIENT_EVIDENCE
    assert decision.is_equivalent is False
    assert decision.reason_code == "MISSING_OBSERVATION_DATA"


def test_7_canonicalization_is_deterministic():
    """Requirement 7: Canonicalization is completely deterministic across repeated evaluations."""
    obs = {
        "url": "https://example.com/complex?b=2&a=1&utm_medium=email",
        "title": "Deterministic Test Page",
        "interactive_elements": [
            {"tag_name": "button", "role": "button", "ax_name": "Submit", "selector_candidates": ["#btn-submit"]},
            {"tag_name": "input", "role": "textbox", "ax_name": "Email", "selector_candidates": ["input[name='email']"]},
        ],
        "landmarks": ["main", "nav", "footer"],
    }
    reference_id = CanonicalStateIdentityBuilder.build(**obs).canonical_id
    for _ in range(50):
        current_id = CanonicalStateIdentityBuilder.build(**obs).canonical_id
        assert current_id == reference_id


def test_8_candidate_deduplication_uses_canonical_state_identity():
    """Requirement 8: Candidate deduplication uses canonical state identity correctly."""
    queue = CandidateActionQueue()

    # Two actions targeting the same logical element on two separate state observations with the SAME canonical_id
    cand1 = CandidateAction(
        source_state_id="state_uuid_1",
        source_canonical_id="canonical_hash_abc",
        action_type="click",
        target_element_id="btn_1",
        label="Accept Cookies",
    )
    cand2 = CandidateAction(
        source_state_id="state_uuid_2",  # Different physical state row ID
        source_canonical_id="canonical_hash_abc",  # Same canonical ID
        action_type="click",
        target_element_id="btn_1",
        label="Accept Cookies",
    )

    added1 = queue.enqueue([cand1])
    assert added1 == 1
    added2 = queue.enqueue([cand2])
    assert added2 == 0  # Deduplicated because source_canonical_id and action signature match!
    assert len(queue._queue) == 1


@pytest.mark.asyncio
async def test_9_replay_succeeds_when_all_preconditions_match(temp_store, replay_service):
    """Requirement 9: Replay succeeds when all preconditions match."""
    site = temp_store.get_or_create_website("https://example.com")
    s1 = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/step1",
        title="Step 1 Form",
        interactive_elements=[{"tag_name": "button", "role": "button", "ax_name": "Continue to Step 2", "selector_candidates": ["button#next"]}],
    )
    s2 = temp_store.record_page_state(
        website_id=site.id,
        url="https://example.com/step2",
        title="Step 2 Form",
        interactive_elements=[{"tag_name": "button", "role": "button", "ax_name": "Finish", "selector_candidates": ["button#finish"]}],
    )

    preconditions = ReplayPreconditions(
        source_canonical_id=s1.canonical_id,
        source_route="/step1",
        action_type="click",
        target_element=ElementPrecondition(
            tag_name="button",
            role="button",
            ax_name="Continue to Step 2",
            selector_candidates=["button#next"],
        ),
    )

    trans = temp_store.record_action_transition(
        source_state_id=s1.id,
        action_type="click",
        action_params={"selector": "button#next", "ax_name": "Continue to Step 2"},
        target_state_id=s2.id,
        preconditions=preconditions.model_dump(),
    )

    mock_browser = MagicMock()
    mock_browser.execute_action = AsyncMock(return_value=True)

    states = [
        {"url": "https://example.com/step1", "title": "Step 1 Form", "interactive_elements": [{"tag_name": "button", "role": "button", "ax_name": "Continue to Step 2", "selector_candidates": ["button#next"]}]},
        {"url": "https://example.com/step2", "title": "Step 2 Form", "interactive_elements": [{"tag_name": "button", "role": "button", "ax_name": "Finish", "selector_candidates": ["button#finish"]}]},
    ]
    state_iter = iter(states)
    async def get_state():
        return next(state_iter, states[-1])

    result = await replay_service.replay_workflow(mock_browser, [trans], get_state)
    assert result.success is True
    assert result.steps_executed == 1
    assert result.failure_reason is None


@pytest.mark.asyncio
async def test_10_replay_rejected_when_source_state_differs(temp_store, replay_service):
    """Requirement 10: Replay is rejected when the source state / route differs."""
    site = temp_store.get_or_create_website("https://example.com")
    s1 = temp_store.record_page_state(site.id, "https://example.com/page-a", "Page A", [])
    trans = temp_store.record_action_transition(
        source_state_id=s1.id,
        action_type="click",
        action_params={"selector": "button#submit"},
        preconditions=ReplayPreconditions(
            source_route="/page-a",
            action_type="click",
            target_element=ElementPrecondition(selector_candidates=["button#submit"]),
        ).model_dump(),
    )

    mock_browser = MagicMock()
    # Live browser is on /page-b instead of /page-a
    async def get_state():
        return {"url": "https://example.com/page-b", "title": "Page B", "interactive_elements": [{"selector_candidates": ["button#submit"]}]}

    result = await replay_service.replay_workflow(mock_browser, [trans], get_state)
    assert result.success is False
    assert result.steps_executed == 0
    assert "source_state_mismatch" in (result.failure_reason or "").lower() or "route_mismatch" in (result.failure_reason or "").lower()


@pytest.mark.asyncio
async def test_11_replay_rejected_when_target_element_missing(temp_store, replay_service):
    """Requirement 11: Replay is rejected when the target element is missing."""
    site = temp_store.get_or_create_website("https://example.com")
    s1 = temp_store.record_page_state(site.id, "https://example.com/login", "Login", [])
    trans = temp_store.record_action_transition(
        source_state_id=s1.id,
        action_type="click",
        action_params={"selector": "button#btn-login"},
        preconditions=ReplayPreconditions(
            source_route="/login",
            action_type="click",
            target_element=ElementPrecondition(
                tag_name="button",
                ax_name="Log In",
                selector_candidates=["button#btn-login"],
            ),
        ).model_dump(),
    )

    mock_browser = MagicMock()
    # Button is missing from live DOM
    async def get_state():
        return {"url": "https://example.com/login", "title": "Login", "interactive_elements": []}

    result = await replay_service.replay_workflow(mock_browser, [trans], get_state)
    assert result.success is False
    assert "target_not_found" in (result.failure_reason or "").lower()


@pytest.mark.asyncio
async def test_12_replay_rejected_when_target_is_ambiguous(temp_store, replay_service):
    """Requirement 12: Replay is rejected when multiple elements match target ambiguously."""
    site = temp_store.get_or_create_website("https://example.com")
    s1 = temp_store.record_page_state(site.id, "https://example.com/items", "Items", [])
    trans = temp_store.record_action_transition(
        source_state_id=s1.id,
        action_type="click",
        action_params={"ax_name": "Delete Item"},
        preconditions=ReplayPreconditions(
            source_route="/items",
            action_type="click",
            target_element=ElementPrecondition(
                tag_name="button",
                ax_name="Delete Item",
                selector_candidates=["button.delete-btn"],
            ),
        ).model_dump(),
    )

    mock_browser = MagicMock()
    # Two identical buttons exist on live DOM without unique disambiguation
    async def get_state():
        return {
            "url": "https://example.com/items",
            "title": "Items",
            "interactive_elements": [
                {"id": "elem_1", "tag_name": "button", "ax_name": "Delete Item", "selector_candidates": ["button.delete-btn"]},
                {"id": "elem_2", "tag_name": "button", "ax_name": "Delete Item", "selector_candidates": ["button.delete-btn"]},
            ],
        }

    result = await replay_service.replay_workflow(mock_browser, [trans], get_state)
    assert result.success is False
    assert "target_ambiguous" in (result.failure_reason or "").lower()


def test_13_replay_deferred_when_required_evidence_insufficient():
    """Requirement 13: Replay is deferred when required evidence is insufficient."""
    res = PreconditionValidator.validate(
        preconditions_data={"action_type": "click"},
        current_live_state=None,  # Missing observation
    )
    assert res.is_satisfied is False
    assert res.status == PreconditionValidationStatus.INSUFFICIENT_EVIDENCE
    assert res.reason_code == "MISSING_LIVE_STATE"


@pytest.mark.asyncio
async def test_14_historical_transitions_without_preconditions_compatibility_policy(temp_store, replay_service):
    """Requirement 14: Historical transitions without preconditions follow conservative compatibility policy."""
    site = temp_store.get_or_create_website("https://example.com")
    s1 = temp_store.record_page_state(
        site.id, "https://example.com/legacy", "Legacy Page",
        [{"tag_name": "button", "ax_name": "Proceed", "selector_candidates": ["button#legacy-proceed"]}],
    )
    # Transition recorded in old format with empty preconditions dict
    trans = temp_store.record_action_transition(
        source_state_id=s1.id,
        action_type="click",
        action_params={"selector": "button#legacy-proceed", "ax_name": "Proceed"},
        preconditions={},
    )

    mock_browser = MagicMock()
    mock_browser.execute_action = AsyncMock(return_value=True)

    states = [
        {"url": "https://example.com/legacy", "title": "Legacy Page", "interactive_elements": [{"tag_name": "button", "ax_name": "Proceed", "selector_candidates": ["button#legacy-proceed"]}]},
        {"url": "https://example.com/next", "title": "Next Page", "interactive_elements": []},
    ]
    state_iter = iter(states)
    async def get_state():
        return next(state_iter, states[-1])

    result = await replay_service.replay_workflow(mock_browser, [trans], get_state)
    assert result.success is True
    assert result.steps_executed == 1
    assert trans.precondition_status == PreconditionValidationStatus.HISTORICAL_COMPATIBILITY_ALLOWED.value


@pytest.mark.asyncio
async def test_15_safety_checks_remain_active_during_replay(temp_store, replay_service):
    """Requirement 15: Safety checks remain active and block replay of consequential actions."""
    site = temp_store.get_or_create_website("https://example.com")
    s1 = temp_store.record_page_state(site.id, "https://example.com/billing", "Billing", [])
    # Consequential action: "pay"
    trans = temp_store.record_action_transition(
        source_state_id=s1.id,
        action_type="click",
        action_params={"selector": "button#btn-pay", "ax_name": "Pay Now $500"},
        preconditions=ReplayPreconditions(
            source_route="/billing",
            action_type="click",
            target_element=ElementPrecondition(
                tag_name="button",
                ax_name="Pay Now $500",
                selector_candidates=["button#btn-pay"],
            ),
        ).model_dump(),
    )

    mock_browser = MagicMock()
    async def get_state():
        return {
            "url": "https://example.com/billing",
            "title": "Billing",
            "interactive_elements": [{"tag_name": "button", "ax_name": "Pay Now $500", "selector_candidates": ["button#btn-pay"]}],
        }

    result = await replay_service.replay_workflow(mock_browser, [trans], get_state)
    assert result.success is False
    assert "safety" in (result.failure_reason or "").lower()
    assert result.precondition_status == PreconditionValidationStatus.SAFETY_BLOCKED.value


@pytest.mark.asyncio
async def test_16_phase5_validation_runs_after_replayed_actions(temp_store, replay_service):
    """Requirement 16: Phase 5 outcome validation runs after replayed actions and stores validation attempt."""
    site = temp_store.get_or_create_website("https://example.com")
    s1 = temp_store.record_page_state(
        site.id, "https://example.com/menu", "Home",
        [{"tag_name": "button", "ax_name": "Open Menu", "selector_candidates": ["button#menu-btn"]}],
    )
    trans = temp_store.record_action_transition(
        source_state_id=s1.id,
        action_type="click",
        action_params={"selector": "button#menu-btn", "ax_name": "Open Menu"},
        expected_outcome="Menu expansion with visible options",
        preconditions=ReplayPreconditions(
            source_route="/menu",
            action_type="click",
            target_element=ElementPrecondition(
                tag_name="button",
                ax_name="Open Menu",
                selector_candidates=["button#menu-btn"],
            ),
        ).model_dump(),
    )

    mock_browser = MagicMock()
    mock_browser.execute_action = AsyncMock(return_value=True)

    # Post state has 2 new menuitems
    states = [
        {"url": "https://example.com/menu", "title": "Home", "interactive_elements": [{"tag_name": "button", "ax_name": "Open Menu", "selector_candidates": ["button#menu-btn"]}]},
        {
            "url": "https://example.com/menu",
            "title": "Home",
            "interactive_elements": [
                {"tag_name": "button", "ax_name": "Open Menu", "selector_candidates": ["button#menu-btn"]},
                {"tag_name": "a", "role": "menuitem", "ax_name": "Profile", "selector_candidates": ["a#p"]},
                {"tag_name": "a", "role": "menuitem", "ax_name": "Settings", "selector_candidates": ["a#s"]},
            ],
        },
    ]
    state_iter = iter(states)
    async def get_state():
        return next(state_iter, states[-1])

    result = await replay_service.replay_workflow(mock_browser, [trans], get_state)
    assert result.success is True

    # Confirm validation attempt was recorded in database
    attempts = temp_store.get_validation_attempts(transition_id=trans.id)
    assert len(attempts) >= 1
    assert attempts[0]["outcome"] == ValidationOutcome.OUTCOME_SUPPORTED.value


def test_17_existing_databases_migrate_without_losing_records(tmp_path):
    """Requirement 17: Existing legacy databases migrate without losing records."""
    legacy_db_file = tmp_path / "legacy_schema.db"
    
    # 1. Create legacy database without Phase 6 columns
    legacy_dir = tmp_path / "legacy_store"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    legacy_db_file = legacy_dir / "knowledge.db"

    conn = sqlite3.connect(str(legacy_db_file))
    conn.execute("CREATE TABLE websites (id TEXT PRIMARY KEY, domain TEXT, origin TEXT, environment TEXT, created_at TIMESTAMP, updated_at TIMESTAMP);")
    conn.execute("""
        CREATE TABLE page_states (
            id TEXT PRIMARY KEY, website_id TEXT NOT NULL, url_route TEXT NOT NULL,
            url_full TEXT NOT NULL, title TEXT DEFAULT '', structural_hash TEXT NOT NULL,
            content_hash TEXT NOT NULL, snapshot_path TEXT, created_at TIMESTAMP,
            last_seen_at TIMESTAMP, visit_count INTEGER DEFAULT 1
        );
    """)
    conn.execute("""
        CREATE TABLE action_transitions (
            id TEXT PRIMARY KEY, source_state_id TEXT NOT NULL, target_state_id TEXT,
            action_type TEXT NOT NULL, action_params_json TEXT NOT NULL DEFAULT '{}',
            target_element_id TEXT, tab_id TEXT, target_tab_id TEXT, validation_status TEXT NOT NULL DEFAULT 'validated',
            success_count INTEGER DEFAULT 1, failure_count INTEGER DEFAULT 0, last_error TEXT,
            preconditions_json TEXT NOT NULL DEFAULT '{}', expected_outcome TEXT,
            created_at TIMESTAMP, last_tested_at TIMESTAMP
        );
    """)
    conn.execute("INSERT INTO websites VALUES ('w1', 'example.com', 'https://example.com', 'production', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP);")
    conn.execute("INSERT INTO page_states VALUES ('s1', 'w1', '/', 'https://example.com', 'Home', 'hash123', 'content123', NULL, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 1);")
    conn.execute("INSERT INTO action_transitions VALUES ('t1', 's1', NULL, 'click', '{}', 'elem1', NULL, NULL, 'validated', 1, 0, NULL, '{}', 'none', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP);")
    conn.commit()
    conn.close()

    # 2. Open with DatabaseManager (triggers additive migrations)
    store = WebsiteKnowledgeStore(storage_dir=legacy_dir, enable_vector=False)

    # 3. Verify all historical records preserved
    state = store.get_state_by_id("s1")
    assert state is not None
    assert state.url_full == "https://example.com"
    assert state.canonical_id is None or isinstance(state.canonical_id, str)

    trans = store.get_transitions_from_state("s1")
    assert len(trans) == 1
    assert trans[0].id == "t1"
    assert trans[0].precondition_status == "unverified"


def test_18_existing_historical_records_remain_readable(tmp_path):
    """Requirement 18: Historical records without the new columns remain fully readable."""
    store = WebsiteKnowledgeStore(storage_dir=tmp_path / "readable_store", enable_vector=False)
    site = store.get_or_create_website("https://example.com")

    # Insert a state and transition
    s1 = store.record_page_state(site.id, "https://example.com/test", "Test Title", [])
    t1 = store.record_action_transition(s1.id, "click", {"selector": "a.test"})

    # Fetch through store and direct SQL
    reloaded_state = store.get_state_by_id(s1.id)
    assert reloaded_state.id == s1.id
    assert reloaded_state.title == "Test Title"

    transitions = store.get_transitions_from_state(s1.id)
    assert len(transitions) == 1
    assert transitions[0].action_type == "click"
    assert transitions[0].preconditions is not None


def test_19_state_and_transition_records_retain_evidence_provenance(temp_store, state_engine):
    """Requirement 19: State and transition records retain evidence provenance."""
    site, state = state_engine.observe({
        "url": "https://example.com/checkout",
        "title": "Checkout",
        "interactive_elements": [
            {"id": "btn_confirm", "tag_name": "button", "ax_name": "Confirm Order", "selector_candidates": ["button#confirm"]}
        ],
    })

    assert state.canonical_id is not None
    assert len(state.canonical_id) == 64  # SHA256 hex length
    assert state.ui_context_json is not None

    precond = extract_preconditions_from_source(
        source_canonical=CanonicalStateIdentityBuilder.build(
            url=state.url,
            title=state.title,
            interactive_elements=[{"tag_name": "button", "ax_name": "Confirm Order", "selector_candidates": ["button#confirm"]}],
        ),
        action_type="click",
        action_params={"selector": "button#confirm"},
        target_meta={"tag_name": "button", "ax_name": "Confirm Order", "selector_candidates": ["button#confirm"]},
        source_route=state.url_route,
    )

    trans = temp_store.record_action_transition(
        source_state_id=state.id,
        action_type="click",
        action_params={"selector": "button#confirm"},
        preconditions=precond.model_dump(),
    )

    assert trans.preconditions["source_canonical_id"] == state.canonical_id
    assert trans.preconditions["target_element"]["ax_name"] == "Confirm Order"


@pytest.mark.asyncio
async def test_20_phases_1_to_5_regression_integration(temp_store, state_engine, replay_service):
    """Requirement 20: Regression integration ensuring Phases 1-5 invariants remain preserved alongside Phase 6."""
    from browser_use.agent.service import Agent
    from browser_use.browser.views import BrowserStateSummary
    from browser_use.exploration.adapter import PersistentExplorationAgent
    from browser_use.exploration.views import ExplorationConfig

    # Verify PersistentExplorationAgent preserves 1-action invariant, safety, and canonical state
    config = ExplorationConfig(
        target_domain="example.com",
        allowed_hostnames=["example.com"],
        require_confirmation_for_consequential=True,
        disallowed_actions=["purchase", "submit"],
        max_actions_per_step=1,
    )
    agent = PersistentExplorationAgent(
        task="Explore catalog",
        config=config,
        knowledge_store=temp_store,
        llm=None,
    )

    assert agent.config.max_actions_per_step == 1
    assert agent.safety_gate is not None
    assert agent.validator is not None

    # Hostname safety gate
    assert agent.safety_gate.validate_url("https://example.com").decision == SafetyDecisionStatus.ALLOWED
    assert agent.safety_gate.validate_url("https://attacker-spoof.com").decision == SafetyDecisionStatus.BLOCKED

    # Consequential action safety check
    decision = agent.safety_gate.evaluate_action(action_type="purchase", action_params={"item": "gift"})
    assert decision.decision == SafetyDecisionStatus.BLOCKED
