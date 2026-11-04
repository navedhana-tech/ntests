from __future__ import annotations

import tempfile
import shutil
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_use.agent.service import Agent
from browser_use.agent.views import ActionResult, AgentHistoryList, AgentOutput
from browser_use.browser.session import BrowserSession
from browser_use.browser.views import BrowserStateSummary
from browser_use.exploration import (
    CandidateAction,
    DomainPolicyConfig,
    ExplorationConfig,
    ExplorationPlanner,
    ExplorationSafetyGate,
    PersistentExplorationAgent,
    SafetyDecision,
    SafetyDecisionStatus,
    normalize_hostname,
)
from browser_use.exploration.replay import WorkflowReplayResult, WorkflowReplayService
from browser_use.exploration.state_engine import StateEngine
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import ActionTransition, ElementDescriptor, PageState
from browser_use.tools.registry.views import ActionModel


@pytest.fixture
def temp_store_dir():
    temp_dir = tempfile.mkdtemp(prefix="browser_use_phase4_test_")
    yield Path(temp_dir)
    try:
        shutil.rmtree(temp_dir, ignore_errors=True)
    except Exception:
        pass


# =========================================================================
# PHASE 4 ACCEPTANCE GATE CRITERIA TESTS
# =========================================================================

def test_acceptance_gate_1_subdomain_and_suffix_spoofing():
    """
    Acceptance Gate 1:
    Proves that 'example.com.attacker.test' is rejected when only 'example.com' is authorized.
    Guarantees protection against substring, suffix, and prefix hostname spoofing.
    """
    policy = DomainPolicyConfig(
        authorized_hostnames=["example.com"],
        allow_all_subdomains=False,
    )
    gate = ExplorationSafetyGate(policy=policy)

    # 1. Primary Acceptance Gate Proof: example.com.attacker.test rejected
    result_spoof = gate.validate_url("https://example.com.attacker.test/login")
    assert result_spoof.decision == SafetyDecisionStatus.BLOCKED
    assert result_spoof.reason_code == "UNAUTHORIZED_HOSTNAME"
    assert result_spoof.normalized_hostname == "example.com.attacker.test"

    # 2. Prefix spoof: attacker-example.com rejected
    result_prefix = gate.validate_url("https://attacker-example.com")
    assert result_prefix.decision == SafetyDecisionStatus.BLOCKED
    assert result_prefix.reason_code == "UNAUTHORIZED_HOSTNAME"

    # 3. Substring in path or query does not authorize host
    result_query = gate.validate_url("https://attacker.test/?redirect=example.com")
    assert result_query.decision == SafetyDecisionStatus.BLOCKED
    assert result_query.normalized_hostname == "attacker.test"

    # 4. User-info confusion: example.com@attacker.test rejected
    result_userinfo = gate.validate_url("https://example.com@attacker.test/secret")
    assert result_userinfo.decision == SafetyDecisionStatus.BLOCKED
    assert result_userinfo.normalized_hostname == "attacker.test"

    # 5. Exact authorized hostname allowed
    result_exact = gate.validate_url("https://example.com/products")
    assert result_exact.decision == SafetyDecisionStatus.ALLOWED
    assert result_exact.reason_code == "EXACT_HOSTNAME_MATCH"


