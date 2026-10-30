from __future__ import annotations

import json
import logging
import shutil
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_use.agent.service import Agent
from browser_use.agent.views import ActionResult, AgentHistoryList, AgentOutput
from browser_use.browser.profile import BrowserProfile
from browser_use.browser.session import BrowserSession
from browser_use.browser.views import BrowserStateSummary
from browser_use.exploration import (
    CandidateAction,
    CandidateActionQueue,
    CandidateQueueState,
    ExplorationConfig,
    ExplorationDecision,
    ExplorationPlanner,
    PersistentExplorationAgent,
)
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import ActionTransition, ElementDescriptor, PageState


@pytest.fixture
def temp_store_dir():
    temp_dir = tempfile.mkdtemp(prefix="browser_use_phase3_test_")
    yield Path(temp_dir)
    try:
        shutil.rmtree(temp_dir, ignore_errors=True)
    except Exception:
        pass


@pytest.fixture
def sample_page_state():
    return PageState(
        id="state_page_home",
        url_full="https://example.com/home",
        url_path="/home",
        title="Example Home",
        content_hash="hash123",
        structural_fingerprint="fp123",
    )


# -------------------------------------------------------------------------
# Test 1: Candidate Extraction from Representative Observed States
# -------------------------------------------------------------------------
def test_candidate_extraction_from_observed_elements(temp_store_dir):
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    planner = ExplorationPlanner(knowledge_store=store)

    elements = [
        ElementDescriptor(
            state_id="state_home",
            tag_name="a",
            role="link",
            text_content="Pricing",
            attributes={"href": "/pricing"},
            is_interactive=True,
        ),
        ElementDescriptor(
            state_id="state_home",
            tag_name="input",
            role="searchbox",
            text_content="",
            attributes={"placeholder": "Search documentation"},
            is_interactive=True,
        ),
    ]

    candidates = planner.extract_candidates("state_home", elements)
    assert len(candidates) == 2
    c_nav = next(c for c in candidates if "Pricing" in (c.label or ""))
    assert c_nav.action_type == "click"
    assert c_nav.source_state_id == "state_home"
    assert c_nav.target_metadata.get("role") == "link"

    c_search = next(c for c in candidates if c.action_type == "input")
    assert c_search.action_params.get("text") == "test search"


# -------------------------------------------------------------------------
# Test 2: Missing or Invalid Target Metadata
# -------------------------------------------------------------------------
def test_candidate_extraction_handles_missing_or_invalid_metadata(temp_store_dir):
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    planner = ExplorationPlanner(knowledge_store=store)

    # Element missing text, id, and valid role
    elem = ElementDescriptor(
        state_id="state_1",
        tag_name="div",
        role=None,
        text_content=None,
        attributes={},
    )
    candidates = planner.extract_candidates("state_1", [elem])
    assert len(candidates) == 1
    cand = candidates[0]
    assert cand.candidate_id is not None
    assert cand.source_state_id == "state_1"
    assert cand.label is not None


# -------------------------------------------------------------------------
# Test 3: Candidate Deduplication
# -------------------------------------------------------------------------
def test_candidate_deduplication(temp_store_dir):
    queue = CandidateActionQueue()
    c1 = CandidateAction(
        candidate_id="c1",
        action_type="click",
        source_state_id="state_1",
        target_element_index=1,
        label="Docs",
        priority_score=50.0,
    )
    c2 = CandidateAction(
        candidate_id="c2",
        action_type="click",
        source_state_id="state_1",
        target_element_index=1,
        label="Docs",  # Identical signature to c1
        priority_score=60.0,
    )
    c3 = CandidateAction(
        candidate_id="c3",
        action_type="click",
        source_state_id="state_1",
        target_element_index=2,
        label="About",  # Distinct
        priority_score=50.0,
    )

    added = queue.enqueue([c1, c2, c3])
    assert added == 2
    assert len(queue._queue) == 2


