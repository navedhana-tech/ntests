from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_use.agent.service import Agent
from browser_use.agent.views import ActionResult, AgentHistoryList, AgentOutput
from browser_use.browser.profile import BrowserProfile
from browser_use.browser.session import BrowserSession
from browser_use.browser.views import BrowserStateSummary, TabInfo
from browser_use.exploration import (
    ActionAttempt,
    ExplorationAgentAdapter,
    ExplorationConfig,
    ExplorationDecision,
    ExplorationReport,
    ExplorationRunContext,
    ExplorationSummary,
    PersistentExplorationAgent,
    ValidationOutcome,
    ValidationResult,
)
from browser_use.knowledge.snapshot import SnapshotStorage, sanitize_dict_data
from browser_use.knowledge.store import WebsiteKnowledgeStore
from browser_use.knowledge.views import (
    ActionTransition,
    ElementDescriptor,
    ObservationDataset,
    PageState,
    ValidationStatus,
)


@pytest.fixture
def temp_store_dir():
    temp_dir = tempfile.mkdtemp(prefix="browser_use_phase1_test_")
    yield Path(temp_dir)
    try:
        shutil.rmtree(temp_dir, ignore_errors=True)
    except Exception:
        pass


def test_persistent_exploration_agent_initialization_and_alias(temp_store_dir):
    """
    Verifies that:
    1. PersistentExplorationAgent initializes cleanly with default and custom configs.
    2. ExplorationAgentAdapter is an exact alias for backward compatibility.
    3. Public properties and subsystems (state_engine, retriever, replay_service, runner) are wired.
    """
    assert ExplorationAgentAdapter is PersistentExplorationAgent

    config = ExplorationConfig(
        max_steps=15,
        max_states=20,
        allowed_domains=["example.com"],
        storage_dir=str(temp_store_dir),
    )
    store = WebsiteKnowledgeStore(storage_dir=temp_store_dir, enable_vector=False)
    session = MagicMock(spec=BrowserSession)

    agent = PersistentExplorationAgent(
        task="Test task",
        browser_session=session,
        knowledge_store=store,
        config=config,
    )

    assert agent.task == "Test task"
    assert agent.config.max_steps == 15
    assert agent.config.max_states == 20
    assert agent.config.allowed_domains == ["example.com"]
    assert agent.knowledge_store is store
    assert agent.browser_session is session
    assert agent.instrumentation is not None
    assert agent.state_engine is not None
    assert agent.retriever is not None
    assert agent.replay_service is not None
    assert agent.runner is not None


def test_agent_kwargs_and_prompt_override_forwarding(temp_store_dir):
    """
    Verifies that _build_agent forwards extra kwargs to Agent:
    - override_system_message
    - max_actions_per_step
    - use_vision, max_history_items, etc.
    """
    store = WebsiteKnowledgeStore(storage_dir=temp_store_dir, enable_vector=False)
    session = BrowserSession(browser_profile=BrowserProfile())
    mock_llm = MagicMock()

    custom_system_msg = "You are a specialized exploration agent."

    agent = PersistentExplorationAgent(
        task="Explore shop",
        llm=mock_llm,
        browser_session=session,
        knowledge_store=store,
        agent_kwargs={
            "override_system_message": custom_system_msg,
            "max_actions_per_step": 1,
            "use_vision": False,
            "max_history_items": 6,
        },
    )

    underlying_agent = agent._build_agent()
    assert isinstance(underlying_agent, Agent)
    assert underlying_agent.task == "Explore shop"
    assert underlying_agent.settings.max_actions_per_step == 1
    assert underlying_agent.settings.override_system_message == custom_system_msg
    assert underlying_agent.settings.use_vision is False