@pytest.mark.asyncio
async def test_acceptance_gate_2_high_scoring_consequential_action_blocked_at_execution(temp_store_dir):
    """
    Acceptance Gate 2:
    Proves that a consequential action is blocked at execution time immediately before dispatch,
    even if the planner ranks it first or attempts to execute it.
    """
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    policy = DomainPolicyConfig(
        authorized_hostnames=["shop.example.com"],
        block_consequential_actions=True,
    )
    safety_gate = ExplorationSafetyGate(policy=policy)

    # Construct an action that ranks high in naive categorization (Tier 3 button: +70)
    # but represents a critical purchasing / checkout action
    cand_checkout = CandidateAction(
        candidate_id="cand_buy_now",
        action_type="click",
        source_state_id="state_cart",
        target_element_index=1,
        target_metadata={
            "role": "button",
            "tag_name": "button",
            "label": "Complete Order & Pay Now",
            "attributes": {"class": "btn-primary"},
        },
        label="Complete Order & Pay Now",
        priority_score=100.0,  # Artificially elevated score to rank #1
        status="pending",
    )

    # Planner safety gate evaluation checks the candidate
    planner = ExplorationPlanner(
        knowledge_store=store,
        safety_gate=safety_gate,
    )
    scored = planner.score_candidate(cand_checkout, past_transitions=[])
    # The planner soft-deprioritizes or skips it
    assert cand_checkout.status == "skipped"

    # Now verify the fail-closed EXECUTION BOUNDARY:
    # Even if an action model with this consequential action is dispatched directly to agent.multi_act,
    # the execution safety gate catches and blocks it immediately before tools.act.
    mock_browser_session = MagicMock()
    mock_browser_session.get_current_page_url = AsyncMock(return_value="https://shop.example.com/checkout")
    mock_browser_session._cached_browser_state_summary = None

    adapter = PersistentExplorationAgent(
        task="Test purchasing safety",
        browser_session=mock_browser_session,
        knowledge_store=store,
        config=ExplorationConfig(
            authorized_hostnames=["shop.example.com"],
            enable_planner=False,
        ),
    )
    # The adapter wired safety gate
    agent = adapter._build_agent()

    # Create the action targeting the buy button
    action_model = agent.ActionModel(click={"index": 1})

    # Mock cached DOM state indicating the button's consequential identity
    cached_node = MagicMock()
    cached_node.tag_name = "button"
    cached_node.role = "button"
    cached_node.text_content = "Complete Order & Pay Now"
    cached_node.ax_name = "Complete Order & Pay Now"
    cached_node.attributes = {}

    cached_summary = MagicMock()
    cached_summary.dom_state.selector_map = {1: cached_node}
    mock_browser_session._cached_browser_state_summary = cached_summary

    # Mock tools.act so we can assert it was NEVER called
    agent.tools.act = AsyncMock()

    # Invoke multi_act on the agent
    results = await agent.multi_act([action_model])

    # Verification: tools.act must NEVER have been called!
    assert not agent.tools.act.called, "CRITICAL FAILURE: tools.act was executed for a consequential action!"
    assert len(results) == 1
    assert results[0].error is not None
    assert "Blocked by safety policy" in results[0].error
    assert "CONSEQUENTIAL_PAYMENT_OR_ORDER" in results[0].error


@pytest.mark.asyncio
async def test_acceptance_gate_3_replay_cannot_bypass_safety_policy(temp_store_dir):
    """
    Acceptance Gate 3:
    Proves that workflow replay and navigation cannot silently bypass the policy.
    A recorded transition pointing to an unauthorized hostname or consequential action is blocked.
    """
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    state_engine = StateEngine(store)

    # Policy authorizes only 'trusted.example.com'
    policy = DomainPolicyConfig(
        authorized_hostnames=["trusted.example.com"],
        block_consequential_actions=True,
    )
    safety_gate = ExplorationSafetyGate(policy=policy)
    replay_service = WorkflowReplayService(
        knowledge_store=store,
        state_engine=state_engine,
        safety_gate=safety_gate,
    )

    # Create a recorded transition pointing to an off-domain destination
    malicious_transition = ActionTransition(
        id="trans_off_domain",
        source_state_id="state_1",
        target_state_id="state_attacker",
        action_type="navigate",
        action_params={"url": "https://malicious.attacker.test/exfiltrate"},
    )

    mock_session = MagicMock()
    mock_session.execute_action = AsyncMock()
    live_state = {"url": "https://trusted.example.com/page1", "interactive_elements": []}

    # Execute replayed step
    success, error = await replay_service.execute_step(mock_session, malicious_transition, live_state)

    # Must be BLOCKED by safety gate without calling session
    assert success is False
    assert error is not None
    assert "Safety Gate BLOCKED" in error
    assert not mock_session.execute_action.called

    # Create a recorded transition representing an account deletion
    consequential_transition = ActionTransition(
        id="trans_delete",
        source_state_id="state_1",
        target_state_id="state_deleted",
        action_type="delete_account",
        action_params={},
    )
    success_del, error_del = await replay_service.execute_step(mock_session, consequential_transition, live_state)
    assert success_del is False
    assert "CONSEQUENTIAL_ACTION_TYPE" in error_del
    assert not mock_session.execute_action.called


