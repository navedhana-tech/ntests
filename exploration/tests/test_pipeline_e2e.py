"""
End-to-end check of what exploration actually stores: a real browser explores the local
test site with no LLM, then the stored data goes through the downstream agents and compiler.
Unit tests cannot catch these failures because they arise between the components.
"""

from __future__ import annotations

import asyncio
import http.server
import json
import sqlite3
import threading
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from browser_use.agents.automation.agent import AutomationTestDevelopmentAgent
from browser_use.browser import BrowserProfile, BrowserSession
from browser_use.browser.events import NavigateToUrlEvent
from browser_use.exploration import ExplorationConfig, PersistentExplorationAgent
from browser_use.exploration.live_page import ERROR_CAPTURE_SCRIPT, LivePageLocators, collect_page_evidence
from browser_use.exploration.planner import ExplorationPlanner
from browser_use.exploration.precommit import PreCommitNavigationEnforcer
from browser_use.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate, SafetyDecisionStatus
from browser_use.exploration.tests.benchmark_site import BenchmarkSite
from browser_use.exploration.tests.test_server import WorkflowTestServer
from browser_use.exploration.validator import OutcomeValidator
from browser_use.exploration.views import (
    ActionAttempt,
    CandidateAction,
    ExplorationDecision,
    SiteProfile,
    ValidationOutcome,
)
from browser_use.knowledge import WebsiteKnowledgeStore


class NoLLM:
    """Fast mode must not need a model; any fallback call fails the step loudly."""
    model = 'none'
    provider = 'none'
    name = 'none'
    model_name = 'none'

    async def ainvoke(self, *args, **kwargs):
        raise RuntimeError('LLM must not be called in fast mode')


@pytest.mark.asyncio
async def test_exploration_stores_data_downstream_agents_can_use(tmp_path):
    server = WorkflowTestServer(host='127.0.0.1', port=0)
    server.start()
    url = server.get_url('/')
    storage = str(tmp_path / 'knowledge')
    session = BrowserSession(browser_profile=BrowserProfile(headless=True, user_data_dir=tmp_path / 'profile'))
    store = WebsiteKnowledgeStore(storage_dir=storage, enable_vector=False)
    agent = PersistentExplorationAgent(
        task=f'Go to {url} and explore',
        llm=NoLLM(),
        browser_session=session,
        knowledge_store=store,
        config=ExplorationConfig(
            max_steps=14,
            max_states=30,
            storage_dir=storage,
            enable_vector_retrieval=False,
            enable_vector=False,
            fast_mode=True,
            exploration_mode='fast',
            authorized_hostnames=['127.0.0.1'],
        ),
        enable_replay=False,
        agent_kwargs={'use_judge': False, 'skip_verification': True},
    )
    try:
        await agent.run(max_steps=14)
    finally:
        await session.kill()
        server.stop()

    conn = sqlite3.connect(f'{storage}/knowledge.db')
    conn.row_factory = sqlite3.Row
    steps = conn.execute(
        """
        SELECT v.source_state_id, v.target_state_id, t.action_type, t.action_params_json,
               t.target_element_id, t.preconditions_json
        FROM validation_attempts v JOIN action_transitions t ON t.id = v.transition_id
        ORDER BY v.tested_at;
        """
    ).fetchall()
    assert len(steps) >= 5, 'exploration recorded too few actions to judge'

    # Each action starts on the page the previous one ended on
    wrong_page = [
        (a['action_type'], b['action_type'])
        for a, b in zip(steps, steps[1:])
        if a['target_state_id'] and a['target_state_id'] != b['source_state_id']
    ]
    assert not wrong_page, f'actions attributed to the wrong page: {wrong_page}'

    # Only page actions are transitions
    assert not {s['action_type'] for s in steps} & {'done', 'write_file', 'read_file', 'extract'}

    # Actions on an element are linked to it, and the element belongs to the source page
    element_steps = [s for s in steps if s['action_type'] in ('click', 'input')]
    assert element_steps
    for s in element_steps:
        assert s['target_element_id'], f"unlinked {s['action_type']}: {s['action_params_json']}"
        assert s['target_element_id'].startswith(s['source_state_id'])

    # The same control on a page is bounded, even when each click looks like a new state
    routes = dict(conn.execute('SELECT id, url_route FROM page_states;').fetchall())
    clicks = Counter(
        (routes[s['source_state_id']], s['preconditions_json'].split('"element_fingerprint": ')[1].split(',')[0])
        for s in element_steps
    )
    assert max(clicks.values()) <= 2, f'same control acted on repeatedly: {clicks.most_common(1)}'

    # Locators were checked against the live page, and a screenshot exists for each visited site state
    validated = conn.execute("SELECT COUNT(*) FROM locator_candidates WHERE validation_status = 'validated';").fetchone()[0]
    assert validated > 0
    assert list(Path(storage, 'snapshots').rglob('*.png'))

    # Stored locators are backed by what the page really has
    for row in conn.execute("SELECT value, observation_id FROM locator_candidates WHERE value LIKE '%aria-label=%';"):
        attrs = conn.execute('SELECT attributes_json FROM elements WHERE id = ?;', (row['observation_id'],)).fetchone()
        assert attrs and 'aria-label' in attrs['attributes_json'], f"fabricated locator: {row['value']}"

    # The pipeline produces live test code from a fresh run
    website_id = agent.runner._current_website.id
    test_agent = AutomationTestDevelopmentAgent(store=store, website_id=website_id)
    result = test_agent.compile_test_specification(test_agent.generate_test_specification())
    assert result.compiled_steps_count >= 1, [d.message for d in result.diagnostics][:5]
    assert 'getBy' in result.source_code or '.locator(' in result.source_code, 'no element step compiled'


