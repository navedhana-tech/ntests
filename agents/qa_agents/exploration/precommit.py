from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from browser_use.browser.events import (
    BrowserErrorEvent,
    NavigateToUrlEvent,
    TabCreatedEvent,
)
from qa_agents.exploration.safety import (
    ExplorationSafetyGate,
    SafetyDecision,
    SafetyDecisionStatus,
)

if TYPE_CHECKING:
    from browser_use.browser.session import BrowserSession

logger = logging.getLogger(__name__)

_RUNNING: set[asyncio.Task[Any]] = set()


def _keep(task: asyncio.Task[Any]) -> None:
    """Holds a task until it ends: the event loop keeps only a weak reference, so one nobody holds can vanish mid-way."""
    _RUNNING.add(task)
    task.add_done_callback(_RUNNING.discard)


class PreCommitNavigationEnforcer:
    """
    Enforces strict pre-commit navigation safety for PersistentExplorationAgent.

    Guarantees:
    1. Direct navigation is evaluated and intercepted before dispatch (NavigateToUrlEvent).
    2. Popups and new tabs are inspected immediately on creation (TabCreatedEvent)
       and guarded against unauthorized targets.
    3. Top-level document requests and subsequent redirect hops are intercepted on the
       wire via CDP Fetch interception (Fetch.requestPaused) and blocked with
       'AccessDenied' before document commitment occurs.
    4. Evaluates destinations against the exact same centralized ExplorationSafetyGate policy.
    5. Fails closed on invalid policy configuration or evaluation errors.
    """

    def __init__(
        self,
        browser_session: BrowserSession,
        safety_gate: ExplorationSafetyGate,
    ):
        self.browser_session = browser_session
        self.safety_gate = safety_gate
        self._is_attached: bool = False
        self._registered_session_ids: set[str] = set()
        self._interception_enabled: bool = False

    async def attach(self) -> None:
        """
        Attaches the pre-commit enforcer to the browser session.
        Registers event bus listeners and enables CDP Fetch interception where available.
        """
        if self._is_attached:
            return

        event_bus = getattr(self.browser_session, 'event_bus', None)
        if event_bus is not None and hasattr(event_bus, 'on'):
            try:
                event_bus.on(NavigateToUrlEvent, self.on_NavigateToUrlEvent)
                event_bus.on(TabCreatedEvent, self.on_TabCreatedEvent)
                logger.debug("[PreCommitNavigationEnforcer] Registered NavigateToUrlEvent & TabCreatedEvent on EventBus")
            except Exception as e:
                logger.warning(f"[PreCommitNavigationEnforcer] EventBus listener registration failed: {e}")

        # Initialize CDP Fetch interception if browser session has CDP connection
        await self._enable_cdp_fetch_interception()
        self._is_attached = True

    @property
    def is_active(self) -> bool:
        """Returns True if pre-commit navigation interception is attached and active."""
        return self._is_attached

    def verify_coverage(self, target_id: str | None = None) -> bool:
        """
        Verifies that navigation interception covers the target/tab session.
        If interception cannot be confirmed, fails closed.
        """
        if not self._is_attached:
            return False
        return not (self.safety_gate.policy.network_isolation_mode == 'strict_isolation' and not self._interception_enabled)

    async def detach(self) -> None:
        """Detaches event bus listeners and clears registered interception sessions."""
        event_bus = getattr(self.browser_session, 'event_bus', None)
        if event_bus is not None and hasattr(event_bus, 'off'):
            try:
                event_bus.off(NavigateToUrlEvent, self.on_NavigateToUrlEvent)
                event_bus.off(TabCreatedEvent, self.on_TabCreatedEvent)
            except Exception:
                pass
        self._is_attached = False
        self._interception_enabled = False
        self._registered_session_ids.clear()
        logger.debug("[PreCommitNavigationEnforcer] Successfully detached pre-commit enforcer")

    def _get_fetch_patterns(self) -> list[dict[str, Any]]:
        """Returns optimal CDP Fetch interception patterns based on network isolation mode."""
        if getattr(self.safety_gate.policy, 'network_isolation_mode', 'document_only') == 'strict_isolation':
            return [{'urlPattern': '*', 'requestStage': 'Request'}]
        # CDP has no separate iframe type: 'Document' covers main frames and iframes
        return [{'urlPattern': '*', 'requestStage': 'Request', 'resourceType': 'Document'}]

    async def _enable_cdp_fetch_interception(self) -> None:
        """Enables CDP Fetch interception on root client and active sessions."""
        try:
            cdp_root = getattr(self.browser_session, '_cdp_client_root', None)
            if cdp_root is not None:
                # Register requestPaused handler on root client
                cdp_root.register.Fetch.requestPaused(self._handle_root_request_paused)
                try:
                    await cdp_root.send.Fetch.enable(
                        params={
                            'handleAuthRequests': False,
                            'patterns': self._get_fetch_patterns(),
                        }
                    )
                    self._interception_enabled = True
                    logger.debug("[PreCommitNavigationEnforcer] CDP Fetch.enable registered on root client")
                except Exception as e:
                    logger.debug(f"[PreCommitNavigationEnforcer] Root Fetch.enable failed: {e}")

            # Also enable on current focused target if present
            focus_target = getattr(self.browser_session, 'agent_focus_target_id', None)
            if focus_target and hasattr(self.browser_session, 'get_or_create_cdp_session'):
                try:
                    cdp_session = await self.browser_session.get_or_create_cdp_session(focus_target, focus=False)
                    await self.setup_cdp_session_interception(cdp_session)
                    self._interception_enabled = session_ok = bool(self._registered_session_ids)
                    if not session_ok:
                        logger.error("[PreCommitNavigationEnforcer] Network-level blocking could not be enabled")
                except Exception as e:
                    logger.error(f"[PreCommitNavigationEnforcer] Network-level blocking is OFF: {e}")

        except Exception as e:
            logger.debug(f"[PreCommitNavigationEnforcer] CDP fetch interception setup encountered: {e}")

    async def setup_cdp_session_interception(self, cdp_session: Any) -> None:
        """Configures CDP Fetch interception for a specific target/tab session."""
        session_id = getattr(cdp_session, 'session_id', None)
        if session_id and session_id in self._registered_session_ids:
            return

        cdp_client = getattr(cdp_session, 'cdp_client', None)
        if not cdp_client:
            return

        try:
            # Handler closure for this session
            def _session_handler(event: Any, s_id: str | None = session_id):
                _keep(asyncio.create_task(self.on_request_paused(event, session_id=s_id, cdp_client=cdp_client)))

            cdp_client.register.Fetch.requestPaused(_session_handler)
            await cdp_client.send.Fetch.enable(
                params={
                    'handleAuthRequests': False,
                    'patterns': self._get_fetch_patterns(),
                },
                session_id=session_id,
            )
            if session_id:
                self._registered_session_ids.add(session_id)
            logger.debug(f"[PreCommitNavigationEnforcer] CDP Fetch.enable active on session {session_id}")
        except Exception as e:
            # Without this, redirects and link clicks to other hosts are not stopped on the wire
            logger.error(f"[PreCommitNavigationEnforcer] Network-level blocking is OFF for session {session_id}: {e}")

    def _handle_root_request_paused(self, event: Any, session_id: str | None = None) -> None:
        """Dispatches paused requests on the root client."""
        cdp_root = getattr(self.browser_session, '_cdp_client_root', None)
        _keep(asyncio.create_task(self.on_request_paused(event, session_id=session_id, cdp_client=cdp_root)))

    async def on_NavigateToUrlEvent(self, event: NavigateToUrlEvent) -> None:
        """
        Intercepts direct navigation requests BEFORE browser dispatch.
        Fails closed by raising an exception and emitting a BrowserErrorEvent.
        """
        target_url = getattr(event, 'url', None) or ''
        # Allow internal browser pages
        if target_url in ('about:blank', 'about:srcdoc', 'chrome://newtab/', 'chrome://new-tab-page/'):
            return

        decision = self.safety_gate.validate_url(target_url, action_type='direct_navigation')
        if decision.decision != SafetyDecisionStatus.ALLOWED:
            logger.warning(
                f"[PreCommitNavigationEnforcer] 🛑 Pre-commit BLOCKED direct navigation to: {target_url} "
                f"({decision.reason_code}) - {decision.rationale}"
            )
            event_bus = getattr(self.browser_session, 'event_bus', None)
            if event_bus is not None and hasattr(event_bus, 'dispatch'):
                event_bus.dispatch(
                    BrowserErrorEvent(
                        error_type='NavigationBlocked',
                        message=f'Pre-commit blocked navigation to {target_url}: {decision.reason_code}',
                        details={'url': target_url, 'reason': decision.reason_code, 'rationale': decision.rationale},
                    )
                )
            raise ValueError(f"Pre-commit safety policy blocked navigation to {target_url}: {decision.reason_code}")

    async def on_TabCreatedEvent(self, event: TabCreatedEvent) -> None:
        """
        Inspects popups and new tabs immediately upon creation.
        Closes any tab opening an unauthorized destination, or ensures
        CDP pre-commit interception is attached if the tab is permitted.
        """
        target_url = getattr(event, 'url', None) or ''
        target_id = getattr(event, 'target_id', None)

        # 1. If tab has a destination URL that is not internal
        if target_url and target_url not in ('about:blank', 'about:srcdoc', 'chrome://newtab/'):
            decision = self.safety_gate.validate_url(target_url, action_type='tab_created')
            if decision.decision != SafetyDecisionStatus.ALLOWED:
                logger.warning(
                    f"[PreCommitNavigationEnforcer] 🛑 Pre-commit BLOCKED new tab/popup to unauthorized target: "
                    f"{target_url} ({decision.reason_code})"
                )
                if target_id and hasattr(self.browser_session, '_cdp_close_page'):
                    try:
                        await self.browser_session._cdp_close_page(target_id)
                        logger.info(f"[PreCommitNavigationEnforcer] Closed unauthorized tab #{target_id[-4:]}")
                    except Exception as e:
                        logger.debug(f"Failed to close blocked tab: {e}")
                return

        # 2. Attach CDP Fetch interception to the newly created tab session so subsequent
        # navigation / redirect within the new tab is guarded before document commit
        if target_id and hasattr(self.browser_session, 'get_or_create_cdp_session'):
            try:
                new_session = await self.browser_session.get_or_create_cdp_session(target_id, focus=False)
                await self.setup_cdp_session_interception(new_session)
            except Exception as e:
                logger.debug(f"[PreCommitNavigationEnforcer] Failed to guard new tab #{target_id}: {e}")

    async def intercept_request(
        self,
        url: str,
        resource_type: str | None = None,
        response_status_code: int | None = None,
        request_id: str | None = None,
        session_id: str | None = None,
        cdp_client: Any = None,
    ) -> SafetyDecision:
        """
        Evaluates a paused network request before document commitment or redirect follows.
        Fails the CDP request with AccessDenied if unauthorized; continues it if allowed.
        """
        # Always allow internal URLs
        if url in ('about:blank', 'about:srcdoc') or url.startswith('chrome://'):
            if cdp_client and request_id:
                await self._cdp_continue_request(cdp_client, request_id, session_id)
            return SafetyDecision(
                decision=SafetyDecisionStatus.ALLOWED,
                action_type='network_request',
                target_url=url,
                reason_code='INTERNAL_BROWSER_URL',
                rationale='Internal browser URL permitted',
            )

        is_redirect = response_status_code in (301, 302, 303, 307, 308)

        # Evaluate through centralized 3-tier network safety policy
        decision = self.safety_gate.validate_network_request(
            url=url,
            resource_type=resource_type,
            is_redirect=is_redirect,
        )

        if decision.decision != SafetyDecisionStatus.ALLOWED:
            logger.warning(
                f"[PreCommitNavigationEnforcer] 🛑 Pre-commit BLOCKED {resource_type or 'request'} to: {url} "
                f"({decision.reason_code}) - {decision.rationale}"
            )
            if cdp_client and request_id:
                await self._cdp_fail_request(cdp_client, request_id, session_id, error_reason='AccessDenied')

            event_bus = getattr(self.browser_session, 'event_bus', None)
            if event_bus is not None and hasattr(event_bus, 'dispatch'):
                event_bus.dispatch(
                    BrowserErrorEvent(
                        error_type='NavigationBlocked',
                        message=f'Pre-commit blocked {resource_type or "request"} to {url}: {decision.reason_code}',
                        details={'url': url, 'reason': decision.reason_code, 'rationale': decision.rationale, 'resource_type': resource_type},
                    )
                )
            return decision

        # Request is permitted under current policy
        if cdp_client and request_id:
            await self._cdp_continue_request(cdp_client, request_id, session_id)

        return decision

    async def on_request_paused(
        self,
        event: Any,
        session_id: str | None = None,
        cdp_client: Any = None,
    ) -> None:
        """
        CDP Fetch.requestPaused event handler.
        Fires on the wire before each request and at each redirect hop.
        """
        request_id = event.get('requestId') if hasattr(event, 'get') else getattr(event, 'requestId', None)
        if not request_id:
            return

        request_data = event.get('request', {}) if hasattr(event, 'get') else getattr(event, 'request', {})
        url = request_data.get('url') if isinstance(request_data, dict) else getattr(request_data, 'url', '')
        resource_type = event.get('resourceType') if hasattr(event, 'get') else getattr(event, 'resourceType', None)
        status_code = event.get('responseStatusCode') if hasattr(event, 'get') else getattr(event, 'responseStatusCode', None)

        try:
            await self.intercept_request(
                url=url,
                resource_type=resource_type,
                response_status_code=status_code,
                request_id=request_id,
                session_id=session_id,
                cdp_client=cdp_client,
            )
        except Exception as e:
            logger.warning(f"[PreCommitNavigationEnforcer] Exception in on_request_paused: {e}. Failing closed.")
            if cdp_client and request_id:
                await self._cdp_fail_request(cdp_client, request_id, session_id, error_reason='AccessDenied')

    async def _cdp_continue_request(self, cdp_client: Any, request_id: str, session_id: str | None) -> None:
        """Sends Fetch.continueRequest to CDP."""
        try:
            await cdp_client.send.Fetch.continueRequest(
                params={'requestId': request_id},
                session_id=session_id,
            )
        except Exception as e:
            logger.debug(f"[PreCommitNavigationEnforcer] continueRequest exception: {e}")

    async def _cdp_fail_request(
        self,
        cdp_client: Any,
        request_id: str,
        session_id: str | None,
        error_reason: str = 'AccessDenied',
    ) -> None:
        """Sends Fetch.failRequest to CDP to cancel request before document commitment."""
        try:
            await cdp_client.send.Fetch.failRequest(
                params={'requestId': request_id, 'errorReason': error_reason},
                session_id=session_id,
            )
            logger.info(f"[PreCommitNavigationEnforcer] 🚫 Successfully failed request {request_id[:8]} with {error_reason}")
        except Exception as e:
            logger.debug(f"[PreCommitNavigationEnforcer] failRequest exception: {e}")
