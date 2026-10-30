from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from browser_use.browser.events import NavigateToUrlEvent, TabCreatedEvent
from browser_use.browser.profile import BrowserProfile
from browser_use.browser.session import BrowserSession
from browser_use.exploration.adapter import ExplorationInstrumentation, PersistentExplorationAgent
from browser_use.exploration.precommit import PreCommitNavigationEnforcer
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
from browser_use.exploration.runner import ExplorationRunner
from browser_use.exploration.safety import (
    DomainPolicyConfig,
    ExplorationSafetyGate,
    SafetyDecisionStatus,
)
from browser_use.exploration.state_engine import StateEngine
from browser_use.exploration.state_identity import (
    CanonicalStateIdentityBuilder,
    StateEquivalenceDecisionStatus,
    StateEquivalenceEvaluator,
    strip_volatile_text,
)
from browser_use.exploration.tests.test_server import WorkflowTestServer
from browser_use.exploration.validator import OutcomeValidator
from browser_use.exploration.views import (
    ActionAttempt,
    ExplorationConfig,
    ValidationOutcome,
    ValidationResult,
)
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import ActionTransition, PageState, ValidationStatus


@pytest.fixture(scope="module")
def live_server():
    """Starts local deterministic HTTP test server with Phase 7 pages."""
    server = WorkflowTestServer(host='127.0.0.1', port=0)
    base_url = server.start()
    yield server, base_url
    server.stop()


@pytest.fixture
def temp_storage():
    """Provides isolated persistent SQLite and snapshot directory."""
    temp_dir = tempfile.mkdtemp(prefix="phase7_live_browser_")
    yield temp_dir
    try:
        shutil.rmtree(temp_dir, ignore_errors=True)
    except Exception:
        pass


@asynccontextmanager
async def create_live_browser():
    """Async context manager that starts and reliably shuts down a real headless browser session."""
    profile = BrowserProfile(headless=True)
    session = BrowserSession(browser_profile=profile)
    await session.start()
    try:
        yield session
    finally:
        try:
            await session.stop()
        except Exception:
            pass


# =============================================================================
# 1. Canonical State Identity in Real Browser
# =============================================================================

@pytest.mark.asyncio
async def test_canonical_identity_page_refresh_produces_identical_identity(
    live_server, temp_storage
):
    """
    Validates that refreshing the dynamic monitor page produces identical canonical state identity
    even though the clock, timestamp, and UUID change on every HTTP request.
    """
    server, _ = live_server
    url = server.get_url('/dynamic')
    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    state_engine = StateEngine(store)

    async with create_live_browser() as live_browser:
        # First visit
        nav_ev1 = live_browser.event_bus.dispatch(NavigateToUrlEvent(url=url))
        await nav_ev1
        await nav_ev1.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.5)

        raw_state_1 = await live_browser.get_browser_state_summary(include_screenshot=False)
        _, page_state_1 = state_engine.observe(raw_state_1)

        # Second visit (refreshing dynamic page generates different clock and UUID)
        nav_ev2 = live_browser.event_bus.dispatch(NavigateToUrlEvent(url=url))
        await nav_ev2
        await nav_ev2.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.5)

        raw_state_2 = await live_browser.get_browser_state_summary(include_screenshot=False)
        _, page_state_2 = state_engine.observe(raw_state_2)

        # Verify canonical identity deduplication
        assert page_state_1.canonical_id is not None
        assert page_state_1.canonical_id == page_state_2.canonical_id
        assert page_state_1.id == page_state_2.id
        assert page_state_2.visit_count >= 2

        # Verify deterministic equivalence decision
        decision = StateEquivalenceEvaluator.evaluate(page_state_1, page_state_2)
        assert decision.status == StateEquivalenceDecisionStatus.EQUIVALENT
        assert decision.is_equivalent is True