@pytest.mark.asyncio
async def test_redirect_to_unauthorized_host_is_stopped_on_the_wire(tmp_path):
    outside_hits = []

    class Outside(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            outside_hits.append(self.path)
            self.send_response(200)
            self.end_headers()

    outside = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Outside)
    outside_url = f'http://localhost:{outside.server_address[1]}/secret'

    class Inside(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(302)
            self.send_header('Location', outside_url)
            self.end_headers()

    inside = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Inside)
    for server in (outside, inside):
        threading.Thread(target=server.serve_forever, daemon=True).start()

    session = BrowserSession(browser_profile=BrowserProfile(headless=True, user_data_dir=tmp_path / 'profile'))
    await session.start()
    try:
        gate = ExplorationSafetyGate(policy=DomainPolicyConfig(authorized_hostnames=['127.0.0.1']))
        enforcer = PreCommitNavigationEnforcer(browser_session=session, safety_gate=gate)
        await enforcer.attach()
        assert enforcer._interception_enabled

        event = session.event_bus.dispatch(NavigateToUrlEvent(url=f'http://127.0.0.1:{inside.server_address[1]}/go'))
        await event
        await event.event_result(raise_if_any=False, raise_if_none=False)
        await asyncio.sleep(0.5)
        assert outside_hits == []
    finally:
        await session.kill()
        outside.shutdown()
        inside.shutdown()


@pytest.mark.asyncio
async def test_navigation_does_not_wait_out_the_readiness_timeout(tmp_path):
    # The delay depended on a startup race, so one browser session proves little
    site = BenchmarkSite()
    url = site.start()
    try:
        for attempt in range(4):
            session = BrowserSession(browser_profile=BrowserProfile(headless=True, user_data_dir=tmp_path / str(attempt)))
            await session.start()
            try:
                started = time.perf_counter()
                event = session.event_bus.dispatch(NavigateToUrlEvent(url=url))
                await event
                await event.event_result(raise_if_any=True, raise_if_none=False)
                assert time.perf_counter() - started < 2
            finally:
                await session.kill()
    finally:
        site.stop()