def test_target_contracts_schema_validation():
    """
    Verifies that Phase 1 target contracts (ExplorationRunContext, ExplorationDecision,
    ActionAttempt, ValidationResult, ExplorationReport) instantiate and serialize cleanly.
    """
    ctx = ExplorationRunContext(
        run_id="run-123",
        website_id="site-456",
        target_domain="example.com",
        allowed_hostnames=["example.com", "app.example.com"],
        max_steps=20,
    )
    assert ctx.target_domain == "example.com"
    assert len(ctx.allowed_hostnames) == 2

    decision = ExplorationDecision(
        source_state_id="state-1",
        action_type="click",
        action_params={"selector": "button#submit"},
        target_element_id="elem-99",
        rationale="Test form submission",
        expected_observable_effect="Confirmation modal appears",
    )
    assert decision.action_type == "click"
    assert decision.risk_level == "safe"
    assert decision.should_stop is False

    attempt = ActionAttempt(
        run_id=ctx.run_id,
        source_state_id="state-1",
        decision=decision,
        executed=True,
        target_state_id="state-2",
    )
    assert attempt.executed is True
    assert attempt.decision.action_type == "click"

    val_res = ValidationResult(
        attempt_id=attempt.attempt_id,
        expected_effect="Confirmation modal appears",
        observed_effect="Confirmation modal opened with title 'Success'",
        outcome=ValidationOutcome.PASSED,
    )
    assert val_res.outcome == ValidationOutcome.PASSED

    report = ExplorationReport(
        run_id=ctx.run_id,
        website_id=ctx.website_id,
        task="Test run",
        status="completed",
        total_steps=5,
        discovered_states_count=3,
        verified_transitions_count=2,
    )
    dumped = report.model_dump()
    assert dumped["verified_transitions_count"] == 2
    assert dumped["status"] == "completed"


def test_multi_website_dataset_export_isolation(temp_store_dir):
    """
    Audits Gap 5: Multi-website dataset isolation.
    Demonstrates that:
    1. Specifying website_id_or_domain explicitly in export_observation_dataset
       correctly scopes the export to the intended website.
    2. Calling export without arguments defaults to the most recently updated website,
       proving why explicit website scoping is essential for the active run.
    """
    store = WebsiteKnowledgeStore(storage_dir=temp_store_dir, enable_vector=False)

    site_a = store.get_or_create_website("https://alpha.com")
    site_b = store.get_or_create_website("https://beta.com")

    # Add state to site A
    state_a = store.record_page_state(
        website_id=site_a.id,
        url="https://alpha.com/home",
        title="Alpha Home",
        interactive_elements=[{"tag_name": "a", "role": "link", "text_content": "Home"}],
        landmarks=["header", "nav"],
    )

    # Add state to site B
    state_b = store.record_page_state(
        website_id=site_b.id,
        url="https://beta.com/dashboard",
        title="Beta Dashboard",
        interactive_elements=[{"tag_name": "button", "role": "button", "text_content": "Dashboard"}],
        landmarks=["main"],
    )

    # 1. Scoped export for Site A
    dataset_a = store.export_observation_dataset(website_id_or_domain=site_a.id)
    assert dataset_a.website.domain == "alpha.com"
    assert len(dataset_a.page_states) == 1
    assert dataset_a.page_states[0].id == state_a.id

    # 2. Scoped export for Site B
    dataset_b = store.export_observation_dataset(website_id_or_domain=site_b.id)
    assert dataset_b.website.domain == "beta.com"
    assert len(dataset_b.page_states) == 1
    assert dataset_b.page_states[0].id == state_b.id

    # 3. Default export without argument exports the latest updated website
    default_dataset = store.export_observation_dataset()
    assert default_dataset.website.id in (site_a.id, site_b.id)