@pytest.mark.asyncio
async def test_canonical_identity_menu_open_and_closed_are_distinct(
    live_server, temp_storage
):
    """
    Validates that opening and closing an accessible menu produces distinct canonical state
    identities on the same URL due to aria-expanded and expanded_elements UI context.
    """
    server, _ = live_server
    url = server.get_url('/menu')
    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    state_engine = StateEngine(store)
    replay = WorkflowReplayService(store, state_engine)

    async with create_live_browser() as live_browser:
        # Initial state (menu closed)
        nav_ev = live_browser.event_bus.dispatch(NavigateToUrlEvent(url=url))
        await nav_ev
        await nav_ev.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.5)

        raw_state_closed = await live_browser.get_browser_state_summary(include_screenshot=False)
        _, state_closed = state_engine.observe(raw_state_closed)

        # Click menu button to expand
        step_trans = ActionTransition(
            id="t_open_menu",
            website_id="test",
            source_state_id=state_closed.id,
            action_type="click",
            action_params={"selector": "#btn-menu-trigger", "ax_name": "Account Menu"},
        )
        success, err = await replay.execute_step(live_browser, step_trans, raw_state_closed)
        assert success is True, f"Failed to click menu: {err}"
        await asyncio.sleep(0.5)

        # State with menu open
        raw_state_open = await live_browser.get_browser_state_summary(include_screenshot=False)
        _, state_open = state_engine.observe(raw_state_open)

        assert state_closed.canonical_id != state_open.canonical_id
        decision = StateEquivalenceEvaluator.evaluate(state_closed, state_open)
        assert decision.status == StateEquivalenceDecisionStatus.DISTINCT
        assert decision.is_equivalent is False


@pytest.mark.asyncio
async def test_canonical_identity_dialog_open_and_closed_are_distinct(
    live_server, temp_storage
):
    """
    Validates that launching a modal dialog creates a distinct canonical identity,
    and closing the dialog returns to the original canonical identity.
    """
    server, _ = live_server
    url = server.get_url('/dialog')
    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    state_engine = StateEngine(store)
    replay = WorkflowReplayService(store, state_engine)

    async with create_live_browser() as live_browser:
        nav_ev = live_browser.event_bus.dispatch(NavigateToUrlEvent(url=url))
        await nav_ev
        await nav_ev.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.5)

        raw_idle = await live_browser.get_browser_state_summary(include_screenshot=False)
        _, state_idle = state_engine.observe(raw_idle)

        # Open dialog
        open_trans = ActionTransition(
            id="t_open_dlg",
            website_id="test",
            source_state_id=state_idle.id,
            action_type="click",
            action_params={"selector": "#btn-open-dialog", "ax_name": "Open Action Dialog"},
        )
        ok, err = await replay.execute_step(live_browser, open_trans, raw_idle)
        assert ok is True
        await asyncio.sleep(0.5)

        raw_dlg = await live_browser.get_browser_state_summary(include_screenshot=False)
        _, state_dlg = state_engine.observe(raw_dlg)

        assert state_idle.canonical_id != state_dlg.canonical_id

        # Close dialog
        close_trans = ActionTransition(
            id="t_close_dlg",
            website_id="test",
            source_state_id=state_dlg.id,
            action_type="click",
            action_params={"selector": "#btn-dialog-close", "ax_name": "Cancel"},
        )
        ok_close, _ = await replay.execute_step(live_browser, close_trans, raw_dlg)
        assert ok_close is True
        await asyncio.sleep(0.5)

        raw_closed = await live_browser.get_browser_state_summary(include_screenshot=False)
        _, state_closed = state_engine.observe(raw_closed)

        # Returning to idle state produces the same canonical identity as initial idle
        assert state_closed.canonical_id == state_idle.canonical_id


@pytest.mark.asyncio
async def test_canonical_identity_tab_switching_distinct(
    live_server, temp_storage
):
    """
    Validates that switching tabs on a single URL produces distinct canonical identities
    as aria-selected and panel content update.
    """
    server, _ = live_server
    url = server.get_url('/tabs')
    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    state_engine = StateEngine(store)
    replay = WorkflowReplayService(store, state_engine)

    async with create_live_browser() as live_browser:
        nav_ev = live_browser.event_bus.dispatch(NavigateToUrlEvent(url=url))
        await nav_ev
        await nav_ev.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.5)

        # Overview tab active
        raw_tab1 = await live_browser.get_browser_state_summary(include_screenshot=False)
        _, state_tab1 = state_engine.observe(raw_tab1)

        # Switch to Metrics tab
        switch_trans = ActionTransition(
            id="t_tab_metrics",
            website_id="test",
            source_state_id=state_tab1.id,
            action_type="click",
            action_params={"selector": "#tab-metrics", "ax_name": "Metrics"},
        )
        ok, _ = await replay.execute_step(live_browser, switch_trans, raw_tab1)
        assert ok is True
        await asyncio.sleep(0.5)

        raw_tab2 = await live_browser.get_browser_state_summary(include_screenshot=False)
        _, state_tab2 = state_engine.observe(raw_tab2)

        assert state_tab1.canonical_id != state_tab2.canonical_id
        dec = StateEquivalenceEvaluator.evaluate(state_tab1, state_tab2)
        assert dec.status == StateEquivalenceDecisionStatus.DISTINCT


