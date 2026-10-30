import tempfile
from unittest.mock import MagicMock

import pytest

from browser_use.knowledge.retriever import HybridRAGRetriever
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.vector import LocalEmbeddingEngine


@pytest.fixture
def temp_retriever_store():
    with tempfile.TemporaryDirectory() as tmpdir:
        store = WebsiteKnowledgeStore(storage_dir=tmpdir)
        mock_engine = LocalEmbeddingEngine(enabled=False)

        def mock_embed(text: str):
            t = text.lower()
            if "apply" in t or "bus pass" in t:
                return [1.0, 0.0, 0.0]
            elif "contact" in t or "support" in t:
                return [0.0, 1.0, 0.0]
            return [0.5, 0.5, 0.0]

        mock_engine.embed_text = MagicMock(side_effect=mock_embed)
        store.vector_index.embedding_engine = mock_engine
        yield store


def test_hybrid_retriever_exact_and_graph(temp_retriever_store: WebsiteKnowledgeStore):
    store = temp_retriever_store
    site = store.get_or_create_website("https://portal.gov")

    # State 1: Home
    s_home = store.record_page_state(
        site.id, "https://portal.gov/", "Portal Home", [{"tag_name": "a", "ax_name": "Services"}]
    )
    # State 2: Services
    s_services = store.record_page_state(
        site.id, "https://portal.gov/services", "Services List", [{"tag_name": "a", "ax_name": "Apply Bus Pass"}]
    )
    # State 3: Bus Pass Application
    s_apply = store.record_page_state(
        site.id, "https://portal.gov/bus-pass", "Apply Bus Pass", [{"tag_name": "button", "ax_name": "Submit Application"}]
    )

    # Connect Home -> Services -> Bus Pass
    store.record_action_transition(s_home.id, "click", {"selector": "a#services"}, target_state_id=s_services.id)
    store.record_action_transition(s_services.id, "click", {"selector": "a#bus-pass"}, target_state_id=s_apply.id)

    # Hybrid retrieval starting from Home for query "apply for bus pass"
    results = store.retriever.retrieve(
        current_state_id=s_home.id,
        task_query="apply for student bus pass",
        website_id=site.id,
        goal_url="https://portal.gov/bus-pass",
    )

    assert len(results) > 0
    top = results[0]
    assert top.target_state_id == s_apply.id
    assert len(top.workflow_path) == 2
    assert top.workflow_path[0].source_state_id == s_home.id
    assert top.workflow_path[1].target_state_id == s_apply.id
    assert top.ranking_score > 70.0


def test_hybrid_retriever_stale_edge_warning(temp_retriever_store: WebsiteKnowledgeStore):
    store = temp_retriever_store
    site = store.get_or_create_website("https://portal.gov")

    s1 = store.record_page_state(site.id, "https://portal.gov/a", "A", [])
    s2 = store.record_page_state(site.id, "https://portal.gov/b", "B", [])

    trans = store.record_action_transition(s1.id, "click", {}, target_state_id=s2.id)
    store.graph.mark_edge_stale(trans.id, error_message="Button not found")

    results = store.retriever.retrieve(
        current_state_id=s1.id,
        task_query="navigate to B",
        website_id=site.id,
        goal_url="https://portal.gov/b",
    )

    assert len(results) > 0
    top = results[0]
    assert len(top.warnings) > 0
    assert any("stale" in w.lower() for w in top.warnings)
