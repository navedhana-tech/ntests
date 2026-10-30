from __future__ import annotations

import tempfile
from datetime import datetime, timezone

import pytest

from browser_use.exploration.runner import ExplorationRunner
from browser_use.knowledge.snapshot import (
    is_target_sensitive,
    sanitize_action_params,
    sanitize_text_value,
)
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import (
    ObservationDataset,
    ValidationStatus,
)


@pytest.fixture
def temp_store():
    with tempfile.TemporaryDirectory() as tmpdir:
        store = WebsiteKnowledgeStore(storage_dir=tmpdir, enable_vector=False)
        yield store


# =============================================================================
# 1. Sensitive Data Protection Tests (Finding 2)
# =============================================================================

def test_password_redaction_with_target_metadata():
    """Verify that password inputs under generic 'text' parameter are redacted using target metadata."""
    # Context 1: input type='password'
    target_meta_pwd = {
        'tag_name': 'input',
        'role': 'textbox',
        'attributes': {'type': 'password', 'name': 'password'},
    }
    assert is_target_sensitive(target_meta_pwd) is True

    params = {'text': 'secret_sauce', 'index': 4}
    sanitized = sanitize_action_params(params, target_metadata=target_meta_pwd)
    assert sanitized['text'] == '[REDACTED]'
    assert sanitized['index'] == 4

    # Context 2: autocomplete='current-password'
    target_meta_ac = {
        'tag_name': 'input',
        'attributes': {'autocomplete': 'current-password', 'id': 'login_key'},
    }
    assert is_target_sensitive(target_meta_ac) is True
    sanitized_ac = sanitize_action_params({'text': 'MyP@ssw0rd!'}, target_metadata=target_meta_ac)
    assert sanitized_ac['text'] == '[REDACTED]'

    # Context 3: accessibility label indicates password
    target_meta_ax = {
        'tag_name': 'input',
        'ax_name': 'Account Password',
        'attributes': {},
    }
    assert is_target_sensitive(target_meta_ax) is True
    sanitized_ax = sanitize_action_params({'text': 'topSecret123'}, target_metadata=target_meta_ax)
    assert sanitized_ax['text'] == '[REDACTED]'


def test_credential_declaration_scrubbing_in_text():
    """Verify credential declaration patterns in done/summary text are scrubbed."""
    # Common pattern in historical exploration runs: 'Password: secret_sauce'
    summary1 = "Logged in successfully with Username: standard_user, Password: secret_sauce"
    scrubbed1 = sanitize_text_value(summary1)
    assert "secret_sauce" not in scrubbed1
    assert "Password: [REDACTED]" in scrubbed1
    assert "standard_user" in scrubbed1

    # Pattern: 'with password "secret_sauce"'
    summary2 = "Tested login form with password 'secret_sauce' and username 'standard_user'"
    scrubbed2 = sanitize_text_value(summary2)
    assert "secret_sauce" not in scrubbed2
    assert "standard_user" in scrubbed2

    # Pattern: 'password is secret_sauce'
    summary3 = "User authentication where password is secret_sauce"
    scrubbed3 = sanitize_text_value(summary3)
    assert "secret_sauce" not in scrubbed3


def test_non_sensitive_inputs_strictly_preserved():
    """Verify useful non-sensitive inputs are not indiscriminately redacted."""
    target_meta_user = {
        'tag_name': 'input',
        'role': 'textbox',
        'attributes': {'name': 'user-name', 'type': 'text'},
        'ax_name': 'Username',
    }
    assert is_target_sensitive(target_meta_user) is False

    user_params = {'text': 'standard_user', 'index': 3}
    sanitized_user = sanitize_action_params(user_params, target_metadata=target_meta_user)
    assert sanitized_user['text'] == 'standard_user'

    search_meta = {
        'tag_name': 'input',
        'role': 'searchbox',
        'attributes': {'placeholder': 'Search products'},
    }
    search_params = {'text': 'Sauce Labs Backpack', 'index': 8}
    sanitized_search = sanitize_action_params(search_params, target_metadata=search_meta)
    assert sanitized_search['text'] == 'Sauce Labs Backpack'


# =============================================================================
# 2. Target Identity Resolution and Diagnostics Tests (Finding 1)
# =============================================================================