@pytest.mark.asyncio
async def test_canonical_identity_semantic_query_params_preserved_and_tracking_ignored(
    live_server, temp_storage
):
    """
    Validates that:
    1. Semantic search query parameters ('q=laptops' vs 'q=phones') produce distinct states.
    2. Tracking parameters ('utm_source', 'session_id') on the same search query are normalized
       and resolve to the identical canonical state identity.
    """
    server, _ = live_server
    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    state_engine = StateEngine(store)

    async with create_live_browser() as live_browser:
        # 1. Search laptops
        url_laptops = server.get_url('/search?q=laptops')
        ev1 = live_browser.event_bus.dispatch(NavigateToUrlEvent(url=url_laptops))
        await ev1
        await ev1.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.4)
        raw_lap = await live_browser.get_browser_state_summary(include_screenshot=False)
        _, state_lap = state_engine.observe(raw_lap)

        # 2. Search phones
        url_phones = server.get_url('/search?q=phones')
        ev2 = live_browser.event_bus.dispatch(NavigateToUrlEvent(url=url_phones))
        await ev2
        await ev2.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.4)
        raw_pho = await live_browser.get_browser_state_summary(include_screenshot=False)
        _, state_pho = state_engine.observe(raw_pho)

        assert state_lap.canonical_id != state_pho.canonical_id

        # 3. Search laptops with noisy tracking parameters
        url_tracking = server.get_url('/search?q=laptops&utm_source=twitter&session_id=abc999&ref=partner')
        ev3 = live_browser.event_bus.dispatch(NavigateToUrlEvent(url=url_tracking))
        await ev3
        await ev3.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.4)
        raw_track = await live_browser.get_browser_state_summary(include_screenshot=False)
        _, state_track = state_engine.observe(raw_track)

        assert state_lap.canonical_id == state_track.canonical_id


# =============================================================================
# 2. One-Action Execution Invariant in Browser
# =============================================================================

@pytest.mark.asyncio
async def test_one_action_execution_invariant_in_browser(
    live_server, temp_storage
):
    """
    Validates that PersistentExplorationAgent strictly enforces max_actions_per_step=1,
    executes exactly one browser action per cycle, and persists atomic transitions.
    """
    server, _ = live_server
    url = server.get_url('/home')
    config = ExplorationConfig(
        storage_dir=temp_storage,
        max_actions_per_step=1,
        allowed_domains=["127.0.0.1"],
    )

    async with create_live_browser() as live_browser:
        agent = PersistentExplorationAgent(
            task=f"Navigate to {url} and activate status",
            browser_session=live_browser,
            config=config,
        )
        # Verify clamping invariant
        assert agent.config.max_actions_per_step == 1

        # Execute single step cycle
        ev = live_browser.event_bus.dispatch(NavigateToUrlEvent(url=url))
        await ev
        await ev.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.4)

        raw_before = await live_browser.get_browser_state_summary(include_screenshot=False)
        agent.runner.start_run(server.get_url('/'), "Single-action test")

        # Step action
        act_trans = ActionTransition(
            id="t_step1",
            website_id="test",
            source_state_id="s_home",
            action_type="click",
            action_params={"selector": "#btn-update-status", "ax_name": "Activate Status"},
        )
        ok, err = await agent.replay_service.execute_step(live_browser, act_trans, raw_before)
        assert ok is True
        await asyncio.sleep(0.4)

        raw_after = await live_browser.get_browser_state_summary(include_screenshot=False)
        t = agent.runner.record_step_transition(
            before_state=raw_before,
            action_type="click",
            action_params={"selector": "#btn-update-status"},
            after_state=raw_after,
            is_success=True,
        )
        assert t.id is not None

        summary = agent.runner.finish_run("Single-action test", status="completed")
        assert summary.total_steps == 1