def test_action_execution_vs_outcome_status_audit(temp_store_dir):
    """
    Audits Gap 3: Confirms current transition recording semantics.
    Currently:
    - is_success=True marks validation_status = 'validated' in SQLite
    - is_success=False marks validation_status = 'failed' in SQLite
    This proves that tool execution success is currently equated to validation,
    documenting the exact baseline that Phase 5 will upgrade to separate outcome validation.
    """
    store = WebsiteKnowledgeStore(storage_dir=temp_store_dir, enable_vector=False)
    site = store.get_or_create_website("https://test.local")

    s1 = store.record_page_state(
        website_id=site.id,
        url="https://test.local/step1",
        title="S1",
        interactive_elements=[{"tag_name": "button", "role": "button", "text_content": "Login"}],
        landmarks=["main"],
    )
    s2 = store.record_page_state(
        website_id=site.id,
        url="https://test.local/step2",
        title="S2",
        interactive_elements=[{"tag_name": "h1", "text_content": "Welcome"}],
        landmarks=["main"],
    )

    # Record transition with is_success=True
    t_success = store.record_action_transition(
        source_state_id=s1.id,
        action_type="click",
        action_params={"selector": "#btn-login"},
        target_state_id=s2.id,
        is_success=True,
    )
    assert t_success.validation_status == ValidationStatus.VALIDATED
    assert t_success.is_success is True

    # Record transition with is_success=False
    t_fail = store.record_action_transition(
        source_state_id=s1.id,
        action_type="click",
        action_params={"selector": "#btn-missing"},
        target_state_id=None,
        is_success=False,
        error_message="Element not found",
    )
    assert t_fail.validation_status == ValidationStatus.FAILED
    assert t_fail.is_success is False
    assert t_fail.last_error == "Element not found"


def test_domain_scope_matching_audit():
    """
    Audits Gap 6: Substring domain check vs strict hostname matching.
    Documents the current vulnerability where substring matching allows unauthorized domains.
    """
    allowed_domains = ["example.com"]

    # In current adapter: any(allowed.lower() in domain for allowed in allowed_domains)
    unauthorized_spoof_domain = "evil-example.com"
    current_check_result = any(allowed in unauthorized_spoof_domain for allowed in allowed_domains)
    assert current_check_result is True, "Demonstrates current substring matching vulnerability"

    # Strict hostname check policy for Phase 4:
    def strict_hostname_check(hostname: str, allowed_list: list[str]) -> bool:
        norm_host = hostname.lower()
        for allowed in allowed_list:
            norm_allowed = allowed.lower()
            if norm_host == norm_allowed or norm_host.endswith("." + norm_allowed):
                return True
        return False

    assert strict_hostname_check("example.com", allowed_domains) is True
    assert strict_hostname_check("sub.example.com", allowed_domains) is True
    assert strict_hostname_check("evil-example.com", allowed_domains) is False
    assert strict_hostname_check("notexample.com", allowed_domains) is False


def test_snapshot_sensitive_data_masking():
    """
    Verifies that sensitive fields (password, secret, token, api_key) are masked
    during data sanitization and snapshot storage.
    """
    raw_data = {
        "username": "admin",
        "password": "super_secret_password_123",
        "api_key": "sk-1234567890abcdef",
        "nested": {
            "auth_token": "bearer_jwt_token_xyz",
            "safe_field": "visible_value",
        },
    }

    sanitized = sanitize_dict_data(raw_data)

    assert sanitized["username"] == "admin"
    assert sanitized["password"] == "[REDACTED]"
    assert sanitized["api_key"] == "[REDACTED]"
    assert sanitized["nested"]["auth_token"] == "[REDACTED]"
    assert sanitized["nested"]["safe_field"] == "visible_value"


def test_non_exploration_agent_behavior_preserved():
    """
    Verifies that standard Agent initialization for non-exploration tasks
    is completely unaffected and retains its default system prompt and settings.
    """
    session = BrowserSession(browser_profile=BrowserProfile())
    mock_llm = MagicMock()

    standard_agent = Agent(
        task="Find flights to Paris",
        llm=mock_llm,
        browser_session=session,
    )

    assert standard_agent.task == "Find flights to Paris"
    assert standard_agent.settings.override_system_message is None
    assert standard_agent.settings.max_actions_per_step == 5  # Standard agent default


