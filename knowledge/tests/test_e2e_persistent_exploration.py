import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from browser_use.exploration.replay import WorkflowReplayService
from browser_use.exploration.runner import ExplorationRunner
from browser_use.exploration.state_engine import StateEngine
from browser_use.exploration.views import ExplorationConfig
from browser_use.knowledge.retriever import HybridRAGRetriever
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.vector import LocalEmbeddingEngine
from browser_use.knowledge.views import ValidationStatus


@pytest.mark.asyncio
async def test_e2e_persistence_restart_and_workflow_reuse():
    """
    End-to-End Verification:
    1. Explores a multi-step workflow on a website and persists knowledge.
    2. Simulates application shutdown and restart by re-initializing store from disk.
    3. Verifies that states, snapshots, and transitions survive restart.
    4. Uses HybridRAGRetriever to find the previously discovered workflow.
    5. Replays the workflow successfully.
    6. Modifies the page and verifies stale knowledge detection and safety guard.
    """
    with tempfile.TemporaryDirectory() as storage_dir:
        # ==========================================================
        # RUN 1: Exploration & Knowledge Ingestion
        # ==========================================================
        store_1 = WebsiteKnowledgeStore(storage_dir=storage_dir, enable_vector=False)
        # Mock embedding engine to be fast and deterministic
        mock_engine = LocalEmbeddingEngine(enabled=False)
        mock_engine.embed_text = MagicMock(return_value=[0.8, 0.2, 0.0])
        store_1.vector_index.embedding_engine = mock_engine

        runner_1 = ExplorationRunner(knowledge_store=store_1)
        run_id = runner_1.start_run("https://studentportal.edu", task="Apply for Student Bus Pass")

        state_portal_home = {
            "url": "https://studentportal.edu/",
            "title": "Student Portal Home",
            "interactive_elements": [
                {"tag_name": "a", "ax_name": "Transport Services", "selector_candidates": ["a#transport", ".nav-link"]},
                {"tag_name": "input", "ax_name": "Search", "selector_candidates": ["#search"]},
            ],
            "landmarks": ["header", "nav", "main"],
        }
        state_bus_pass_form = {
            "url": "https://studentportal.edu/bus-pass",
            "title": "Bus Pass Application",
            "interactive_elements": [
                {"tag_name": "input", "ax_name": "Student Roll Number", "selector_candidates": ["input#roll"]},
                {"tag_name": "button", "ax_name": "Proceed Next", "selector_candidates": ["button#btn-next"]},
            ],
            "landmarks": ["main", "form"],
        }

        # Record step transition from Home -> Bus Pass Application Form
        trans = runner_1.record_step_transition(
            before_state=state_portal_home,
            action_type="click",
            action_params={"selector": "a#transport"},
            after_state=state_bus_pass_form,
            is_success=True,
        )
        summary_1 = runner_1.finish_run(task="Apply for Student Bus Pass")
        assert summary_1.discovered_states_count == 2
        assert summary_1.total_steps == 1

        # ==========================================================
        # RUN 2: Application Restart (Cold Start)
        # ==========================================================
        # New instance pointing to same storage_dir (simulating process restart)
        store_2 = WebsiteKnowledgeStore(storage_dir=storage_dir, enable_vector=False)
        store_2.vector_index.embedding_engine = mock_engine
        engine_2 = StateEngine(store_2)
        replay_service = WorkflowReplayService(knowledge_store=store_2, state_engine=engine_2)

        # 1. Verify Website and PageStates survived restart
        site_2 = store_2.get_or_create_website("https://studentportal.edu")
        assert site_2.id == summary_1.website_id

        # 2. Re-observe home page
        _, current_home = engine_2.observe(state_portal_home)
        assert current_home.visit_count == 2  # Incremented from previous visit

        # 3. Hybrid RAG Retrieval: Finds path from current home state to Bus Pass
        results = store_2.retriever.retrieve(
            current_state_id=current_home.id,
            task_query="apply student bus pass",
            website_id=site_2.id,
            goal_url="https://studentportal.edu/bus-pass",
        )
        assert len(results) > 0
        top_workflow = results[0]
        assert top_workflow.target_url == "https://studentportal.edu/bus-pass"
        assert len(top_workflow.workflow_path) == 1
        assert top_workflow.workflow_path[0].action_type == "click"

        # 4. Replay the retrieved workflow
        mock_browser = MagicMock()
        mock_browser.execute_action = AsyncMock(return_value=True)

        states_sequence = [state_portal_home, state_bus_pass_form]
        seq_iter = iter(states_sequence)
        async def mock_get_browser_state():
            return next(seq_iter, states_sequence[-1])

        replay_result = await replay_service.replay_workflow(
            browser_session=mock_browser,
            workflow_path=top_workflow.workflow_path,
            get_current_browser_state_fn=mock_get_browser_state,
        )
        assert replay_result.success is True
        assert replay_result.steps_executed == 1

        # ==========================================================
        # RUN 3: Page Mutation & Stale Knowledge Detection
        # ==========================================================
        # Website changed: "Transport Services" was removed or broken
        mutated_home_page = {
            "url": "https://studentportal.edu/",
            "title": "Student Portal Home - Redesigned",
            "interactive_elements": [
                {"tag_name": "div", "ax_name": "Unrelated Banner"}
            ],
            "landmarks": ["header"],
        }
        async def mock_mutated_browser_state():
            return mutated_home_page

        stale_replay = await replay_service.replay_workflow(
            browser_session=mock_browser,
            workflow_path=top_workflow.workflow_path,
            get_current_browser_state_fn=mock_mutated_browser_state,
        )
        # Safety: must not blindly execute against mutated state
        assert stale_replay.success is False
        assert len(stale_replay.stale_transition_ids) > 0
        assert "precondition failed" in stale_replay.failure_reason.lower()
