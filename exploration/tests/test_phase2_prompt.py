from __future__ import annotations

import logging
import tempfile
import shutil
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_use.agent.service import Agent
from browser_use.agent.views import ActionResult, AgentHistoryList, AgentOutput
from browser_use.browser.profile import BrowserProfile
from browser_use.browser.session import BrowserSession
from browser_use.exploration import (
    ExplorationAgentAdapter,
    ExplorationConfig,
    PersistentExplorationAgent,
    load_exploration_system_prompt,
)
from browser_use.knowledge.store import WebsiteKnowledgeStore


@pytest.fixture
def temp_store_dir():
    temp_dir = tempfile.mkdtemp(prefix="browser_use_phase2_test_")
    yield Path(temp_dir)
    try:
        shutil.rmtree(temp_dir, ignore_errors=True)
    except Exception:
        pass


def test_exploration_prompt_loads_and_contains_required_sections():
    """
    Verifies that:
    1. load_exploration_system_prompt() loads the markdown file successfully.
    2. Prompt establishes the systematic exploration role.
    3. Required instruction keywords and output schema constraints are present.
    """
    prompt = load_exploration_system_prompt()
    assert isinstance(prompt, str)
    assert len(prompt) > 200

    # Role and objective
    assert "systematic website exploration agent" in prompt
    assert "not primarily trying to complete one user task as quickly as possible" in prompt

    # Required instructions
    assert "Inspect the current page" in prompt
    assert "unvisited" in prompt
    assert "EXACTLY ONE" in prompt
    assert "consequential or destructive" in prompt
    assert "grounding" in prompt.lower() or "ground" in prompt.lower()
    assert "coverage gaps" in prompt


def test_prompt_loader_failure_raises_clear_runtime_error():
    """
    Verifies that if the prompt resource cannot be located or loaded,
    an explicit RuntimeError is raised rather than falling back silently to an unrelated prompt.
    """
    with patch("browser_use.exploration.prompts.EXPLORATION_PROMPT_FILENAME", "non_existent_prompt_file.md"):
        with pytest.raises(RuntimeError) as exc_info:
            load_exploration_system_prompt()
        assert "Failed to load exploration system prompt" in str(exc_info.value)


def test_build_agent_uses_exploration_prompt_by_default(temp_store_dir):
    """
    Verifies that _build_agent() sets override_system_message to the dedicated
    exploration prompt when no caller override is provided.
    """
    store = WebsiteKnowledgeStore(storage_dir=temp_store_dir, enable_vector=False)
    session = BrowserSession(browser_profile=BrowserProfile())
    mock_llm = MagicMock()

    agent = PersistentExplorationAgent(
        task="Explore catalog",
        llm=mock_llm,
        browser_session=session,
        knowledge_store=store,
    )

    built_agent = agent._build_agent()
    assert built_agent.settings.override_system_message is not None
    assert "systematic website exploration agent" in built_agent.settings.override_system_message
    assert built_agent.settings.max_actions_per_step == 1


def test_build_agent_explicit_override_precedence(temp_store_dir):
    """
    Verifies that an explicit caller override_system_message takes strict precedence
    over the default exploration prompt.
    """
    store = WebsiteKnowledgeStore(storage_dir=temp_store_dir, enable_vector=False)
    session = BrowserSession(browser_profile=BrowserProfile())
    mock_llm = MagicMock()
    custom_prompt = "You are a custom security testing agent."

    agent = PersistentExplorationAgent(
        task="Explore security",
        llm=mock_llm,
        browser_session=session,
        knowledge_store=store,
        agent_kwargs={
            "override_system_message": custom_prompt,
        },
    )

    built_agent = agent._build_agent()
    assert built_agent.settings.override_system_message == custom_prompt