def test_runner_resolves_target_element_identity(temp_store: WebsiteKnowledgeStore):
    """Verify live element is resolved against state elements and persisted as stable target_element_id."""
    runner = ExplorationRunner(knowledge_store=temp_store)
    runner.start_run('https://example.com', 'Test target resolution')

    before_state = {
        'url': 'https://example.com/login',
        'title': 'Login',
        'interactive_elements': [
            {'index': 10, 'tag_name': 'input', 'ax_name': 'Username', 'selector_candidates': ['#user']},
            {'index': 20, 'tag_name': 'input', 'ax_name': 'Password', 'attributes': {'type': 'password'}, 'selector_candidates': ['#pwd']},
            {'index': 30, 'tag_name': 'button', 'ax_name': 'Login', 'selector_candidates': ['#login-btn']},
        ],
    }
    after_state = {
        'url': 'https://example.com/inventory',
        'title': 'Products',
        'interactive_elements': [],
    }

    # Action targeting index 30 (Login button)
    transition = runner.record_step_transition(
        before_state=before_state,
        action_type='click',
        action_params={'index': 30},
        after_state=after_state,
        is_success=True,
    )

    # Must resolve target_element_id
    assert transition.target_element_id is not None
    assert "_elem_30" in transition.target_element_id
    assert transition.precondition_status == 'preconditions_satisfied'
    assert transition.preconditions.get('target_resolution_status') == 'resolved'
    assert transition.preconditions.get('target_element', {}).get('ax_name') == 'Login'


def test_runner_handles_stale_index_without_fabricating_id(temp_store: WebsiteKnowledgeStore):
    """Verify stale element index records explicit diagnostic and target_element_id = None."""
    runner = ExplorationRunner(knowledge_store=temp_store)
    runner.start_run('https://example.com', 'Test stale index')

    before_state = {
        'url': 'https://example.com/page',
        'title': 'Page',
        'interactive_elements': [
            {'index': 5, 'tag_name': 'button', 'ax_name': 'Submit', 'selector_candidates': ['#submit']},
        ],
    }
    after_state = {
        'url': 'https://example.com/page',
        'title': 'Page',
        'interactive_elements': [],
    }

    # Action targeting stale index 999
    transition = runner.record_step_transition(
        before_state=before_state,
        action_type='click',
        action_params={'index': 999},
        after_state=after_state,
        is_success=False,
    )

    assert transition.target_element_id is None
    assert transition.precondition_status == 'target_not_found'
    assert transition.preconditions.get('target_resolution_status') == 'target_not_found'
    assert 'stale index' in transition.preconditions.get('target_resolution_diagnostic', '').lower()


def test_runner_handles_missing_target_metadata(temp_store: WebsiteKnowledgeStore):
    """Verify action requiring target without index/selector records explicit diagnostic."""
    runner = ExplorationRunner(knowledge_store=temp_store)
    runner.start_run('https://example.com', 'Test missing metadata')

    before_state = {
        'url': 'https://example.com/page',
        'title': 'Page',
        'interactive_elements': [{'index': 1, 'tag_name': 'button', 'ax_name': 'Click'}],
    }
    after_state = {
        'url': 'https://example.com/page',
        'title': 'Page',
        'interactive_elements': [],
    }

    transition = runner.record_step_transition(
        before_state=before_state,
        action_type='click',
        action_params={},  # Empty params
        after_state=after_state,
        is_success=False,
    )

    assert transition.target_element_id is None
    assert transition.precondition_status == 'missing_target_metadata'
    assert transition.preconditions.get('target_resolution_status') == 'missing_target_metadata'


# =============================================================================
# 3. Cross-Website Quarantine & Counter Consistency Tests (Finding 4 & P1-2)
# =============================================================================

def test_cross_website_transition_quarantine(temp_store: WebsiteKnowledgeStore):
    """Verify cross-origin transition without allow_cross_origin is quarantined with UNCERTAIN status."""
    site_a = temp_store.get_or_create_website('https://example.com')
    site_b = temp_store.get_or_create_website('https://external-auth.com')

    state_a = temp_store.record_page_state(
        website_id=site_a.id,
        url='https://example.com/home',
        title='Example Home',
        interactive_elements=[],
    )
    state_b = temp_store.record_page_state(
        website_id=site_b.id,
        url='https://external-auth.com/oauth',
        title='OAuth Login',
        interactive_elements=[],
    )

    # Attempt cross-website transition without explicit allowance
    transition = temp_store.record_action_transition(
        source_state_id=state_a.id,
        target_state_id=state_b.id,
        action_type='click',
        action_params={'selector': '#oauth-btn'},
        is_success=True,
        allow_cross_origin=False,
    )

    # Must be quarantined
    assert transition.target_state_id is None
    assert transition.validation_status == ValidationStatus.UNCERTAIN
    assert 'UNAUTHORIZED_CROSS_ORIGIN' in (transition.last_error or '')


