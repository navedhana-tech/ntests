import tempfile
from pathlib import Path

import pytest

from browser_use.knowledge.graph import ActionGraph
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import ValidationStatus


@pytest.fixture
def temp_graph_store():
    with tempfile.TemporaryDirectory() as tmpdir:
        store = WebsiteKnowledgeStore(storage_dir=tmpdir, enable_vector=False)
        yield store


def test_graph_pathfinding_multihop(temp_graph_store: WebsiteKnowledgeStore):
    store = temp_graph_store
    site = store.get_or_create_website("https://shop.com")

    # Create 3 sequential states: Catalog -> Product -> Cart
    s_catalog = store.record_page_state(site.id, "https://shop.com/catalog", "Catalog", [{"tag_name": "a", "ax_name": "Item"}])
    s_product = store.record_page_state(site.id, "https://shop.com/product/1", "Product", [{"tag_name": "button", "ax_name": "Add to Cart"}])
    s_cart = store.record_page_state(site.id, "https://shop.com/cart", "Cart", [{"tag_name": "button", "ax_name": "Checkout"}])

    # Connect Catalog -> Product
    store.record_action_transition(
        source_state_id=s_catalog.id,
        target_state_id=s_product.id,
        action_type="click",
        action_params={"selector": "a.item-1"},
    )

    # Connect Product -> Cart
    store.record_action_transition(
        source_state_id=s_product.id,
        target_state_id=s_cart.id,
        action_type="click",
        action_params={"selector": "button#add-to-cart"},
    )

    # Pathfind Catalog -> Cart
    path = store.graph.find_path(s_catalog.id, s_cart.id, max_depth=5)
    assert path is not None
    assert len(path) == 2
    assert path[0].source_state_id == s_catalog.id
    assert path[0].target_state_id == s_product.id
    assert path[1].source_state_id == s_product.id
    assert path[1].target_state_id == s_cart.id


def test_graph_cycle_detection(temp_graph_store: WebsiteKnowledgeStore):
    store = temp_graph_store
    site = store.get_or_create_website("https://app.com")

    s1 = store.record_page_state(site.id, "https://app.com/1", "State 1", [])
    s2 = store.record_page_state(site.id, "https://app.com/2", "State 2", [])

    # Create cycle: s1 -> s2 -> s1
    store.record_action_transition(s1.id, "click", {}, target_state_id=s2.id)
    store.record_action_transition(s2.id, "click", {}, target_state_id=s1.id)

    # Search for non-existent target, ensuring cycle detection terminates cleanly
    path = store.graph.find_path(s1.id, "non_existent_target", max_depth=10)
    assert path is None


def test_graph_scoring_and_staleness(temp_graph_store: WebsiteKnowledgeStore):
    store = temp_graph_store
    site = store.get_or_create_website("https://app.com")

    s1 = store.record_page_state(site.id, "https://app.com/a", "A", [])
    s2 = store.record_page_state(site.id, "https://app.com/b", "B", [])

    trans = store.record_action_transition(s1.id, "click", {"id": "btn"}, target_state_id=s2.id, is_success=True)

    # Validated path score
    path = [trans]
    initial_score = store.graph.score_path(path)
    assert initial_score > 80.0

    # Mark edge stale and verify score degradation
    store.graph.mark_edge_stale(trans.id, error_message="Element removed")
    outgoing = store.graph.get_outgoing_transitions(s1.id, include_unvalidated=True)
    stale_trans = outgoing[0]
    assert stale_trans.validation_status == ValidationStatus.STALE

    stale_score = store.graph.score_path([stale_trans])
    assert stale_score < initial_score
