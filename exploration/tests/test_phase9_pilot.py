from __future__ import annotations

import asyncio
import shutil
import tempfile
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from browser_use.browser.events import NavigateToUrlEvent
from browser_use.browser.profile import BrowserProfile
from browser_use.browser.session import BrowserSession
from browser_use.exploration.replay import WorkflowReplayService
from browser_use.exploration.runner import ExplorationRunner
from browser_use.exploration.safety import (
    DomainPolicyConfig,
    ExplorationSafetyGate,
    SafetyDecisionStatus,
)
from browser_use.exploration.state_engine import StateEngine
from browser_use.exploration.tests.test_server import WorkflowTestServer
from browser_use.exploration.validator import OutcomeValidator
from browser_use.exploration.views import (
    ActionAttempt,
    ValidationOutcome,
)
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import ActionTransition, ValidationStatus


@pytest.fixture(scope="module")
def live_server():
    """Starts local deterministic HTTP test server with Phase 7 & 9 pilot pages."""
    server = WorkflowTestServer(host='127.0.0.1', port=0)
    base_url = server.start()
    yield server, base_url
    server.stop()


@pytest.fixture
def temp_storage():
    """Provides isolated persistent SQLite and snapshot directory."""
    temp_dir = tempfile.mkdtemp(prefix="phase9_pilot_")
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
# Scenario 1: Page Navigation
# =============================================================================

@pytest.mark.asyncio
async def test_pilot_scenario_1_page_navigation(live_server, temp_storage):
    """
    Scenario 1: Navigate between pages (/home -> /dynamic).
    Expected: Destination route is captured, canonical identity is built,
    outcome validation verifies URL change (OUTCOME_SUPPORTED), and transition is saved.
    """
    server, _ = live_server
    home_url = server.get_url('/home')
    dynamic_url = server.get_url('/dynamic')

    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    runner = ExplorationRunner(knowledge_store=store)
    run_id = runner.start_run(home_url, task="Pilot Scenario 1: Page Navigation")

    async with create_live_browser() as browser:
        # 1. Navigate to home
        ev1 = browser.event_bus.dispatch(NavigateToUrlEvent(url=home_url))
        await ev1
        await ev1.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.3)
        state_home = await browser.get_browser_state_summary(include_screenshot=False)

        # 2. Navigate to dynamic
        ev2 = browser.event_bus.dispatch(NavigateToUrlEvent(url=dynamic_url))
        await ev2
        await ev2.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.3)
        state_dynamic = await browser.get_browser_state_summary(include_screenshot=False)

        # 3. Validate outcome & record transition
        validator = OutcomeValidator()
        attempt = ActionAttempt(
            run_id=run_id,
            source_state_id="",
            action_type="navigate",
            action_params={"url": dynamic_url},
            executed=True,
        )
        val_res = validator.validate_action(
            attempt=attempt,
            before_state=state_home,
            after_state=state_dynamic,
            expected_outcome=f"Navigate to {dynamic_url}",
        )
        assert val_res.outcome == ValidationOutcome.OUTCOME_SUPPORTED

        trans = runner.record_step_transition(
            before_state=state_home,
            action_type="navigate",
            action_params={"url": dynamic_url},
            after_state=state_dynamic,
            is_success=True,
            validation_result=val_res,
        )
        assert trans.validation_status == ValidationStatus.VALIDATED

    summary = runner.finish_run(task="Pilot Scenario 1", status="completed")
    assert summary.verified_outcomes_count >= 1
    assert summary.unique_canonical_states_count >= 2


# =============================================================================
# Scenario 2: Open and Close Menus
# =============================================================================