def test_build_agent_preserves_extend_system_message(temp_store_dir):
    """
    Verifies that caller-supplied extend_system_message is forwarded and applied
    by the Agent alongside the dedicated exploration prompt.
    """
    store = WebsiteKnowledgeStore(storage_dir=temp_store_dir, enable_vector=False)
    session = BrowserSession(browser_profile=BrowserProfile())
    mock_llm = MagicMock()
    extension = "ADDITIONAL DIRECTIVE: Prioritize table pagination links."

    agent = PersistentExplorationAgent(
        task="Explore data tables",
        llm=mock_llm,
        browser_session=session,
        knowledge_store=store,
        agent_kwargs={
            "extend_system_message": extension,
        },
    )

    built_agent = agent._build_agent()
    assert built_agent.settings.extend_system_message == extension

    # Verify that MessageManager's system prompt actually contains both the exploration prompt and the extension
    system_prompt_content = built_agent._message_manager.system_prompt.content
    assert "systematic website exploration agent" in system_prompt_content
    assert extension in system_prompt_content


def test_one_action_invariant_enforcement_and_override_clamping(temp_store_dir, caplog):
    """
    Verifies the one-action invariant:
    1. By default, max_actions_per_step is 1.
    2. If a caller attempts to set max_actions_per_step > 1 in agent_kwargs,
       it is clamped to 1 with an informative warning so the invariant cannot be broken.
    """
    store = WebsiteKnowledgeStore(storage_dir=temp_store_dir, enable_vector=False)
    session = BrowserSession(browser_profile=BrowserProfile())
    mock_llm = MagicMock()

    # Attempt to set max_actions_per_step=5
    with caplog.at_level(logging.WARNING):
        agent = PersistentExplorationAgent(
            task="Explore items",
            llm=mock_llm,
            browser_session=session,
            knowledge_store=store,
            agent_kwargs={
                "max_actions_per_step": 5,
            },
        )
        built_agent = agent._build_agent()

    # Invariant must be preserved
    assert built_agent.settings.max_actions_per_step == 1
    assert any("Enforcing max_actions_per_step=1" in record.message for record in caplog.records)


def test_standard_agent_defaults_unmodified():
    """
    Verifies that non-exploration Agent instances retain their original behavior:
    - Default system prompt (not exploration prompt)
    - max_actions_per_step = 5
    """
    session = BrowserSession(browser_profile=BrowserProfile())
    mock_llm = MagicMock()

    standard_agent = Agent(
        task="Book train ticket",
        llm=mock_llm,
        browser_session=session,
    )

    assert standard_agent.settings.override_system_message is None
    assert standard_agent.settings.max_actions_per_step == 5
    # The default prompt for Agent is the standard browser-use prompt
    assert "systematic website exploration agent" not in standard_agent._message_manager.system_prompt.content


@pytest.mark.asyncio
async def test_execution_level_multi_action_clipping():
    """
    Execution-Level Test Seam:
    Directly tests that if an LLM returns multiple actions in a single completion,
    the Agent's get_model_output() runtime strictly truncates the action list to
    max_actions_per_step (1), guaranteeing that multiple actions cannot be executed
    between observations.
    """
    session = BrowserSession(browser_profile=BrowserProfile())
    mock_llm = MagicMock()

    # Construct Agent with max_actions_per_step=1 (as configured by PersistentExplorationAgent)
    agent = Agent(
        task="Test multi-action clipping",
        llm=mock_llm,
        browser_session=session,
        max_actions_per_step=1,
    )
    assert agent.settings.max_actions_per_step == 1

    # Create dummy actions matching AgentOutput schema
    from browser_use.agent.views import AgentOutput
    mock_completion = agent.AgentOutput(
        thinking="Candidate actions to explore",
        evaluation_previous_goal="Initialized",
        memory="None",
        next_goal="Explore links",
        action=[
            {"click": {"index": 1}},
            {"click": {"index": 2}},
            {"click": {"index": 3}},
        ],
    )
    assert len(mock_completion.action) == 3

    mock_llm_response = MagicMock()
    mock_llm_response.completion = mock_completion
    mock_llm.ainvoke = AsyncMock(return_value=mock_llm_response)

    # Invoke get_model_output
    result = await agent.get_model_output(input_messages=[])

    # Execution-level invariant verified: exactly 1 action survived clipping
    assert len(result.action) == 1
    action_dict = result.action[0].model_dump(exclude_unset=True)
    assert "click" in action_dict
    assert action_dict["click"]["index"] == 1