@pytest.mark.asyncio
async def test_live_page_evidence_and_locator_matching(tmp_path):
    server = WorkflowTestServer(host='127.0.0.1', port=0)
    server.start()
    session = BrowserSession(browser_profile=BrowserProfile(headless=True, user_data_dir=tmp_path / 'profile'))
    await session.start()
    try:
        await session._cdp_add_init_script(ERROR_CAPTURE_SCRIPT)
        event = session.event_bus.dispatch(NavigateToUrlEvent(url=server.get_url('/form')))
        await event
        page = await session.get_current_page()
        await page.evaluate("() => { console.error('boom'); return 1; }")
        await page.evaluate("() => { fetch('/definitely-missing'); return 1; }")
        await asyncio.sleep(1)

        evidence = await collect_page_evidence(page)
        assert evidence['forms'] and evidence['forms'][0]['fields']
        assert not any('value' in field for form in evidence['forms'] for field in form['fields'])
        assert any('boom' in e for e in evidence['errors'])
        assert any('HTTP 404' in e and 'definitely-missing' in e for e in evidence['errors'])

        state = await session.get_browser_state_summary(include_screenshot=False)
        selector_map = state.dom_state.selector_map
        live = LivePageLocators(page, server.get_url('/form'), selector_map)
        assert await live.locator('form').count() >= 1
        assert await live.get_by_role('button').count() >= 1
        assert await live.get_by_role('button', name='no-such-control').count() == 0
        button = next(n for n in selector_map.values() if n.tag_name == 'button')
        assert await live.locator(f'xpath={button.xpath}').count() == 1
        info = await live.locator('form').first.evaluate('(el) => ({ tag_name: el.tagName.toLowerCase() })')
        assert info['tag_name'] == 'form'
    finally:
        await session.kill()
        server.stop()


def test_site_profile_supplies_values_and_passwords_are_never_guessed(tmp_path, monkeypatch):
    store = WebsiteKnowledgeStore(storage_dir=str(tmp_path), enable_vector=False)
    password = {'id': 'elem_1', 'index': 1, 'tag_name': 'input', 'attributes': {'type': 'password', 'name': 'password'}, 'is_interactive': True}

    assert ExplorationPlanner(knowledge_store=store).extract_candidates('S', [password]) == []

    monkeypatch.setenv('SITE_PASSWORD', 'from-env')
    profile = SiteProfile(credentials={'password': 'SITE_PASSWORD'}, field_values={'city': 'Pune'})
    planner = ExplorationPlanner(knowledge_store=store, config=ExplorationConfig(site_profile=profile))
    city = {'id': 'elem_2', 'index': 2, 'tag_name': 'input', 'attributes': {'name': 'city'}, 'is_interactive': True}
    values = [c.action_params['text'] for c in planner.extract_candidates('S', [password, city])]
    assert values == ['from-env', 'Pune']


def test_profile_allowances_never_apply_in_production(tmp_path):
    checkout = {'tag_name': 'button', 'role': 'button', 'ax_name': 'Checkout', 'text_content': 'Checkout'}
    allowed = lambda env: PersistentExplorationAgent(  # noqa: E731
        task='explore',
        knowledge_store=WebsiteKnowledgeStore(storage_dir=str(tmp_path), enable_vector=False),
        config=ExplorationConfig(environment=env, site_profile=SiteProfile(allowed_action_patterns=['checkout'])),
    ).safety_gate.evaluate_action('click', {'index': 1}, checkout).decision
    assert allowed('test') == SafetyDecisionStatus.ALLOWED
    assert allowed('production') == SafetyDecisionStatus.BLOCKED


@pytest.mark.asyncio
async def test_planner_returns_by_url_gives_up_and_samples_templates(tmp_path):
    store = WebsiteKnowledgeStore(storage_dir=str(tmp_path), enable_vector=False)
    gate = ExplorationSafetyGate(policy=DomainPolicyConfig(authorized_hostnames=['shop.com']))
    planner = ExplorationPlanner(knowledge_store=store, safety_gate=gate)
    button = {'id': 'elem_1', 'index': 1, 'tag_name': 'button', 'role': 'button', 'ax_name': 'Open', 'attributes': {}, 'is_interactive': True}

    planner.state_urls['A'] = 'https://shop.com/a'
    planner.queue.set_state('A')
    planner.queue.enqueue(planner.extract_candidates('A', [button]))
    planner.queue.set_state('B')
    planner.url_frontier = ['https://shop.com/new']

    decisions = [await planner.select_candidate([]) for _ in range(3)]
    assert [d.action_params.get('url') for d in decisions[:2]] == ['https://shop.com/a', 'https://shop.com/new']
    assert decisions[2].should_stop

    links = {i: SimpleNamespace(tag_name='a', attributes={'href': f'/product/{i}'}) for i in range(10)}
    links[20] = SimpleNamespace(tag_name='a', attributes={'href': 'https://evil-shop.com/x'})
    links[21] = SimpleNamespace(tag_name='a', attributes={'href': '/delete-account'})
    links[22] = SimpleNamespace(tag_name='a', attributes={'href': '/somewhere', 'aria-label': 'Buy now'})
    links[23] = SimpleNamespace(tag_name='a', attributes={'href': '/logout'})
    state = SimpleNamespace(url='https://shop.com/', dom_state=SimpleNamespace(selector_map=links))
    planner._discover_frontier_urls(state, SimpleNamespace(url_full='https://shop.com/'))
    assert len(planner.url_frontier) == 3
    assert not any(bad in u for u in planner.url_frontier for bad in ('evil', 'delete', 'somewhere', 'logout'))

    # A relative link gets judged against the page it is on
    link = {'id': 'elem_9', 'index': 9, 'tag_name': 'a', 'ax_name': 'Product', 'attributes': {'href': '/product/9'}, 'is_interactive': True}
    planner.state_urls['C'] = 'https://shop.com/'
    candidate = planner.extract_candidates('C', [link])[0]
    planner.score_candidate(candidate, [])
    assert candidate.status == 'pending'


