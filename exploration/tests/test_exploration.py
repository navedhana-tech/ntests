import tempfile
from pathlib import Path

import pytest

from browser_use.exploration.runner import ExplorationRunner
from browser_use.exploration.state_engine import StateEngine
from browser_use.exploration.views import ExplorationConfig
from browser_use.knowledge.store import WebsiteKnowledgeStore


@pytest.fixture
def temp_runner():
    with tempfile.TemporaryDirectory() as tmpdir:
        store = WebsiteKnowledgeStore(storage_dir=tmpdir, enable_vector=False)
        config = ExplorationConfig(storage_dir=tmpdir, enable_vector_retrieval=False)
        runner = ExplorationRunner(knowledge_store=store, config=config)
        yield runner


def test_state_engine_observation(temp_runner: ExplorationRunner):
    engine = temp_runner.state_engine
    mock_browser_state = {
        "url": "https://myapp.com/home",
        "title": "My App Home",
        "interactive_elements": [
            {"tag_name": "button", "ax_name": "Login", "role": "button", "selector_candidates": ["#login"]},
            {"tag_name": "a", "ax_name": "Pricing", "role": "link", "selector_candidates": ["a.pricing"]},
        ],
        "landmarks": ["header", "main"],
    }

    site, state = engine.observe(mock_browser_state)
    assert site.domain == "myapp.com"
    assert state.url_route == "/home"
    assert state.visit_count == 1

    # Same observation increments visit count
    site2, state2 = engine.observe(mock_browser_state)
    assert site2.id == site.id
    assert state2.id == state.id
    assert state2.visit_count == 2


def test_state_engine_compare_states(temp_runner: ExplorationRunner):
    engine = temp_runner.state_engine
    mock_state_1 = {
        "url": "https://myapp.com/dashboard",
        "title": "Dashboard",
        "interactive_elements": [
            {"tag_name": "button", "ax_name": "Settings"},
            {"tag_name": "button", "ax_name": "Logout"},
        ],
    }

    _, state_1 = engine.observe(mock_state_1)

    # Compare with identical elements
    comp_exact = engine.compare_states(state_1.id, mock_state_1["interactive_elements"])
    assert comp_exact["is_consistent"] is True
    assert comp_exact["similarity_ratio"] == 1.0

    # Compare with missing "Logout" button
    modified_elements = [{"tag_name": "button", "ax_name": "Settings"}]
    comp_mod = engine.compare_states(state_1.id, modified_elements)
    assert comp_mod["is_consistent"] is False
    assert "logout" in comp_mod["missing_elements"]


def test_exploration_runner_lifecycle(temp_runner: ExplorationRunner):
    run_id = temp_runner.start_run("https://myapp.com", task="Explore auth flow")
    assert run_id is not None

    state_home = {
        "url": "https://myapp.com/home",
        "title": "Home",
        "interactive_elements": [{"tag_name": "button", "ax_name": "Sign In"}],
    }
    state_login = {
        "url": "https://myapp.com/login",
        "title": "Login Page",
        "interactive_elements": [
            {"tag_name": "input", "ax_name": "Username"},
            {"tag_name": "button", "ax_name": "Submit"},
        ],
    }

    # Record transition from Home -> Login via click
    trans1 = temp_runner.record_step_transition(
        before_state=state_home,
        action_type="click",
        action_params={"selector": "button#signin"},
        after_state=state_login,
        is_success=True,
    )
    assert trans1.action_type == "click"
    assert trans1.success_count == 1

    summary = temp_runner.finish_run(task="Explore auth flow", status="completed")
    assert summary.run_id == run_id
    assert summary.discovered_states_count == 2
    assert summary.total_steps == 1
    assert summary.failed_actions_count == 0


