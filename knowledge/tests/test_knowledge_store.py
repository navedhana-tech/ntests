import tempfile
from pathlib import Path

import pytest

from browser_use.knowledge.snapshot import sanitize_dict_data
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import ValidationStatus


@pytest.fixture
def temp_store():
    with tempfile.TemporaryDirectory() as tmpdir:
        store = WebsiteKnowledgeStore(storage_dir=tmpdir, enable_vector=False)
        yield store


def test_database_initialization(temp_store: WebsiteKnowledgeStore):
    with temp_store.db_manager.connection() as conn:
        cur = conn.execute("SELECT version FROM schema_version;")
        row = cur.fetchone()
        assert row is not None
        assert row[0] >= 1

        cur = conn.execute("PRAGMA foreign_keys;")
        assert cur.fetchone()[0] == 1


def test_website_identity_deduplication(temp_store: WebsiteKnowledgeStore):
    # Register production website
    site1 = temp_store.get_or_create_website("https://example.com/login", environment="production")
    assert site1.domain == "example.com"
    assert site1.origin == "https://example.com"

    # Same origin & env returns identical record
    site2 = temp_store.get_or_create_website("https://example.com/dashboard", environment="production")
    assert site1.id == site2.id

    # Staging env creates separate record
    site_staging = temp_store.get_or_create_website("https://example.com", environment="staging")
    assert site_staging.id != site1.id


def test_page_state_fingerprint_and_deduplication(temp_store: WebsiteKnowledgeStore):
    site = temp_store.get_or_create_website("https://test.com")

    elements = [
        {"tag_name": "button", "role": "button", "ax_name": "Submit", "selector_candidates": ["#submit"]},
        {"tag_name": "input", "role": "textbox", "ax_name": "Username", "selector_candidates": ["input[name='user']"]},
    ]

    state1 = temp_store.record_page_state(
        website_id=site.id,
        url="https://test.com/form",
        title="Form Page",
        interactive_elements=elements,
        landmarks=["main", "form"],
    )
    assert state1.visit_count == 1

    # Second observation with same structure increments visit_count and does not duplicate
    state2 = temp_store.record_page_state(
        website_id=site.id,
        url="https://test.com/form?session=xyz",
        title="Form Page",
        interactive_elements=elements,
        landmarks=["main", "form"],
    )
    assert state1.id == state2.id
    assert state2.visit_count == 2

    # Modified structure creates a distinct page state
    different_elements = [
        {"tag_name": "button", "role": "button", "ax_name": "Different", "selector_candidates": ["#diff"]}
    ]
    state3 = temp_store.record_page_state(
        website_id=site.id,
        url="https://test.com/form",
        title="Form Page",
        interactive_elements=different_elements,
        landmarks=["main"],
    )
    assert state3.id != state1.id
    assert state3.visit_count == 1


def test_elements_persistence_and_retrieval(temp_store: WebsiteKnowledgeStore):
    site = temp_store.get_or_create_website("https://test.com")
    elements = [
        {
            "tag_name": "button",
            "role": "button",
            "ax_name": "Sign In",
            "selector_candidates": ["button#signin", ".btn-primary"],
            "attributes": {"class": "btn-primary", "data-testid": "btn-login"},
        }
    ]

    state = temp_store.record_page_state(
        website_id=site.id,
        url="https://test.com/login",
        title="Login",
        interactive_elements=elements,
    )

    retrieved = temp_store.get_elements_for_state(state.id)
    assert len(retrieved) == 1
    assert retrieved[0].ax_name == "Sign In"
    assert "button#signin" in retrieved[0].selector_candidates
    assert retrieved[0].attributes["data-testid"] == "btn-login"


def test_action_transition_recording(temp_store: WebsiteKnowledgeStore):
    site = temp_store.get_or_create_website("https://test.com")
    state_a = temp_store.record_page_state(
        website_id=site.id,
        url="https://test.com/page1",
        title="Page 1",
        interactive_elements=[{"tag_name": "button", "ax_name": "Next"}],
    )
    state_b = temp_store.record_page_state(
        website_id=site.id,
        url="https://test.com/page2",
        title="Page 2",
        interactive_elements=[{"tag_name": "button", "ax_name": "Finish"}],
    )

    # Record successful transition
    transition = temp_store.record_action_transition(
        source_state_id=state_a.id,
        target_state_id=state_b.id,
        action_type="click",
        action_params={"selector": "button#next"},
        is_success=True,
    )
    assert transition.success_count == 1
    assert transition.validation_status == ValidationStatus.VALIDATED

    # Re-recording increments success count
    updated = temp_store.record_action_transition(
        source_state_id=state_a.id,
        target_state_id=state_b.id,
        action_type="click",
        action_params={"selector": "button#next"},
        is_success=True,
    )
    assert updated.id == transition.id
    assert updated.success_count == 2

    # Query outgoing transitions from state A
    outgoing = temp_store.get_transitions_from_state(state_a.id)
    assert len(outgoing) == 1
    assert outgoing[0].target_state_id == state_b.id


def test_snapshot_sensitive_data_exclusion(temp_store: WebsiteKnowledgeStore):
    # Test dictionary sanitization directly
    raw_data = {
        "normal_field": "hello world",
        "user_password": "super_secret_password",
        "nested": {
            "auth_token": "Bearer 123456",
            "session_cookie": "sess_abc",
            "public_info": "safe",
        },
        "items": [
            {"api_key": "secret_key", "name": "service_1"},
        ]
    }

    sanitized = sanitize_dict_data(raw_data)
    assert sanitized["normal_field"] == "hello world"
    assert sanitized["user_password"] == "[REDACTED]"
    assert sanitized["nested"]["auth_token"] == "[REDACTED]"
    assert sanitized["nested"]["session_cookie"] == "[REDACTED]"
    assert sanitized["nested"]["public_info"] == "safe"
    assert sanitized["items"][0]["api_key"] == "[REDACTED]"
    assert sanitized["items"][0]["name"] == "service_1"


def test_exploration_run_lifecycle(temp_store: WebsiteKnowledgeStore):
    site = temp_store.get_or_create_website("https://test.com")
    run = temp_store.start_exploration_run(site.id, task="Explore user dashboard")
    assert run.status == "running"

    temp_store.finish_exploration_run(
        run_id=run.id,
        discovered_states=5,
        reused_transitions=3,
        failed_actions=0,
        status="completed",
    )

    with temp_store.db_manager.connection() as conn:
        cur = conn.execute("SELECT status, discovered_states_count FROM exploration_runs WHERE id = ?;", (run.id,))
        row = cur.fetchone()
        assert row["status"] == "completed"
        assert row["discovered_states_count"] == 5
