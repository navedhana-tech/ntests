from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_use.exploration.precommit import PreCommitNavigationEnforcer
from browser_use.exploration.replay import WorkflowReplayService
from browser_use.exploration.runner import ExplorationRunner
from browser_use.exploration.safety import (
    DomainPolicyConfig,
    ExplorationSafetyGate,
    SafetyDecisionStatus,
)
from browser_use.exploration.state_engine import StateEngine
from browser_use.exploration.validator import OutcomeValidator
from browser_use.knowledge.snapshot import sanitize_dict_data
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import ActionTransition, ValidationStatus

logger = logging.getLogger(__name__)


# =============================================================================
# 1. Network Security Boundary Tests (3-Tier Enforcement)
# =============================================================================

def test_network_policy_configuration_tiers():
    """Verify explicit configuration of network isolation tiers."""
    # Default: document_only mode
    config_default = DomainPolicyConfig(authorized_hostnames=['example.com'])
    assert config_default.network_isolation_mode == 'document_only'
    assert config_default.block_unauthorized_iframes is True
    assert config_default.block_unauthorized_subresources is False
    assert config_default.block_unauthorized_websockets is True

    # Strict isolation mode
    config_strict = DomainPolicyConfig(
        authorized_hostnames=['example.com'],
        network_isolation_mode='strict_isolation',
        block_unauthorized_subresources=True,
    )
    assert config_strict.network_isolation_mode == 'strict_isolation'
    assert config_strict.block_unauthorized_subresources is True


def test_top_level_document_and_redirect_isolation():
    """Verify top-level document navigation and redirect hops are strictly enforced."""
    policy = DomainPolicyConfig(authorized_hostnames=['myapp.internal'])
    gate = ExplorationSafetyGate(policy=policy)

    # Authorized top-level document
    dec1 = gate.validate_network_request('http://myapp.internal/dashboard', resource_type='Document')
    assert dec1.decision == SafetyDecisionStatus.ALLOWED
    assert dec1.reason_code == 'EXACT_HOSTNAME_MATCH'

    # Unauthorized top-level document
    dec2 = gate.validate_network_request('http://evil.com/phish', resource_type='Document')
    assert dec2.decision == SafetyDecisionStatus.BLOCKED
    assert dec2.reason_code == 'UNAUTHORIZED_HOSTNAME'

    # Redirect hop to unauthorized host
    dec3 = gate.validate_network_request('http://evil.com/redirect', is_redirect=True)
    assert dec3.decision == SafetyDecisionStatus.BLOCKED
    assert dec3.reason_code == 'UNAUTHORIZED_HOSTNAME'


def test_iframe_navigation_isolation_policy():
    """Verify unauthorized iframe / sub_frame navigations are blocked."""
    policy = DomainPolicyConfig(
        authorized_hostnames=['myapp.internal'],
        block_unauthorized_iframes=True,
    )
    gate = ExplorationSafetyGate(policy=policy)

    # Iframe within authorized host
    dec_auth = gate.validate_network_request(
        'http://myapp.internal/widget',
        resource_type='sub_frame',
    )
    assert dec_auth.decision == SafetyDecisionStatus.ALLOWED

    # Iframe to unauthorized destination
    dec_unauth = gate.validate_network_request(
        'http://thirdparty-tracker.test/frame',
        resource_type='sub_frame',
    )
    assert dec_unauth.decision == SafetyDecisionStatus.BLOCKED
    assert dec_unauth.action_type == 'iframe_navigation'
    assert dec_unauth.reason_code == 'UNAUTHORIZED_HOSTNAME'


def test_subresource_isolation_mode_distinction():
    """
    Verify the difference between document_only (subresources allowed)
    and strict_isolation (subresources to unauthorized hosts blocked).
    """
    # 1. document_only mode
    policy_doc = DomainPolicyConfig(
        authorized_hostnames=['myapp.internal'],
        network_isolation_mode='document_only',
        block_unauthorized_subresources=False,
    )
    gate_doc = ExplorationSafetyGate(policy=policy_doc)

    dec_script_doc = gate_doc.validate_network_request(
        'https://cdn.external.test/bundle.js',
        resource_type='Script',
    )
    assert dec_script_doc.decision == SafetyDecisionStatus.ALLOWED
    assert dec_script_doc.reason_code == 'SUBRESOURCE_ALLOWED'

    # 2. strict_isolation mode
    policy_strict = DomainPolicyConfig(
        authorized_hostnames=['myapp.internal'],
        network_isolation_mode='strict_isolation',
    )
    gate_strict = ExplorationSafetyGate(policy=policy_strict)

    dec_script_strict = gate_strict.validate_network_request(
        'https://cdn.external.test/bundle.js',
        resource_type='Script',
    )
    assert dec_script_strict.decision == SafetyDecisionStatus.BLOCKED
    assert dec_script_strict.reason_code == 'UNAUTHORIZED_HOSTNAME'
    assert dec_script_strict.action_type == 'subresource_script'