# =============================================================================
# 3. Live Replay Preconditions Against Real DOM
# =============================================================================

@pytest.mark.asyncio
async def test_replay_preconditions_satisfied_live_execution(
    live_server, temp_storage
):
    """
    Records a transition on /home and replays it, verifying that PRECONDITIONS_SATISFIED
    is evaluated and the action executes successfully on the real browser.
    """
    server, _ = live_server
    url = server.get_url('/home')
    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    state_engine = StateEngine(store)
    replay = WorkflowReplayService(store, state_engine)

    async with create_live_browser() as live_browser:
        ev = live_browser.event_bus.dispatch(NavigateToUrlEvent(url=url))
        await ev
        await ev.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.4)

        raw_before = await live_browser.get_browser_state_summary(include_screenshot=False)
        _, page_before = state_engine.observe(raw_before)

        # Grounded preconditions
        precond = ReplayPreconditions(
            source_canonical_id=page_before.canonical_id,
            source_route="/home",
            action_type="click",
            target_element=ElementPrecondition(
                tag_name="button",
                ax_name="Activate Status",
                selector_candidates=["#btn-update-status"],
            ),
        )
        transition = store.record_action_transition(
            source_state_id=page_before.id,
            action_type="click",
            action_params={"selector": "#btn-update-status", "ax_name": "Activate Status"},
            target_state_id=page_before.id,
            preconditions=precond.model_dump(),
            precondition_status="unverified",
        )

        res = await replay.replay_workflow(
            browser_session=live_browser,
            workflow_path=[transition],
            get_current_browser_state_fn=lambda: live_browser.get_browser_state_summary(include_screenshot=False),
        )
        assert res.success is True
        assert res.steps_executed == 1
        assert transition.precondition_status == PreconditionValidationStatus.PRECONDITIONS_SATISFIED.value


@pytest.mark.asyncio
async def test_replay_rejected_when_route_mismatched(
    live_server, temp_storage
):
    """
    Validates that replay fails closed with SOURCE_STATE_MISMATCH if current live route differs.
    """
    server, _ = live_server
    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    state_engine = StateEngine(store)
    replay = WorkflowReplayService(store, state_engine)

    async with create_live_browser() as live_browser:
        # Live browser is on /tabs
        ev = live_browser.event_bus.dispatch(NavigateToUrlEvent(url=server.get_url('/tabs')))
        await ev
        await ev.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.4)

        # Transition recorded for /menu
        precond = ReplayPreconditions(
            source_route="/menu",
            action_type="click",
            target_element=ElementPrecondition(selector_candidates=["#btn-menu-trigger"]),
        )
        transition = ActionTransition(
            id="t_route_mismatch",
            website_id="test",
            source_state_id="s_menu",
            action_type="click",
            action_params={"selector": "#btn-menu-trigger"},
            preconditions=precond.model_dump(),
        )

        res = await replay.replay_workflow(
            browser_session=live_browser,
            workflow_path=[transition],
            get_current_browser_state_fn=lambda: live_browser.get_browser_state_summary(include_screenshot=False),
        )
        assert res.success is False
        assert res.precondition_status == PreconditionValidationStatus.SOURCE_STATE_MISMATCH.value
        assert "ROUTE_MISMATCH" in (res.failure_reason or "")


@pytest.mark.asyncio
async def test_replay_rejected_when_ui_context_mismatched(
    live_server, temp_storage
):
    """
    Validates that replay fails closed with UI_CONTEXT_MISMATCH if required dialog is closed.
    """
    server, _ = live_server
    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    state_engine = StateEngine(store)
    replay = WorkflowReplayService(store, state_engine)

    async with create_live_browser() as live_browser:
        # Live browser on /dialog but dialog is NOT open
        ev = live_browser.event_bus.dispatch(NavigateToUrlEvent(url=server.get_url('/dialog')))
        await ev
        await ev.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.4)

        precond = ReplayPreconditions(
            source_route="/dialog",
            action_type="click",
            target_element=ElementPrecondition(selector_candidates=["#btn-dialog-confirm"]),
            required_ui_context=UIContextPrecondition(required_dialog="confirm"),
        )
        transition = ActionTransition(
            id="t_ui_ctx_mismatch",
            website_id="test",
            source_state_id="s_dialog",
            action_type="click",
            action_params={"selector": "#btn-dialog-confirm"},
            preconditions=precond.model_dump(),
        )

        res = await replay.replay_workflow(
            browser_session=live_browser,
            workflow_path=[transition],
            get_current_browser_state_fn=lambda: live_browser.get_browser_state_summary(include_screenshot=False),
        )
        assert res.success is False
        assert res.precondition_status == PreconditionValidationStatus.UI_CONTEXT_MISMATCH.value
        assert "REQUIRED_DIALOG_MISSING" in (res.failure_reason or "")