# -------------------------------------------------------------------------
# Test 4: Stable Candidate Identity
# -------------------------------------------------------------------------
def test_stable_candidate_identity(temp_store_dir):
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    planner = ExplorationPlanner(knowledge_store=store)

    id1 = planner.generate_candidate_id("state_1", "click", "el_42", "Sign in")
    id2 = planner.generate_candidate_id("state_1", "click", "el_42", "Sign in")
    id3 = planner.generate_candidate_id("state_2", "click", "el_42", "Sign in")

    assert id1 == id2
    assert id1 != id3
    assert id1.startswith("cand_")


# -------------------------------------------------------------------------
# Test 5: Deterministic Score Calculation & Tie-Breaking
# -------------------------------------------------------------------------
def test_deterministic_score_calculation_and_tie_breaking(temp_store_dir):
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    planner = ExplorationPlanner(knowledge_store=store)

    # Candidate with primary nav role (Tier 1: 90)
    c_nav = CandidateAction(
        candidate_id="cand_nav",
        action_type="click",
        source_state_id="state_1",
        target_element_index=5,
        target_metadata={"role": "navigation"},
        label="Home",
    )
    # Candidate with button role (Tier 3: 70)
    c_btn = CandidateAction(
        candidate_id="cand_btn",
        action_type="click",
        source_state_id="state_1",
        target_element_index=2,
        target_metadata={"role": "button"},
        label="Submit Feedback",
    )

    scored = planner.score_candidates("state_1", [c_btn, c_nav])
    assert scored[0].candidate_id == "cand_nav"
    assert scored[0].priority_score > scored[1].priority_score

    # Tie-breaking test: two candidates with identical category tier
    c_tie_a = CandidateAction(
        candidate_id="cand_tie_a",
        action_type="click",
        source_state_id="state_1",
        target_element_index=1,
        target_metadata={"role": "link"},
        label="Link A",
    )
    c_tie_b = CandidateAction(
        candidate_id="cand_tie_b",
        action_type="click",
        source_state_id="state_1",
        target_element_index=3,
        target_metadata={"role": "link"},
        label="Link B",
    )
    queue = CandidateActionQueue()
    queue.enqueue([c_tie_b, c_tie_a])
    # Lower element index (1) breaks tie before higher (3)
    next_cand = queue.get_next_candidate("state_1")
    assert next_cand.target_element_index == 1


# -------------------------------------------------------------------------
# Test 6: Repeated-Action & Failure Penalties
# -------------------------------------------------------------------------
def test_repeated_action_and_failure_penalties(temp_store_dir):
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    site = store.get_or_create_website("https://example.com")
    p1 = store.record_page_state(
        website_id=site.id,
        url="https://example.com/state1",
        title="State 1",
        interactive_elements=[],
    )
    # Record past transition with 2 failures
    store.record_action_transition(
        source_state_id=p1.id,
        action_type="click",
        action_params={"index": 4},
        target_state_id=None,
        is_success=False,
        error_message="Element click intercepted",
    )
    store.record_action_transition(
        source_state_id=p1.id,
        action_type="click",
        action_params={"index": 4},
        target_state_id=None,
        is_success=False,
        error_message="Element click intercepted",
    )

    planner = ExplorationPlanner(knowledge_store=store)
    c_failing = CandidateAction(
        candidate_id="c_fail",
        action_type="click",
        source_state_id=p1.id,
        target_element_index=4,
        target_metadata={"role": "button"},
        label="Broken Button",
    )
    scored = planner.score_candidates(p1.id, [c_failing])[0]
    # Button baseline (70) - 2 failures * 20 (40) = 30.0
    assert scored.priority_score == 30.0
    assert any("Previously failed" in r for r in scored.score_reasons)


