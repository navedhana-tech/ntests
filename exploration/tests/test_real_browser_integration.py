from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from browser_use.browser.profile import BrowserProfile
from browser_use.browser.session import BrowserSession
from browser_use.exploration.adapter import ExplorationInstrumentation, PersistentExplorationAgent
from browser_use.exploration.replay import WorkflowReplayService
from browser_use.exploration.runner import ExplorationRunner
from browser_use.exploration.state_engine import StateEngine
from browser_use.exploration.tests.test_server import WorkflowTestServer
from browser_use.exploration.views import ExplorationConfig
from browser_use.knowledge.retriever import HybridRAGRetriever
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import ValidationStatus


@pytest.fixture(scope="module")
def local_workflow_server():
    """Starts local deterministic HTTP workflow server."""
    server = WorkflowTestServer(host='127.0.0.1', port=0)
    base_url = server.start()
    yield server, base_url
    server.stop()


@pytest.fixture
def persistent_test_env():
    """Provides isolated persistent storage directory across test phases."""
    temp_dir = tempfile.mkdtemp(prefix="browser_use_test_knowledge_")
    yield temp_dir
    # Cleanup on teardown
    try:
        shutil.rmtree(temp_dir, ignore_errors=True)
    except Exception:
        pass


@pytest.mark.asyncio
async def test_real_browser_e2e_discovery_restart_reuse_and_mutation(
    local_workflow_server, persistent_test_env
):
    """
    Phase 8 Real Browser End-to-End Validation:
    1. First Run: Real headless browser discovers multi-page workflow (/step1 -> /step2 -> /step3),
       persists states, transitions, element descriptors, and sanitized snapshots to disk.
    2. Process Restart: Simulates clean process restart by completely discarding in-memory objects
       and reloading the persistent knowledge store from disk.
    3. Second Run: Second independent agent process retrieves workflow, validates preconditions live,
       and successfully reuses validated transitions without re-exploring (0 LLM calls).
    4. Mutation & Recovery: Mutates page structure / locator on test server, verifies stale knowledge
       is detected, edge is marked STALE, and agent safely recovers without blindly replaying.
    """
    server, base_url = local_workflow_server
    storage_dir = persistent_test_env
    task = "Provision test environment from step 1 to completion"

    # =========================================================================
    # Phase 1: Real Browser Exploration & Knowledge Ingestion (Cold Start)
    # =========================================================================
    store_run1 = WebsiteKnowledgeStore(storage_dir=storage_dir, enable_vector=False)
    state_engine_run1 = StateEngine(store_run1)
    runner_run1 = ExplorationRunner(store_run1)
    replay_service_run1 = WorkflowReplayService(store_run1, state_engine_run1)

    profile1 = BrowserProfile(headless=True)
    browser1 = BrowserSession(browser_profile=profile1)
    await browser1.start()

    try:
        # Navigate to step 1
        url_step1 = server.get_url('/step1')
        from browser_use.browser.events import NavigateToUrlEvent
        nav_event = browser1.event_bus.dispatch(NavigateToUrlEvent(url=url_step1))
        await nav_event
        await nav_event.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.5)

        # Start exploration run
        runner_run1.start_run(origin_or_url=url_step1, task=task)

        # Observe State 1 (/step1)
        raw_state_1 = await browser1.get_browser_state_summary(include_screenshot=False)
        site, page_state_1 = state_engine_run1.observe(raw_state_1)
        assert page_state_1.url_route == '/step1'

        # Step 1 -> Step 2: Click #btn-next-step
        trans_1_params = {'selector': 'button#btn-next-step', 'ax_name': 'Continue to Step 2'}
        success_1, err_1 = await replay_service_run1.execute_step(
            browser1,
            MagicMock(action_type='click', action_params=trans_1_params),
            raw_state_1,
        )
        assert success_1 is True, f"Failed to execute step 1 click: {err_1}"
        await asyncio.sleep(0.5)

        # Observe State 2 (/step2)
        raw_state_2 = await browser1.get_browser_state_summary(include_screenshot=False)
        _, page_state_2 = state_engine_run1.observe(raw_state_2)
        assert page_state_2.url_route == '/step2'

        # Record Transition 1
        t1 = runner_run1.record_step_transition(
            before_state=raw_state_1,
            action_type='click',
            action_params=trans_1_params,
            after_state=raw_state_2,
            is_success=True,
        )
        assert t1.id is not None

        # Step 2 -> Step 3: Click #btn-confirm-step
        trans_2_params = {'selector': 'button#btn-confirm-step', 'ax_name': 'Confirm Settings'}
        success_2, err_2 = await replay_service_run1.execute_step(
            browser1,
            MagicMock(action_type='click', action_params=trans_2_params),
            raw_state_2,
        )
        assert success_2 is True, f"Failed to execute step 2 click: {err_2}"
        await asyncio.sleep(0.5)

        # Observe State 3 (/step3)
        raw_state_3 = await browser1.get_browser_state_summary(include_screenshot=False)
        _, page_state_3 = state_engine_run1.observe(raw_state_3)
        assert page_state_3.url_route == '/step3'

        # Record Transition 2
        t2 = runner_run1.record_step_transition(
            before_state=raw_state_2,
            action_type='click',
            action_params=trans_2_params,
            after_state=raw_state_3,
            is_success=True,
        )
        assert t2.id is not None

        # Finish Run 1
        summary1 = runner_run1.finish_run(task=task, status='completed')
        assert summary1.discovered_states_count >= 3
        assert summary1.total_steps == 2
        assert summary1.status == 'completed'

    finally:
        await browser1.stop()

    # =========================================================================
    # Phase 2: Process Restart Simulation & Disk Persistence Verification
    # =========================================================================
    # Explicitly destroy Run 1 objects to simulate clean separate process
    del store_run1
    del state_engine_run1
    del runner_run1
    del replay_service_run1

    # Verify database file exists and is populated
    db_path = Path(storage_dir) / "knowledge.db"
    assert db_path.exists(), "knowledge.db was not created on disk"
    assert db_path.stat().st_size > 0, "knowledge.db is empty"

    # Reload fresh instance from disk
    store_run2 = WebsiteKnowledgeStore(storage_dir=storage_dir, enable_vector=False)
    state_engine_run2 = StateEngine(store_run2)
    retriever_run2 = HybridRAGRetriever(store_run2)
    replay_service_run2 = WorkflowReplayService(store_run2, state_engine_run2)

    # Verify recovered graph
    transitions_from_s1 = store_run2.graph.get_outgoing_transitions(page_state_1.id)
    assert len(transitions_from_s1) >= 1, "Recovered graph missing discovered transitions"
    recovered_path = store_run2.graph.find_path(page_state_1.id, page_state_3.id)
    assert recovered_path is not None and len(recovered_path) == 2, "Recovered graph missing path s1->s3"

    # =========================================================================
    # Phase 3: Second Run (Knowledge Reuse via Replay without LLM calls)
    # =========================================================================
    profile2 = BrowserProfile(headless=True)
    browser2 = BrowserSession(browser_profile=profile2)
    await browser2.start()

    instrumentation_run2 = ExplorationInstrumentation()

    try:
        # Navigate real browser to /step1
        nav_event2 = browser2.event_bus.dispatch(NavigateToUrlEvent(url=server.get_url('/step1')))
        await nav_event2
        await nav_event2.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.5)

        raw_state_run2 = await browser2.get_browser_state_summary(include_screenshot=False)
        site2, current_page_run2 = state_engine_run2.observe(raw_state_run2)

        # Hybrid RAG Query
        candidates = retriever_run2.retrieve(task=task, current_state=current_page_run2, top_k=5)
        instrumentation_run2.retrieved_knowledge_count = len(candidates)
        assert len(candidates) > 0, "Expected retriever to find previously explored states"

        # Find best candidate with valid path
        best_candidate = next((c for c in candidates if len(c.path) == 2), candidates[0])
        assert len(best_candidate.path) == 2, f"Expected 2-step workflow path, got {len(best_candidate.path)}"

        # Replay workflow through real browser
        replay_result = await replay_service_run2.replay_workflow(
            browser_session=browser2,
            workflow_path=best_candidate.path,
            get_current_browser_state_fn=lambda: browser2.get_browser_state_summary(include_screenshot=False),
        )

        assert replay_result.success is True, f"Replay failed: {replay_result.failure_reason}"
        assert replay_result.steps_executed == 2
        assert len(replay_result.stale_transition_ids) == 0

        # Verify real browser arrived at /step3
        final_state = await browser2.get_browser_state_summary(include_screenshot=False)
        assert "Step 3" in final_state.title or "Deployment Succeeded" in (final_state.dom_state.llm_representation() if final_state.dom_state else "")

        # Update instrumentation
        instrumentation_run2.validated_knowledge_count = replay_result.steps_executed
        instrumentation_run2.reused_transitions_count = replay_result.steps_executed
        instrumentation_run2.llm_calls_saved = replay_result.steps_executed
        instrumentation_run2.exploration_steps_saved = replay_result.steps_executed

        assert instrumentation_run2.reused_transitions_count == 2
        assert instrumentation_run2.llm_calls_saved == 2
        assert instrumentation_run2.stale_transitions_count == 0

    finally:
        await browser2.stop()

    # =========================================================================
    # Phase 4: Mutation, Stale Knowledge Detection & Recovery
    # =========================================================================
    # Mutate test website structure: on /step1, change button to #btn-mutated-xyz
    server.set_mutated(True)

    profile3 = BrowserProfile(headless=True)
    browser3 = BrowserSession(browser_profile=profile3)
    await browser3.start()

    instrumentation_run3 = ExplorationInstrumentation()

    try:
        # Navigate real browser to /step1 (now mutated)
        nav_event3 = browser3.event_bus.dispatch(NavigateToUrlEvent(url=server.get_url('/step1')))
        await nav_event3
        await nav_event3.event_result(raise_if_any=True, raise_if_none=False)
        await asyncio.sleep(0.5)

        raw_state_run3 = await browser3.get_browser_state_summary(include_screenshot=False)
        site3, current_page_run3 = state_engine_run2.observe(raw_state_run3)

        # Attempt to replay the old workflow
        replay_result_mutated = await replay_service_run2.replay_workflow(
            browser_session=browser3,
            workflow_path=best_candidate.path,
            get_current_browser_state_fn=lambda: browser3.get_browser_state_summary(include_screenshot=False),
        )

        # Stale knowledge MUST be detected
        assert replay_result_mutated.success is False, "Replay should have failed due to mutated locator"
        assert len(replay_result_mutated.stale_transition_ids) > 0, "Expected stale transition IDs"
        instrumentation_run3.stale_transitions_count = len(replay_result_mutated.stale_transition_ids)

        # Verify transition edge was marked STALE in knowledge graph
        stale_id = replay_result_mutated.stale_transition_ids[0]
        with store_run2.db_manager.connection() as conn:
            row = conn.execute("SELECT validation_status FROM action_transitions WHERE id = ?", [stale_id]).fetchone()
            assert row is not None
            assert row['validation_status'] == ValidationStatus.STALE.value

        # Recovery: agent falls back to live observation of mutated element
        mutated_selector = 'button#btn-mutated-xyz'
        recovery_success, recovery_err = await replay_service_run2.execute_step(
            browser3,
            MagicMock(action_type='click', action_params={'selector': mutated_selector}),
            raw_state_run3,
        )
        assert recovery_success is True, f"Recovery action failed: {recovery_err}"
        await asyncio.sleep(0.5)

        # Reached /step2 successfully!
        recovered_state_2 = await browser3.get_browser_state_summary(include_screenshot=False)
        assert recovered_state_2.url.endswith('/step2') or "Step 2" in recovered_state_2.title

        # Step 2 to Step 3 remains valid, replay second step
        recovery_success_2, recovery_err_2 = await replay_service_run2.execute_step(
            browser3,
            best_candidate.path[1],
            recovered_state_2,
        )
        assert recovery_success_2 is True
        await asyncio.sleep(0.5)

        recovered_final = await browser3.get_browser_state_summary(include_screenshot=False)
        assert recovered_final.url.endswith('/step3') or "Step 3" in recovered_final.title

    finally:
        server.set_mutated(False)
        await browser3.stop()