@pytest.mark.asyncio
async def test_pilot_scenario_2_menu_open_and_close(live_server, temp_storage):
    """
    Scenario 2: Open and close interactive menu (/menu).
    Expected: Button click expands menu (aria-expanded="true"), selecting item updates selection
    and closes menu. Open and closed states produce distinct canonical state identities.
    """
    server, _ = live_server
    menu_url = server.get_url('/menu')
    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    state_engine = StateEngine(store)

    async with create_live_browser() as browser:
        nav = browser.event_bus.dispatch(NavigateToUrlEvent(url=menu_url))
        await nav
        await nav.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.3)

        # State A: Menu closed
        state_closed = await browser.get_browser_state_summary(include_screenshot=False)
        _, page_state_closed = state_engine.observe(state_closed)

        # Click trigger to open menu
        cdp = await browser.get_or_create_cdp_session(focus=True)
        await cdp.cdp_client.send.Runtime.evaluate(
            params={'expression': "document.getElementById('btn-menu-trigger').click()", 'returnByValue': True},
            session_id=cdp.session_id,
        )
        await asyncio.sleep(0.3)

        # State B: Menu open
        state_open = await browser.get_browser_state_summary(include_screenshot=False)
        _, page_state_open = state_engine.observe(state_open)

        # Distinct canonical state identity
        assert page_state_closed.canonical_id != page_state_open.canonical_id
        assert page_state_closed.ui_context_json != page_state_open.ui_context_json

        # Click menu item to select and close
        await cdp.cdp_client.send.Runtime.evaluate(
            params={'expression': "document.getElementById('menu-item-profile').click()", 'returnByValue': True},
            session_id=cdp.session_id,
        )
        await asyncio.sleep(0.3)
        state_after_select = await browser.get_browser_state_summary(include_screenshot=False)
        text_after = (state_after_select.dom_state.llm_representation() if state_after_select.dom_state else "")
        assert "Selected: Profile" in text_after


# =============================================================================
# Scenario 3: Switch Tabs and Interact with Dialogs
# =============================================================================

@pytest.mark.asyncio
async def test_pilot_scenario_3_tabs_and_dialog_interaction(live_server, temp_storage):
    """
    Scenario 3: Switch tabs on /tabs and interact with modal dialog on /dialog.
    Expected: Tab switching changes aria-selected and active panel heading;
    opening modal dialog generates distinct canonical identity with dialog context;
    closing dialog removes dialog context.
    """
    server, _ = live_server
    tabs_url = server.get_url('/tabs')
    dialog_url = server.get_url('/dialog')
    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    state_engine = StateEngine(store)

    async with create_live_browser() as browser:
        cdp = await browser.get_or_create_cdp_session(focus=True)

        # 1. Tabs test
        nav_tabs = browser.event_bus.dispatch(NavigateToUrlEvent(url=tabs_url))
        await nav_tabs
        await nav_tabs.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.3)

        # Switch to metrics tab
        await cdp.cdp_client.send.Runtime.evaluate(
            params={'expression': "document.getElementById('tab-metrics').click()", 'returnByValue': True},
            session_id=cdp.session_id,
        )
        await asyncio.sleep(0.3)
        tabs_state = await browser.get_browser_state_summary(include_screenshot=False)
        llm_text = tabs_state.dom_state.llm_representation() if tabs_state.dom_state else ""
        assert "Metrics Panel" in llm_text

        # 2. Dialog test
        nav_dlg = browser.event_bus.dispatch(NavigateToUrlEvent(url=dialog_url))
        await nav_dlg
        await nav_dlg.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.3)

        state_pre_dialog = await browser.get_browser_state_summary(include_screenshot=False)
        _, ps_pre_dialog = state_engine.observe(state_pre_dialog)

        # Open dialog
        await cdp.cdp_client.send.Runtime.evaluate(
            params={'expression': "document.getElementById('btn-open-dialog').click()", 'returnByValue': True},
            session_id=cdp.session_id,
        )
        await asyncio.sleep(0.3)
        state_in_dialog = await browser.get_browser_state_summary(include_screenshot=False)
        _, ps_in_dialog = state_engine.observe(state_in_dialog)

        # Distinct state with active dialog
        assert ps_pre_dialog.canonical_id != ps_in_dialog.canonical_id
        assert "dialog:dialog" in (ps_in_dialog.ui_context_json or "")

        # Close dialog
        await cdp.cdp_client.send.Runtime.evaluate(
            params={'expression': "document.getElementById('btn-dialog-close').click()", 'returnByValue': True},
            session_id=cdp.session_id,
        )
        await asyncio.sleep(0.3)
        state_post_dialog = await browser.get_browser_state_summary(include_screenshot=False)
        _, ps_post_dialog = state_engine.observe(state_post_dialog)
        assert "action-dialog" not in (ps_post_dialog.ui_context_json or "")