@pytest.mark.asyncio
async def test_llm_is_consulted_only_when_the_budget_is_short(tmp_path):
    class CountingLLM:
        calls = 0

        async def ainvoke(self, *args, **kwargs):
            CountingLLM.calls += 1
            raise RuntimeError('fall back to the deterministic choice')

    llm = CountingLLM()
    store = WebsiteKnowledgeStore(storage_dir=str(tmp_path), enable_vector=False)
    elements = [
        {'id': f'elem_{i}', 'index': i, 'tag_name': 'button', 'role': 'button', 'ax_name': f'Option {i}', 'attributes': {}, 'is_interactive': True}
        for i in range(4)
    ]

    async def choose(max_steps: int) -> None:
        planner = ExplorationPlanner(knowledge_store=store, llm=llm, config=ExplorationConfig(max_steps=max_steps))
        candidates = planner.score_candidates('S', planner.extract_candidates('S', elements))
        planner.queue.enqueue(candidates)
        await planner.select_candidate(planner.queue.get_pending_candidates('S'), current_url='https://shop.com/')

    await choose(max_steps=30)
    assert CountingLLM.calls == 0
    await choose(max_steps=2)
    assert CountingLLM.calls == 1

    # One nav link repeated across page states is one step of work
    planner = ExplorationPlanner(knowledge_store=store)
    link = {'id': 'elem_1', 'index': 1, 'tag_name': 'a', 'ax_name': 'Cart', 'attributes': {'href': '/cart'}, 'is_interactive': True}
    for state in ('A', 'B', 'C'):
        planner.state_urls[state] = f'https://shop.com/{state}'
        planner.queue.enqueue(planner.extract_candidates(state, [link], source_canonical_id=state))
    assert planner._distinct_work_waiting() == 1


@pytest.mark.asyncio
async def test_llm_answer_is_reused_for_the_same_choices(tmp_path):
    class Answering:
        calls = 0
        answer = ''

        async def ainvoke(self, *args, **kwargs):
            Answering.calls += 1
            return SimpleNamespace(completion=json.dumps({'selected_candidate_id': Answering.answer}))

    planner = ExplorationPlanner(
        knowledge_store=WebsiteKnowledgeStore(storage_dir=str(tmp_path), enable_vector=False), llm=Answering()
    )
    elements = [
        {'id': f'elem_{i}', 'index': i, 'tag_name': 'button', 'role': 'button', 'ax_name': f'Option {i}', 'attributes': {}, 'is_interactive': True}
        for i in range(3)
    ]
    first = planner.extract_candidates('S1', elements)
    Answering.answer = first[1].candidate_id
    url = 'https://shop.com/page'
    assert (await planner.select_with_llm(first, url, 'T')).candidate_id == first[1].candidate_id

    # A re-render gives new ids and indexes for the same controls, and costs no second call
    rerendered = planner.extract_candidates('S2', [{**e, 'index': e['index'] + 50} for e in elements])
    chosen = await planner.select_with_llm(rerendered, url, 'T')
    assert Answering.calls == 1
    assert chosen.element_fingerprint == first[1].element_fingerprint
    assert chosen.source_state_id == 'S2'

    # Different choices do need asking
    Answering.answer = first[0].candidate_id
    await planner.select_with_llm(first[:2], url, 'T')
    assert Answering.calls == 2