# -------------------------------------------------------------------------
# Test 7: Previously Explored Candidates Deprioritized
# -------------------------------------------------------------------------
def test_previously_explored_candidates_deprioritized(temp_store_dir):
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    site = store.get_or_create_website("https://example.com")
    p1 = store.record_page_state(
        website_id=site.id,
        url="https://example.com/state1",
        title="State 1",
        interactive_elements=[],
    )
    p2 = store.record_page_state(
        website_id=site.id,
        url="https://example.com/state2",
        title="State 2",
        interactive_elements=[],
    )
    # Record successful prior exploration
    store.record_action_transition(
        source_state_id=p1.id,
        action_type="click",
        action_params={"index": 10},
        target_state_id=p2.id,
        is_success=True,
    )

    planner = ExplorationPlanner(knowledge_store=store)
    c_explored = CandidateAction(
        candidate_id="c_exp",
        action_type="click",
        source_state_id=p1.id,
        target_element_index=10,
        target_metadata={"role": "link"},
        label="Pricing",
    )
    c_unexplored = CandidateAction(
        candidate_id="c_unexp",
        action_type="click",
        source_state_id=p1.id,
        target_element_index=11,
        target_metadata={"role": "link"},
        label="Features",
    )

    scored = planner.score_candidates(p1.id, [c_explored, c_unexplored])
    assert scored[0].candidate_id == "c_unexp"
    assert scored[1].candidate_id == "c_exp"
    assert scored[0].priority_score > scored[1].priority_score


# -------------------------------------------------------------------------
# Test 8: LLM Selection of a Valid Candidate
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_llm_selection_of_valid_candidate(temp_store_dir):
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    mock_llm = MagicMock()
    # Mock LLM returning valid candidate JSON
    mock_response = MagicMock()
    mock_response.completion = json.dumps({
        "selected_candidate_id": "cand_target",
        "rationale": "High value navigation branch",
    })
    mock_llm.ainvoke = AsyncMock(return_value=mock_response)

    planner = ExplorationPlanner(knowledge_store=store, llm=mock_llm)
    c1 = CandidateAction(
        candidate_id="cand_1",
        action_type="click",
        source_state_id="state_1",
        target_element_index=1,
        label="Option 1",
        priority_score=80.0,
    )
    c2 = CandidateAction(
        candidate_id="cand_target",
        action_type="click",
        source_state_id="state_1",
        target_element_index=2,
        label="Option 2",
        priority_score=80.0,
    )

    decision = await planner.select_candidate(
        candidates=[c1, c2],
        current_url="https://example.com",
        current_title="Example",
        force_llm=True,
    )

    assert decision.decision_source == "llm_assisted"
    assert decision.candidate.candidate_id == "cand_target"
    assert "LLM selected" in decision.rationale


# -------------------------------------------------------------------------
# Test 9: Invalid or Unknown LLM Candidate IDs Fallback
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_invalid_llm_candidate_id_falls_back_deterministically(temp_store_dir):
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    mock_llm = MagicMock()
    # LLM hallucinates an unknown ID
    mock_response = MagicMock()
    mock_response.completion = json.dumps({
        "selected_candidate_id": "hallucinated_cand_999",
        "rationale": "Made up action",
    })
    mock_llm.ainvoke = AsyncMock(return_value=mock_response)

    planner = ExplorationPlanner(knowledge_store=store, llm=mock_llm)
    c1 = CandidateAction(
        candidate_id="valid_c1",
        action_type="click",
        source_state_id="state_1",
        target_element_index=1,
        label="Real Option 1",
        priority_score=85.0,
    )

    decision = await planner.select_candidate(
        candidates=[c1],
        current_url="https://example.com",
        force_llm=True,
    )

    # Safe deterministic fallback triggered; hallucinated action rejected
    assert decision.decision_source == "deterministic"
    assert decision.candidate.candidate_id == "valid_c1"


# -------------------------------------------------------------------------
# Test 10: Malformed LLM Output and Failure Fallback
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_malformed_llm_output_falls_back_deterministically(temp_store_dir):
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    mock_llm = MagicMock()
    # LLM raises exception
    mock_llm.ainvoke = AsyncMock(side_effect=RuntimeError("Provider 500 error"))

    planner = ExplorationPlanner(knowledge_store=store, llm=mock_llm)
    c1 = CandidateAction(
        candidate_id="valid_c1",
        action_type="click",
        source_state_id="state_1",
        target_element_index=1,
        label="Docs",
        priority_score=75.0,
    )

    decision = await planner.select_candidate(
        candidates=[c1],
        current_url="https://example.com",
        force_llm=True,
    )

    assert decision.decision_source == "deterministic"
    assert decision.candidate.candidate_id == "valid_c1"