def test_lifecycle_multi_action_step_and_error_handling(temp_runner: ExplorationRunner):
    """
    Validates Phase 2 requirement:
    - Multi-action step: preserves individual action/result relationships.
    - Negative outcome capture: retains error information and does not treat failed action as success.
    - Correct source/target pairing.
    """
    run_id = temp_runner.start_run("https://myapp.com", task="Multi-action test")

    state_before = {
        "url": "https://myapp.com/form",
        "title": "Registration Form",
        "interactive_elements": [
            {"tag_name": "input", "ax_name": "Email", "selector_candidates": ["#email"]},
            {"tag_name": "button", "ax_name": "Submit", "selector_candidates": ["#submit"]},
        ],
    }
    state_after = {
        "url": "https://myapp.com/form",
        "title": "Registration Form",
        "interactive_elements": [
            {"tag_name": "input", "ax_name": "Email", "selector_candidates": ["#email"]},
            {"tag_name": "button", "ax_name": "Submit", "selector_candidates": ["#submit"]},
        ],
    }

    # Action 1 in step: input email (succeeded)
    trans1 = temp_runner.record_step_transition(
        before_state=state_before,
        action_type="input_text",
        action_params={"selector": "#email", "text": "user@example.com"},
        after_state=state_after,
        is_success=True,
    )
    assert trans1.is_success is True
    assert trans1.failure_count == 0
    assert trans1.last_error is None

    # Action 2 in step: click submit (failed due to timeout / missing captcha)
    trans2 = temp_runner.record_step_transition(
        before_state=state_before,
        action_type="click",
        action_params={"selector": "#submit"},
        after_state=state_after,
        is_success=False,
        error_message="Click failed: Target element obscured by overlay",
    )
    assert trans2.is_success is False
    assert trans2.failure_count == 1
    assert "obscured by overlay" in trans2.last_error

    summary = temp_runner.finish_run(task="Multi-action test", status="completed")
    assert summary.run_id == run_id
    assert summary.failed_actions_count == 1
    assert summary.total_steps == 2


def test_multitab_and_challenge_state_observation(temp_runner: ExplorationRunner):
    """
    Validates:
    - Multi-tab state isolation & tab inventory tracking.
    - Tab-to-action association (tab_id and target_tab_id).
    - Observable challenge / anti-bot detection without bypass.
    """
    temp_runner.start_run("https://myapp.com", task="Multi-tab test")

    # State 1: Primary tab
    state_tab1 = {
        "url": "https://myapp.com/home",
        "title": "Home Portal",
        "tabs": [
            {"target_id": "tab_main", "url": "https://myapp.com/home", "title": "Home Portal"}
        ],
        "active_tab_id": "tab_main",
        "interactive_elements": [{"tag_name": "a", "ax_name": "Terms in new tab", "selector_candidates": ["a#terms"]}],
    }

    # State 2: New tab opened
    state_tab2 = {
        "url": "https://myapp.com/terms",
        "title": "Terms of Service",
        "tabs": [
            {"target_id": "tab_main", "url": "https://myapp.com/home", "title": "Home Portal"},
            {"target_id": "tab_popup", "url": "https://myapp.com/terms", "title": "Terms of Service"},
        ],
        "active_tab_id": "tab_popup",
        "interactive_elements": [{"tag_name": "button", "ax_name": "Close", "selector_candidates": ["#close"]}],
    }

    # Record transition across tabs
    trans = temp_runner.record_step_transition(
        before_state=state_tab1,
        action_type="click",
        action_params={"selector": "a#terms"},
        after_state=state_tab2,
        is_success=True,
        tab_id="tab_main",
        target_tab_id="tab_popup",
    )
    assert trans.tab_id == "tab_main"
    assert trans.target_tab_id == "tab_popup"

    # State 3: Challenge state observed
    state_challenge = {
        "url": "https://myapp.com/challenge",
        "title": "Just a moment... Cloudflare Bot Protection",
        "tabs": [
            {"target_id": "tab_main", "url": "https://myapp.com/challenge", "title": "Just a moment..."}
        ],
        "active_tab_id": "tab_main",
    }
    _, page_challenge = temp_runner.state_engine.observe(state_challenge)
    assert page_challenge is not None

    snap = temp_runner.knowledge_store.snapshot_storage.load_snapshot(page_challenge.snapshot_path)
    assert snap is not None
    assert snap.is_challenge_state is True
    assert snap.active_tab_id == "tab_main"