def test_locators_never_validate_inside_iframes():
    frame = SimpleNamespace(tag_name='iframe', parent_node=None)
    def node(parent):
        return SimpleNamespace(
            tag_name='button', parent_node=parent, attributes={}, xpath='html/body/button',
            ax_node=SimpleNamespace(role='button', name='Save'),
        )
    live = LivePageLocators(None, 'https://shop.com/', {1: node(None), 2: node(frame)})
    assert len(live.get_by_role('button', name='Save')._nodes) == 1


def test_native_dropdown_chooses_an_unselected_option(tmp_path):
    planner = ExplorationPlanner(knowledge_store=WebsiteKnowledgeStore(storage_dir=str(tmp_path), enable_vector=False))
    select = {
        'id': 'elem_1', 'index': 1, 'tag_name': 'select', 'role': 'combobox', 'ax_name': 'Theme', 'attributes': {}, 'is_interactive': True,
        'options': [{'text': 'Light', 'selected': True}, {'text': 'Dark', 'selected': False}],
    }
    candidate = planner.extract_candidates('S', [select])[0]
    assert candidate.action_type == 'select_dropdown'
    assert candidate.action_params == {'text': 'Dark', 'index': 1}


def test_detected_next_page_control_is_prioritised(tmp_path):
    planner = ExplorationPlanner(knowledge_store=WebsiteKnowledgeStore(storage_dir=str(tmp_path), enable_vector=False))
    base = {'tag_name': 'button', 'role': 'button', 'attributes': {}, 'is_interactive': True}
    plain = planner.extract_candidates('S', [{**base, 'id': 'elem_1', 'index': 1, 'ax_name': 'More'}])[0]
    following = planner.extract_candidates('S', [{**base, 'id': 'elem_2', 'index': 2, 'ax_name': 'Go', 'is_next_page': True}])[0]
    assert planner.score_candidate(following, []) > planner.score_candidate(plain, [])


@pytest.mark.asyncio
async def test_alert_on_load_is_dismissed_once_without_stalling(tmp_path):
    site = BenchmarkSite()
    url = site.start()
    session = BrowserSession(browser_profile=BrowserProfile(headless=True, user_data_dir=tmp_path / 'profile'))
    await session.start()
    try:
        started = time.perf_counter()
        event = session.event_bus.dispatch(NavigateToUrlEvent(url=f'{url}broken'))
        await event
        state = await session.get_browser_state_summary(include_screenshot=False)
        assert time.perf_counter() - started < 1.5
        assert state.closed_popup_messages == ['[alert] status-alert']
        assert state.dom_state.selector_map
    finally:
        await session.kill()
        site.stop()


@pytest.mark.asyncio
async def test_saved_session_keeps_a_login_between_browser_runs(tmp_path):
    site = BenchmarkSite()
    url = site.start()
    state_file = tmp_path / 'state.json'
    first = BrowserSession(browser_profile=BrowserProfile(headless=True, user_data_dir=tmp_path / 'a'))
    await first.start()
    try:
        event = first.event_bus.dispatch(NavigateToUrlEvent(url=url))
        await event
        page = await first.get_current_page()
        await page.evaluate("() => { document.cookie = 'bench_login=1; path=/'; return 1; }")
        await first.export_storage_state(state_file)
    finally:
        await first.kill()

    second = BrowserSession(browser_profile=BrowserProfile(headless=True, user_data_dir=tmp_path / 'b', storage_state=state_file))
    await second.start()
    try:
        event = second.event_bus.dispatch(NavigateToUrlEvent(url=f'{url}account'))
        await event
        await event.event_result(raise_if_any=True, raise_if_none=False)
        assert (await second.get_current_page_url()).endswith('/account')
    finally:
        await second.kill()
        site.stop()


@pytest.mark.asyncio
async def test_finished_tab_opened_by_a_link_is_closed(tmp_path):
    planner = ExplorationPlanner(knowledge_store=WebsiteKnowledgeStore(storage_dir=str(tmp_path), enable_vector=False))
    tabs = [SimpleNamespace(url='https://shop.com/', target_id='AAAA1111'), SimpleNamespace(url='https://shop.com/gallery', target_id='BBBB2222')]
    state = SimpleNamespace(url='https://shop.com/gallery', tabs=tabs, dom_state=SimpleNamespace(selector_map={}))
    decision = await planner.plan_step(SimpleNamespace(id='S', url_full=state.url, title='', canonical_id='C', structural_hash='C'), state)
    assert (decision.action_type, decision.action_params) == ('close', {'tab_id': '2222'})