def test_websocket_connection_isolation():
    """Verify WebSocket connection attempts are audited and blocked when destination is unauthorized."""
    policy = DomainPolicyConfig(
        authorized_hostnames=['myapp.internal'],
        block_unauthorized_websockets=True,
    )
    gate = ExplorationSafetyGate(policy=policy)

    # Authorized WebSocket
    dec_auth = gate.validate_network_request(
        'ws://myapp.internal/socket',
        resource_type='WebSocket',
    )
    assert dec_auth.decision == SafetyDecisionStatus.ALLOWED

    # Unauthorized WebSocket
    dec_unauth = gate.validate_network_request(
        'wss://exfiltration-server.test/ws',
        resource_type='WebSocket',
    )
    assert dec_unauth.decision == SafetyDecisionStatus.BLOCKED
    assert dec_unauth.action_type == 'websocket_connection'
    assert dec_unauth.reason_code == 'UNAUTHORIZED_HOSTNAME'


def test_fail_closed_on_cdp_disconnection():
    """Verify that if CDP interception coverage cannot be verified, the enforcer fails closed."""
    session = MagicMock()
    policy = DomainPolicyConfig(
        authorized_hostnames=['myapp.internal'],
        network_isolation_mode='strict_isolation',
    )
    gate = ExplorationSafetyGate(policy=policy)
    enforcer = PreCommitNavigationEnforcer(browser_session=session, safety_gate=gate)

    # Not attached
    assert enforcer.verify_coverage() is False

    # Attached but strict isolation interception not active
    enforcer._is_attached = True
    enforcer._interception_enabled = False
    assert enforcer.verify_coverage() is False

    # Fully enabled
    enforcer._interception_enabled = True
    assert enforcer.verify_coverage() is True


# =============================================================================
# 2. Replay Dispatch Hardening Tests
# =============================================================================

@pytest.mark.asyncio
async def test_replay_rejects_ambiguous_target_at_dispatch(tmp_path):
    """Verify that if multiple matching elements exist at dispatch time, replay fails with AMBIGUOUS_TARGET."""
    store = WebsiteKnowledgeStore(tmp_path / 'knowledge')
    state_engine = StateEngine(store)
    replay = WorkflowReplayService(knowledge_store=store, state_engine=state_engine)

    browser_session = MagicMock()
    del browser_session.execute_action
    cdp_session = MagicMock()
    cdp_client = MagicMock()
    cdp_session.cdp_client = cdp_client
    cdp_session.session_id = 'sess-1'
    browser_session.get_or_create_cdp_session = AsyncMock(return_value=cdp_session)

    # Simulate CDP evaluate returning AMBIGUOUS_TARGET error from live DOM check
    cdp_client.send.Runtime.evaluate = AsyncMock(return_value={
        'result': {
            'value': {
                'success': False,
                'error': 'AMBIGUOUS_TARGET: Found 3 matching elements for button.action',
            }
        }
    })

    now = datetime.now(timezone.utc)
    transition = ActionTransition(
        id='trans-1',
        source_state_id='state-1',
        target_state_id='state-2',
        action_type='click',
        action_params={'selector': 'button.action'},
        validation_status=ValidationStatus.VALIDATED,
        created_at=now,
        last_tested_at=now,
    )

    success, err = await replay.execute_step(
        browser_session=browser_session,
        transition=transition,
        current_live_state={'url': 'http://example.com/step'},
        resolved_selector='button.action',
    )

    assert success is False
    assert 'AMBIGUOUS_TARGET' in (err or '')