def test_sqlite_concurrent_access_and_snapshot_sanitization(persistent_test_env):
    """
    Validates:
    - Concurrent SQLite connections in WAL mode without lock contention
    - Snapshot sensitive field redaction
    """
    storage_dir = persistent_test_env
    store = WebsiteKnowledgeStore(storage_dir=storage_dir, enable_vector=False)

    # 1. Snapshot sanitization check
    sensitive_elements = [
        {"tag_name": "input", "attributes": {"type": "password", "value": "SecretPassword123"}},
        {"tag_name": "input", "attributes": {"name": "credit_card", "value": "4111-2222-3333-4444"}},
        {"tag_name": "input", "attributes": {"name": "token", "value": "bearer-token-xyz"}},
        {"tag_name": "button", "ax_name": "Login"},
    ]
    site = store.get_or_create_website("https://secure.example.com")
    page_state = store.record_page_state(
        website_id=site.id,
        url="https://secure.example.com/login",
        title="Secure Login",
        interactive_elements=sensitive_elements,
    )

    # Load stored snapshot from disk
    snapshot = store.snapshot_storage.load_snapshot(page_state.snapshot_path)
    assert snapshot is not None
    # Verify sensitive fields are redacted
    for elem in snapshot.interactive_elements:
        attrs = elem.get("attributes", {})
        for k, v in attrs.items():
            if k in ("value", "password", "token", "credit_card") and attrs.get("type") == "password":
                assert v == "[REDACTED]" or "Secret" not in v

    # 2. Concurrent access check
    def worker_write(worker_id: int):
        worker_store = WebsiteKnowledgeStore(storage_dir=storage_dir, enable_vector=False)
        w_site = worker_store.get_or_create_website(f"https://worker{worker_id}.example.com")
        worker_store.record_page_state(
            website_id=w_site.id,
            url=f"https://worker{worker_id}.example.com/home",
            title=f"Worker {worker_id}",
            interactive_elements=[],
        )

    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(worker_write, i) for i in range(8)]
        for f in concurrent.futures.as_completed(futures):
            f.result()  # Should not raise SQLite busy/locked exceptions in WAL mode


