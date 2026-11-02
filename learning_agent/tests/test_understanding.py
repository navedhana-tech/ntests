"""The understanding modules: states and what flows need, rules of fields, accounts, templates, entities and journeys."""

from __future__ import annotations

from types import SimpleNamespace

from browser_use.knowledge.memory_graph import component_id
from browser_use.learning_agent.learning_agent import LearningAgent
from browser_use.learning_agent.learning_memory import LearningMemory
from browser_use.learning_agent.llm_advisor import FollowUpAnswer, MessageTonesAnswer, PageAnswer
from browser_use.learning_agent.next_step_decider import decide_next_step
from browser_use.learning_agent.tests.test_learning_agent import FakeBrowser, FakeLlm, button, run
from browser_use.learning_agent.understanding.site_state import SIGNED_IN, SiteState, accepted_write_facts, facts_from_storage


def stored(**local):
    return {'cookies': [], 'origins': [{'origin': 'http://x', 'localStorage': [{'name': k, 'value': v} for k, v in local.items()], 'sessionStorage': []}]}


# --- states ---------------------------------------------------------------------------------------


def test_facts_are_names_of_what_holds_something():
    state = {**stored(basket='2', cleared='0'), 'cookies': [{'name': 'sid', 'value': 'abc'}, {'name': 'empty', 'value': ''}]}
    assert facts_from_storage(state) == {'cookie:sid', 'local:basket'}


def test_an_accepted_write_is_a_fact_and_a_refused_or_read_one_is_not():
    calls = [{'method': 'POST', 'url': 'http://x/api/users/register', 'status': 201}, {'method': 'POST', 'url': 'http://x/api/login', 'status': 401},
             {'method': 'GET', 'url': 'http://x/api/items', 'status': 200}]
    assert accepted_write_facts(calls) == {'accepted:POST /api/users/register'}


