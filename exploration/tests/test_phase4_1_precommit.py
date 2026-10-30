from __future__ import annotations

import tempfile
import shutil
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_use.browser.events import (
    BrowserErrorEvent,
    NavigateToUrlEvent,
    TabCreatedEvent,
)
from browser_use.exploration import (
    DomainPolicyConfig,
    ExplorationConfig,
    ExplorationSafetyGate,
    PersistentExplorationAgent,
    PreCommitNavigationEnforcer,
    SafetyDecisionStatus,
)
from browser_use.knowledge.store import WebsiteKnowledgeStore


@pytest.fixture
def temp_store_dir():
    temp_dir = tempfile.mkdtemp(prefix="browser_use_phase4_1_test_")
    yield Path(temp_dir)
    try:
        shutil.rmtree(temp_dir, ignore_errors=True)
    except Exception:
        pass


@pytest.mark.asyncio
async def test_allowed_page_redirecting_to_unauthorized_hostname():
    """
    Verifies that when an allowed origin initiates or returns an HTTP redirect
    to an unauthorized destination, the pre-commit enforcer intercepts the redirect
    hop on the wire and fails the request before document commitment.
    """
    policy = DomainPolicyConfig(authorized_hostnames=["trusted.example.com"])
    gate = ExplorationSafetyGate(policy=policy)
    mock_session = MagicMock()
    enforcer = PreCommitNavigationEnforcer(browser_session=mock_session, safety_gate=gate)

    mock_cdp = MagicMock()
    mock_cdp.send.Fetch.continueRequest = AsyncMock()
    mock_cdp.send.Fetch.failRequest = AsyncMock()

    # Hop 1: Allowed request to trusted.example.com
    decision_1 = await enforcer.intercept_request(
        url="https://trusted.example.com/login",
        resource_type="Document",
        request_id="req_101",
        session_id="sess_1",
        cdp_client=mock_cdp,
    )
    assert decision_1.decision == SafetyDecisionStatus.ALLOWED
    mock_cdp.send.Fetch.continueRequest.assert_called_with(
        params={"requestId": "req_101"},
        session_id="sess_1",
    )
    assert not mock_cdp.send.Fetch.failRequest.called

    # Hop 2: Redirect hop (302) to unauthorized hostname
    mock_cdp.send.Fetch.continueRequest.reset_mock()
    decision_redirect = await enforcer.intercept_request(
        url="https://attacker.test/exfiltrate",
        resource_type="Document",
        response_status_code=302,
        request_id="req_102",
        session_id="sess_1",
        cdp_client=mock_cdp,
    )
    assert decision_redirect.decision == SafetyDecisionStatus.BLOCKED
    assert decision_redirect.reason_code == "UNAUTHORIZED_HOSTNAME"
    assert decision_redirect.normalized_hostname == "attacker.test"

    # Pre-commit failure issued via CDP before document commits
    mock_cdp.send.Fetch.failRequest.assert_called_once_with(
        params={"requestId": "req_102", "errorReason": "AccessDenied"},
        session_id="sess_1",
    )
    assert not mock_cdp.send.Fetch.continueRequest.called


@pytest.mark.asyncio
async def test_javascript_triggered_external_navigation():
    """
    Verifies that client-side JavaScript navigation (e.g. window.location.href = "https://evil.com")
    is intercepted by Fetch.requestPaused and blocked before document commitment.
    """
    policy = DomainPolicyConfig(authorized_hostnames=["app.example.com"])
    gate = ExplorationSafetyGate(policy=policy)
    mock_session = MagicMock()
    enforcer = PreCommitNavigationEnforcer(browser_session=mock_session, safety_gate=gate)

    mock_cdp = MagicMock()
    mock_cdp.send.Fetch.continueRequest = AsyncMock()
    mock_cdp.send.Fetch.failRequest = AsyncMock()

    decision = await enforcer.intercept_request(
        url="https://evil-destination.com/phishing",
        resource_type="Document",
        request_id="req_js_nav",
        session_id="sess_tab1",
        cdp_client=mock_cdp,
    )

    assert decision.decision == SafetyDecisionStatus.BLOCKED
    assert decision.reason_code == "UNAUTHORIZED_HOSTNAME"
    mock_cdp.send.Fetch.failRequest.assert_called_once_with(
        params={"requestId": "req_js_nav", "errorReason": "AccessDenied"},
        session_id="sess_tab1",
    )
    assert not mock_cdp.send.Fetch.continueRequest.called