@pytest.mark.asyncio
async def test_replay_rejects_detached_element_at_dispatch(tmp_path):
    """Verify that if an element is detached from the DOM right before dispatch, replay fails with ELEMENT_DETACHED."""
    store = WebsiteKnowledgeStore(tmp_path / 'knowledge')
    state_engine = StateEngine(store)
    replay = WorkflowReplayService(knowledge_store=store, state_engine=state_engine)

    browser_session = MagicMock()
    del browser_session.execute_action
    cdp_session = MagicMock()
    cdp_client = MagicMock()
    cdp_session.cdp_client = cdp_client
    cdp_session.session_id = 'sess-2'
    browser_session.get_or_create_cdp_session = AsyncMock(return_value=cdp_session)

    cdp_client.send.Runtime.evaluate = AsyncMock(return_value={
        'result': {
            'value': {
                'success': False,
                'error': 'ELEMENT_DETACHED: Target element is no longer attached to DOM',
            }
        }
    })

    now = datetime.now(timezone.utc)
    transition = ActionTransition(
        id='trans-2',
        source_state_id='state-1',
        target_state_id='state-2',
        action_type='click',
        action_params={'selector': '#btn-transient'},
        validation_status=ValidationStatus.VALIDATED,
        created_at=now,
        last_tested_at=now,
    )

    success, err = await replay.execute_step(
        browser_session=browser_session,
        transition=transition,
        current_live_state={'url': 'http://example.com/step'},
        resolved_selector='#btn-transient',
    )

    assert success is False
    assert 'ELEMENT_DETACHED' in (err or '')


@pytest.mark.asyncio
async def test_replay_rejects_disabled_element_at_dispatch(tmp_path):
    """Verify that if an element is disabled or aria-disabled, replay fails with ELEMENT_DISABLED."""
    store = WebsiteKnowledgeStore(tmp_path / 'knowledge')
    state_engine = StateEngine(store)
    replay = WorkflowReplayService(knowledge_store=store, state_engine=state_engine)

    browser_session = MagicMock()
    del browser_session.execute_action
    cdp_session = MagicMock()
    cdp_client = MagicMock()
    cdp_session.cdp_client = cdp_client
    cdp_session.session_id = 'sess-3'
    browser_session.get_or_create_cdp_session = AsyncMock(return_value=cdp_session)

    cdp_client.send.Runtime.evaluate = AsyncMock(return_value={
        'result': {
            'value': {
                'success': False,
                'error': 'ELEMENT_DISABLED: Target element is disabled or has aria-disabled=true',
            }
        }
    })

    now = datetime.now(timezone.utc)
    transition = ActionTransition(
        id='trans-3',
        source_state_id='state-1',
        target_state_id='state-2',
        action_type='click',
        action_params={'selector': '#btn-disabled'},
        validation_status=ValidationStatus.VALIDATED,
        created_at=now,
        last_tested_at=now,
    )

    success, err = await replay.execute_step(
        browser_session=browser_session,
        transition=transition,
        current_live_state={'url': 'http://example.com/step'},
        resolved_selector='#btn-disabled',
    )

    assert success is False
    assert 'ELEMENT_DISABLED' in (err or '')


# =============================================================================
# 3. Persistence and Recovery Guarantees
# =============================================================================

def test_persistence_failure_returns_uncertain_status(tmp_path):
    """
    Verify that if a database persistence error occurs after a browser action has executed,
    the transition is recorded with UNCERTAIN status and last_error, never marked as VALIDATED.
    """
    store = WebsiteKnowledgeStore(tmp_path / 'knowledge')
    runner = ExplorationRunner(knowledge_store=store)
    _ = runner.start_run('http://example.com', 'Test persistence failure handling')

    before_state = {
        'url': 'http://example.com/page1',
        'title': 'Page 1',
        'interactive_elements': [{'tag_name': 'button', 'ax_name': 'Submit', 'selector_candidates': ['#btn']}],
    }
    after_state = {
        'url': 'http://example.com/page2',
        'title': 'Page 2',
        'interactive_elements': [],
    }

    # Simulate database disk error / lock error during record_action_transition
    with patch.object(store, 'record_action_transition', side_effect=sqlite3.OperationalError("database is locked")):
        transition = runner.record_step_transition(
            before_state=before_state,
            action_type='click',
            action_params={'selector': '#btn'},
            after_state=after_state,
            is_success=True,
        )

    assert transition.validation_status == ValidationStatus.UNCERTAIN
    assert 'PERSISTENCE_FAILURE' in (transition.last_error or '')
    assert transition.failure_count == 1
    assert transition.success_count == 0


def test_interrupted_run_distinguishable_from_completed(tmp_path):
    """Verify that an interrupted or degraded exploration run is distinguishable from a completed run."""
    store = WebsiteKnowledgeStore(tmp_path / 'knowledge')
    runner = ExplorationRunner(knowledge_store=store)
    run_id = runner.start_run('http://example.com', 'Test run lifecycle')

    # Finish with interrupted status
    summary = runner.finish_run(task='Test run lifecycle', status='interrupted')
    assert summary.status == 'interrupted'

    # Verify persistent state in DB
    with store.db_manager.connection() as conn:
        row = conn.execute("SELECT status FROM exploration_runs WHERE id = ?;", (run_id,)).fetchone()
        assert row['status'] == 'interrupted'