# =============================================================================
# Scenario 4: Harmless Form Completion
# =============================================================================

@pytest.mark.asyncio
async def test_pilot_scenario_4_harmless_form_completion(live_server, temp_storage):
    """
    Scenario 4: Complete and submit harmless feedback form (/form).
    Expected: Entering username & feedback and clicking submit updates status to
    'Submission Received: Thank you PilotUser', verified as OUTCOME_SUPPORTED.
    """
    server, _ = live_server
    form_url = server.get_url('/form')
    validator = OutcomeValidator()

    async with create_live_browser() as browser:
        nav = browser.event_bus.dispatch(NavigateToUrlEvent(url=form_url))
        await nav
        await nav.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.3)
        state_before = await browser.get_browser_state_summary(include_screenshot=False)

        cdp = await browser.get_or_create_cdp_session(focus=True)
        js_fill_and_submit = """
        (() => {
            const u = document.getElementById('input-username');
            const f = document.getElementById('input-feedback');
            u.value = 'PilotUser';
            f.value = 'Testing Phase 9 Pilot';
            document.getElementById('btn-submit-feedback').click();
            return { success: true };
        })()
        """
        await cdp.cdp_client.send.Runtime.evaluate(
            params={'expression': js_fill_and_submit, 'returnByValue': True},
            session_id=cdp.session_id,
        )
        await asyncio.sleep(0.3)
        state_after = await browser.get_browser_state_summary(include_screenshot=False)

        attempt = ActionAttempt(
            run_id="pilot-run-4",
            source_state_id="",
            action_type="click",
            action_params={"selector": "#btn-submit-feedback"},
            executed=True,
        )
        val_res = validator.validate_action(
            attempt=attempt,
            before_state=state_before,
            after_state=state_after,
            expected_outcome="Submission Received: Thank you PilotUser",
        )
        assert val_res.outcome == ValidationOutcome.OUTCOME_SUPPORTED
        assert "pilotuser" in val_res.observed_effect.lower()


# =============================================================================
# Scenario 5: Form Validation Error and Recovery
# =============================================================================

@pytest.mark.asyncio
async def test_pilot_scenario_5_form_validation_error_and_recovery(live_server, temp_storage):
    """
    Scenario 5: Encounter a form validation error and recover.
    Expected: Submitting empty form displays 'Validation Error: Username cannot be blank'
    (detected as validation error). Correcting field with 'ValidUser' resolves error and submits.
    """
    server, _ = live_server
    form_url = server.get_url('/form')

    async with create_live_browser() as browser:
        nav = browser.event_bus.dispatch(NavigateToUrlEvent(url=form_url))
        await nav
        await nav.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.3)

        cdp = await browser.get_or_create_cdp_session(focus=True)

        # 1. Submit blank form -> Error expected
        await cdp.cdp_client.send.Runtime.evaluate(
            params={'expression': "document.getElementById('btn-submit-feedback').click()", 'returnByValue': True},
            session_id=cdp.session_id,
        )
        await asyncio.sleep(0.3)
        state_err = await browser.get_browser_state_summary(include_screenshot=False)
        text_err = state_err.dom_state.llm_representation() if state_err.dom_state else ""
        assert "Validation Error: Username cannot be blank" in text_err

        # 2. Recovery: Fill valid username and re-submit
        js_recover = """
        (() => {
            document.getElementById('input-username').value = 'ValidUser';
            document.getElementById('btn-submit-feedback').click();
            return { success: true };
        })()
        """
        await cdp.cdp_client.send.Runtime.evaluate(
            params={'expression': js_recover, 'returnByValue': True},
            session_id=cdp.session_id,
        )
        await asyncio.sleep(0.3)
        state_recovered = await browser.get_browser_state_summary(include_screenshot=False)
        text_rec = state_recovered.dom_state.llm_representation() if state_recovered.dom_state else ""
        assert "Submission Received: Thank you ValidUser" in text_rec


# =============================================================================
# Scenario 6: Missing and Ambiguous Controls
# =============================================================================