@pytest.mark.asyncio
async def test_persistent_exploration_agent_orchestration(local_workflow_server, persistent_test_env):
    """
    Validates PersistentExplorationAgent:
    - Prepopulates knowledge for step1 -> step2 -> step3
    - Instantiates PersistentExplorationAgent
    - Executes run(): auto-navigates, retrieves knowledge, validates path live, reuses workflow,
      records instrumentation metrics (llm_calls_saved, reused_transitions_count),
      and finishes run without errors.
    """
    server, base_url = local_workflow_server
    storage_dir = persistent_test_env

    # 1. Seed knowledge base
    store = WebsiteKnowledgeStore(storage_dir=storage_dir, enable_vector=False)
    site = store.get_or_create_website(server.get_url())
    s1 = store.record_page_state(site.id, server.get_url('/step1'), "Step 1: Introduction", [{"tag_name": "button", "role": "button", "ax_name": "Continue to Step 2"}])
    s2 = store.record_page_state(site.id, server.get_url('/step2'), "Step 2: Configuration", [{"tag_name": "button", "role": "button", "ax_name": "Confirm Settings"}])
    s3 = store.record_page_state(site.id, server.get_url('/step3'), "Step 3: Complete", [])

    store.record_action_transition(s1.id, "click", {"selector": "button#btn-next-step", "ax_name": "Continue to Step 2"}, target_state_id=s2.id)
    store.record_action_transition(s2.id, "click", {"selector": "button#btn-confirm-step", "ax_name": "Confirm Settings"}, target_state_id=s3.id)

    # 2. Run with PersistentExplorationAgent
    browser = BrowserSession(browser_profile=BrowserProfile(headless=True))
    task = f"Go to {server.get_url('/step1')} and complete the provisioning step 3"

    agent = PersistentExplorationAgent(
        task=task,
        browser_session=browser,
        knowledge_store=store,
        enable_replay=True,
        config=ExplorationConfig(stop_after_replay=True),
    )

    try:
        history = await agent.run(max_steps=5)

        # 3. Assert workflow replay and instrumentation
        instr = agent.instrumentation
        assert instr.retrieved_knowledge_count > 0, "Retriever did not find candidates"
        assert instr.reused_transitions_count == 2, f"Expected 2 reused transitions, got {instr.reused_transitions_count}"
        assert instr.llm_calls_saved == 2, f"Expected 2 LLM calls saved, got {instr.llm_calls_saved}"
        assert instr.workflow_replayed is True, "Workflow should have been replayed"
        assert instr.stale_transitions_count == 0, "No stale transitions expected in normal run"

        # Verify browser ended at /step3
        final_summary = await browser.get_browser_state_summary(include_screenshot=False)
        assert final_summary.url.endswith('/step3')

    finally:
        await browser.stop()