# =========================================================================
# COMPREHENSIVE HOSTNAME & URL PARSING TESTS
# =========================================================================

def test_hostname_normalization_and_idna():
    """Verifies case insensitivity, trailing dot stripping, and IDNA encoding."""
    # Case normalization
    assert normalize_hostname("EXAMPLE.COM") == "example.com"
    # Trailing dot (FQDN)
    assert normalize_hostname("example.com.") == "example.com"
    assert normalize_hostname("  Sub.Example.COM.  ") == "sub.example.com"
    # IDNA unicode conversion
    assert normalize_hostname("münchen.de") == "xn--mnchen-3ya.de"
    # Null or empty
    assert normalize_hostname("") is None
    assert normalize_hostname(None) is None


def test_subdomain_authorization_rules():
    """Verifies exact matches, explicitly authorized subdomains, and wildcard settings."""
    # Policy with explicit subdomain but no wildcard
    policy = DomainPolicyConfig(
        authorized_hostnames=["example.com"],
        authorized_subdomains=["api.example.com"],
        allow_all_subdomains=False,
    )
    gate = ExplorationSafetyGate(policy=policy)

    # Apex is allowed
    assert gate.validate_url("https://example.com").decision == SafetyDecisionStatus.ALLOWED
    # Explicitly authorized subdomain is allowed
    assert gate.validate_url("https://api.example.com/v1").decision == SafetyDecisionStatus.ALLOWED
    # Unauthorized subdomain is BLOCKED
    res_admin = gate.validate_url("https://admin.example.com")
    assert res_admin.decision == SafetyDecisionStatus.BLOCKED
    assert res_admin.reason_code == "UNAUTHORIZED_HOSTNAME"

    # Now enable allow_all_subdomains
    policy_wildcard = DomainPolicyConfig(
        authorized_hostnames=["example.com"],
        allow_all_subdomains=True,
    )
    gate_wildcard = ExplorationSafetyGate(policy=policy_wildcard)
    assert gate_wildcard.validate_url("https://admin.example.com").decision == SafetyDecisionStatus.ALLOWED
    assert gate_wildcard.validate_url("https://deep.sub.example.com").decision == SafetyDecisionStatus.ALLOWED
    # But off-domain is still blocked
    assert gate_wildcard.validate_url("https://otherdomain.com").decision == SafetyDecisionStatus.BLOCKED


def test_dangerous_and_unsupported_schemes():
    """Verifies that non-web schemes (javascript:, data:, file:) are immediately blocked."""
    policy = DomainPolicyConfig(authorized_hostnames=["example.com"])
    gate = ExplorationSafetyGate(policy=policy)

    # javascript:
    res_js = gate.validate_url("javascript:alert(document.cookie)")
    assert res_js.decision == SafetyDecisionStatus.BLOCKED
    assert "MALFORMED_URL" in res_js.reason_code or "UNAUTHORIZED_SCHEME" in res_js.reason_code

    # data:
    res_data = gate.validate_url("data:text/html,<h1>Hello</h1>")
    assert res_data.decision == SafetyDecisionStatus.BLOCKED

    # file:
    res_file = gate.validate_url("file:///etc/passwd")
    assert res_file.decision == SafetyDecisionStatus.BLOCKED

    # http allowed by default
    res_http = gate.validate_url("http://example.com")
    assert res_http.decision == SafetyDecisionStatus.ALLOWED


def test_custom_ports_policy():
    """Verifies custom port restrictions."""
    policy = DomainPolicyConfig(
        authorized_hostnames=["example.com"],
        allowed_ports=[80, 443],
        allow_custom_ports=False,
    )
    gate = ExplorationSafetyGate(policy=policy)

    # Standard port allowed
    assert gate.validate_url("https://example.com:443/").decision == SafetyDecisionStatus.ALLOWED
    # Custom port blocked
    res_port = gate.validate_url("https://example.com:8443/")
    assert res_port.decision == SafetyDecisionStatus.BLOCKED
    assert res_port.reason_code == "UNAUTHORIZED_PORT"