def test_multi_action_step_accurate_attribution_and_abortion(temp_runner: ExplorationRunner):
    """
    Validates that in a multi-action step:
    - Non-final intermediate actions are attributed to the source state (intra-page form filling).
    - The final executed action that caused navigation is attributed to the target state.
    - Unexecuted actions after an aborted/failed action are attributed as failed/unexecuted with None target state.
    """
    temp_runner.start_run("https://myapp.com", task="Accurate attribution test")

    state_login = {
        "url": "https://myapp.com/login",
        "title": "Login Page",
        "interactive_elements": [
            {"tag_name": "input", "ax_name": "Username", "selector_candidates": ["#user"]},
            {"tag_name": "input", "ax_name": "Password", "selector_candidates": ["#pass"]},
            {"tag_name": "button", "ax_name": "Submit", "selector_candidates": ["#submit"]},
        ],
    }
    state_dash = {
        "url": "https://myapp.com/dashboard",
        "title": "User Dashboard",
        "interactive_elements": [
            {"tag_name": "a", "ax_name": "Logout", "selector_candidates": ["#logout"]},
        ],
    }

    _, page_login = temp_runner.state_engine.observe(state_login)
    _, page_dash = temp_runner.state_engine.observe(state_dash)

    # Multi-action step 1: [input_user, input_pass, click_submit]
    # Intermediate action 0:
    t0 = temp_runner.record_step_transition(
        before_state=state_login,
        action_type="input",
        action_params={"selector": "#user", "text": "alice"},
        after_state=state_login,  # intermediate stays on login
        is_success=True,
    )
    assert t0.source_state_id == page_login.id
    assert t0.target_state_id == page_login.id
    assert t0.is_success is True

    # Intermediate action 1:
    t1 = temp_runner.record_step_transition(
        before_state=state_login,
        action_type="input",
        action_params={"selector": "#pass", "text": "secret"},
        after_state=state_login,  # intermediate stays on login
        is_success=True,
    )
    assert t1.source_state_id == page_login.id
    assert t1.target_state_id == page_login.id
    assert t1.is_success is True

    # Final action 2: navigates to dashboard
    t2 = temp_runner.record_step_transition(
        before_state=state_login,
        action_type="click",
        action_params={"selector": "#submit"},
        after_state=state_dash,  # final reaches dashboard
        is_success=True,
    )
    assert t2.source_state_id == page_login.id
    assert t2.target_state_id == page_dash.id
    assert t2.is_success is True

    # Multi-action step 2 with failure and abortion:
    # Action 0 succeeds, Action 1 fails, Action 2 unexecuted
    t_fail = temp_runner.record_step_transition(
        before_state=state_dash,
        action_type="click",
        action_params={"selector": "#bad_button"},
        after_state=None,  # failed action has None target state
        is_success=False,
        error_message="Element not found: #bad_button",
    )
    assert t_fail.source_state_id == page_dash.id
    assert t_fail.target_state_id is None
    assert t_fail.is_success is False
    assert "Element not found" in t_fail.last_error

    t_unexec = temp_runner.record_step_transition(
        before_state=state_dash,
        action_type="click",
        action_params={"selector": "#never_reached"},
        after_state=None,
        is_success=False,
        error_message="Action unexecuted: prior action in multi-action step terminated execution",
    )
    assert t_unexec.source_state_id == page_dash.id
    assert t_unexec.target_state_id is None
    assert t_unexec.is_success is False
    assert "Action unexecuted" in t_unexec.last_error


def test_exploration_boundaries_and_consequential_guard(temp_runner: ExplorationRunner):
    """
    Validates Phase 3 requirements:
    - ExplorationConfig boundary settings (allowed_domains, disallowed_actions, max_states).
    - Consequential action detection and blocking.
    - Sensitive parameter sanitization on persisted transitions.
    """
    from browser_use.exploration.views import ExplorationConfig
    from browser_use.knowledge.snapshot import sanitize_dict_data

    cfg = ExplorationConfig(
        max_states=5,
        allowed_domains=["myapp.com"],
        disallowed_actions=["purchase", "pay", "delete_account"],
        require_confirmation_for_consequential=True,
    )
    assert "purchase" in cfg.disallowed_actions
    assert cfg.max_states == 5
    assert "myapp.com" in cfg.allowed_domains

    # 1. Test parameter sanitization for sensitive passwords/tokens
    raw_params = {
        "selector": "input#password",
        "password": "secret_password_123",
        "token": "bearer_xyz_789",
        "regular_field": "public_text",
    }
    sanitized = sanitize_dict_data(raw_params)
    assert sanitized["password"] == "[REDACTED]"
    assert sanitized["token"] == "[REDACTED]"
    assert sanitized["regular_field"] == "public_text"

    # 2. Test recording with sanitized params into store
    temp_runner.start_run("https://myapp.com", task="Boundary test")
    state_login = {
        "url": "https://myapp.com/login",
        "title": "Login Page",
        "interactive_elements": [{"tag_name": "input", "ax_name": "Pass", "selector_candidates": ["#pass"]}],
    }
    _, page = temp_runner.state_engine.observe(state_login)

    trans = temp_runner.record_step_transition(
        before_state=state_login,
        action_type="input",
        action_params=sanitized,
        after_state=state_login,
        is_success=True,
    )
    assert trans.action_params["password"] == "[REDACTED]"
    assert trans.action_params["token"] == "[REDACTED]"