@pytest.mark.asyncio
async def test_unauthorized_redirect_chain():
    """
    Verifies that multi-hop redirect chains (A -> B -> C) are evaluated at each hop:
    Hop 1: authorized -> allowed
    Hop 2: authorized redirector -> allowed
    Hop 3: unauthorized terminus -> blocked before commit.
    """
    policy = DomainPolicyConfig(
        authorized_hostnames=["origin.example.com", "auth.example.com"],
        allow_all_subdomains=False,
    )
    gate = ExplorationSafetyGate(policy=policy)
    mock_session = MagicMock()
    enforcer = PreCommitNavigationEnforcer(browser_session=mock_session, safety_gate=gate)

    mock_cdp = MagicMock()
    mock_cdp.send.Fetch.continueRequest = AsyncMock()
    mock_cdp.send.Fetch.failRequest = AsyncMock()

    # Hop 1
    d1 = await enforcer.intercept_request(
        url="https://origin.example.com/start",
        resource_type="Document",
        request_id="hop_1",
        session_id="s1",
        cdp_client=mock_cdp,
    )
    assert d1.decision == SafetyDecisionStatus.ALLOWED

    # Hop 2
    d2 = await enforcer.intercept_request(
        url="https://auth.example.com/oauth/authorize",
        resource_type="Document",
        response_status_code=302,
        request_id="hop_2",
        session_id="s1",
        cdp_client=mock_cdp,
    )
    assert d2.decision == SafetyDecisionStatus.ALLOWED

    # Hop 3: Redirected to rogue external domain
    d3 = await enforcer.intercept_request(
        url="https://rogue-service.test/callback",
        resource_type="Document",
        response_status_code=302,
        request_id="hop_3",
        session_id="s1",
        cdp_client=mock_cdp,
    )
    assert d3.decision == SafetyDecisionStatus.BLOCKED
    assert d3.reason_code == "UNAUTHORIZED_HOSTNAME"
    mock_cdp.send.Fetch.failRequest.assert_called_with(
        params={"requestId": "hop_3", "errorReason": "AccessDenied"},
        session_id="s1",
    )


@pytest.mark.asyncio
async def test_popup_opening_unauthorized_destination():
    """
    Verifies that when a popup or new tab is created targeting an unauthorized URL,
    the pre-commit enforcer closes the offending tab immediately.
    """
    policy = DomainPolicyConfig(authorized_hostnames=["portal.example.com"])
    gate = ExplorationSafetyGate(policy=policy)
    mock_session = MagicMock()
    mock_session._cdp_close_page = AsyncMock()
    enforcer = PreCommitNavigationEnforcer(browser_session=mock_session, safety_gate=gate)

    event = TabCreatedEvent(
        target_id="target_popup_999",
        url="https://malicious-popup.test/ad",
    )

    await enforcer.on_TabCreatedEvent(event)

    # Offending tab closed immediately
    mock_session._cdp_close_page.assert_called_once_with("target_popup_999")


@pytest.mark.asyncio
async def test_navigation_blocked_before_document_commitment_via_eventbus():
    """
    Verifies that direct navigation attempts via NavigateToUrlEvent are blocked
    before browser dispatch by raising a ValueError and emitting a BrowserErrorEvent.
    """
    policy = DomainPolicyConfig(authorized_hostnames=["safe.example.com"])
    gate = ExplorationSafetyGate(policy=policy)
    mock_session = MagicMock()
    mock_event_bus = MagicMock()
    mock_session.event_bus = mock_event_bus
    enforcer = PreCommitNavigationEnforcer(browser_session=mock_session, safety_gate=gate)

    event = NavigateToUrlEvent(url="https://blocked-destination.org/exploit")

    with pytest.raises(ValueError) as excinfo:
        await enforcer.on_NavigateToUrlEvent(event)

    assert "Pre-commit safety policy blocked navigation" in str(excinfo.value)
    assert "UNAUTHORIZED_HOSTNAME" in str(excinfo.value)
    assert mock_event_bus.dispatch.called
    emitted = mock_event_bus.dispatch.call_args[0][0]
    assert isinstance(emitted, BrowserErrorEvent)
    assert emitted.error_type == "NavigationBlocked"