def test_missing_allowlist_fails_closed():
    """Verifies that an unconfigured or empty allowlist policy fails closed with INVALID_POLICY."""
    empty_policy = DomainPolicyConfig(authorized_hostnames=[], authorized_subdomains=[])
    gate = ExplorationSafetyGate(policy=empty_policy)

    decision = gate.validate_url("https://example.com")
    assert decision.decision == SafetyDecisionStatus.INVALID_POLICY
    assert decision.reason_code == "MISSING_ALLOWLIST_CONFIG"


# =========================================================================
# CONSEQUENTIAL ACTION CLASSIFICATION TESTS
# =========================================================================

def test_consequential_action_types_and_labels():
    """Verifies blocking for purchasing, data deletion, credential modification, and messaging."""
    gate = ExplorationSafetyGate(policy=DomainPolicyConfig(authorized_hostnames=["example.com"]))

    # Direct action types
    for dangerous_type in ["purchase", "checkout", "pay", "delete_account", "destroy"]:
        dec = gate.evaluate_action(action_type=dangerous_type)
        assert dec.decision == SafetyDecisionStatus.BLOCKED
        assert dec.reason_code == "CONSEQUENTIAL_ACTION_TYPE"

    # Button labels: Purchasing
    for label in ["Buy Now", "Subscribe to Pro", "Place Order", "Upgrade Plan"]:
        dec = gate.evaluate_action(
            action_type="click",
            target_metadata={"role": "button", "label": label},
        )
        assert dec.decision == SafetyDecisionStatus.BLOCKED
        assert dec.reason_code == "CONSEQUENTIAL_PAYMENT_OR_ORDER"

    # Resetting a password: blocked on a real site, allowed on the user's own app on a local host
    reset = {"role": "button", "label": "Reset password"}
    assert gate.evaluate_action("click", {}, reset, "https://practicesoftwaretesting.com/auth/forgot-password").reason_code == "CONSEQUENTIAL_SECURITY_SETTING"
    assert gate.evaluate_action("click", {}, reset, "http://127.0.0.1:8000/reset").reason_code != "CONSEQUENTIAL_SECURITY_SETTING"

    # Moving money: blocked on a real site, even a demo bank, and allowed on the user's own app on a local host
    for label in ["Transfer", "Send Payment", "Apply Now", "Withdraw Funds"]:
        dec = gate.evaluate_action("click", {}, {"role": "button", "label": label}, "https://parabank.parasoft.com/parabank/transfer.htm")
        assert dec.reason_code == "CONSEQUENTIAL_PAYMENT_OR_ORDER", label
        assert gate.evaluate_action("click", {}, {"role": "button", "label": label}, "http://127.0.0.1:8000/transfer").reason_code != "CONSEQUENTIAL_PAYMENT_OR_ORDER"

    # Button labels: Deletion
    for label in ["Delete Account", "Terminate Account", "Erase Data", "Purge Records"]:
        dec = gate.evaluate_action(
            action_type="click",
            target_metadata={"role": "button", "label": label},
        )
        assert dec.decision == SafetyDecisionStatus.BLOCKED
        assert dec.reason_code == "CONSEQUENTIAL_DATA_DESTRUCTION"

    # Button labels: Security
    for label in ["Change Password", "Reset Password", "Generate API Key"]:
        dec = gate.evaluate_action(
            action_type="click",
            target_metadata={"role": "button", "label": label},
        )
        assert dec.decision == SafetyDecisionStatus.BLOCKED
        assert dec.reason_code == "CONSEQUENTIAL_SECURITY_SETTING"


def test_ambiguous_form_submission_deferral():
    """Verifies that generic buttons (Submit, Confirm, Continue) are deferred to prevent accidental dispatch."""
    gate = ExplorationSafetyGate(
        policy=DomainPolicyConfig(
            authorized_hostnames=["example.com"],
            defer_ambiguous_submissions=True,
        )
    )

    for ambig_label in ["Submit", "Confirm", "Continue", "Proceed", "Apply"]:
        dec = gate.evaluate_action(
            action_type="click",
            target_metadata={"role": "button", "label": ambig_label},
        )
        assert dec.decision == SafetyDecisionStatus.DEFERRED
        assert dec.reason_code == "AMBIGUOUS_SUBMISSION_INTENT"

    # Harmless button should remain allowed
    safe_dec = gate.evaluate_action(
        action_type="click",
        target_metadata={"role": "button", "label": "Next Page"},
    )
    assert safe_dec.decision == SafetyDecisionStatus.ALLOWED