def test_download_wait_defaults_to_upstream_value_and_exploration_shortens_it():
    assert BrowserProfile().wait_for_download_start == 0.5
    assert ExplorationConfig().download_start_wait < 0.5


def test_expected_effects_are_specific(tmp_path):
    planner = ExplorationPlanner(knowledge_store=WebsiteKnowledgeStore(storage_dir=str(tmp_path), enable_vector=False))
    effect = lambda **elem: planner._predict_effect(  # noqa: E731
        CandidateAction(source_state_id='S', target_metadata=elem), 'https://shop.com/a'
    )
    assert effect(tag_name='a', attributes={'href': '/Cart'}) == 'Navigation to https://shop.com/Cart'
    assert effect(tag_name='a', attributes={'href': '#top'}) is None
    assert effect(tag_name='button', attributes={'aria-haspopup': 'dialog'}) == 'Dialog opens'
    assert effect(tag_name='button', attributes={'aria-haspopup': 'true'}) == 'Menu expands'
    assert effect(tag_name='button', attributes={}) is None
    assert effect(tag_name='button', attributes={'aria-haspopup': 'true', 'aria-expanded': 'true'}) is None


def test_closing_a_menu_is_not_judged_as_failing_to_expand():
    button = SimpleNamespace(
        tag_name='button', attributes={'aria-haspopup': 'true', 'aria-expanded': 'true'},
        ax_node=SimpleNamespace(role='button', name='Account Menu'),
    )
    state = lambda nodes: SimpleNamespace(  # noqa: E731
        url='https://shop.com/', title='Shop', dom_state=SimpleNamespace(selector_map=nodes)
    )
    attempt = ActionAttempt(run_id='r', source_state_id='S', action_type='click', action_params={'index': 1}, executed=True)
    result = OutcomeValidator().validate_action(attempt, state({1: button}), state({1: button}))
    assert result.outcome != ValidationOutcome.OUTCOME_CONTRADICTED


def test_llm_chosen_actions_get_their_own_expectation(tmp_path):
    agent = PersistentExplorationAgent(
        task='explore',
        knowledge_store=WebsiteKnowledgeStore(storage_dir=str(tmp_path), enable_vector=False),
        config=ExplorationConfig(),
    )
    link = {'tag_name': 'a', 'attributes': {'href': '/cart'}}

    # Pure LLM mode has no planner decision
    assert agent._plan_and_expectation('click', 7, link, 'https://shop.com/') == (None, 'Navigation to https://shop.com/cart')

    # An LLM fallback must not inherit the expectation of the action the planner had picked
    other = CandidateAction(source_state_id='S', target_element_index=3)
    agent._current_decision = ExplorationDecision(
        source_state_id='S', action_type='click', candidate=other, rationale='r', expected_observable_effect='Dialog opens',
    )
    assert agent._plan_and_expectation('click', 7, link, 'https://shop.com/') == (None, 'Navigation to https://shop.com/cart')

    # The planned action keeps it
    assert agent._plan_and_expectation('click', 3, {}, 'https://shop.com/') == (agent._current_decision, 'Dialog opens')


def _planner_with_candidates(tmp_path, elements):
    from browser_use.exploration.planner import ExplorationPlanner
    from browser_use.exploration.views import CandidateAction
    from browser_use.knowledge import WebsiteKnowledgeStore

    store = WebsiteKnowledgeStore(storage_dir=str(tmp_path), enable_vector=False)
    site = store.get_or_create_website('http://x.test', environment='test')
    state = store.record_page_state(site.id, 'http://x.test/', 't', [])
    planner = ExplorationPlanner(knowledge_store=store)
    planner.state_urls[state.id] = 'http://x.test/'
    candidates = [
        CandidateAction(action_type='click', source_state_id=state.id, label=name, element_fingerprint=name or str(i), target_element_index=i,
                        target_metadata={'tag_name': tag, 'role': role, 'ax_name': name, 'attributes': attrs})
        for i, (tag, role, name, attrs) in enumerate(elements)
    ]
    planner.score_candidates(state.id, candidates)
    return planner, candidates