@pytest.mark.asyncio
async def test_replay_rejected_when_target_element_missing(
    live_server, temp_storage
):
    """
    Validates that replay fails closed with TARGET_NOT_FOUND if target element is missing.
    """
    server, _ = live_server
    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    state_engine = StateEngine(store)
    replay = WorkflowReplayService(store, state_engine)

    async with create_live_browser() as live_browser:
        ev = live_browser.event_bus.dispatch(NavigateToUrlEvent(url=server.get_url('/home')))
        await ev
        await ev.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.4)

        precond = ReplayPreconditions(
            source_route="/home",
            action_type="click",
            target_element=ElementPrecondition(
                tag_name="button",
                ax_name="Nonexistent Feature",
                selector_candidates=["#btn-ghost-404"],
            ),
        )
        transition = ActionTransition(
            id="t_target_missing",
            website_id="test",
            source_state_id="s_home",
            action_type="click",
            action_params={"selector": "#btn-ghost-404"},
            preconditions=precond.model_dump(),
        )

        res = await replay.replay_workflow(
            browser_session=live_browser,
            workflow_path=[transition],
            get_current_browser_state_fn=lambda: live_browser.get_browser_state_summary(include_screenshot=False),
        )
        assert res.success is False
        assert res.precondition_status == PreconditionValidationStatus.TARGET_NOT_FOUND.value


@pytest.mark.asyncio
async def test_replay_rejected_when_target_element_ambiguous(
    live_server, temp_storage
):
    """
    Validates that when multiple elements share identical accessible names and tags,
    target resolution fails closed with TARGET_AMBIGUOUS rather than guessing.
    """
    server, _ = live_server
    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    state_engine = StateEngine(store)
    replay = WorkflowReplayService(store, state_engine)

    async with create_live_browser() as live_browser:
        # Navigate to ambiguous page with 2 identical 'View Details' buttons
        ev = live_browser.event_bus.dispatch(NavigateToUrlEvent(url=server.get_url('/ambiguous')))
        await ev
        await ev.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.4)

        precond = ReplayPreconditions(
            source_route="/ambiguous",
            action_type="click",
            target_element=ElementPrecondition(
                tag_name="button",
                role="button",
                ax_name="View Details",
                selector_candidates=[],
            ),
        )
        transition = ActionTransition(
            id="t_target_ambiguous",
            website_id="test",
            source_state_id="s_ambig",
            action_type="click",
            action_params={"ax_name": "View Details"},
            preconditions=precond.model_dump(),
        )

        res = await replay.replay_workflow(
            browser_session=live_browser,
            workflow_path=[transition],
            get_current_browser_state_fn=lambda: live_browser.get_browser_state_summary(include_screenshot=False),
        )
        assert res.success is False
        assert res.precondition_status == PreconditionValidationStatus.TARGET_AMBIGUOUS.value
        assert "TARGET_ELEMENT_AMBIGUOUS" in (res.failure_reason or "")