# -------------------------------------------------------------------------
# Test 11: Empty Queue Termination
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_empty_queue_termination(temp_store_dir):
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    planner = ExplorationPlanner(knowledge_store=store)

    decision = await planner.select_candidate(candidates=[])
    assert decision.should_stop is True
    assert decision.stop_reason == "queue_exhausted"
    assert decision.candidate is None


# -------------------------------------------------------------------------
# Test 12: Queue Exhaustion and Retry Loop Prevention
# -------------------------------------------------------------------------
def test_queue_exhaustion_and_retry_prevention():
    queue = CandidateActionQueue()
    c = CandidateAction(
        candidate_id="cand_1",
        action_type="click",
        source_state_id="state_1",
        target_element_index=1,
        priority_score=50.0,
    )
    queue.enqueue([c])

    # Initially not exhausted
    assert queue.is_exhausted("state_1") is False

    # Mark executed
    queue.mark_executed("cand_1", success=True)
    assert queue.is_exhausted("state_1") is True
    assert queue.get_next_candidate("state_1") is None

    # Re-enqueuing identical candidate does not re-add or create retry loop
    added = queue.enqueue([c])
    assert added == 0
    assert queue.is_exhausted("state_1") is True


# -------------------------------------------------------------------------
# Test 13: Candidate Invalidation After State Change
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_candidate_invalidation_after_state_change(temp_store_dir):
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    planner = ExplorationPlanner(knowledge_store=store)

    c_old = CandidateAction(
        candidate_id="cand_from_state_a",
        action_type="click",
        source_state_id="state_A",
        target_element_index=2,
    )
    planner.queue.enqueue([c_old])

    # Querying candidate for state_B returns None (stale candidate from state_A not selected)
    cand_for_b = planner.queue.get_next_candidate("state_B")
    assert cand_for_b is None


# -------------------------------------------------------------------------
# Test 14: Exactly One Action Per Observe/Execute Cycle
# -------------------------------------------------------------------------
def test_persistent_agent_enforces_one_action_with_planner(temp_store_dir):
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    session = BrowserSession(browser_profile=BrowserProfile())
    adapter = PersistentExplorationAgent(
        task="Systematic exploration test",
        browser_session=session,
        knowledge_store=store,
    )
    agent = adapter._build_agent()
    # Invariant verified: max_actions_per_step is 1
    assert agent.settings.max_actions_per_step == 1
    assert adapter.config.enable_planner is True
    assert adapter.planner is not None
    assert adapter.candidate_queue is not None


# -------------------------------------------------------------------------
# Test 15: Persistence and Queue Status Updates
# -------------------------------------------------------------------------
def test_queue_status_updates_and_state_snapshot():
    queue = CandidateActionQueue()
    c1 = CandidateAction(
        candidate_id="c1",
        action_type="click",
        source_state_id="state_1",
        target_element_index=1,
        priority_score=60.0,
    )
    c2 = CandidateAction(
        candidate_id="c2",
        action_type="click",
        source_state_id="state_1",
        target_element_index=2,
        priority_score=50.0,
    )
    queue.enqueue([c1, c2])

    queue.mark_selected("c1")
    queue.mark_executed("c1", success=True)
    queue.mark_skipped("c2", reason="Consequential keyword")

    state = queue.get_queue_state("state_1")
    assert state.completed_candidates_count == 1
    assert state.skipped_candidates_count == 1
    assert state.pending_candidates_count == 0
    assert state.is_exhausted is True


# -------------------------------------------------------------------------
# Test 16: Consequential Action Keyword Deferral / Penalty
# -------------------------------------------------------------------------
def test_consequential_action_penalty_and_deferral(temp_store_dir):
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    planner = ExplorationPlanner(knowledge_store=store)

    c_purchase = CandidateAction(
        candidate_id="c_buy",
        action_type="click",
        source_state_id="state_1",
        target_element_index=3,
        target_metadata={"role": "button"},
        label="Complete Purchase Now",
    )
    scored = planner.score_candidates("state_1", [c_purchase])[0]
    assert scored.priority_score < 0
    assert scored.status == "skipped"
    assert any("consequential" in r.lower() for r in scored.score_reasons)