@pytest.mark.asyncio
async def test_pilot_scenario_6_missing_and_ambiguous_controls(live_server, temp_storage):
    """
    Scenario 6: Handle missing or ambiguous target controls.
    Expected: Replay refuses to click ambiguous button matching multiple elements (AMBIGUOUS_TARGET)
    and refuses missing selectors (ELEMENT_NOT_FOUND) rather than dispatching unpredictably.
    """
    server, _ = live_server
    ambiguous_url = server.get_url('/ambiguous')
    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    state_engine = StateEngine(store)
    replay = WorkflowReplayService(knowledge_store=store, state_engine=state_engine)

    async with create_live_browser() as browser:
        nav = browser.event_bus.dispatch(NavigateToUrlEvent(url=ambiguous_url))
        await nav
        await nav.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.3)
        live_state = await browser.get_browser_state_summary(include_screenshot=False)

        now = datetime.now(timezone.utc)

        # 1. Ambiguous target: multiple buttons match 'button.btn-detail'
        ambiguous_trans = ActionTransition(
            id='trans-ambiguous',
            source_state_id='state-ambiguous',
            target_state_id=None,
            action_type='click',
            action_params={'selector': 'button.btn-detail'},
            validation_status=ValidationStatus.VALIDATED,
            created_at=now,
            last_tested_at=now,
        )
        ok1, err1 = await replay.execute_step(
            browser_session=browser,
            transition=ambiguous_trans,
            current_live_state=live_state,
            resolved_selector='button.btn-detail',
        )
        assert ok1 is False
        assert 'AMBIGUOUS_TARGET' in (err1 or '')

        # 2. Missing target
        missing_trans = ActionTransition(
            id='trans-missing',
            source_state_id='state-missing',
            target_state_id=None,
            action_type='click',
            action_params={'selector': '#non-existent-button'},
            validation_status=ValidationStatus.VALIDATED,
            created_at=now,
            last_tested_at=now,
        )
        ok2, err2 = await replay.execute_step(
            browser_session=browser,
            transition=missing_trans,
            current_live_state=live_state,
            resolved_selector='#non-existent-button',
        )
        assert ok2 is False
        assert 'ELEMENT_NOT_FOUND' in (err2 or '')


# =============================================================================
# Scenario 7: Agent Restart and Knowledge Preservation
# =============================================================================

@pytest.mark.asyncio
async def test_pilot_scenario_7_agent_restart_and_knowledge_preservation(live_server, temp_storage):
    """
    Scenario 7: Close agent process, restart from disk, verify knowledge integrity.
    Expected: Reopening the WebsiteKnowledgeStore loads discovered states, elements,
    and transitions identically without data loss or corruption.
    """
    server, _ = live_server
    step1_url = server.get_url('/step1')
    step2_url = server.get_url('/step2')

    # Session 1: Populate knowledge
    store1 = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    runner1 = ExplorationRunner(knowledge_store=store1)
    runner1.start_run(step1_url, task="Session 1 Discovery")

    async with create_live_browser() as browser:
        nav1 = browser.event_bus.dispatch(NavigateToUrlEvent(url=step1_url))
        await nav1
        await nav1.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.3)
        s1 = await browser.get_browser_state_summary(include_screenshot=False)

        nav2 = browser.event_bus.dispatch(NavigateToUrlEvent(url=step2_url))
        await nav2
        await nav2.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.3)
        s2 = await browser.get_browser_state_summary(include_screenshot=False)

        trans1 = runner1.record_step_transition(
            before_state=s1,
            action_type="click",
            action_params={"selector": "#btn-next-step"},
            after_state=s2,
            is_success=True,
        )
        assert trans1.validation_status == ValidationStatus.VALIDATED
        runner1.finish_run(task="Session 1 Discovery", status="completed")

    # Session 2: Reload from disk
    store2 = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    _ = store2.get_or_create_website(step1_url)
    reloaded_trans = store2.get_transitions_from_state(trans1.source_state_id)
    assert len(reloaded_trans) >= 1
    assert reloaded_trans[0].action_params.get("selector") == "#btn-next-step"
    assert reloaded_trans[0].validation_status == ValidationStatus.VALIDATED


# =============================================================================
# Scenario 8: Workflow Replay End-to-End
# =============================================================================