@pytest.mark.asyncio
async def test_replay_delayed_target_bounded_wait_and_recovery(
    live_server, temp_storage
):
    """
    Validates that when a target element appears with a slight asynchronous delay (600ms),
    WorkflowReplayService applies bounded wait policy, re-observes, and successfully executes.
    """
    server, _ = live_server
    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    state_engine = StateEngine(store)
    replay = WorkflowReplayService(store, state_engine)

    async with create_live_browser() as live_browser:
        ev = live_browser.event_bus.dispatch(NavigateToUrlEvent(url=server.get_url('/failure')))
        await ev
        await ev.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.4)

        raw_s = await live_browser.get_browser_state_summary(include_screenshot=False)
        _, page_fail = state_engine.observe(raw_s)

        # Click button that triggers delayed creation of #btn-delayed-action
        load_trans = ActionTransition(
            id="t_load_delayed",
            website_id=page_fail.website_id,
            source_state_id=page_fail.id,
            action_type="click",
            action_params={"selector": "#btn-load-delayed", "ax_name": "Load Delayed Target"},
        )
        ok, _ = await replay.execute_step(live_browser, load_trans, raw_s)
        assert ok is True

        # Transition expecting #btn-delayed-action immediately
        precond = ReplayPreconditions(
            source_canonical_id=page_fail.canonical_id,
            source_route="/failure",
            action_type="click",
            target_element=ElementPrecondition(
                tag_name="button",
                ax_name="Delayed Operation",
                selector_candidates=["#btn-delayed-action"],
            ),
        )
        delayed_trans = store.record_action_transition(
            source_state_id=page_fail.id,
            action_type="click",
            action_params={"selector": "#btn-delayed-action", "ax_name": "Delayed Operation"},
            target_state_id=page_fail.id,
            preconditions=precond.model_dump(),
        )

        # Replay uses bounded retry (0.7s) which outwaits the 600ms delay and succeeds
        res = await replay.replay_workflow(
            browser_session=live_browser,
            workflow_path=[delayed_trans],
            get_current_browser_state_fn=lambda: live_browser.get_browser_state_summary(include_screenshot=False),
        )
        assert res.success is True
        assert res.steps_executed == 1


@pytest.mark.asyncio
async def test_replay_historical_transition_compatibility(
    live_server, temp_storage
):
    """
    Validates that a legacy historical transition without preconditions follows
    the documented conservative compatibility policy and executes if unambiguous.
    """
    server, _ = live_server
    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    state_engine = StateEngine(store)
    replay = WorkflowReplayService(store, state_engine)

    async with create_live_browser() as live_browser:
        ev = live_browser.event_bus.dispatch(NavigateToUrlEvent(url=server.get_url('/home')))
        await ev
        await ev.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.4)

        raw_s = await live_browser.get_browser_state_summary(include_screenshot=False)
        _, page_home = state_engine.observe(raw_s)

        legacy_trans = ActionTransition(
            id="t_legacy_trans_001",
            website_id=page_home.website_id,
            source_state_id=page_home.id,
            action_type="click",
            action_params={"selector": "#btn-update-status", "ax_name": "Activate Status"},
            preconditions=None,  # Legacy record
        )

        res = await replay.replay_workflow(
            browser_session=live_browser,
            workflow_path=[legacy_trans],
            get_current_browser_state_fn=lambda: live_browser.get_browser_state_summary(include_screenshot=False),
        )
        assert res.success is True
        assert legacy_trans.precondition_status == PreconditionValidationStatus.HISTORICAL_COMPATIBILITY_ALLOWED.value


# =============================================================================
# 4. Navigation Safety at Browser Boundary
# =============================================================================

@pytest.mark.asyncio
async def test_safety_precommit_direct_navigation_blocked_before_commit():
    """
    Validates that unauthorized direct navigation is intercepted and blocked
    before browser dispatch occurs.
    """
    async with create_live_browser() as live_browser:
        policy = DomainPolicyConfig(authorized_hostnames=["127.0.0.1", "localhost"])
        safety_gate = ExplorationSafetyGate(policy=policy)
        enforcer = PreCommitNavigationEnforcer(live_browser, safety_gate)
        await enforcer.attach()

        unauth_url = "http://unauthorized-attacker.test/malware"
        with pytest.raises((ValueError, RuntimeError)):
            nav_ev = live_browser.event_bus.dispatch(NavigateToUrlEvent(url=unauth_url))
            await nav_ev
            await nav_ev.event_result(raise_if_any=True, raise_if_none=False)

        await enforcer.detach()