# -------------------------------------------------------------------------
# Test 17: Wiring Verification — PersistentExplorationAgent Uses Planner
# -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_planner_wired_into_agent_step_lifecycle(temp_store_dir):
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    session = BrowserSession(browser_profile=BrowserProfile())
    mock_llm = MagicMock()
    adapter = PersistentExplorationAgent(
        task="Test planner wiring",
        llm=mock_llm,
        browser_session=session,
        knowledge_store=store,
    )
    agent = adapter._build_agent()

    # Create dummy browser summary
    summary = BrowserStateSummary(
        dom_state=MagicMock(),
        url="https://example.com",
        title="Example Test",
        tabs=[],
    )

    # Mock state_engine.observe and planner.plan_step
    with patch.object(adapter.state_engine, "observe") as mock_observe, \
         patch.object(adapter.planner, "plan_step") as mock_plan:

        mock_page = PageState(
            id="state_mock_1",
            website_id="web_1",
            url_route="/",
            url_full="https://example.com",
            title="Example Test",
            structural_hash="sh123",
            content_hash="ch123",
        )
        mock_site = MagicMock()
        mock_observe.return_value = (mock_site, mock_page)

        planned_cand = CandidateAction(
            candidate_id="cand_planned_1",
            action_type="click",
            source_state_id="state_mock_1",
            target_element_index=1,
            label="Learn More",
        )
        mock_plan.return_value = ExplorationDecision(
            source_state_id="state_mock_1",
            action_type="click",
            action_params={"index": 1},
            candidate=planned_cand,
            decision_source="deterministic",
            rationale="Deterministic high-priority element",
        )

        # Execute agent._get_next_action (which was wrapped by adapter._wire_planner_to_agent)
        await agent._get_next_action(summary)

        # Confirm planner was called
        mock_plan.assert_awaited_once_with(mock_page, summary)
        assert agent.state.last_model_output is not None
        assert len(agent.state.last_model_output.action) == 1
        act = agent.state.last_model_output.action[0].model_dump(exclude_unset=True)
        assert "click" in act
        assert act["click"]["index"] == 1


# -------------------------------------------------------------------------
# Test 18: Standard Agent Remains Completely Unchanged
# -------------------------------------------------------------------------
def test_standard_agent_remains_unchanged():
    session = BrowserSession(browser_profile=BrowserProfile())
    mock_llm = MagicMock()

    standard_agent = Agent(
        task="Regular user task",
        llm=mock_llm,
        browser_session=session,
    )

    # Verify standard Agent defaults remain untouched
    assert standard_agent.settings.override_system_message is None
    assert standard_agent.settings.max_actions_per_step == 5
    assert not hasattr(standard_agent, "planner")
    assert not hasattr(standard_agent, "candidate_queue")


# -------------------------------------------------------------------------
# Test 19: Submit Input Classified as Click Action
# -------------------------------------------------------------------------
def test_submit_button_classified_as_click_action(temp_store_dir):
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    planner = ExplorationPlanner(knowledge_store=store)

    elements = [
        {
            "id": "login-button",
            "tag_name": "input",
            "role": "button",
            "attributes": {"type": "submit", "id": "login-button", "value": "Login"},
            "ax_name": "Login",
            "text_content": "Login",
            "selector_candidates": ["#login-button"],
            "is_interactive": True,
        },
        {
            "id": "user-name",
            "tag_name": "input",
            "role": "textbox",
            "attributes": {"type": "text", "id": "user-name", "placeholder": "Username"},
            "ax_name": "Username",
            "text_content": "",
            "selector_candidates": ["#user-name"],
            "is_interactive": True,
        },
    ]

    cands = planner.extract_candidates("state_login_1", elements)
    login_cand = next(c for c in cands if c.target_element_id == "login-button")
    username_cand = next(c for c in cands if c.target_element_id == "user-name")

    # input type="submit" must be click, NOT text input
    assert login_cand.action_type == "click"
    assert username_cand.action_type == "input"

    scored = planner.score_candidates("state_login_1", cands)
    scored_login = next(c for c in scored if c.target_element_id == "login-button")
    # Base Tier 3 button score is assigned; safety gate defers submission until inputs are filled
    assert "Tier 3: Primary interactive button or link (+70)" in scored_login.score_reasons[0]
    assert scored_login.priority_score > 0.0


