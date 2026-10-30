import tempfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.vector import LocalEmbeddingEngine, VectorIndex, cosine_similarity


def test_cosine_similarity():
    v1 = [1.0, 0.0, 0.0]
    v2 = [1.0, 0.0, 0.0]
    assert pytest.approx(cosine_similarity(v1, v2)) == 1.0

    v3 = [0.0, 1.0, 0.0]
    assert pytest.approx(cosine_similarity(v1, v3)) == 0.0

    v4 = [-1.0, 0.0, 0.0]
    assert pytest.approx(cosine_similarity(v1, v4)) == -1.0


def test_vector_indexing_and_caching():
    with tempfile.TemporaryDirectory() as tmpdir:
        store = WebsiteKnowledgeStore(storage_dir=tmpdir)
        mock_engine = LocalEmbeddingEngine(enabled=False)
        # Mock embedding return: vector of dimension 4
        mock_engine.embed_text = MagicMock(return_value=[0.5, 0.5, 0.5, 0.5])
        store.vector_index.embedding_engine = mock_engine

        site = store.get_or_create_website("https://testapp.com")
        elements = [{"tag_name": "button", "ax_name": "Buy Now"}]

        state = store.record_page_state(
            website_id=site.id,
            url="https://testapp.com/checkout",
            title="Checkout Page",
            interactive_elements=elements,
        )

        assert mock_engine.embed_text.call_count >= 1

        # Re-index same state: content_hash caching prevents re-embedding
        reindexed = store.vector_index.index_page_state(state, store.get_elements_for_state(state.id))
        assert reindexed is False  # Skipped because content_hash matched!


def test_semantic_query_retrieval():
    with tempfile.TemporaryDirectory() as tmpdir:
        store = WebsiteKnowledgeStore(storage_dir=tmpdir)
        mock_engine = LocalEmbeddingEngine(enabled=False)

        # State 1 (Checkout): embedding [1.0, 0.0, 0.0]
        # State 2 (Support): embedding [0.0, 1.0, 0.0]
        def mock_embed(text: str):
            t = text.lower()
            if "checkout" in t or "buy" in t:
                return [1.0, 0.0, 0.0]
            elif "support" in t or "help" in t:
                return [0.0, 1.0, 0.0]
            return [0.7, 0.7, 0.0]

        mock_engine.embed_text = MagicMock(side_effect=mock_embed)
        store.vector_index.embedding_engine = mock_engine

        site = store.get_or_create_website("https://store.com")
        s_checkout = store.record_page_state(
            site.id, "https://store.com/cart", "Checkout", [{"tag_name": "button", "ax_name": "Buy Now"}]
        )
        s_support = store.record_page_state(
            site.id, "https://store.com/help", "Support", [{"tag_name": "a", "ax_name": "Contact Support"}]
        )

        # Query for "buy items" -> should rank checkout top
        results = store.semantic_search_states(query="buy items", website_id=site.id, top_k=2, similarity_threshold=0.1)
        assert len(results) > 0
        top_state, top_score = results[0]
        assert top_state.id == s_checkout.id
        assert top_score > 0.8