def test_decorative_elements_and_wrappers_wait_behind_real_controls(tmp_path):
    planner, candidates = _planner_with_candidates(tmp_path, [
        ('svg', None, '', {}), ('span', 'image', 'Logo', {}), ('h4', 'heading', 'BUILD', {}), ('li', 'menuitem', 'Home', {}),
        ('a', 'link', 'Home', {'href': '/home'}), ('div', 'button', 'Open', {}), ('div', None, 'Handler', {'onclick': 'x()'}),
        ('input', None, 'Attachment', {'type': 'file'}),
    ])
    deferred = {c.target_metadata['tag_name'] + ':' + (c.label or '') for c in planner.deferred_noise.values()}
    assert deferred == {'span:Logo', 'h4:BUILD', 'li:Home'}
    held_back = {c.target_metadata['tag_name'] + ':' + (c.label or '') for c in candidates if c.priority_score < 0}
    assert {'svg:', 'input:Attachment'} <= held_back


def test_deferred_elements_get_a_turn_once_real_work_is_done(tmp_path):
    import asyncio

    planner, candidates = _planner_with_candidates(tmp_path, [('span', None, 'Maybe', {}), ('input', None, 'File', {'type': 'file'})])
    decision = asyncio.run(planner.select_candidate(candidates, 'http://x.test/', 't'))
    assert decision.candidate is not None and decision.candidate.label == 'Maybe'


def test_new_kinds_of_page_come_before_optional_controls_and_after_required_fields(tmp_path):
    planner, candidates = _planner_with_candidates(tmp_path, [
        ('label', 'checkbox', 'Filter', {}), ('a', 'link', 'Hammer', {'href': '/product/01M697KKYW9C8HY4GAQA0HDN73'}),
        ('button', 'button', 'Sort', {'type': 'button'}),
    ])
    required = candidates[0].model_copy(update={'action_type': 'input', 'label': 'Name', 'target_metadata': {'tag_name': 'input', 'attributes': {'required': ''}}})
    order = sorted([*candidates, required], key=planner._work_order)
    assert [c.label for c in order[:2]] == ['Name', 'Hammer']
    planner.visited_urls.add(planner._normalize_url('http://x.test/product/01M697KKZ061BD6KAAJP823WT6'))
    assert not planner._opens_new_page_type(candidates[1]), 'one product page is enough to know that kind of page'


def test_blocked_and_nameless_elements_never_get_a_late_turn(tmp_path):
    import asyncio

    # A nameless icon or container can sit on a delete link, and a blocked label stays blocked
    planner, candidates = _planner_with_candidates(tmp_path, [
        ('svg', None, '', {}), ('div', None, '', {}), ('span', None, 'Delete account', {}), ('span', None, 'Buy now', {}),
    ])
    assert not planner.deferred_noise
    decision = asyncio.run(planner.select_candidate(candidates, 'http://x.test/', 't'))
    assert decision.candidate is None and decision.should_stop


def test_safety_gate_reads_the_destination_when_a_link_has_no_name():
    from browser_use.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate, SafetyDecisionStatus

    gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['x.test']))
    def decide(href, name=''):
        return gate.evaluate_action('click', {}, {'tag_name': 'a', 'ax_name': name, 'attributes': {'href': href}}, 'http://x.test/').decision
    assert decide('/delete-account') != SafetyDecisionStatus.ALLOWED
    assert decide('/delete_account') != SafetyDecisionStatus.ALLOWED
    assert decide('/checkout/pay') != SafetyDecisionStatus.ALLOWED
    assert decide('/about') == SafetyDecisionStatus.ALLOWED
    assert decide('/product/12', 'Hammer') == SafetyDecisionStatus.ALLOWED


def test_optional_controls_are_capped_per_page(tmp_path):
    import asyncio

    elements = [('label', 'checkbox', f'Filter {i}', {}) for i in range(9)] + [('a', 'link', 'Hammer', {'href': '/product/01M697KKYW9C8HY4GAQA0HDN73'})]
    planner, candidates = _planner_with_candidates(tmp_path, elements)
    planner.steps_planned = 0
    first = asyncio.run(planner.select_candidate(candidates, 'http://x.test/', 't'))
    assert first.candidate.label == 'Hammer'
    picked = []
    candidates = [c for c in candidates if c.label != 'Hammer']
    for _ in range(9):
        decision = asyncio.run(planner.select_candidate(candidates, 'http://x.test/', 't'))
        if decision.candidate is None or decision.candidate.label in picked:
            break
        picked.append(decision.candidate.label)
        decision.candidate.status = 'completed'
    assert 5 <= len(picked) <= 6, 'the rest of the 9 filters stay untried'