@pytest.mark.asyncio
async def test_legitimate_authorized_navigation_and_subdomains():
    """
    Verifies that legitimate navigation within authorized hostnames and explicitly
    authorized subdomains is continued without disruption.
    """
    policy = DomainPolicyConfig(
        authorized_hostnames=["example.com"],
        authorized_subdomains=["api.example.com"],
        allow_all_subdomains=False,
    )
    gate = ExplorationSafetyGate(policy=policy)
    mock_session = MagicMock()
    enforcer = PreCommitNavigationEnforcer(browser_session=mock_session, safety_gate=gate)

    mock_cdp = MagicMock()
    mock_cdp.send.Fetch.continueRequest = AsyncMock()
    mock_cdp.send.Fetch.failRequest = AsyncMock()

    # Apex domain
    d_apex = await enforcer.intercept_request(
        url="https://example.com/docs",
        resource_type="Document",
        request_id="req_apex",
        cdp_client=mock_cdp,
    )
    assert d_apex.decision == SafetyDecisionStatus.ALLOWED
    mock_cdp.send.Fetch.continueRequest.assert_called_with(
        params={"requestId": "req_apex"},
        session_id=None,
    )

    # Authorized subdomain
    mock_cdp.send.Fetch.continueRequest.reset_mock()
    d_sub = await enforcer.intercept_request(
        url="https://api.example.com/v1/health",
        resource_type="Document",
        request_id="req_sub",
        cdp_client=mock_cdp,
    )
    assert d_sub.decision == SafetyDecisionStatus.ALLOWED
    mock_cdp.send.Fetch.continueRequest.assert_called_with(
        params={"requestId": "req_sub"},
        session_id=None,
    )
    assert not mock_cdp.send.Fetch.failRequest.called


@pytest.mark.asyncio
async def test_invalid_policy_fails_closed():
    """
    Verifies that when policy configuration is missing or invalid, all navigations fail closed.
    """
    empty_policy = DomainPolicyConfig(authorized_hostnames=[], authorized_subdomains=[])
    gate = ExplorationSafetyGate(policy=empty_policy)
    mock_session = MagicMock()
    enforcer = PreCommitNavigationEnforcer(browser_session=mock_session, safety_gate=gate)

    mock_cdp = MagicMock()
    mock_cdp.send.Fetch.failRequest = AsyncMock()

    decision = await enforcer.intercept_request(
        url="https://any-site.com",
        resource_type="Document",
        request_id="req_failclosed",
        cdp_client=mock_cdp,
    )
    assert decision.decision == SafetyDecisionStatus.INVALID_POLICY
    assert decision.reason_code == "MISSING_ALLOWLIST_CONFIG"
    mock_cdp.send.Fetch.failRequest.assert_called_once_with(
        params={"requestId": "req_failclosed", "errorReason": "AccessDenied"},
        session_id=None,
    )


@pytest.mark.asyncio
async def test_subresource_handling_within_allowed_document():
    """
    Verifies that legitimate non-document subresources (images, scripts, CSS) loaded
    by an allowed page are continued so pages render correctly.
    """
    policy = DomainPolicyConfig(authorized_hostnames=["example.com"])
    gate = ExplorationSafetyGate(policy=policy)
    mock_session = MagicMock()
    enforcer = PreCommitNavigationEnforcer(browser_session=mock_session, safety_gate=gate)

    mock_cdp = MagicMock()
    mock_cdp.send.Fetch.continueRequest = AsyncMock()
    mock_cdp.send.Fetch.failRequest = AsyncMock()

    # Image subresource
    d_img = await enforcer.intercept_request(
        url="https://cdn.example.com/assets/logo.png",
        resource_type="Image",
        request_id="req_img",
        cdp_client=mock_cdp,
    )
    assert d_img.decision == SafetyDecisionStatus.ALLOWED
    assert d_img.reason_code == "SUBRESOURCE_ALLOWED"
    mock_cdp.send.Fetch.continueRequest.assert_called_with(
        params={"requestId": "req_img"},
        session_id=None,
    )
    assert not mock_cdp.send.Fetch.failRequest.called


@pytest.mark.asyncio
async def test_adapter_attaches_precommit_enforcer(temp_store_dir):
    """
    Verifies that PersistentExplorationAgent instantiates and attaches PreCommitNavigationEnforcer
    to the active browser session upon run().
    """
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    mock_browser = MagicMock()
    mock_browser.start = AsyncMock()
    mock_browser.get_current_page_url = AsyncMock(return_value="about:blank")
    mock_browser.event_bus = MagicMock()
    mock_browser._cdp_client_root = None

    adapter = PersistentExplorationAgent(
        task="Test task",
        browser_session=mock_browser,
        knowledge_store=store,
        config=ExplorationConfig(authorized_hostnames=["example.com"]),
    )

    assert hasattr(adapter, "precommit_enforcer")
    assert isinstance(adapter.precommit_enforcer, PreCommitNavigationEnforcer)
    assert adapter.precommit_enforcer.browser_session == mock_browser