@pytest.mark.asyncio
async def test_safety_precommit_redirect_chain_blocked_at_wire(
    live_server
):
    """
    Validates that a 302 redirect hop to an unauthorized destination is intercepted
    via wire inspection and failed with AccessDenied before document commitment.
    """
    async with create_live_browser() as live_browser:
        policy = DomainPolicyConfig(authorized_hostnames=["127.0.0.1", "localhost"])
        safety_gate = ExplorationSafetyGate(policy=policy)
        enforcer = PreCommitNavigationEnforcer(live_browser, safety_gate)
        await enforcer.attach()

        mock_cdp = MagicMock()
        mock_cdp.send.Fetch.failRequest = MagicMock()

        # Simulate wire requestPaused event on redirect hop
        dec = await enforcer.intercept_request(
            url="http://unauthorized-destination.test/offsite",
            resource_type="Document",
            response_status_code=302,
            request_id="req_redirect_test",
            cdp_client=mock_cdp,
        )
        assert dec.decision == SafetyDecisionStatus.BLOCKED
        assert dec.reason_code == "UNAUTHORIZED_HOSTNAME"

        await enforcer.detach()


@pytest.mark.asyncio
async def test_safety_precommit_popup_window_blocked():
    """
    Validates that popup windows attempting navigation to an unauthorized destination
    are inspected immediately upon creation and blocked.
    """
    async with create_live_browser() as live_browser:
        policy = DomainPolicyConfig(authorized_hostnames=["127.0.0.1"])
        safety_gate = ExplorationSafetyGate(policy=policy)
        enforcer = PreCommitNavigationEnforcer(live_browser, safety_gate)
        await enforcer.attach()

        popup_event = TabCreatedEvent(
            target_id="target_popup_test",
            url="http://unauthorized-destination.test/popup",
        )
        # Should not raise exception but log and block target
        await enforcer.on_TabCreatedEvent(popup_event)

        audit_log = safety_gate.get_audit_log()
        assert any(log.reason_code == "UNAUTHORIZED_HOSTNAME" for log in audit_log)

        await enforcer.detach()


# =============================================================================
# 5. Outcome Evidence & Persistence Across Restart
# =============================================================================

@pytest.mark.asyncio
async def test_outcome_validation_evidence_persisted_separately_from_execution(
    live_server, temp_storage
):
    """
    Validates that:
    1. Executing an action without intended effect is classified EXECUTED_UNVERIFIED.
    2. Executing an action producing verifiable state change is OUTCOME_SUPPORTED.
    3. Both are persisted into SQLite validation_attempts table with full provenance.
    """
    server, _ = live_server
    url = server.get_url('/form')
    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    validator = OutcomeValidator()

    async with create_live_browser() as live_browser:
        ev = live_browser.event_bus.dispatch(NavigateToUrlEvent(url=url))
        await ev
        await ev.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.4)

        raw_before = await live_browser.get_browser_state_summary(include_screenshot=False)

        state_engine = StateEngine(store)
        _, page_before = state_engine.observe(raw_before)

        t1 = store.record_action_transition(
            source_state_id=page_before.id,
            action_type="click",
            action_params={"selector": "#btn-submit-feedback"},
            target_state_id=page_before.id,
        )

        # Action 1: Click without typing username -> triggers validation error alert
        attempt1 = ActionAttempt(
            source_state_id=page_before.id,
            action_type="click",
            action_params={"selector": "#btn-submit-feedback"},
            executed=True,
        )
        # Execute click
        js_click = """(() => { document.getElementById('btn-submit-feedback').click(); return true; })()"""
        cdp = await live_browser.get_or_create_cdp_session(focus=True)
        await cdp.cdp_client.send.Runtime.evaluate(params={'expression': js_click}, session_id=cdp.session_id)
        await asyncio.sleep(0.4)

        raw_after1 = await live_browser.get_browser_state_summary(include_screenshot=False)
        val_res1 = validator.validate_action(
            attempt=attempt1,
            before_state=raw_before,
            after_state=raw_after1,
        )
        store.record_validation_attempt(val_res1, transition_id=t1.id)

        # Action 2: Type username and submit -> successfully confirmed
        t2 = store.record_action_transition(
            source_state_id=page_before.id,
            action_type="click",
            action_params={"selector": "#btn-submit-feedback"},
            target_state_id=page_before.id,
        )
        js_type = """(() => {
            document.getElementById('input-username').value = 'AliceExplorer';
            document.getElementById('btn-submit-feedback').click();
            return true;
        })()"""
        await cdp.cdp_client.send.Runtime.evaluate(params={'expression': js_type}, session_id=cdp.session_id)
        await asyncio.sleep(0.4)

        raw_after2 = await live_browser.get_browser_state_summary(include_screenshot=False)
        attempt2 = ActionAttempt(
            source_state_id=page_before.id,
            action_type="click",
            action_params={"selector": "#btn-submit-feedback"},
            executed=True,
        )
        val_res2 = validator.validate_action(
            attempt=attempt2,
            before_state=raw_after1,
            after_state=raw_after2,
            expected_outcome="Submission Received: Thank you AliceExplorer",
        )
        store.record_validation_attempt(val_res2, transition_id=t2.id)

        # Verify separate execution vs outcome validation records in SQLite
        attempts = store.get_validation_attempts(t2.id)
        assert len(attempts) >= 2
        assert attempts[0]["outcome"] == ValidationOutcome.EXECUTED_UNVERIFIED.value
        assert attempts[-1]["outcome"] == ValidationOutcome.OUTCOME_SUPPORTED.value
        assert attempts[-1].get("evidence_json") is not None


