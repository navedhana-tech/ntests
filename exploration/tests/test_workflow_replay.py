import tempfile
from unittest.mock import AsyncMock, MagicMock

import pytest

from browser_use.exploration.replay import WorkflowReplayService
from browser_use.exploration.state_engine import StateEngine
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import ValidationStatus


@pytest.fixture
def temp_replay_service():
    with tempfile.TemporaryDirectory() as tmpdir:
        store = WebsiteKnowledgeStore(storage_dir=tmpdir, enable_vector=False)
        engine = StateEngine(store)
        service = WorkflowReplayService(knowledge_store=store, state_engine=engine)
        yield service, store, engine


def test_locator_resolution(temp_replay_service):
    service, _, _ = temp_replay_service

    current_elements = [
        {"ax_name": "Submit Form", "selector_candidates": ["button#submit-v2", ".btn-primary"]},
        {"ax_name": "Cancel", "selector_candidates": ["button#cancel"]},
    ]

    # Exact match on candidate selector
    resolved_1 = service.resolve_locator(["button#submit-v2"], current_elements, "Submit Form")
    assert resolved_1 == "button#submit-v2"

    # Primary selector changed (e.g. was #submit-old), but ax_name matches -> falls back to current valid candidate!
    resolved_2 = service.resolve_locator(["button#submit-old"], current_elements, "Submit Form")
    assert resolved_2 == "button#submit-v2"


@pytest.mark.asyncio
async def test_workflow_replay_lifecycle(temp_replay_service):
    service, store, engine = temp_replay_service
    site = store.get_or_create_website("https://example.com")

    # State 1: Form start
    s1 = store.record_page_state(
        site.id, "https://example.com/step1", "Step 1", [{"tag_name": "input", "ax_name": "Name"}]
    )
    # State 2: Form review
    s2 = store.record_page_state(
        site.id, "https://example.com/step2", "Step 2", [{"tag_name": "button", "ax_name": "Confirm"}]
    )

    trans = store.record_action_transition(s1.id, "input", {"text": "Alice"}, target_state_id=s2.id)

    # Mock browser session
    mock_browser = MagicMock()
    mock_browser.execute_action = AsyncMock(return_value=True)

    # State sequence: starts at s1, then transitions to s2
    states = [
        {"url": "https://example.com/step1", "title": "Step 1", "interactive_elements": [{"tag_name": "input", "ax_name": "Name"}]},
        {"url": "https://example.com/step2", "title": "Step 2", "interactive_elements": [{"tag_name": "button", "ax_name": "Confirm"}]},
    ]
    state_iter = iter(states)

    async def get_state():
        return next(state_iter, states[-1])

    result = await service.replay_workflow(mock_browser, [trans], get_state)
    assert result.success is True
    assert result.steps_executed == 1
    assert result.final_state_id == s2.id


@pytest.mark.asyncio
async def test_workflow_replay_consequential_action_guard(temp_replay_service):
    service, store, engine = temp_replay_service
    site = store.get_or_create_website("https://example.com")

    s1 = store.record_page_state(site.id, "https://example.com/pay", "Payment", [])
    trans = store.record_action_transition(s1.id, "submit", {"amount": 100})

    mock_browser = MagicMock()
    async def get_state():
        return {"url": "https://example.com/pay", "title": "Payment", "interactive_elements": []}

    result = await service.replay_workflow(mock_browser, [trans], get_state)
    # Consequential action safety guard must prevent blind execution
    assert result.success is False
    assert "consequential" in result.failure_reason.lower()