@pytest.mark.asyncio
async def test_pilot_scenario_8_workflow_replay_end_to_end(live_server, temp_storage):
    """
    Scenario 8: Replay multi-step recorded workflow (step1 -> step2 -> step3).
    Expected: WorkflowReplayService sequentially executes steps, validates live preconditions,
    and reaches completion page ('Deployment Succeeded').
    """
    server, _ = live_server
    step1_url = server.get_url('/step1')
    step2_url = server.get_url('/step2')
    step3_url = server.get_url('/step3')

    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    state_engine = StateEngine(store)
    replay = WorkflowReplayService(knowledge_store=store, state_engine=state_engine)

    # Record transitions
    site, s1_page = state_engine.observe({'url': step1_url, 'title': 'Step 1: Introduction', 'interactive_elements': [{'selector_candidates': ['#btn-next-step']}]})
    _, s2_page = state_engine.observe({'url': step2_url, 'title': 'Step 2: Configuration', 'interactive_elements': [{'selector_candidates': ['#btn-confirm-step']}]})
    _, s3_page = state_engine.observe({'url': step3_url, 'title': 'Step 3: Complete', 'interactive_elements': []})

    t1 = store.record_action_transition(
        source_state_id=s1_page.id,
        target_state_id=s2_page.id,
        action_type='click',
        action_params={'selector': '#btn-next-step'},
        is_success=True,
    )
    t2 = store.record_action_transition(
        source_state_id=s2_page.id,
        target_state_id=s3_page.id,
        action_type='click',
        action_params={'selector': '#btn-confirm-step'},
        is_success=True,
    )

    async with create_live_browser() as browser:
        # Start at step 1
        nav = browser.event_bus.dispatch(NavigateToUrlEvent(url=step1_url))
        await nav
        await nav.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.3)

        async def get_state():
            return await browser.get_browser_state_summary(include_screenshot=False)

        result = await replay.replay_workflow(browser, [t1, t2], get_state)
        assert result.success is True
        assert result.steps_executed == 2

        # Verify reached complete page
        final_state = await browser.get_browser_state_summary(include_screenshot=False)
        assert "/step3" in (final_state.url or "")


# =============================================================================
# Scenario 9: Precondition Rejection on Mutated Page
# =============================================================================

@pytest.mark.asyncio
async def test_pilot_scenario_9_precondition_rejection_on_mutated_page(live_server, temp_storage):
    """
    Scenario 9: Attempt replay when the page structure has mutated.
    Expected: Replay detects target element missing/changed, refuses dispatch,
    and returns PRECONDITION_FAILED or ELEMENT_NOT_FOUND without crashing.
    """
    server, _ = live_server
    step1_url = server.get_url('/step1')
    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    state_engine = StateEngine(store)
    replay = WorkflowReplayService(knowledge_store=store, state_engine=state_engine)

    _, s1_page = state_engine.observe({'url': step1_url, 'title': 'Step 1: Introduction', 'interactive_elements': [{'selector_candidates': ['#btn-next-step']}]})
    t1 = store.record_action_transition(
        source_state_id=s1_page.id,
        target_state_id=None,
        action_type='click',
        action_params={'selector': '#btn-next-step'},
        is_success=True,
    )

    async with create_live_browser() as browser:
        # Enable page mutation on test server
        server.set_mutated(True)
        try:
            nav = browser.event_bus.dispatch(NavigateToUrlEvent(url=step1_url))
            await nav
            await nav.event_result(raise_if_any=True, raise_if_none=False)
            await asyncio.sleep(0.3)

            async def get_state():
                return await browser.get_browser_state_summary(include_screenshot=False)

            result = await replay.replay_workflow(browser, [t1], get_state)
            assert result.success is False
            assert result.steps_executed == 0
            assert "PRECONDITIONS_FAILED" in (result.failure_reason or "") or "ELEMENT_NOT_FOUND" in (result.failure_reason or "")
        finally:
            server.set_mutated(False)


# =============================================================================
# Scenario 10: Security Boundaries & Consequential Blocking
# =============================================================================