def test_failed_status_does_not_increment_success_count(temp_store: WebsiteKnowledgeStore):
    """Verify that a transition with FAILED status never increments success_count."""
    site = temp_store.get_or_create_website('https://example.com')
    state1 = temp_store.record_page_state(
        website_id=site.id,
        url='https://example.com/step1',
        title='Step 1',
        interactive_elements=[],
    )
    state2 = temp_store.record_page_state(
        website_id=site.id,
        url='https://example.com/step2',
        title='Step 2',
        interactive_elements=[],
    )

    # Record first failed attempt
    t1 = temp_store.record_action_transition(
        source_state_id=state1.id,
        target_state_id=state2.id,
        action_type='click',
        action_params={'selector': '#broken-btn'},
        is_success=False,
        validation_status=ValidationStatus.FAILED,
        error_message='Button did not respond',
    )
    assert t1.success_count == 0
    assert t1.failure_count == 1
    assert t1.validation_status == ValidationStatus.FAILED

    # Record second failed attempt on same edge
    t2 = temp_store.record_action_transition(
        source_state_id=state1.id,
        target_state_id=state2.id,
        action_type='click',
        action_params={'selector': '#broken-btn'},
        is_success=False,
        validation_status=ValidationStatus.FAILED,
        error_message='Button timed out',
    )
    assert t2.success_count == 0
    assert t2.failure_count == 2
    assert t2.validation_status == ValidationStatus.FAILED


# =============================================================================
# 4. Canonical Identity Export Round-Trip Tests (Finding 3)
# =============================================================================

def test_canonical_identity_export_roundtrip(temp_store: WebsiteKnowledgeStore):
    """Verify canonical_id, canonical_fingerprint, and ui_context_json are preserved in export and load."""
    site = temp_store.get_or_create_website('https://example.com')

    elements = [
        {'tag_name': 'button', 'ax_name': 'Checkout', 'selector_candidates': ['#checkout']},
        {'tag_name': 'input', 'ax_name': 'Postal Code', 'selector_candidates': ['#zip']},
    ]

    # Record page state (computes and saves canonical identity)
    state = temp_store.record_page_state(
        website_id=site.id,
        url='https://example.com/cart',
        title='Your Cart',
        interactive_elements=elements,
        landmarks=['header', 'main'],
    )

    assert state.canonical_id is not None
    assert state.canonical_fingerprint is not None
    assert state.ui_context_json is not None

    # Export dataset model
    dataset = temp_store.export_observation_dataset('example.com')
    assert len(dataset.page_states) == 1
    exported_state = dataset.page_states[0]

    assert exported_state.canonical_id == state.canonical_id
    assert exported_state.canonical_fingerprint == state.canonical_fingerprint
    assert exported_state.ui_context_json == state.ui_context_json

    # Export to JSON string and reload
    json_str = temp_store.export_observation_dataset_json('example.com')
    loaded_dataset = ObservationDataset.load_from_json(json_str)

    assert len(loaded_dataset.page_states) == 1
    loaded_state = loaded_dataset.page_states[0]

    assert loaded_state.canonical_id == state.canonical_id
    assert loaded_state.canonical_fingerprint == state.canonical_fingerprint
    assert loaded_state.ui_context_json == state.ui_context_json


def test_export_quarantines_dangling_cross_website_transition(temp_store: WebsiteKnowledgeStore):
    """Verify dataset export quarantines target_state_id outside the exported website scope."""
    site_a = temp_store.get_or_create_website('https://site-a.com')
    site_b = temp_store.get_or_create_website('https://site-b.com')

    state_a = temp_store.record_page_state(
        website_id=site_a.id,
        url='https://site-a.com/page1',
        title='Site A',
        interactive_elements=[],
    )
    state_b = temp_store.record_page_state(
        website_id=site_b.id,
        url='https://site-b.com/page2',
        title='Site B',
        interactive_elements=[],
    )

    # Directly insert a cross-site transition to simulate a legacy record
    with temp_store.db_manager.connection() as conn:
        now = datetime.now(timezone.utc)
        conn.execute(
            """
            INSERT INTO action_transitions (
                id, source_state_id, target_state_id, action_type, action_params_json,
                validation_status, success_count, failure_count, created_at, last_tested_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            ('legacy-cross-edge', state_a.id, state_b.id, 'click', '{}', 'validated', 1, 0, now, now),
        )
        conn.commit()

    # Export site A
    dataset = temp_store.export_observation_dataset('site-a.com')
    assert len(dataset.transitions) == 1
    t = dataset.transitions[0]

    # Target state ID must be quarantined as None because state_b is not in site A's page states
    assert t.target_state_id is None