# -------------------------------------------------------------------------
# Test 20: Container Elements and Repeated Input Penalized
# -------------------------------------------------------------------------
def test_container_elements_and_repeated_input_penalized(temp_store_dir):
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    planner = ExplorationPlanner(knowledge_store=store)

    elements = [
        {
            "id": "root",
            "tag_name": "div",
            "role": "generic",
            "attributes": {"id": "root"},
            "ax_name": "",
            "text_content": "Large body of text " * 20,
            "selector_candidates": ["#root"],
            "is_interactive": True,
        },
        {
            "id": "btn-action",
            "tag_name": "button",
            "role": "button",
            "attributes": {"id": "btn-action"},
            "ax_name": "Explore",
            "text_content": "Explore",
            "selector_candidates": ["#btn-action"],
            "is_interactive": True,
        },
    ]

    cands = planner.extract_candidates("state_home_1", elements)
    scored = planner.score_candidates("state_home_1", cands)

    root_cand = next(c for c in scored if c.target_element_id == "root")
    btn_cand = next(c for c in scored if c.target_element_id == "btn-action")

    # Root container must be heavily penalized below button
    assert root_cand.priority_score < 0.0
    assert btn_cand.priority_score > root_cand.priority_score


def test_carousel_and_chatbot_traps_penalized(temp_store_dir):
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    planner = ExplorationPlanner(knowledge_store=store)

    elements = [
        {
            "id": "btn-next-slide",
            "tag_name": "button",
            "role": "button",
            "attributes": {"aria-label": "next slide"},
            "ax_name": "next slide",
            "text_content": "",
            "is_interactive": True,
        },
        {
            "id": "btn-chatbot",
            "tag_name": "button",
            "role": "button",
            "attributes": {"aria-label": "Open chatbot window"},
            "ax_name": "Open chatbot window",
            "text_content": "",
            "is_interactive": True,
        },
        {
            "id": "link-products",
            "tag_name": "a",
            "role": "link",
            "attributes": {"href": "/collections/wall-tiles"},
            "ax_name": "Wall Tiles",
            "text_content": "Wall Tiles",
            "is_interactive": True,
        },
    ]

    cands = planner.extract_candidates("state_1", elements)
    scored = planner.score_candidates("state_1", cands)

    cand_slide = next(c for c in scored if c.target_element_id == "btn-next-slide")
    cand_bot = next(c for c in scored if c.target_element_id == "btn-chatbot")
    cand_nav = next(c for c in scored if c.target_element_id == "link-products")

    assert cand_slide.priority_score <= 10.0
    assert cand_bot.priority_score <= 10.0
    assert cand_nav.priority_score >= 90.0
    assert cand_nav.priority_score > cand_slide.priority_score


def test_target_section_boosting(temp_store_dir):
    store = WebsiteKnowledgeStore(storage_dir=str(temp_store_dir), enable_vector=False)
    planner = ExplorationPlanner(knowledge_store=store, target_section="Wall Tiles")

    elements = [
        {
            "id": "link-kitchen",
            "tag_name": "a",
            "role": "link",
            "attributes": {"href": "/collections/kitchen-sinks"},
            "ax_name": "Kitchen Sinks",
            "text_content": "Kitchen Sinks",
            "is_interactive": True,
        },
        {
            "id": "link-target-section",
            "tag_name": "a",
            "role": "link",
            "attributes": {"href": "/collections/wall-tiles"},
            "ax_name": "Wall Tiles Collection",
            "text_content": "Wall Tiles Collection",
            "is_interactive": True,
        },
    ]

    cands = planner.extract_candidates("state_sec", elements)
    scored = planner.score_candidates("state_sec", cands)

    target_cand = next(c for c in scored if c.target_element_id == "link-target-section")
    other_cand = next(c for c in scored if c.target_element_id == "link-kitchen")

    assert target_cand.priority_score > other_cand.priority_score
    assert any("Target Section Match" in r for r in target_cand.score_reasons)

