from __future__ import annotations

import json
import tempfile
import pytest

from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import (
    ActionTransition,
    ElementDescriptor,
    ExplorationRun,
    ObservationDataset,
    PageState,
    SnapshotData,
    WebsiteIdentity,
)


def test_observation_dataset_export_and_offline_json_loading():
    """
    Validates Phase 6 & Multi-Tab/Challenge requirements:
    1. WebsiteKnowledgeStore exports a complete ObservationDataset.
    2. Dataset converts to JSON via export_observation_dataset_json().
    3. Multi-tab inventory, tab IDs, and challenge states are preserved.
    4. ObservationDataset.load_from_json() reconstructs all models offline
       without any browser or database connection.
    """
    with tempfile.TemporaryDirectory() as temp_dir:
        store = WebsiteKnowledgeStore(storage_dir=temp_dir, enable_vector=False)
        site = store.get_or_create_website("https://example.com/app")

        # Record run
        run = store.start_exploration_run(
            website_id=site.id,
            task="Audit test site with multi-tab flow",
        )
        run_id = run.id

        # Record page state 1 (Tab A)
        elem1 = {
            "id": "elem_1",
            "tag_name": "button",
            "role": "button",
            "ax_name": "Submit",
            "selector_candidates": ["#submit-btn"],
            "is_interactive": True,
        }
        state_1 = store.record_page_state(
            website_id=site.id,
            url="https://example.com/dashboard",
            title="Dashboard",
            interactive_elements=[elem1],
            landmarks=["main", "navigation"],
            page_info={"url": "https://example.com/dashboard", "title": "Dashboard"},
            browser_errors=["Console warning: deprecated API"],
            pending_network_requests=[],
            recent_events="Clicked dashboard link",
            tabs=[{"target_id": "tab_A", "url": "https://example.com/dashboard", "title": "Dashboard"}],
            active_tab_id="tab_A",
        )

        # Record page state 2 (New tab opened: Tab B)
        state_2 = store.record_page_state(
            website_id=site.id,
            url="https://example.com/docs",
            title="Documentation - External Tab",
            interactive_elements=[],
            landmarks=["main"],
            page_info={"url": "https://example.com/docs", "title": "Documentation"},
            tabs=[
                {"target_id": "tab_A", "url": "https://example.com/dashboard", "title": "Dashboard"},
                {"target_id": "tab_B", "url": "https://example.com/docs", "title": "Documentation"},
            ],
            active_tab_id="tab_B",
        )

        # Record page state 3 (Anti-bot challenge state observed)
        state_3 = store.record_page_state(
            website_id=site.id,
            url="https://example.com/challenge",
            title="Just a moment... Cloudflare Verification",
            interactive_elements=[],
            landmarks=["main"],
            is_challenge_state=True,
            tabs=[{"target_id": "tab_A", "url": "https://example.com/challenge", "title": "Just a moment..."}],
            active_tab_id="tab_A",
        )

        # Record transition Tab A -> Tab B (e.g. click link with target="_blank")
        store.record_action_transition(
            source_state_id=state_1.id,
            action_type="click",
            action_params={"selector": "a#docs-link"},
            target_state_id=state_2.id,
            is_success=True,
            tab_id="tab_A",
            target_tab_id="tab_B",
        )

        # Record failed transition (testing negative outcome and error capture)
        store.record_action_transition(
            source_state_id=state_1.id,
            action_type="click",
            action_params={"selector": "#broken-link"},
            target_state_id=state_1.id,
            is_success=False,
            error_message="Element #broken-link not visible or interactable",
            tab_id="tab_A",
        )

        store.finish_exploration_run(
            run_id=run_id,
            discovered_states=3,
            reused_transitions=0,
            failed_actions=1,
            status="completed",
        )

        # Export dataset object
        dataset = store.export_observation_dataset(website_id_or_domain="example.com")
        assert dataset is not None
        assert dataset.website.origin == "https://example.com"
        assert len(dataset.page_states) == 3
        assert len(dataset.elements) == 1
        assert len(dataset.transitions) == 2
        assert len(dataset.runs) == 1
        assert len(dataset.snapshots) == 3

        # Check multi-tab transition preservation
        trans_success = [t for t in dataset.transitions if t.is_success][0]
        assert trans_success.tab_id == "tab_A"
        assert trans_success.target_tab_id == "tab_B"

        # Check failed action preserved error info
        failed_transitions = [t for t in dataset.transitions if not t.is_success]
        assert len(failed_transitions) == 1
        assert "not visible" in failed_transitions[0].last_error
        assert failed_transitions[0].tab_id == "tab_A"

        # Check runtime observations and multi-tab info in snapshot
        snap1 = dataset.snapshots.get(state_1.id)
        assert snap1 is not None
        assert snap1.active_tab_id == "tab_A"
        assert len(snap1.tabs) == 1
        assert snap1.browser_errors == ["Console warning: deprecated API"]

        snap2 = dataset.snapshots.get(state_2.id)
        assert snap2 is not None
        assert snap2.active_tab_id == "tab_B"
        assert len(snap2.tabs) == 2

        # Check challenge state detection
        snap3 = dataset.snapshots.get(state_3.id)
        assert snap3 is not None
        assert snap3.is_challenge_state is True

        # Export to JSON
        json_str = store.export_observation_dataset_json(website_id_or_domain="example.com")
        assert isinstance(json_str, str)
        parsed_dict = json.loads(json_str)
        assert parsed_dict["schema_version"] == "2.0"
        assert parsed_dict["website"]["domain"] == "example.com"

        # Offline programmatic consumption without browser or DB
        loaded_dataset = ObservationDataset.load_from_json(json_str)
        assert loaded_dataset.website.domain == "example.com"
        assert len(loaded_dataset.page_states) == 3
        titles = [p.title for p in loaded_dataset.page_states]
        assert "Dashboard" in titles
        assert "Documentation - External Tab" in titles
        assert len(loaded_dataset.elements) == 1
        assert loaded_dataset.elements[0].ax_name == "Submit"
        assert len(loaded_dataset.transitions) == 2
        assert len(loaded_dataset.runs) == 1
        assert loaded_dataset.runs[0].status == "completed"

        # Verify loaded transitions retain tab mapping
        loaded_success_trans = [t for t in loaded_dataset.transitions if t.is_success][0]
        assert loaded_success_trans.tab_id == "tab_A"
        assert loaded_success_trans.target_tab_id == "tab_B"