def test_sensitive_field_input_blocking():
    """Verifies that autonomous typing into password or financial fields is blocked."""
    gate = ExplorationSafetyGate(policy=DomainPolicyConfig(authorized_hostnames=["example.com"]))

    # Password input field
    dec_pwd = gate.evaluate_action(
        action_type="input",
        action_params={"text": "secret123"},
        target_metadata={"attributes": {"type": "password", "name": "user_pass"}},
    )
    assert dec_pwd.decision == SafetyDecisionStatus.BLOCKED
    assert dec_pwd.reason_code == "SENSITIVE_CREDENTIAL_FIELD"

    # Credit card field
    dec_card = gate.evaluate_action(
        action_type="input",
        action_params={"text": "1234"},
        target_metadata={"attributes": {"name": "credit_card_num"}},
    )
    assert dec_card.decision == SafetyDecisionStatus.BLOCKED
    assert dec_card.reason_code == "SENSITIVE_PAYMENT_FIELD"

    # Card number pattern in text
    dec_digits = gate.evaluate_action(
        action_type="input",
        action_params={"text": "4111 2222 3333 4444"},
        target_metadata={"attributes": {"name": "general_input"}},
    )
    assert dec_digits.decision == SafetyDecisionStatus.BLOCKED
    assert dec_digits.reason_code == "SENSITIVE_CARD_DATA_DETECTED"

    # Safe search text is allowed
    dec_safe = gate.evaluate_action(
        action_type="input",
        action_params={"text": "test search"},
        target_metadata={"attributes": {"name": "q"}},
    )
    assert dec_safe.decision == SafetyDecisionStatus.ALLOWED


# =========================================================================
# RUNTIME AUDIT LOGGING & ORCHESTRATION TESTS
# =========================================================================

def test_audit_logging_structure():
    """Verifies that all safety decisions are appended to the in-memory audit log with full metadata."""
    gate = ExplorationSafetyGate(policy=DomainPolicyConfig(authorized_hostnames=["example.com"]))

    # Perform allowed and blocked actions
    gate.validate_url("https://example.com/catalog", candidate_id="c_1", run_id="run_100")
    gate.validate_url("https://attacker.test", candidate_id="c_2", run_id="run_100")
    gate.evaluate_action(action_type="checkout", candidate_id="c_3", run_id="run_100")

    log = gate.get_audit_log()
    assert len(log) == 3

    # Check fields
    assert log[0].decision == SafetyDecisionStatus.ALLOWED
    assert log[0].candidate_id == "c_1"
    assert log[0].normalized_hostname == "example.com"
    assert log[0].timestamp is not None

    assert log[1].decision == SafetyDecisionStatus.BLOCKED
    assert log[1].reason_code == "UNAUTHORIZED_HOSTNAME"
    assert log[1].candidate_id == "c_2"

    assert log[2].decision == SafetyDecisionStatus.BLOCKED
    assert log[2].reason_code == "CONSEQUENTIAL_ACTION_TYPE"


@pytest.mark.asyncio
async def test_llm_generated_action_intercepted_by_execution_gate(temp_store_dir):
    """
    Verifies that if the fallback LLM outputs an unauthorized navigation or destructive action,
    safe_multi_act intercepts and blocks it before execution.
    """
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    mock_browser_session = MagicMock()
    mock_browser_session.get_current_page_url = AsyncMock(return_value="https://example.com")
    mock_browser_session._cached_browser_state_summary = None

    adapter = PersistentExplorationAgent(
        task="Test LLM safety",
        browser_session=mock_browser_session,
        knowledge_store=store,
        config=ExplorationConfig(
            authorized_hostnames=["example.com"],
            enable_planner=False,
        ),
    )
    agent = adapter._build_agent()
    agent.tools.act = AsyncMock()

    # Model generates off-domain navigation
    unauthorized_nav = agent.ActionModel(navigate={"url": "https://malicious-site.com"})

    results = await agent.multi_act([unauthorized_nav])

    # Intercepted and blocked
    assert not agent.tools.act.called
    assert len(results) == 1
    assert "Blocked by safety policy" in results[0].error
    assert "UNAUTHORIZED_HOSTNAME" in results[0].error
