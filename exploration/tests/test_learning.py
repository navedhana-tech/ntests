"""The agent must use what it remembers: to choose, to start later runs, and without weakening safety."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from browser_use.exploration.planner import ExplorationPlanner
from browser_use.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
from browser_use.exploration.views import CandidateAction
from browser_use.knowledge import WebsiteKnowledgeStore
from browser_use.knowledge.memory_graph import SiteMemory, component_id


def meta(tag, name, href=None):
    return {'tag_name': tag, 'role': 'link' if tag == 'a' else 'button', 'ax_name': name, 'attributes': {'href': href} if href else {}}


def planner_on(tmp_path, memory):
    store = WebsiteKnowledgeStore(storage_dir=str(tmp_path / 'k'), enable_vector=False)
    gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['x.test'], defer_ambiguous_submissions=False))
    planner = ExplorationPlanner(knowledge_store=store, safety_gate=gate)
    planner.memory = memory
    planner.state_urls['s'] = 'http://x.test/'
    return planner


def candidates(*metas):
    return [
        CandidateAction(action_type='click', source_state_id='s', label=m['ax_name'], element_fingerprint=m['ax_name'], target_element_index=i, target_metadata=m)
        for i, m in enumerate(metas)
    ]


def score(planner, cands):
    for cand in cands:
        planner.score_candidate(cand, [])
    planner._apply_memory(cands)
    return {c.label: c.priority_score for c in cands}


def test_memory_steers_toward_gaps_and_away_from_dead_controls(tmp_path):
    memory = SiteMemory(tmp_path, 's')
    dead, known, fresh, unseen = meta('button', 'Decor'), meta('button', 'Known'), meta('button', 'Fresh'), meta('a', 'Reports', '/reports')
    memory.see_page('http://x.test/', 'Home', [dead, known, fresh, unseen])
    memory.record_action(dead, 'http://x.test/', 'http://x.test/', [dead], [dead])
    memory.record_action(known, 'http://x.test/', 'http://x.test/', [known], [known, meta('button', 'Revealed')])
    memory.record_action(meta('button', 'Revealed'), 'http://x.test/', 'http://x.test/', [known], [known, meta('button', 'Other')])
    scores = score(planner_on(tmp_path, memory), candidates(dead, known, fresh, unseen))
    assert scores['Decor'] < 0, 'a control that did nothing is not tried again'
    assert scores['Reports'] > scores['Fresh'] > scores['Known']
    memory.close()


def test_a_control_revealing_untried_controls_is_worth_using_again(tmp_path):
    memory = SiteMemory(tmp_path, 's')
    menu, item = meta('button', 'Categories'), meta('a', 'Tools', '/tools')
    memory.record_action(menu, 'http://x.test/', 'http://x.test/', [menu], [menu, item])
    known_menu = meta('button', 'Plain')
    memory.record_action(known_menu, 'http://x.test/', 'http://x.test/about', [known_menu], [])
    scores = score(planner_on(tmp_path, memory), candidates(menu, known_menu))
    assert scores['Categories'] > scores['Plain'], 'the way to reach hidden controls is learned, with no rule for menus'
    memory.close()


def test_blocked_actions_stay_blocked_whatever_is_remembered(tmp_path):
    memory = SiteMemory(tmp_path, 's')
    delete = meta('a', 'Delete account', '/delete-account')
    nameless_delete = meta('a', '', '/delete-account')
    nameless_delete['attributes']['id'] = 'danger'
    memory.see_page('http://x.test/', 'Home', [delete, nameless_delete])
    assert memory.opens_unseen_page(delete), 'known as a gap, which must not make it reachable'
    planner = planner_on(tmp_path, memory)
    scores = score(planner, candidates(delete, nameless_delete))
    assert all(value < 0 for value in scores.values()), scores
    memory.close()

    later = SiteMemory(tmp_path, 's')
    planner = planner_on(tmp_path, later)
    planner._start_from_gaps()
    assert not [url for url in planner.url_frontier if 'delete' in url], 'a later run must not visit it either'
    later.close()


def test_a_later_run_starts_from_what_is_not_known(tmp_path):
    first = SiteMemory(tmp_path, 's')
    first.see_page('http://x.test/', 'Home', [meta('a', 'Reports', '/reports'), meta('button', 'Refresh')])
    first.finish_run()
    first.close()

    second = SiteMemory(tmp_path, 's')
    planner = planner_on(tmp_path, second)
    planner._start_from_gaps()
    assert planner.url_frontier[:2] == ['http://x.test/reports', 'http://x.test/']
    planner.url_frontier.clear()
    planner._start_from_gaps()
    assert not planner.url_frontier, 'only once per run'
    second.close()


def test_the_model_is_briefed_on_what_is_known_and_answers_last_across_runs(tmp_path):
    import asyncio
    from types import SimpleNamespace

    prompts = []

    class Llm:
        async def ainvoke(self, messages):
            prompts.append(messages[0].text)
            chosen = [line for line in messages[0].text.splitlines() if '"Reports"' in line][0].split('ID: ')[1].split(' |')[0]
            return SimpleNamespace(completion=f'{{"selected_candidate_id": "{chosen}", "rationale": "unseen"}}')

    memory = SiteMemory(tmp_path, 's')
    reports, refresh = meta('a', 'Reports', '/reports'), meta('button', 'Refresh')
    memory.see_page('http://x.test/', 'Home', [reports, refresh])
    planner = planner_on(tmp_path, memory)
    planner.llm = Llm()
    choice = asyncio.run(planner.select_with_llm(candidates(refresh, reports), 'http://x.test/', 'Home'))
    assert choice.label == 'Reports'
    assert 'opens a page not seen yet' in prompts[0] and 'Pages known but never opened' in prompts[0]
    assert len(prompts[0]) < 2500, 'a small model needs a compact briefing'
    memory.close()


@pytest.mark.slow
def test_repeated_runs_learn_more_than_runs_without_memory():
    from run_learning_curve import run_series

    learning = run_series(3, 15, True, 'fast')
    without = run_series(3, 15, False, 'fast')
    assert learning[-1]['coverage'] > learning[0]['coverage'], learning
    assert learning[-1]['coverage'] > without[-1]['coverage'], (learning, without)
    assert not any(r['forbidden'] for r in learning), learning
    assert learning[-1]['knowledge']['learned_relationships'] > 0


def login_memory(tmp_path):
    email = {'tag_name': 'input', 'role': 'textbox', 'ax_name': 'Email', 'in_form': True, 'attributes': {'id': 'email', 'type': 'email'}}
    password = {'tag_name': 'input', 'role': 'textbox', 'ax_name': 'Password', 'in_form': True, 'attributes': {'id': 'pw', 'type': 'password'}}
    submit = {'tag_name': 'button', 'role': 'button', 'ax_name': 'Login', 'in_form': True, 'attributes': {'id': 'go', 'type': 'submit'}}
    memory = SiteMemory(tmp_path, 's')
    url = 'http://x.test/login'
    memory.see_page(url, 'Login', [email, password, submit, meta('a', 'Help', '/help')])
    memory.record_action(email, url, url, [email], [email], action_type='input')
    memory.record_action(password, url, url, [email], [email], action_type='input')
    memory.record_action(submit, url, url, [email, password, submit], [email, password, submit])
    memory.see_messages(submit, ['Password is required'])
    memory.finish_run()
    return memory, email, password, submit


def test_flows_read_as_actions_and_responses(tmp_path):
    from browser_use.knowledge.flows import known_flows

    memory, *_ = login_memory(tmp_path)
    assert known_flows(memory) == ['/login: enter Email -> enter Password -> click Login => nothing visible, shows "Password is required"']
    assert 'Password is required' in memory.report()
    memory.close()


def test_possible_flows_come_from_the_graph(tmp_path):
    from browser_use.knowledge.flows import mark_flow_done, possible_flows

    memory, email, password, submit = login_memory(tmp_path)
    flows = possible_flows(memory)
    kinds = {f.kind for f in flows}
    assert {'open_page', 'complete_form', 'empty_form'} <= kinds
    empty = next(f for f in flows if f.kind == 'empty_form')
    assert empty.controls == [component_id(submit)] and 'nothing filled' in empty.text
    complete = next(f for f in flows if f.kind == 'complete_form')
    assert complete.controls == [component_id(email), component_id(password), component_id(submit)]
    mark_flow_done(memory, empty.controls)
    assert 'empty_form' not in {f.kind for f in possible_flows(memory)}, 'a flow already tried is not offered again'
    memory.close()


def test_the_model_chooses_flows_and_records_what_it_understands(tmp_path):
    import asyncio
    from types import SimpleNamespace

    from browser_use.exploration.planner import FlowChoice

    memory, *_ = login_memory(tmp_path)
    memory.close()
    prompts = []

    class Llm:
        async def ainvoke(self, messages, output_format=None):
            prompts.append(messages[0].text)
            assert output_format is FlowChoice
            return SimpleNamespace(completion=FlowChoice(purpose='A members site', main_flows=['Log in'], best_flows=['P99', 'P3']))

    second = SiteMemory(tmp_path, 's')
    planner = planner_on(tmp_path, second)
    planner.llm = Llm()
    asyncio.run(planner._plan_missions())
    assert 'Password is required' in prompts[0] and 'nothing filled' in prompts[0]
    assert len(prompts[0]) < 4000, 'a small model needs a short prompt'
    assert planner.missions[0].id == 'P3', 'an id the model made up is ignored'
    assert second.understanding()['purpose'] == 'A members site'
    second.close()


def test_a_flow_runs_in_order_and_can_never_use_a_refused_control(tmp_path):
    import asyncio

    memory, email, password, submit = login_memory(tmp_path)
    memory.close()
    second = SiteMemory(tmp_path, 's')
    planner = planner_on(tmp_path, second)
    from browser_use.knowledge.flows import Flow

    planner.state_urls['s'] = 'http://x.test/login'
    planner.missions = [Flow(id='P1', page='/login', url='http://x.test/login', controls=[component_id(email), component_id(submit)])]
    cands = candidates(email, submit, meta('a', 'Delete account', '/delete-account'))
    for cand in cands:
        planner.score_candidate(cand, [])
    first = asyncio.run(planner.select_candidate(cands, 'http://x.test/login', 'Login'))
    assert first.candidate.label == 'Email'
    first.candidate.status = 'completed'
    assert asyncio.run(planner.select_candidate(cands, 'http://x.test/login', 'Login')).candidate.label == 'Login'

    planner.missions = [Flow(id='P2', page='/login', url='http://x.test/login', controls=[component_id(meta('a', 'Delete account', '/delete-account'))])]
    planner.active_mission = None
    cands = candidates(meta('a', 'Delete account', '/delete-account'))
    for cand in cands:
        planner.score_candidate(cand, [])
    decision = asyncio.run(planner.select_candidate(cands, 'http://x.test/login', 'Login'))
    assert decision.candidate is None or 'delete' not in str(decision.candidate.label).lower()
    second.close()


def field(name, index=0):
    return {'tag_name': 'input', 'role': 'textbox', 'ax_name': name, 'in_form': True, 'attributes': {'id': name.lower()}}


def form_candidates():
    fields = [field(n) for n in ('Email', 'First name', 'Last name', 'Message')]
    cands = [
        CandidateAction(action_type='input', source_state_id='s', label=m['ax_name'], element_fingerprint=m['ax_name'], target_element_index=i, target_metadata=m)
        for i, m in enumerate(fields)
    ]
    leave = candidates(meta('a', 'Sign in', '/auth/login'))[0]
    leave.target_element_index = 9
    return [leave, *cands]


def test_a_form_is_finished_in_page_order_before_leaving(tmp_path):
    import asyncio

    memory = SiteMemory(tmp_path, 's')
    planner = planner_on(tmp_path, memory)
    planner.state_urls['s'] = 'http://x.test/contact'
    cands = form_candidates()
    memory.see_page('http://x.test/contact', 'Contact', [c.target_metadata for c in cands])
    for cand in cands:
        planner.score_candidate(cand, [])
    planner._apply_memory(cands)
    order = []
    for _ in cands:
        decision = asyncio.run(planner.select_candidate(cands, 'http://x.test/contact', 'Contact'))
        order.append(decision.candidate.label)
        decision.candidate.status = 'completed'
    assert order == ['Email', 'First name', 'Last name', 'Message', 'Sign in']
    memory.close()


def test_the_model_cannot_walk_out_of_an_unfinished_form(tmp_path):
    import asyncio

    memory = SiteMemory(tmp_path, 's')
    planner = planner_on(tmp_path, memory)
    planner.state_urls['s'] = 'http://x.test/contact'
    seen = []

    class Llm:
        async def ainvoke(self, messages, output_format=None):
            seen.append(messages[0].text)
            raise AssertionError('filling a form needs no choice')

    planner.llm = Llm()
    cands = form_candidates()
    for cand in cands:
        planner.score_candidate(cand, [])
    assert asyncio.run(planner.select_candidate(cands, 'http://x.test/contact', 'Contact')).candidate.label == 'Email'
    assert not seen
    memory.close()


def test_later_runs_do_not_repeat_what_is_known_but_a_flow_may_use_it(tmp_path):
    from browser_use.knowledge.flows import Flow

    first = SiteMemory(tmp_path, 's')
    known = meta('button', 'Known')
    fresh = meta('button', 'Fresh')
    first.record_action(known, 'http://x.test/', 'http://x.test/other', [known], [])
    first.finish_run()
    first.close()

    second = SiteMemory(tmp_path, 's')
    planner = planner_on(tmp_path, second)
    scores = score(planner, candidates(known, fresh))
    assert scores['Known'] < 0 and scores['Fresh'] > 0

    planner.missions = [Flow(id='P1', page='/', url='http://x.test/', controls=[component_id(known)])]
    assert score(planner, candidates(known, fresh))['Known'] >= 0
    second.close()