def test_additive_and_idempotent_database_migrations(tmp_path):
    """Verify that database initialization and migrations are additive and idempotent."""
    store1 = WebsiteKnowledgeStore(tmp_path / 'knowledge1')
    assert store1.db_manager is not None

    # Reopening the database must not fail or drop columns
    store2 = WebsiteKnowledgeStore(tmp_path / 'knowledge1')
    with store2.db_manager.connection() as conn:
        cur = conn.execute("PRAGMA table_info(page_states);")
        cols = {r['name'] for r in cur.fetchall()}
        assert 'canonical_id' in cols
        assert 'ui_context_json' in cols
        assert 'canonical_fingerprint' in cols


# =============================================================================
# 4. Secrets and Sensitive Data Audit Tests
# =============================================================================

def test_sensitive_credentials_and_tokens_redacted_from_evidence():
    """Verify credentials, bearer tokens, API keys, and credit cards are scrubbed from serialized evidence."""
    raw_evidence = {
        'url': 'https://example.com/account',
        'title': 'Account Settings',
        'password': 'SuperSecretPassword999!',
        'api_key': 'sk-live-123456789abcdef',
        'authorization': 'Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...',
        'credit_card': '4111-2222-3333-4444',
        'user_input': {
            'username': 'admin_user',
            'token': 'private_session_token_xyz',
            'nested_card': '5500 0000 0000 0004',
        },
    }

    sanitized = sanitize_dict_data(raw_evidence)

    assert sanitized['password'] == '[REDACTED]'
    assert sanitized['api_key'] == '[REDACTED]'
    assert sanitized['authorization'] == '[REDACTED]'
    assert sanitized['credit_card'] == '[REDACTED]'
    assert sanitized['user_input']['token'] == '[REDACTED]'
    assert sanitized['user_input']['nested_card'] == '[REDACTED]'
    assert sanitized['user_input']['username'] == 'admin_user'


def test_password_input_values_excluded_from_text_corpus():
    """Verify password field values are excluded from validator text_corpus and element representations."""
    validator = OutcomeValidator()

    mock_state = {
        'url': 'https://example.com/login',
        'title': 'Login Page',
        'elements': [
            {
                'tag_name': 'input',
                'role': 'textbox',
                'attributes': {'type': 'password', 'name': 'password'},
                'text': 'PlaintextSecret123',
            },
            {
                'tag_name': 'button',
                'role': 'button',
                'text': 'Sign In',
            },
        ],
    }

    ev = validator._extract_state_evidence(mock_state)
    # The password text must not appear in text_corpus
    for text_item in ev.get('text_corpus', []):
        assert 'PlaintextSecret123' not in text_item


# =============================================================================
# 5. Resource Lifecycle & Concurrency Tests
# =============================================================================

@pytest.mark.asyncio
async def test_precommit_enforcer_clean_lifecycle_and_detachment():
    """Verify precommit enforcer cleanly detaches EventBus listeners without leakage."""
    session = MagicMock()
    event_bus = MagicMock()
    session.event_bus = event_bus

    gate = ExplorationSafetyGate(policy=DomainPolicyConfig(authorized_hostnames=['example.com']))
    enforcer = PreCommitNavigationEnforcer(browser_session=session, safety_gate=gate)

    await enforcer.attach()
    assert enforcer.is_active is True
    assert event_bus.on.call_count >= 2

    await enforcer.detach()
    assert enforcer.is_active is False
    assert event_bus.off.call_count >= 2


def test_concurrent_sqlite_access_integrity(tmp_path):
    """Verify multiple store sessions can read and write concurrently without corruption (WAL mode)."""
    db_dir = tmp_path / 'concurrent_db'
    store1 = WebsiteKnowledgeStore(db_dir)
    store2 = WebsiteKnowledgeStore(db_dir)

    site1 = store1.get_or_create_website('http://concurrent1.test')
    site2 = store2.get_or_create_website('http://concurrent2.test')

    assert site1.domain == 'concurrent1.test'
    assert site2.domain == 'concurrent2.test'

    # Both sites readable from either store instance
    assert store1.get_website_by_id(site2.id) is not None
    assert store2.get_website_by_id(site1.id) is not None