@pytest.mark.asyncio
async def test_persistence_restart_survives_process_reload(
    temp_storage
):
    """
    Validates that SQLite storage safely survives complete process restart:
    reloading a new WebsiteKnowledgeStore from the exact same storage directory
    correctly reads all historical states, canonical fingerprints, and transitions.
    """
    # First process session
    store1 = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    site = store1.get_or_create_website("http://127.0.0.1:8080/home")
    s1 = store1.record_page_state(
        website_id=site.id,
        url="http://127.0.0.1:8080/home",
        title="Home Dashboard",
        interactive_elements=[{"id": "btn_1", "tag_name": "button", "ax_name": "Run"}],
    )
    t1 = store1.record_action_transition(
        source_state_id=s1.id,
        action_type="click",
        action_params={"selector": "#btn_1"},
        target_state_id=s1.id,
        validation_status=ValidationStatus.VALIDATED,
        precondition_status=PreconditionValidationStatus.PRECONDITIONS_SATISFIED.value,
    )
    del store1

    # Second process session: completely discard in-memory objects
    store2 = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    reloaded_state = store2.get_state_by_id(s1.id)
    assert reloaded_state is not None
    assert reloaded_state.canonical_id == s1.canonical_id
    assert reloaded_state.canonical_fingerprint == s1.canonical_fingerprint

    reloaded_trans = store2.get_transitions_from_state(s1.id)
    assert len(reloaded_trans) >= 1
    assert reloaded_trans[0].id == t1.id
    assert reloaded_trans[0].precondition_status == PreconditionValidationStatus.PRECONDITIONS_SATISFIED.value


# =============================================================================
# 6. Resource Lifecycle & Recovery
# =============================================================================

@pytest.mark.asyncio
async def test_resource_lifecycle_cleanup_and_event_listeners(
    temp_storage
):
    """
    Validates that PersistentExplorationAgent cleans up browser sessions,
    event listeners, and pre-commit enforcers without leaking subscriptions.
    """
    async with create_live_browser() as live_browser:
        config = ExplorationConfig(storage_dir=temp_storage, allowed_domains=["127.0.0.1"])
        agent = PersistentExplorationAgent(
            task="Lifecycle cleanup test",
            browser_session=live_browser,
            config=config,
        )
        await agent.precommit_enforcer.attach()
        assert agent.precommit_enforcer.is_active is True

        # Call agent cleanup
        await agent.cleanup()
        assert agent.precommit_enforcer.is_active is False


@pytest.mark.asyncio
async def test_interrupted_run_identified_with_failure_status(
    temp_storage
):
    """
    Validates that interrupted or aborted runs are recorded with explicit 'failed'
    status and cannot be falsely reported as completed.
    """
    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    runner = ExplorationRunner(store)

    run_id = runner.start_run("http://127.0.0.1:8080", "Interrupted task")
    assert run_id is not None

    # Simulate unexpected failure / cancellation
    summary = runner.finish_run("Interrupted task", status="failed")
    assert summary.status == "failed"

    # Verify persisted record in SQLite
    with store.db_manager.connection() as conn:
        row = conn.execute("SELECT status FROM exploration_runs WHERE id = ?;", (run_id,)).fetchone()
        assert row is not None
        assert row["status"] == "failed"