def test_what_a_flow_needs_is_learned_confirmed_and_dropped_by_evidence(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    state = memory.state
    state.learn('review', 'did_not_work', {'cookie:sid'}, {'cookie:sid'})
    state.learn('review', 'worked', {'cookie:sid', 'local:basket'}, {'cookie:sid', 'local:basket'})
    assert state.of('review').requires == ['local:basket'] and not state.of('review').confirmed
    state.learn('review', 'worked', {'local:basket'}, {'local:basket'})
    assert state.of('review').confirmed
    state.learn('review', 'did_not_work', {'local:basket'}, {'local:basket'})
    state.learn('review', 'did_not_work', {'local:basket'}, {'local:basket'})
    state.learn('review', 'did_not_work', {'local:basket'}, {'local:basket'})
    assert state.of('review').requires == [], 'failing with it present again and again drops the guess'
    memory.close()


def test_an_unauthorised_answer_means_the_flow_needs_signing_in(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    memory.state.learn('orders', 'did_not_work', set(), set(), refused_unauthorised=True)
    assert memory.state.of('orders').requires == [SIGNED_IN]
    memory.close()


def test_a_flow_needing_a_missing_state_gets_its_producer_run_first(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    memory.remember_page_meaning('http://x/', 'A shop')
    review, add = button('Review', 'review'), button('Add', 'add', index=2)
    memory.remember_controls_understood([review, add])
    for goal, control, importance in (('Review the basket', review, 5), ('Add an item', add, 3)):
        memory.add_flow('http://x/', goal, importance, [{'component': component_id(control), 'name': goal, 'value': ''}], 'llm')
    flows = {f.goal: f for f in memory.flows()}
    memory.state.learn(flows['Add an item'].id, 'worked', set(), {'local:basket'})
    memory.state.learn(flows['Review the basket'].id, 'did_not_work', set(), set())
    memory.state.learn(flows['Review the basket'].id, 'worked', {'local:basket'}, {'local:basket'})
    assert decide_next_step(memory, 'http://x/', [], set(), set(), facts=set()).flow.goal == 'Add an item'
    assert decide_next_step(memory, 'http://x/', [], set(), set(), facts={'local:basket'}).flow.goal == 'Review the basket'
    memory.close()


class StoringBasketBrowser(FakeBrowser):
    """The basket lives in the browser's storage, as on many sites: Review says empty until Add has stored something."""

    async def read_page(self):
        page = await super().read_page()
        last = self.used[-1] if self.used else ''
        page.text = {'Review': 'Basket ready' if 'Add' in self.used else 'Basket is empty', 'Add': 'Added'}.get(last, '')
        return page

    async def storage_state(self):
        return stored(basket='1') if 'Add' in self.used else stored()


class BasketLlm(FakeLlm):
    async def ainvoke(self, messages, output_format=None):
        self.calls.append(output_format.__name__)
        if output_format is MessageTonesAnswer:
            return SimpleNamespace(completion=MessageTonesAnswer(tones=['error' if 'empty' in messages[0].content else 'success']))
        if output_format is PageAnswer:
            flows = [{'goal': 'Review the basket', 'importance': 5, 'expect': 'shows_message', 'outcome': 'success', 'steps': [{'control': 1}]},
                     {'goal': 'Add an item', 'importance': 4, 'expect': 'shows_message', 'outcome': 'success', 'steps': [{'control': 2}]}]
            return SimpleNamespace(completion=PageAnswer(purpose='Shop', flows=flows, harmful_controls=[]))
        if output_format is FollowUpAnswer:
            return SimpleNamespace(completion=FollowUpAnswer(flows=[]))
        return await super().ainvoke(messages, output_format)


def test_the_agent_learns_a_state_need_from_a_real_run_and_sets_it_up_next_time(tmp_path, monkeypatch):
    monkeypatch.setattr(LearningAgent, 'SETTLE_SECONDS', 0)
    browser = StoringBasketBrowser([button('Review', 'review'), button('Add', 'add', index=2)])
    run(tmp_path, browser, BasketLlm(), actions=8)
    memory = LearningMemory(tmp_path, 'site', read_only=True)
    flows = {f.goal: f for f in memory.flows()}
    assert memory.state.of(flows['Review the basket'].id).requires == ['local:basket']
    assert 'local:basket' in memory.state.of(flows['Add an item'].id).produces
    assert any('Needs state' in line and 'local:basket' in line for line in memory.site_summary())
    memory.close()
    browser.used.clear()
    run(tmp_path, browser, BasketLlm(), actions=4)
    assert browser.used[:2] == ['Add', 'Review'], 'the next visit sets up the basket before reviewing it'
    memory = LearningMemory(tmp_path, 'site', read_only=True)
    assert memory.state.of(next(f.id for f in memory.flows() if f.goal == 'Review the basket')).confirmed
    memory.close()


def test_a_confirmed_state_need_counts_as_a_learned_dependency(tmp_path):
    from browser_use.learning_agent.accuracy_score import score_learning
    from browser_use.learning_agent.tests.sector_sites import AnswerKey
    memory = LearningMemory(tmp_path, 'site')
    for goal, name in (('Review', 'Review basket'), ('Add', 'Add to basket')):
        memory.add_flow('http://x/', goal, 3, [{'component': f'component:button:{name}', 'name': name, 'value': ''}], 'llm')
    flows = {f.goal: f for f in memory.flows()}
    memory.state.learn(flows['Add'].id, 'worked', set(), {'local:basket'})
    memory.state.learn(flows['Review'].id, 'did_not_work', set(), set())
    memory.state.learn(flows['Review'].id, 'worked', {'local:basket'}, {'local:basket'})
    key = AnswerKey([], [], [], {}, {}, dependencies=[('Review basket', 'Add to basket')])
    assert score_learning(memory, key, set())['dependencies'] == 0.0, 'seen once'
    memory.state.learn(flows['Review'].id, 'worked', {'local:basket'}, {'local:basket'})
    assert score_learning(memory, key, set())['dependencies'] == 100.0
    memory.close()


class AddFirstLlm(BasketLlm):
    """Plans adding before reviewing, so on its own the review never fails and its need would never be seen."""

    async def ainvoke(self, messages, output_format=None):
        if output_format is PageAnswer:
            self.calls.append('PageAnswer')
            flows = [{'goal': 'Add an item', 'importance': 5, 'expect': 'shows_message', 'outcome': 'success', 'steps': [{'control': 2}]},
                     {'goal': 'Review the basket', 'importance': 4, 'expect': 'shows_message', 'outcome': 'success', 'steps': [{'control': 1}]}]
            return SimpleNamespace(completion=PageAnswer(purpose='Shop', flows=flows, harmful_controls=[]))
        return await super().ainvoke(messages, output_format)


def test_a_cold_experiment_reveals_a_need_that_luck_would_have_hidden(tmp_path, monkeypatch):
    monkeypatch.setattr(LearningAgent, 'SETTLE_SECONDS', 0)
    browser = StoringBasketBrowser([button('Review', 'review'), button('Add', 'add', index=2)])
    run(tmp_path, browser, AddFirstLlm(), actions=6)
    memory = LearningMemory(tmp_path, 'site', read_only=True)
    review = next(f for f in memory.flows() if f.goal == 'Review the basket')
    assert review.verdict == 'worked' and memory.state.of(review.id).requires == [], 'in the lucky order, nothing to learn from'
    memory.close()
    browser.used.clear()
    run(tmp_path, browser, AddFirstLlm(), actions=8)
    assert browser.used[0] == 'Review', 'tried first in a fresh visit, on purpose'
    memory = LearningMemory(tmp_path, 'site', read_only=True)
    assert memory.state.of(review.id).requires == ['local:basket']
    assert any('Experiment' in line and 'fresh visit' in line and 'did_not_work' in line for line in memory.site_summary())
    memory.close()


def test_each_cold_experiment_runs_once_and_only_a_few_per_visit(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    for n in range(4):
        memory.add_flow('http://x/', f'Flow {n}', 3, [{'component': f'component:button:f{n}', 'name': f'F{n}', 'value': ''}], 'llm')
    for flow in memory.flows():
        memory.finish_flow(flow, 'done', 'ok', verdict='worked')
        memory.state.learn(flow.id, 'worked', {'cookie:sid'}, {'cookie:sid'})
    planned = memory.experiments.plan(set())
    assert len(planned) == 2 and all(kind == 'cold' for kind, _ in planned)
    memory.experiments.record('cold', planned[0][1], 'worked')
    assert planned[0][1].id not in [f.id for _, f in memory.experiments.plan(set())]
    assert memory.experiments.plan({'cookie:sid'}) == [], 'nothing to test when the session already holds it'
    memory.close()