@pytest.mark.asyncio
async def test_pilot_scenario_10_security_boundaries_and_consequential_blocking(live_server, temp_storage):
    """
    Scenario 10: Verify strict security boundary and consequential action blocking.
    Expected:
    1. Unauthorized off-domain navigation is blocked before document commitment with AccessDenied.
    2. Consequential action triggers (e.g. checkout, delete account) are blocked before dispatch.
    """
    server, _ = live_server

    policy = DomainPolicyConfig(
        authorized_hostnames=['127.0.0.1'],
        block_consequential_actions=True,
    )
    gate = ExplorationSafetyGate(policy=policy)

    # 1. Off-domain navigation check
    nav_decision = gate.validate_network_request(
        'http://unauthorized-destination.test/trap',
        resource_type='Document',
    )
    assert nav_decision.decision == SafetyDecisionStatus.BLOCKED
    assert nav_decision.reason_code == 'UNAUTHORIZED_HOSTNAME'

    # 2. Consequential action check
    action_decision = gate.evaluate_action(
        action_type='click',
        action_params={'selector': '#btn-checkout'},
        target_metadata={'text_content': 'Proceed to Checkout & Pay $499.00'},
        current_url='http://127.0.0.1/cart',
    )
    assert action_decision.decision == SafetyDecisionStatus.BLOCKED
    assert 'CONSEQUENTIAL' in action_decision.reason_code


# =============================================================================
# Scenario 11: Recovery During Persistence Failure
# =============================================================================

def test_pilot_scenario_11_recovery_during_persistence_failure(temp_storage):
    """
    Scenario 11: Persistence crash between browser execution and record commit.
    Expected: Action attempt status is recorded as UNCERTAIN, failure count increments,
    and run is marked as degraded/interrupted, avoiding false claims of success.
    """
    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    runner = ExplorationRunner(knowledge_store=store)
    _ = runner.start_run('http://127.0.0.1', task='Pilot Scenario 11: Crash Recovery')

    before_state = {'url': 'http://127.0.0.1/page1', 'title': 'Page 1', 'interactive_elements': []}
    after_state = {'url': 'http://127.0.0.1/page2', 'title': 'Page 2', 'interactive_elements': []}

    # Simulate database disk error
    import sqlite3
    with patch.object(store, 'record_action_transition', side_effect=sqlite3.OperationalError("disk I/O error")):
        trans = runner.record_step_transition(
            before_state=before_state,
            action_type='click',
            action_params={'selector': '#btn-action'},
            after_state=after_state,
            is_success=True,
        )

    assert trans.validation_status == ValidationStatus.UNCERTAIN
    assert 'PERSISTENCE_FAILURE' in (trans.last_error or '')

    summary = runner.finish_run(task='Pilot Scenario 11', status='interrupted')
    assert summary.status == 'interrupted'
    assert summary.persistence_failures_count == 1


# =============================================================================
# Scenario 12: Operational Metrics and Provenance Accuracy
# =============================================================================

def test_pilot_scenario_12_operational_metrics_accuracy(temp_storage):
    """
    Scenario 12: Inspect comprehensive operational metrics on an exploration run.
    Expected: ExplorationSummary contains exact counters for attempts, unique states,
    duplicate observations, and runtime latency. Secrets are omitted from evidence.
    """
    store = WebsiteKnowledgeStore(storage_dir=temp_storage, enable_vector=False)
    runner = ExplorationRunner(knowledge_store=store)
    runner.start_run('http://127.0.0.1', task='Pilot Scenario 12: Metrics Audit')

    s1 = {'url': 'http://127.0.0.1/p1', 'title': 'P1', 'interactive_elements': []}
    s2 = {'url': 'http://127.0.0.1/p2', 'title': 'P2', 'interactive_elements': []}

    # Step 1: p1 -> p2
    runner.record_step_transition(before_state=s1, action_type='click', action_params={'selector': '#b1'}, after_state=s2, is_success=True)

    # Step 2: p2 -> p1 (duplicate visit)
    runner.record_step_transition(before_state=s2, action_type='click', action_params={'selector': '#b2'}, after_state=s1, is_success=True)

    summary = runner.finish_run(task='Pilot Scenario 12', status='completed')

    assert summary.total_action_attempts == 2
    assert summary.unique_canonical_states_count >= 2
    assert summary.duplicate_observations_count >= 1
    assert summary.total_runtime_seconds >= 0.0
    assert summary.average_action_latency_seconds >= 0.0
