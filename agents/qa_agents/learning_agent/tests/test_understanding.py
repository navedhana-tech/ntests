"""The understanding modules: states and what flows need, rules of fields, accounts, templates, entities and journeys."""

from __future__ import annotations

import json
from types import SimpleNamespace

from qa_agents.knowledge.memory_graph import component_id
from qa_agents.learning_agent.learning_agent import LearningAgent
from qa_agents.learning_agent.learning_memory import LearningMemory
from qa_agents.learning_agent.llm_advisor import FollowUpAnswer, MessageTonesAnswer, PageAnswer
from qa_agents.learning_agent.next_step_decider import decide_next_step
from qa_agents.learning_agent.tests.test_learning_agent import FakeBrowser, FakeLlm, button, run
from qa_agents.learning_agent.understanding.site_state import SIGNED_IN, SiteState, accepted_write_facts, facts_from_storage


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


def test_a_refused_input_is_not_a_missing_state(tmp_path):
    """Upload refused a file of the wrong type, then took a good one after a sign-in: the sign-in is not what it needed."""
    memory = LearningMemory(tmp_path, 'site')
    upload = button('Upload', 'upload')
    memory.remember_controls_understood([upload])
    memory.add_flow('http://x/upload', 'Upload a photo', 3, [{'component': component_id(upload), 'name': 'Upload', 'value': ''}], 'llm')
    flow = memory.flows()[0]
    memory.state.learn(flow.id, 'did_not_work', set(), set(), refused_input=True)
    memory.state.learn(flow.id, 'worked', {'signed_in', 'cookie:session'}, {'signed_in', 'cookie:session'})
    assert memory.state.of(flow.id).requires == []
    # Refused for want of a session (401 or 403) still is one
    memory.state.learn(flow.id, 'did_not_work', set(), set(), refused_unauthorised=True, refused_input=True)
    assert memory.state.of(flow.id).requires == ['signed_in']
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
    from qa_agents.learning_agent.accuracy_score import score_learning
    from qa_agents.learning_agent.tests.sector_sites import AnswerKey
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


def test_cold_experiments_prefer_flows_the_site_answered_in_place(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    for n, _result in enumerate(['goes to /product/{id}', 'goes to /deals', 'nothing visible: Orders loaded']):
        memory.add_flow('http://x/', f'Flow {n}', 5 - n, [{'component': f'component:button:f{n}', 'name': f'F{n}', 'value': ''}], 'llm')
    for flow in memory.flows():
        result = {'Flow 0': 'goes to /product/{id}', 'Flow 1': 'goes to /deals', 'Flow 2': 'nothing visible: Orders loaded'}[flow.goal]
        memory.finish_flow(flow, 'done', result, verdict='worked')
        memory.state.learn(flow.id, 'worked', {'local:signedIn'}, {'local:signedIn'})
    assert memory.experiments.plan(set())[0][1].goal == 'Flow 2', 'a reply in place first, even when less important'
    memory.close()


# --- field rules and test accounts -----------------------------------------------------------------

from qa_agents.learning_agent.understanding.field_rules import build_value, satisfies  # noqa: E402


def test_values_are_built_to_the_rules_a_site_taught():
    assert build_value('Test', [('format', 'YYYY-MM-DD')]) == '1990-05-15'
    assert build_value('+1 555-0100', [('numeric', '')]) == '15550100'
    assert len(build_value('Hello', [('min_length', '50')])) >= 50
    assert build_value('a@example.com', [('unique', '')], fresh='r2n0c1') == 'a+r2n0c1@example.com'
    assert build_value('a+r1n0c1@example.com', [('unique', '')], fresh='r2n0c1') == 'a+r2n0c1@example.com', 'an old suffix is replaced, not piled up'
    assert build_value('agent' + 'r1n0c1t5', [('unique', '')], fresh='r2n0c1') == 'agentr2n0c1'
    assert satisfies('1990-05-15', [('format', 'YYYY-MM-DD')]) and not satisfies('15/05/1990', [('format', 'YYYY-MM-DD')])
    assert not satisfies('+1555', [('numeric', '')])


def test_rules_belong_to_a_field_in_a_form(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    memory.field_rules.learn('component:input:#phone', 'component:button:register', [('numeric', '')], 'message')
    assert memory.field_rules.of('component:input:#phone', 'component:button:register') == [('numeric', '')]
    assert memory.field_rules.of('component:input:#phone', 'component:button:search') == []
    assert any('Field rule' in line and 'numeric' in line for line in memory.site_summary())
    memory.close()


def test_an_account_making_form_gets_a_fresh_email_and_signing_in_uses_the_account_made(tmp_path):
    from qa_agents.learning_agent.llm_advisor import LlmAdvisor
    from qa_agents.learning_agent.tests.test_learning_agent import field, placed
    memory = LearningMemory(tmp_path, 'site')
    email, secret, register = placed(field('Email', 'email'), 1), placed(field('Password', 'password', index=2), 1), placed(button('Register', 'register', index=3), 1)
    login_email, login_secret, sign_in = placed(field('Email', 'email', index=4), 2), placed(field('Password', 'password', index=5), 2), placed(button('Sign in', 'signin', index=6), 2)
    agent = LearningAgent(FakeBrowser([email, secret, register, login_email, login_secret, sign_in]), memory, LlmAdvisor(None, memory), 'http://x/', test_password='made-up')
    assert '+' in agent._value_for({'name': 'Email', 'value': 'user@example.com'}, email), 'with no account yet, any form gets a fresh email'
    memory.test_data.created('learning.agent+r1n0c1@example.com', component_id(register))
    fresh = agent._value_for({'name': 'Email', 'value': 'user@example.com'}, email)
    assert fresh != 'learning.agent+r1n0c1@example.com' and '+' in fresh, 'a form that makes accounts never reuses an email'
    assert agent._value_for({'name': 'Email', 'value': 'user@example.com'}, login_email) == 'learning.agent+r1n0c1@example.com'
    reset_email = placed(field('Email', 'email', index=7), 3)
    agent.driver.controls.append(reset_email)
    assert agent._account_email('test@example.com', {'type': 'email'}, [], 'component:button:reset', False) == 'learning.agent+r1n0c1@example.com', \
        'a form about an account, like forgot password, uses the account made'
    memory.close()


def test_a_refusal_becomes_a_rule_and_the_next_value_keeps_it(tmp_path, monkeypatch):
    from qa_agents.learning_agent.llm_advisor import FieldRulesAnswer
    from qa_agents.learning_agent.tests.test_learning_agent import RegisterBrowser, StubbornLlm, field, placed

    monkeypatch.setattr(LearningAgent, 'SETTLE_SECONDS', 0)

    class RuleLlm(StubbornLlm):
        async def ainvoke(self, messages, output_format=None):
            if output_format is FieldRulesAnswer:
                self.calls.append('FieldRulesAnswer')
                return SimpleNamespace(completion=FieldRulesAnswer(rules=[{'rule': 'numeric'}]))
            return await super().ainvoke(messages, output_format)

    phone, join = placed(field('Phone'), 1), placed(button('Join', 'join', index=2), 1)
    browser = RegisterBrowser([phone, join])
    browser.around = [(phone, 'Phone\nOnly numbers are allowed')]
    llm = RuleLlm()
    run(tmp_path, browser, llm, actions=6)
    run(tmp_path, browser, llm, actions=6)
    memory = LearningMemory(tmp_path, 'site', read_only=True)
    assert memory.field_rules.of(component_id(phone), component_id(join)) == [('numeric', '')]
    assert llm.calls.count('FieldRulesAnswer') == 1, 'one question per kind of message'
    assert [v for name, v in browser.typed if name == 'Phone'][-1].isdigit()
    memory.close()


# --- data checks ----------------------------------------------------------------------------------

from qa_agents.learning_agent.understanding.data_checks import check_reorder, check_results  # noqa: E402


def test_a_sort_must_leave_the_list_in_order_and_a_filter_is_not_judged():
    before = ['Hammer $12', 'Saw $30', 'Drill $55']
    assert check_reorder(before, ['Drill $55', 'Saw $30', 'Hammer $12'])[0] is True
    assert check_reorder(before, ['Saw $30', 'Drill $55', 'Hammer $12'])[0] is False
    assert check_reorder(before, ['Hammer $12', 'Saw $30']) is None, 'different items: a filter, nothing to judge'
    assert check_reorder(['b', 'c', 'a'], ['a', 'b', 'c'])[0] is True, 'in order of words when there are no numbers'


def test_results_should_mention_the_word_typed():
    assert check_results(['hammer'], [], ['Claw Hammer', 'Saw', 'Drill'])[0] is True
    assert check_results(['hammer'], [], ['Saw', 'Drill', 'Wrench'])[0] is False
    assert check_results(['12345'], [], ['a', 'b', 'c']) is None, 'only words are checked, not numbers or codes'
    assert check_results(['Doe', 'John', 'Main Street'], [], ['Saw', 'Drill', 'Wrench']) is None, 'a form with a name in it is not a search'


def test_an_unclear_sort_is_judged_by_the_order_of_the_list(tmp_path, monkeypatch):
    monkeypatch.setattr(LearningAgent, 'SETTLE_SECONDS', 0)

    class SortBrowser(FakeBrowser):
        async def read_page(self):
            page = await super().read_page()
            page.items = ['Saw $30', 'Drill $55', 'Hammer $12'] if self.used else ['Hammer $12', 'Saw $30', 'Drill $55']
            return page

    sort = {**button('Sort', 'sort'), 'tag_name': 'select', 'role': 'combobox', 'options': [{'text': 'Price'}]}
    browser = SortBrowser([sort])
    browser.use_control = lambda control, value, url: _used(browser, control)
    run(tmp_path, browser, FakeLlm(), actions=3)
    memory = LearningMemory(tmp_path, 'site', read_only=True)
    flow = memory.flows()[0]
    assert flow.verdict == 'did_not_work' and 'in no order' in flow.last_result
    assert memory.data_checks.findings()[0]['kind'] == 'reorder'
    memory.close()


async def _used(browser, control):
    from qa_agents.learning_agent.tests.test_learning_agent import ActionResult

    browser.used.append(control['ax_name'])
    return ActionResult(True)


# --- page templates -------------------------------------------------------------------------------

from qa_agents.learning_agent.understanding.page_templates import fingerprint, same_template  # noqa: E402

PRODUCT = ['body>main', 'body>main>h1', 'body>main>img', 'body>main>p', 'body>main>button', 'body>main>div', 'body>main>div>span']
FORM = ['body>main', 'body>main>form', 'body>main>form>label', 'body>main>form>input', 'body>main>form>button', 'body>main>h2']


def test_copies_of_a_template_match_and_other_templates_do_not():
    assert same_template(fingerprint(PRODUCT), fingerprint([*PRODUCT, 'body>main>div>span']))
    assert not same_template(fingerprint(PRODUCT), fingerprint(FORM))


def test_once_two_copies_are_known_the_rest_under_that_path_are_opened_last(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    memory.templates.see('http://x/category/tools', PRODUCT)
    assert not memory.templates.likely_known('http://x/category/paint')
    memory.templates.see('http://x/category/garden', PRODUCT)
    assert memory.templates.likely_known('http://x/category/paint')
    assert not memory.templates.likely_known('http://x/account/orders')
    memory.see_page(
        'http://x/',
        'Home',
        [
            {'tag_name': 'a', 'ax_name': name, 'attributes': {'href': f'/{path}'}}
            for name, path in (('Paint', 'category/paint'), ('Orders', 'account/orders'))
        ],
    )
    memory.remember_page_meaning('http://x/', 'Shop')
    memory.remember_page_meaning('http://x/category/tools', 'Tools')
    memory.remember_page_meaning('http://x/category/garden', 'Garden')
    assert decide_next_step(memory, 'http://x/', [], set(), set()).url == 'http://x/account/orders'
    assert memory.coverage()['templates_seen'] == 1
    memory.close()


# --- entities and business rules ------------------------------------------------------------------


def test_what_a_page_declares_reaches_the_summary_and_the_prompt(tmp_path):
    from qa_agents.learning_agent.context_builder import ContextBuilder

    memory = LearningMemory(tmp_path, 'site')
    memory.entities.see('http://x/product/12', {'types': ['Product', 'Offer'], 'tables': []}, 0)
    memory.entities.see('http://x/accounts', {'types': [], 'tables': [['Account', 'Balance', 'Available']]}, 0)
    memory.entities.see('http://x/about', {'types': [], 'tables': []}, 1)
    summary = ' '.join(memory.site_summary())
    assert 'Offer, Product (schema.org)' in summary and 'a table of Account, Balance, Available' in summary and '/about' not in summary
    assert 'declares Offer, Product' in ContextBuilder(memory).known_about_site('http://x/product/99', [])
    memory.close()


def test_business_rules_from_the_overview_are_kept_and_shown(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    memory.remember_overview('A shop', ['/ then /cart'], [], ['An email can register only once'])
    assert 'Business rule: An email can register only once' in memory.site_summary()
    memory.close()


# --- journeys -------------------------------------------------------------------------------------


def _worked(memory, goal, importance=4):
    memory.add_flow('http://x/', goal, importance, [{'component': f'component:button:{goal}', 'name': goal, 'value': ''}], 'llm')
    flow = next(f for f in memory.flows() if f.goal == goal)
    memory.finish_flow(flow, 'done', 'ok', verdict='worked')
    return next(f for f in memory.flows() if f.goal == goal)


def _ran(memory, flow, typed, calls, verdict='worked'):
    observation_id = memory.observations.record(flow, typed, set(), set(), '/', [], '', calls, verdict, None)
    return memory.dependencies.learn(memory.observations.get(observation_id))


def test_a_journey_links_signing_in_to_the_account_registering_made(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    register, sign_in = _worked(memory, 'Register'), _worked(memory, 'Sign in', 5)
    _ran(memory, register, {'email': 'me+r1n0c1t5@example.com', 'name': 'John'}, ['POST /users/register 201'])
    assert _ran(memory, sign_in, {'email': 'me+r1n0c1t5@example.com'}, ['POST /users/login 200']) == [register.id], (
        'it typed the account register made'
    )
    journeys = memory.journeys.build()
    assert [j.steps for j in journeys] == [[register.id, sign_in.id]]
    memory.close()


def test_a_shared_value_links_flows_only_when_it_picks_out_one_thing(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    register, contact, refused = (_worked(memory, g) for g in ('Register', 'Contact', 'Bad sign-up'))
    _ran(memory, refused, {'email': 'x@example.com'}, ['POST /users/register 422'])
    _ran(memory, register, {'email': 'me@example.com', 'name': 'John'}, ['POST /users/register 201'])
    assert _ran(memory, contact, {'name': 'John'}, ['POST /contact 200']) == [], 'a name typed in two forms says nothing'
    assert _ran(memory, contact, {'email': 'x@example.com'}, ['POST /contact 200']) == [], 'the site refused it, so nothing was made'
    memory.add_flow(
        'http://x/',
        'Sign up once more',
        4,
        [{'component': 'email', 'name': 'Email', 'value': ''}, {'component': 'component:button:Register', 'name': 'Register', 'value': ''}],
        'llm',
    )
    same_form = next(f for f in memory.flows() if f.goal == 'Sign up once more')
    assert _ran(memory, same_form, {'email': 'me@example.com'}, ['POST /users/register 201']) == [], 'the same form sent again'
    memory.close()


def test_a_flow_that_uses_anothers_data_types_its_latest_live_values(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    register, sign_in = _worked(memory, 'Register'), _worked(memory, 'Sign in', 5)
    _ran(memory, register, {'reg_email': 'me@example.com'}, ['POST /users/register 201'])
    memory.test_data.made(register.id, 'component:button:Register', {'reg_email': 'me@example.com'})
    _ran(memory, sign_in, {'login_email': 'me@example.com'}, ['POST /users/login 200'])
    memory.test_data.made(register.id, 'component:button:Register', {'reg_email': 'me+2@example.com'})
    assert memory.dependencies.value_for(sign_in.id, 'login_email') == 'me+2@example.com', 'the newest record the maker made'
    memory.test_data.forget('me+2@example.com')
    assert memory.dependencies.value_for(sign_in.id, 'login_email') == 'me@example.com', 'a stale record is passed over'
    assert memory.dependencies.value_for(sign_in.id, 'other') is None
    memory.close()


def test_a_page_showing_what_another_flow_sent_reads_its_data(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    register, profile, contact = _worked(memory, 'Register'), _worked(memory, 'Open profile'), _worked(memory, 'Contact')
    _ran(memory, register, {'first': 'Annabel', 'email': 'me@example.com'}, ['POST /users/register 201'])
    observation = memory.observations.get(memory.observations.record(profile, {}, set(), set(), '/', [], '', [], 'unclear', None))
    assert memory.dependencies.learn_shown(observation, 'Welcome me@example.com', 'Welcome me@example.com. Name: Annabel') == [register.id]
    assert memory.dependencies.uses_data_from(profile.id) == [register.id]
    observation = memory.observations.get(memory.observations.record(contact, {'name': 'Annabel'}, set(), set(), '/', [], '', [], 'worked', None))
    assert memory.dependencies.learn_shown(observation, 'Welcome me@example.com', 'Welcome me@example.com. Thanks Annabel') == [], (
        'it typed that itself'
    )
    other_sign_in = _worked(memory, 'Sign in with the demo account')
    _ran(memory, other_sign_in, {'email': 'demo@example.com'}, ['POST /login 200'])
    same_form = memory.observations.get(memory.observations.record(other_sign_in, {}, set(), set(), '/', [], '', [], 'worked', None))
    assert memory.dependencies.learn_shown(same_form, '', 'Signed in as demo@example.com') == [], 'the same form sent before made nothing'
    memory.close()


def test_signing_in_with_another_account_weakens_the_link(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    register, sign_in = _worked(memory, 'Register'), _worked(memory, 'Sign in', 5)
    _ran(memory, register, {'reg_email': 'me@example.com'}, ['POST /users/register 201'])
    memory.test_data.made(register.id, 'form', {'reg_email': 'me@example.com'})
    _ran(memory, sign_in, {'login_email': 'me@example.com'}, ['POST /users/login 200'])
    assert memory.dependencies.uses_data_from(sign_in.id) == [register.id]
    _ran(memory, sign_in, {'login_email': 'demo@example.com'}, ['POST /users/login 200'])
    assert memory.dependencies.uses_data_from(sign_in.id) == [], 'one for, one against: it counts no more'
    memory.close()


def test_a_flow_that_breaks_anothers_data_is_learned_and_then_applied_before_anything_fails(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    register, sign_in, reset = _worked(memory, 'Register'), _worked(memory, 'Sign in', 5), _worked(memory, 'Reset password')
    _ran(memory, register, {'reg_email': 'me@example.com'}, ['POST /users/register 201'])
    memory.test_data.mark_creating('form')
    memory.test_data.made(register.id, 'form', {'reg_email': 'me@example.com'})
    _ran(memory, sign_in, {'login_email': 'me@example.com'}, ['POST /users/login 200'])
    _ran(memory, reset, {'reset_email': 'me@example.com'}, ['POST /users/forgot-password 200'])
    observation_id = memory.observations.record(
        sign_in, {'login_email': 'me@example.com'}, set(), set(), '/', [], '', ['POST /users/login 401'], 'did_not_work', None
    )
    assert memory.dependencies.learn_breaks(memory.observations.get(observation_id)) == [(reset.id, register.id)]
    assert memory.test_data.latest_of(register.id) is None, 'its record went stale'
    assert any(line.startswith('Breaks data: Reset password makes what Register made unusable') for line in memory.site_summary())
    memory.test_data.made(register.id, 'form', {'reg_email': 'me+2@example.com'})
    observation_id = memory.observations.record(
        reset, {'reset_email': 'me+2@example.com'}, set(), set(), '/', [], '', ['POST /users/forgot-password 200'], 'worked', None
    )
    assert memory.dependencies.apply_breaks(memory.observations.get(observation_id)) == [register.id]
    assert memory.test_data.latest_account() is None, 'stale at once, before signing in fails on it'
    memory.close()


def test_dependencies_reach_the_page_prompt_before_what_the_llm_wrote(tmp_path):
    from qa_agents.learning_agent.context_builder import ContextBuilder

    memory = LearningMemory(tmp_path, 'site')
    register, sign_in = _worked(memory, 'Register'), _worked(memory, 'Sign in', 5)
    _ran(memory, register, {'email': 'me@example.com'}, ['POST /users/register 201'])
    _ran(memory, sign_in, {'email': 'me@example.com'}, ['POST /users/login 200'])
    memory.remember_overview('A shop', ['Browse'] * 4, ['Q?'] * 4, ['Rule'] * 6)
    known = ContextBuilder(memory).known_about_site('http://x/', [])
    assert 'Depends on data: Sign in uses what Register made' in known
    memory.close()


def test_accounts_kept_before_records_become_records(tmp_path):
    import sqlite3

    db = sqlite3.connect(tmp_path / 'site_memory.db')
    db.execute('CREATE TABLE test_identities (website TEXT, email TEXT, form TEXT, created_run INTEGER, password TEXT)')
    db.execute("INSERT INTO test_identities VALUES ('site', 'old@example.com', 'component:button:register', 1, 'pw')")
    db.execute('CREATE TABLE creating_forms (website TEXT, form TEXT, PRIMARY KEY (website, form))')
    db.execute("INSERT INTO creating_forms VALUES ('site', 'component:button:register')")
    db.commit()
    db.close()
    memory = LearningMemory(tmp_path, 'site')
    assert memory.test_data.latest_account() == ('old@example.com', 'pw')
    memory.close()


def test_two_flows_on_one_api_path_make_no_journey_without_shared_data(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    register, sign_in = _worked(memory, 'Register'), _worked(memory, 'Sign in', 5)
    _ran(memory, sign_in, {'email': 'demo@example.com'}, ['POST /users/login 200'])
    _ran(memory, register, {'email': 'me+r1n0c1t5@example.com'}, ['POST /users/register 201'])
    memory.state.note_touched(sign_in.id, {'/users/login'})
    memory.state.note_touched(register.id, {'/users/register'})
    memory.db.execute(
        "INSERT INTO journeys (website, id, goal, steps) VALUES ('site', 'old', 'Register', ?)", (json.dumps([sign_in.id, register.id]),)
    )
    assert memory.journeys.build() == [], 'both write to /users, but neither used what the other made, so no loop, and an old guessed one goes'
    memory.close()


def test_a_second_booking_does_not_need_the_first(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    first, second = _worked(memory, 'Book Pediatrics'), _worked(memory, 'Book General', 5)
    memory.state.learn(first.id, 'worked', set(), {'accepted:POST /book'})
    memory.state.learn(second.id, 'worked', set(), {'accepted:POST /book'})  # it makes the same thing itself
    memory.state.learn(second.id, 'worked', {'accepted:POST /book'}, {'accepted:POST /book', 'cookie:x'})  # and later ran after the first
    memory.state.note_touched(second.id, {'/book'})
    assert memory.journeys.build() == [], 'making the same thing again is not a step that needs the first'
    memory.close()


def test_a_journey_sets_up_each_need_first_and_keeps_only_whole_chains(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    add, review, pay = _worked(memory, 'Add'), _worked(memory, 'Review'), _worked(memory, 'Checkout', 5)
    memory.state.learn(add.id, 'worked', set(), {'local:basket'})
    memory.state.learn(review.id, 'did_not_work', set(), set())
    memory.state.learn(review.id, 'worked', {'local:basket'}, {'local:basket', 'local:reviewed'})
    memory.state.learn(pay.id, 'did_not_work', {'local:basket'}, {'local:basket'})
    memory.state.learn(pay.id, 'worked', {'local:basket', 'local:reviewed'}, {'local:basket', 'local:reviewed'})
    steps = [j.steps for j in memory.journeys.build()]
    assert [add.id, review.id, pay.id] in steps and [add.id, review.id] not in steps, 'the start of a longer chain is not a journey of its own'
    memory.close()


def test_a_journey_runs_end_to_end_on_the_next_visit_and_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(LearningAgent, 'SETTLE_SECONDS', 0)
    browser = StoringBasketBrowser([button('Review', 'review'), button('Add', 'add', index=2)])
    run(tmp_path, browser, BasketLlm(), actions=8)
    browser.used.clear()
    run(tmp_path, browser, BasketLlm(), actions=8)
    memory = LearningMemory(tmp_path, 'site', read_only=True)
    journey = memory.journeys.all()[0]
    assert journey.verdict == 'worked' and journey.times_run == 1
    assert any(line.startswith('Journey (worked on visit') and 'Add an item -> Review the basket' in line for line in memory.site_summary())
    memory.close()


def test_a_confirm_run_that_is_the_journey_runs_once_and_counts_for_both(tmp_path, monkeypatch):
    from qa_agents.learning_agent.understanding.experiments import CONFIRM, Experiments

    monkeypatch.setattr(LearningAgent, 'SETTLE_SECONDS', 0)
    browser = StoringBasketBrowser([button('Review', 'review'), button('Add', 'add', index=2)])
    run(tmp_path, browser, BasketLlm(), actions=8)
    memory = LearningMemory(tmp_path, 'site', read_only=True)
    review, add = (next(f for f in memory.flows() if f.goal.startswith(word)) for word in ('Review', 'Add'))
    memory.close()
    monkeypatch.setattr(Experiments, 'plan', lambda self, facts: [(CONFIRM, review)])
    monkeypatch.setattr(SiteState, 'missing_for', lambda self, flow, facts: ['accepted:POST /cart'])
    monkeypatch.setattr(SiteState, 'producer_for', lambda self, fact, flows: add)
    browser.used.clear()
    run(tmp_path, browser, BasketLlm(), actions=2)
    assert browser.used == ['Add', 'Review']
    memory = LearningMemory(tmp_path, 'site', read_only=True)
    assert memory.journeys.all()[0].times_run == 1
    assert memory.db.execute('SELECT kind FROM experiments WHERE flow = ?', (review.id,)).fetchone()[0] == CONFIRM
    memory.close()


def test_a_journey_stops_at_the_first_step_that_fails(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    add, review = _worked(memory, 'Add'), _worked(memory, 'Review')
    memory.state.learn(review.id, 'did_not_work', set(), set())  # failed with nothing added, then worked after
    memory.state.learn(review.id, 'worked', {'accepted:POST /cart'}, set())
    memory.state.learn(add.id, 'worked', set(), {'accepted:POST /cart'})
    journey = memory.journeys.build()[0]
    assert memory.journeys.finish(journey, ['did_not_work']) == 'did_not_work'
    assert memory.journeys.all()[0].failed_at == add.id
    memory.close()


# --- the real-site bench --------------------------------------------------------------------------


def test_every_hand_checked_key_loads_and_names_an_approved_site():
    import run_site_bench

    for path in run_site_bench.KEYS.glob('*.json'):
        url, key = run_site_bench.load_key(path)
        assert key.pages and key.outcomes, path.name
        from urllib.parse import urlsplit

        assert urlsplit(url).hostname in run_site_bench.APPROVED_FOR_FORMS


def test_a_journey_in_the_key_is_found_in_the_order_given(tmp_path):
    from qa_agents.learning_agent.accuracy_score import score_learning
    from qa_agents.learning_agent.tests.sector_sites import AnswerKey

    memory = LearningMemory(tmp_path, 'site')
    register, sign_in = _worked(memory, 'Register'), _worked(memory, 'Login', 5)
    _ran(memory, register, {'email': 'me@example.com'}, ['POST /users/register 201'])
    _ran(memory, sign_in, {'email': 'me@example.com'}, ['POST /users/login 200'])
    memory.journeys.build()
    key = AnswerKey([], [], [], {}, {}, journeys=[('Register', 'Login'), ('Login', 'Register')])
    assert score_learning(memory, key, set())['journeys'] == 50.0
    memory.close()


def test_writes_the_site_makes_by_itself_are_background_not_state(tmp_path):
    from qa_agents.learning_agent.understanding.site_state import accepted_write_facts

    memory = LearningMemory(tmp_path, 'site')
    beacon = [{'method': 'POST', 'url': 'http://x/cdn-cgi/rum', 'status': 204}, {'method': 'QUERY', 'url': 'http://x/products', 'status': 200}]
    assert accepted_write_facts(beacon) == {'accepted:POST /cdn-cgi/rum'}, 'QUERY only reads'
    memory.state.remember_server_facts({'accepted:POST /cdn-cgi/rum', 'accepted:POST /users/register'}, 1)
    memory.state.note_background({'accepted:POST /cdn-cgi/rum'})
    assert memory.state.server_facts() == {'accepted:POST /users/register'}
    assert accepted_write_facts(beacon, memory.state.background()) == set()
    memory.close()


def test_a_click_that_sends_nothing_teaches_which_writes_are_background(tmp_path, monkeypatch):
    monkeypatch.setattr(LearningAgent, 'SETTLE_SECONDS', 0)

    class BeaconBrowser(FakeBrowser):
        async def read_page(self):
            page = await super().read_page()
            page.api_calls = [{'method': 'POST', 'url': 'http://x/cdn-cgi/rum', 'status': 204, 'n': len(self.used)}]
            return page

    link = {**button('Help', 'help'), 'tag_name': 'a', 'role': 'link', 'attributes': {'href': '/help'}}
    run(tmp_path, BeaconBrowser([link]), FakeLlm(), actions=3)
    memory = LearningMemory(tmp_path, 'site', read_only=True)
    assert memory.state.background() == {'accepted:POST /cdn-cgi/rum'} and memory.state.server_facts() == set()
    memory.close()


def test_a_409_makes_the_form_a_creating_one_and_it_is_retried_with_a_fresh_email(tmp_path, monkeypatch):
    from qa_agents.learning_agent.tests.test_learning_agent import field, placed

    monkeypatch.setattr(LearningAgent, 'SETTLE_SECONDS', 0)
    email, secret, register = (
        placed(field('Email', 'email'), 1),
        placed(field('Password', 'password', index=2), 1),
        placed(button('Register', 'register', index=3), 1),
    )

    class TakenEmailBrowser(FakeBrowser):
        """The server refuses an email it has seen with 409, like a site remembering accounts from earlier runs."""

        async def use_control(self, control, value, url):
            self.typed = [*getattr(self, 'typed', []), (control['ax_name'], value)]
            return await super().use_control(control, value, url)

        async def read_page(self):
            page = await super().read_page()
            emails = [v for name, v in getattr(self, 'typed', []) if name == 'Email']
            if self.used and self.used[-1] == 'Register':
                taken = not emails or '+' not in emails[-1]
                page.api_calls = [{'method': 'POST', 'url': 'http://x/api/users', 'status': 409 if taken else 201, 'n': len(self.used)}]
            return page

    class RegisterLlm(FakeLlm):
        async def ainvoke(self, messages, output_format=None):
            self.calls.append(output_format.__name__)
            if output_format is PageAnswer:
                steps = [{'control': 1, 'value': 'user@example.com'}, {'control': 3}]
                return SimpleNamespace(
                    completion=PageAnswer(
                        purpose='Sign up',
                        flows=[{'goal': 'Register', 'importance': 5, 'expect': 'shows_message', 'outcome': 'success', 'steps': steps}],
                        harmful_controls=[],
                    )
                )
            return await super().ainvoke(messages, output_format)

    earlier = LearningMemory(tmp_path, 'site')
    earlier.test_data.created('old@example.com', 'component:button:elsewhere', 'pw')  # an account exists, so emails aren't fresh by default
    earlier.close()
    browser = TakenEmailBrowser([email, secret, register])
    run(tmp_path, browser, RegisterLlm(), actions=10)
    emails = [v for name, v in browser.typed if name == 'Email']
    assert emails[0] == 'old@example.com' and '+' in emails[1], 'tried with the account it has, then at once with a fresh email'
    memory = LearningMemory(tmp_path, 'site', read_only=True)
    assert memory.test_data.creates_accounts(component_id(register))
    assert memory.test_data.latest_email() == emails[1]
    memory.close()


def test_201_created_is_success_without_asking_anyone(tmp_path, monkeypatch):
    from qa_agents.learning_agent.tests.test_learning_agent import SubmittingLlm

    monkeypatch.setattr(LearningAgent, 'SETTLE_SECONDS', 0)

    class CreatingBrowser(FakeBrowser):
        async def read_page(self):
            page = await super().read_page()
            page.api_calls = [{'method': 'POST', 'url': 'http://x/api/join', 'status': 201}] if self.used else []
            return page

    llm = SubmittingLlm()
    run(tmp_path, CreatingBrowser([button('Join', 'join')]), llm, actions=2)
    memory = LearningMemory(tmp_path, 'site', read_only=True)
    flow = next(f for f in memory.flows() if f.goal == 'Join')
    assert flow.verdict == 'worked' and '201 Created' in flow.last_result and 'MessageTonesAnswer' not in llm.calls
    memory.close()


def test_rule_numbers_are_read_however_written_and_values_are_bent_to_a_pattern():
    assert not satisfies('Hello', [('min_length', '{50}')]) and len(build_value('Hello', [('min_length', '{50}')])) >= 50
    assert build_value('x' * 30, [('max_length', 'at most 10 characters')]) == 'x' * 10
    assert not satisfies('+1234567890', [('pattern', r'^\d+$')])
    assert build_value('+1234567890', [('pattern', r'^\d+$')]) == '1234567890', 'its digits alone first'
    assert build_value('Test', [('pattern', r'[A-Z]{3}\d{3}')]) == 'ABC123'


def test_a_flow_merely_visited_after_a_server_write_is_not_linked_to_it(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    contact, rentals = _worked(memory, 'Send a message'), _worked(memory, 'View rentals', 5)
    memory.state.learn(contact.id, 'worked', set(), {'accepted:POST /messages'})
    memory.state.learn(rentals.id, 'worked', {'accepted:POST /messages'}, set())  # the server keeps the message, so it is present
    memory.state.note_touched(rentals.id, {'/rentals/filter'})
    assert memory.journeys.build() == []
    memory.close()


def test_a_normal_flow_expecting_an_error_is_a_negative_one():
    from qa_agents.learning_agent.llm_advisor import FlowAnswer, _flows_from
    from qa_agents.learning_agent.tests.test_learning_agent import field

    flows = _flows_from(
        [FlowAnswer(goal='Fix the login', importance=3, outcome='error', steps=[{'control': 1, 'value': 'x@example.com'}])],
        [field('Email', 'email')],
        {},
    )
    assert flows[0].intent == 'negative'


def test_the_agents_own_record_of_calls_is_never_site_state():
    state = {
        'cookies': [],
        'origins': [
            {
                'origin': 'http://x',
                'localStorage': [],
                'sessionStorage': [{'name': '__explorationCalls', 'value': '[{}]'}, {'name': 'cart', 'value': '1'}],
            }
        ],
    }
    assert facts_from_storage(state) == {'session:cart'}


def test_a_check_repeated_with_other_values_counts_as_the_same_loop(tmp_path):
    from qa_agents.learning_agent.next_step_decider import VisitLoops, flow_action, times_done

    memory = LearningMemory(tmp_path, 'site')
    for n, value in enumerate(['Ann', 'Bob']):
        memory.add_flow(
            'http://x/',
            f'Register {n}',
            5,
            [
                {'component': 'component:input:name', 'name': 'Name', 'value': value},
                {'component': 'component:button:join', 'name': 'Join', 'value': ''},
            ],
            'llm',
        )
    first, second = memory.flows()
    loops = VisitLoops()
    loops.record_action(*flow_action(first))
    loops.record_action(*flow_action(first))
    assert times_done(loops, second) == 2, 'same controls, other value: the same check'
    assert times_done(None, second) == 0
    memory.close()


def test_a_field_named_in_words_gets_a_sample_of_its_kind():
    from qa_agents.learning_agent.browser_actions_kinds import value_that_fits

    assert value_that_fits({'name': 'firstName'}) == 'Alex'
    assert value_that_fits({'placeholder': 'Your phone'}) == '5550100'
    assert value_that_fits({'name': 'username'}) == 'learningagent', 'a user name, not a person'
    assert value_that_fits({'name': 'q'}) == 'Test', 'nothing said, nothing guessed'


# --- observation log ---------------------------------------------------------------------------------


def test_an_answer_split_by_a_fact_teaches_that_the_fuller_answer_needs_it(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    memory.add_flow('http://x/basket', 'Review the basket', 5, [{'component': 'component:button:review', 'name': 'Review', 'value': ''}], 'llm')
    review = memory.flows()[0]
    log = memory.observations
    log.record(review, {}, {'cookie:sid'}, {'cookie:sid'}, '/basket', ['Your basket is empty'], 'neutral', [], 'worked', None)
    log.record(
        review,
        {},
        {'cookie:sid', 'local:basket'},
        {'cookie:sid', 'local:basket'},
        '/basket',
        ['Basket ready with 1 items'],
        'success',
        [],
        'worked',
        1,
    )
    log.record(review, {}, {'local:basket'}, {'local:basket'}, '/basket', ['Basket ready with 3 items'], 'success', [], 'worked', 2)
    assert log.state_dependent() == [(review.id, 'local:basket', 'basket ready with # items', 'your basket is empty', 1)]
    memory.state.need_from_answers(review.id, 'local:basket', 1)
    assert memory.state.of(review.id).requires == ['local:basket']
    assert any('Answer depends on local:basket' in line for line in memory.site_summary())
    memory.close()


def test_a_value_typed_on_one_page_and_shown_on_another_is_data_flow(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    memory.add_flow('http://x/signup', 'Sign up', 5, [{'component': 'component:input:name', 'name': 'Name', 'value': ''}], 'llm')
    signup = memory.flows()[0]
    memory.observations.record(
        signup, {'component:input:name': 'Alex Tester', 'component:input:code': 'Test'}, set(), set(), '/welcome', [], '', [], 'worked', None
    )
    assert memory.observations.follow_values('/account', 'Hello ALEX TESTER, your Test page') == [('component:input:name', '/signup')], (
        'short values are chance'
    )
    assert memory.observations.follow_values('/signup', 'Alex Tester') == [], 'the page it was typed on shows nothing new'
    memory.add_flow('http://x/feedback', 'Send feedback', 3, [{'component': 'component:input:who', 'name': 'Your name', 'value': ''}], 'llm')
    feedback = next(f for f in memory.flows() if f.page == '/feedback')
    memory.observations.record(feedback, {'component:input:who': 'Alex Tester'}, set(), set(), '/feedback', [], '', [], 'worked', None)
    assert memory.observations.follow_values('/feedback', 'Thanks for your feedback, Alex Tester!') == [], 'it echoes its own form'
    assert memory.observations.data_flow()[0]['to_page'] == '/account'
    memory.close()


def test_the_trail_and_site_model_come_from_the_log(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    memory.add_flow('http://x/', 'Add to basket', 5, [{'component': 'component:button:add', 'name': 'Add', 'value': ''}], 'llm')
    add = memory.flows()[0]
    first = memory.observations.record(add, {}, set(), {'local:basket'}, '/', ['Added'], 'success', ['POST /basket 201'], 'worked', None)
    second = memory.observations.record(add, {}, {'local:basket'}, {'local:basket'}, '/', ['Added'], 'success', [], 'worked', first)
    assert [o['id'] for o in memory.observations.trail(second)] == [first]
    model = memory.observations.site_model()[0]
    assert model['runs'] == 2 and model['gained'] == {'local:basket': 1} and model['verdicts'] == {'worked': 2}
    memory.close()


# --- form checks and coverage --------------------------------------------------------------------------


def test_every_form_gets_the_standard_checks_from_its_html_alone():
    from qa_agents.learning_agent.form_checks import WRONG_PASSWORD, form_checks

    field = lambda name, **attrs: {'tag_name': 'input', 'ax_name': name, 'attributes': {'id': name.lower(), **attrs}}
    email, password, nickname = field('Email', type='email', required=''), field('Password', type='password', required=''), field('Nickname')
    button = {'tag_name': 'button', 'ax_name': 'Enter', 'attributes': {'id': 'enter', 'type': 'submit'}}
    checks = form_checks(button, [email, password, nickname], lambda f: [], can_sign_in=True)
    goals = [c.goal for c in checks]
    assert goals == [
        'Leave Email empty and use Enter',
        'Leave Password empty and use Enter',
        "Enter 'not-an-email' in Email and use Enter",
        'Use Enter with a wrong password',
    ]
    assert all(c.intent == 'negative' and c.outcome == 'error' for c in checks)
    assert [s['name'] for s in checks[0].steps] == ['Password', 'Nickname', 'Enter'], 'only the field under test is left out'
    assert checks[2].steps[0]['value'] == 'not-an-email' and checks[3].steps[1]['value'] == WRONG_PASSWORD
    taught = form_checks(button, [nickname], lambda f: [('numeric', '')], can_sign_in=False)
    assert [c.steps[0]['value'] for c in taught] == ['abc'], 'a rule the site taught gives a wrong value too'
    assert form_checks(button, [password], lambda f: [], can_sign_in=False) == [], 'nothing it can fill, nothing to check'


def test_a_flow_using_a_control_never_used_comes_before_a_more_important_repeat(tmp_path):
    from qa_agents.learning_agent.next_step_decider import RUN_FLOW, decide_next_step

    memory = LearningMemory(tmp_path, 'site')
    memory.remember_page_meaning('http://x/', 'A shop')
    one = lambda name: {'component': f'component:a:{name}', 'name': name, 'value': ''}
    memory.add_flow('http://x/', 'Open product 1', 5, [one('p1')], 'llm')
    memory.add_flow('http://x/', 'Open product 1 twice', 5, [one('p1'), one('p1')], 'llm')
    memory.add_flow('http://x/', 'Open product 1 from the menu', 4, [one('menu'), one('p1')], 'llm')
    memory.add_flow('http://x/', 'Open help', 3, [one('help')], 'llm')
    memory.finish_flow(next(f for f in memory.flows() if f.goal == 'Open product 1'), 'done', 'ok', verdict='worked')
    memory.finish_run()
    step = decide_next_step(memory, 'http://x/', [], set(), set())
    assert step.kind == RUN_FLOW and step.flow.goal == 'Open product 1 from the menu', 'something new before a more important repeat'
    memory.close()


def test_a_form_used_once_is_broken_next_and_the_same_check_on_another_page_runs_once(tmp_path):
    from qa_agents.learning_agent.next_step_decider import RUN_FLOW, decide_next_step

    memory = LearningMemory(tmp_path, 'site')
    for page in ('http://x/', 'http://x/about'):
        memory.remember_page_meaning(page, 'A bank')
    step = lambda name, value='': {'component': f'component:a:{name}', 'name': name, 'value': value}
    memory.add_flow('http://x/', 'Sign in', 5, [step('user'), step('password'), step('login')], 'llm')
    memory.add_flow('http://x/', 'Wrong password', 3, [step('user'), step('password', 'bad'), step('login')], 'structure', intent='negative')
    memory.add_flow('http://x/about', 'Wrong password', 3, [step('user'), step('password', 'bad'), step('login')], 'structure', intent='negative')
    memory.add_flow('http://x/', 'Open transfers', 4, [step('transfers')], 'llm')
    memory.add_flow('http://x/', 'Sign in with the account made', 5, [step('email'), step('password'), step('login')], 'llm')
    memory.finish_flow(next(f for f in memory.flows() if f.goal == 'Sign in'), 'done', 'ok', verdict='worked')
    memory.finish_run()
    main = decide_next_step(memory, 'http://x/', [], set(), set())
    assert main.flow.goal == 'Sign in with the account made', 'what the site mainly exists for comes before breaking a form'
    memory.finish_flow(main.flow, 'done', 'ok', verdict='worked')
    memory.finish_run()
    first = decide_next_step(memory, 'http://x/', [], set(), set())
    assert first.kind == RUN_FLOW and first.flow.goal == 'Wrong password', 'a form that worked is broken next'
    memory.finish_flow(first.flow, 'done', 'refused', verdict='worked')
    memory.finish_run()
    assert decide_next_step(memory, 'http://x/', [], set(), set()).flow.goal == 'Open transfers', 'the copy on another page is the same check'
    memory.close()


def test_a_memory_started_again_makes_an_email_the_site_has_not_seen(tmp_path, monkeypatch):
    import time

    first = LearningMemory(tmp_path / 'a', 'site').test_data.fresh_suffix()
    monkeypatch.setattr(time, 'time', lambda: 2_000_000_000)
    again = LearningMemory(tmp_path / 'b', 'site').test_data.fresh_suffix()
    assert first != again, 'a real site keeps accounts from an earlier start, so the same email would already exist'


def test_signing_in_uses_the_password_the_account_was_made_with(tmp_path):
    from qa_agents.learning_agent.llm_advisor import LlmAdvisor
    from qa_agents.learning_agent.tests.test_learning_agent import field, placed

    memory = LearningMemory(tmp_path, 'site')
    secret, register = placed(field('Password', 'password', index=2), 1), placed(button('Register', 'register', index=3), 1)
    login_secret, sign_in = placed(field('Password', 'password', index=5), 2), placed(button('Sign in', 'signin', index=6), 2)
    agent = LearningAgent(
        FakeBrowser([secret, register, login_secret, sign_in]), memory, LlmAdvisor(None, memory), 'http://x/', test_password='new-made-up'
    )
    memory.test_data.created('learning.agent+r1@example.com', component_id(register), 'old-made-up')
    assert memory.test_data.latest_account() == ('learning.agent+r1@example.com', 'old-made-up'), 'the account is kept with its password'
    assert agent._value_for({'name': 'Password', 'value': ''}, login_secret) == 'old-made-up', 'signing in uses the account it was made with'
    assert agent.typed_this_flow[str(component_id(login_secret))] == 'old-made-up', 'a password typed is remembered like any value'
    assert agent._value_for({'name': 'Password', 'value': ''}, secret) == 'new-made-up', 'a new account gets the current password'
    memory.close()


def test_a_form_taking_only_the_accounts_email_retires_the_account(tmp_path):
    from qa_agents.learning_agent.llm_advisor import LlmAdvisor

    memory = LearningMemory(tmp_path, 'site')
    memory.test_data.created('me+r1@example.com', 'component:button:register', 'pw')
    memory.add_flow(
        'http://x/',
        'Reset the password',
        3,
        [{'component': 'component:button:reset', 'name': 'Reset', 'value': ''}],
        'structure',
        'shows_message',
        'normal',
        'success',
    )
    flow = memory.flows()[0]
    agent = LearningAgent(FakeBrowser([]), memory, LlmAdvisor(None, memory), 'http://x/')
    agent.typed_this_flow = {'component:input:email': 'me+r1@example.com', 'component:input:name': 'Ann'}
    agent._forget_account_a_form_may_change(flow, False, {'accepted:POST /reset'})
    assert memory.test_data.latest_email() == 'me+r1@example.com', 'a form asking more than the email, like a contact form, keeps it'
    agent.typed_this_flow = {'component:input:email': 'me+r1@example.com'}
    agent.submitted = ('component:button:register', False)
    agent._forget_account_a_form_may_change(flow, False, {'accepted:POST /users'})
    assert memory.test_data.latest_email() == 'me+r1@example.com', 'the form that made the account keeps it'
    agent.submitted = ('component:button:reset', False)
    agent._forget_account_a_form_may_change(flow, False, set())
    assert memory.test_data.latest_email() == 'me+r1@example.com', 'refused by the site, nothing changed'
    agent._forget_account_a_form_may_change(flow, False, {'accepted:POST /reset'})
    assert memory.test_data.latest_account() is None, 'its password may have changed, so the next sign-up makes a new one'
    memory.close()


def test_a_proposed_value_never_replaces_one_the_site_accepted(tmp_path):
    from qa_agents.learning_agent.learning_agent import FIELD_VALUE
    from qa_agents.learning_agent.llm_advisor import LlmAdvisor

    memory = LearningMemory(tmp_path, 'site')
    agent = LearningAgent(FakeBrowser([]), memory, LlmAdvisor(None, memory), 'http://x/')
    memory.remember_answer(FIELD_VALUE + 'phone', '5550100')
    agent._keep_proposed_values([{'component': 'phone', 'value': '+1234567890'}, {'component': 'zip', 'value': '12345'}])
    assert memory.recall_answer(FIELD_VALUE + 'phone') == '5550100', 'accepted by the site, so kept'
    assert memory.recall_answer(FIELD_VALUE + 'zip') == '12345', 'nothing known yet, so the proposal is the best guess'
    memory.remember_answer(FIELD_VALUE + 'phone', '')  # the site refused it
    agent._keep_proposed_values([{'component': 'phone', 'value': '5550199'}])
    assert memory.recall_answer(FIELD_VALUE + 'phone') == '5550199'
    memory.close()


def test_a_check_meant_to_be_refused_that_the_site_accepts_is_a_likely_bug(tmp_path):
    from qa_agents.learning_agent.llm_advisor import LlmAdvisor

    memory = LearningMemory(tmp_path, 'site')
    memory.add_flow(
        'http://x/',
        'Leave Last name empty and use Register',
        3,
        [{'component': 'component:button:register', 'name': 'Register', 'value': ''}],
        'structure',
        'shows_message',
        'negative',
        'error',
    )
    flow = memory.flows()[0]
    agent = LearningAgent(FakeBrowser([]), memory, LlmAdvisor(None, memory), 'http://x/')
    start = SimpleNamespace(api_calls=[])
    end = SimpleNamespace(api_calls=[{'method': 'POST', 'url': 'http://x/api/users', 'status': 201}])
    assert agent._check_refused(flow, start, end, ['goes_to_page'], '', 'worked', 'x') == ('worked', 'x'), (
        'it sent no form, like one ending on a link'
    )
    agent.submitted = ('component:button:register', True)
    agent.typed_this_flow = {'pw': 'Wrong-Password-1'}
    memory.test_data.mark_creating('component:button:register')
    assert agent._check_refused(flow, start, end, ['goes_to_page'], '', 'worked', 'x')[0] == 'unclear', (
        'a wrong password means nothing where accounts are made'
    )
    agent.typed_this_flow = {}
    verdict, text = agent._check_refused(flow, start, end, ['goes_to_page', 'changes_content'], '', 'worked', 'goes to /')
    assert verdict == 'did_not_work' and 'likely bug' in text, 'moving on with the write taken is the site accepting it'
    assert memory.data_checks.findings()[0]['kind'] == 'refuses'
    assert agent._check_refused(flow, start, SimpleNamespace(api_calls=[]), ['shows_message'], 'error', 'worked', 'x')[0] == 'worked', (
        'refused, as it should'
    )
    assert memory.data_checks.findings() == [], 'a later refusal replaces the finding'
    memory.add_flow(
        'http://x/',
        'Book with an empty note',
        3,
        [{'component': 'component:button:book', 'name': 'Book', 'value': ''}],
        'llm',
        'shows_message',
        'negative',
        'error',
    )
    guessed = next(f for f in memory.flows() if f.goal == 'Book with an empty note')
    assert agent._check_refused(guessed, start, end, ['shows_message'], 'success', 'did_not_work', 'x')[0] == 'unclear', (
        'the LLM only guessed it would be refused'
    )
    assert memory.data_checks.findings() == []
    memory.close()


def test_an_account_the_site_dropped_is_forgotten(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    memory.test_data.created('old@example.com', 'component:button:register', 'pw')
    memory.test_data.created('new@example.com', 'component:button:register', 'pw')
    memory.test_data.forget('new@example.com')
    assert memory.test_data.latest_account() == ('old@example.com', 'pw'), 'signing in falls back to an older account'
    memory.test_data.forget('old@example.com')
    assert memory.test_data.latest_account() is None, 'with none left, the next sign-up makes a new one'
    memory.close()


def test_the_chain_site_links_its_flows_only_by_data():
    import urllib.error
    import urllib.parse
    import urllib.request

    from qa_agents.learning_agent.tests.sector_sites import ChainSite, RunningSite

    site = RunningSite(ChainSite())
    url = site.start().rstrip('/')

    def call(path, fields=None, cookie=''):
        request = urllib.request.Request(url + path, urllib.parse.urlencode(fields).encode() if fields is not None else None, {'Cookie': cookie})
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())['message'], response.headers.get('Set-Cookie') or ''
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())['message'], ''

    try:
        me = {'email': 'me@example.com', 'password': 'Long-enough-1'}
        assert call('/api/register', {**me, 'name': 'Ann'})[0] == 201
        assert call('/api/register', me)[:2] == (409, 'That email is already registered')
        assert call('/api/bookings', {'workshop': 'Pottery evening', 'note': 'Bringing my own apron'})[:2] == (401, 'Please sign in first')
        status, _, cookie = call('/api/login', me)
        assert status == 200 and cookie.startswith('session=')
        session = cookie.split(';')[0]
        assert call('/api/bookings', {'workshop': 'Pottery evening', 'note': 'Bringing my own apron'}, session)[:2] == (201, 'Seat booked')
        assert 'Bringing my own apron' in call('/api/bookings', None, session)[1], 'the bookings page shows the note sent'
        request = urllib.request.Request(url + '/api/bookings', headers={'Cookie': session})
        booking = json.loads(urllib.request.urlopen(request).read())['bookings'][0]
        assert booking == {'id': 1, 'workshop': 'Pottery evening', 'note': 'Bringing my own apron', 'user_id': 2}, 'the demo account is user 1'
        assert call('/api/reset', {'email': 'me@example.com'})[0] == 200
        assert call('/api/login', me)[:2] == (401, 'Wrong email or password'), 'the reset made the old password useless'
        assert call('/api/login', {'email': 'demo@workshop.test', 'password': 'Demo-pass-1'})[0] == 200
        assert 'Book seat' in urllib.request.urlopen(url + '/book').read().decode()
    finally:
        site.stop()


def test_two_forms_with_the_same_field_id_have_two_components():
    from qa_agents.learning_agent.task_groups import scope_fields

    sign_up = [
        {'tag_name': 'input', 'ax_name': 'Email', 'attributes': {'id': 'email', 'type': 'email'}, 'form_id': 1},
        {'tag_name': 'button', 'ax_name': 'Create account', 'attributes': {'type': 'submit'}, 'form_id': 1},
    ]
    sign_in = [
        {'tag_name': 'input', 'ax_name': 'Email', 'attributes': {'id': 'email', 'type': 'email'}, 'form_id': 2},
        {'tag_name': 'button', 'ax_name': 'Sign in', 'attributes': {'type': 'submit'}, 'form_id': 2},
    ]
    menu = {'tag_name': 'a', 'ax_name': 'Home', 'attributes': {'href': '/'}}
    scope_fields([*sign_up, menu])
    scope_fields([*sign_in, dict(menu)])
    assert component_id(sign_up[0]) == 'component:input:#email@create account'
    assert component_id(sign_in[0]) == 'component:input:#email@sign in'
    assert component_id(menu) == component_id(dict(menu)), 'a link is the same component on every page'
    assert 'scope' not in sign_up[1], 'a button is its own form'


def test_the_knowledge_package_answers_without_the_browser_or_the_database(tmp_path):
    from qa_agents.learning_agent.knowledge import KnowledgePackage, export

    memory = LearningMemory(tmp_path, 'site')
    register, sign_in = _worked(memory, 'Register'), _worked(memory, 'Sign in', 5)
    memory.see_page('http://x/signin', 'Sign in', [{'tag_name': 'input', 'ax_name': 'Password', 'attributes': {'id': 'pw', 'type': 'password'}}])
    _ran(memory, register, {'email': 'me@example.com', 'component:input:#pw': 'Secret-1'}, ['POST /users/register 201'])
    _ran(memory, sign_in, {'email': 'me@example.com', 'component:input:#pw': 'Secret-1'}, ['POST /users/login 200'])
    _ran(memory, sign_in, {'email': 'me@example.com', 'component:input:#pw': 'Secret-1'}, ['POST /users/login 200'])
    memory.journeys.build()
    package = KnowledgePackage(export(memory, tmp_path / 'knowledge'))
    memory.close()
    assert package.manifest['schema_version'] == 1 and package.manifest['website'] == 'site'
    dependency = package.claims('data_dependency')[0]
    assert dependency['claim'] == 'Sign in uses data made by Register' and dependency['status'] == 'observed', 'seen twice'
    assert [o['goal'] for o in package.evidence(dependency['id'])] == ['Sign in', 'Sign in']
    assert [s['goal'] for s in package.workflow('sign in')['steps']] == ['Register', 'Sign in']
    assert 'Secret-1' not in (tmp_path / 'knowledge' / 'evidence' / 'observations.json').read_text(), 'passwords stay in the memory'
    # What the desktop app reads, so it never opens the agents' database
    flows = {f['goal']: f for f in package.read('behaviour/flows.json')}
    assert flows['Sign in']['times_done'] and flows['Sign in']['importance'] == 5 and 'requires' in flows['Sign in']
    assert {'history/visits.json', 'behaviour/data_checks.json', 'behaviour/surprises.json'} <= set(package.manifest['files'])


def test_a_form_that_signed_in_never_counts_as_making_accounts(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    memory.test_data.mark_signing_in('component:button:sign in')
    memory.test_data.created('me@example.com', 'component:button:sign in', 'pw')
    memory.test_data.mark_creating('component:button:sign in')
    assert not memory.test_data.creates_accounts('component:button:sign in'), 'a 2nd sign-in leaves no new cookie, so it can look like a sign-up'
    memory.test_data.mark_creating('component:button:register')
    memory.test_data.mark_signing_in('component:button:register')
    assert not memory.test_data.creates_accounts('component:button:register'), 'what signed in wins over an earlier guess'
    memory.close()


def test_a_second_flow_on_the_same_form_neither_forgets_fields_nor_breaks_the_data(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    register, sign_in, again = _worked(memory, 'Register'), _worked(memory, 'Sign in', 5), _worked(memory, 'Sign in again')
    for flow in (sign_in, again):  # both send the sign-in form
        memory.db.execute(
            "UPDATE learned_flows SET steps = ? WHERE id = ?",
            (json.dumps([{'component': 'email', 'name': 'Email'}, {'component': 'component:button:Sign in', 'name': 'Sign in'}]), flow.id),
        )
    memory.db.commit()
    register, sign_in, again = (next(f for f in memory.flows() if f.id == x.id) for x in (register, sign_in, again))
    _ran(memory, register, {'reg_email': 'me@example.com', 'reg_pw': 'Secret-1'}, ['POST /users/register 201'])
    memory.test_data.made(register.id, 'form', {'reg_email': 'me@example.com', 'reg_pw': 'Secret-1'})
    _ran(memory, sign_in, {'email': 'me@example.com', 'pw': 'Secret-1'}, ['POST /users/login 200'])
    _ran(memory, sign_in, {'pw': 'Secret-1'}, ['POST /users/login 200'])  # the email box was already filled
    assert memory.dependencies.value_for(sign_in.id, 'email') == 'me@example.com', 'the email mapping is kept'
    _ran(memory, again, {'email': 'me@example.com', 'pw': 'Secret-1'}, ['POST /users/login 200'])
    observation_id = memory.observations.record(
        sign_in, {'email': 'me@example.com', 'pw': 'Secret-1'}, set(), set(), '/', [], '', ['POST /users/login 401'], 'did_not_work', None
    )
    assert memory.dependencies.learn_breaks(memory.observations.get(observation_id)) == [], 'another sign-in flow broke nothing'
    memory.close()


def test_the_api_catalog_keeps_shapes_not_values_and_finds_entities(tmp_path):
    from qa_agents.learning_agent.understanding.api_catalog import body_of, resource_of

    memory = LearningMemory(tmp_path, 'site')
    products = {'data': [{'id': 1, 'name': 'Hammer', 'price': 12.5, 'category_id': 3, 'category': {'id': 3, 'name': 'Tools'}}]}
    assert memory.api.record('GET', '/api/products', None, products, 200, 'page load: /') == ['category', 'product']
    memory.api.record('GET', '/api/products', None, {'data': [{'id': 2, 'name': 'Saw', 'price': None, 'in_stock': True}]}, 200, 'page load: /')
    memory.api.record(
        'POST',
        '/api/login',
        body_of('email=me%40example.com&password=Secret-1'),
        {'message': 'Wrong email or password'},
        401,
        'component:button:sign in',
    )
    endpoint = next(e for e in memory.api.endpoints() if e['route'] == '/api/products')
    assert endpoint['response'] == {
        'data': [
            {
                'id': 'number',
                'name': 'string',
                'price': 'null|number',
                'category_id': 'number',
                'category': {'id': 'number', 'name': 'string'},
                'in_stock': 'boolean',
            }
        ]
    }
    login = next(e for e in memory.api.endpoints() if e['route'] == '/api/login')
    assert login['request'] == {'email': 'string', 'password': 'string'} and login['response'] is None, 'an error answer is about the error'
    assert login['statuses'] == {'401': 1} and login['called_by'] == ['component:button:sign in']
    product = next(e for e in memory.api.entities() if e['name'] == 'product')
    assert product['refs'] == {'category_id': 'category'} and 'in_stock' in product['fields']
    assert 'Secret-1' not in json.dumps([memory.api.endpoints(), memory.api.entities()]), 'shapes, never values'
    assert resource_of('/api/categories/{id}') == 'category'
    assert [resource_of(r) for r in ('/categories/tree', '/users/me', '/products/{id}/related', '/api/register')] == [
        'category',
        'user',
        'product',
        'register',
    ]
    memory.close()


def test_a_flow_the_site_accepted_is_repeated_once_and_what_the_second_run_said_is_kept(tmp_path):
    from qa_agents.learning_agent.knowledge import claims
    from qa_agents.learning_agent.understanding.experiments import REPEAT

    memory = LearningMemory(tmp_path, 'site')
    book, register = _worked(memory, 'Book seat'), _worked(memory, 'Register')
    memory.test_data.mark_creating('component:button:Register')
    _ran(memory, register, {'email': 'me@example.com'}, ['POST /api/register 201'])
    _ran(memory, book, {'note': 'Hello'}, ['POST /api/bookings 201'])
    plan = memory.experiments.plan(set())
    assert [(kind, flow.goal) for kind, flow in plan] == [(REPEAT, 'Book seat'), (REPEAT, 'Book seat')], (
        'a sign-up gets new values, so it is no repeat'
    )
    for reply in ('Seat booked', 'You already have that seat'):
        memory.observations.record(book, {'note': 'Hello'}, set(), set(), '/', [reply], '', ['POST /api/bookings 201'], 'worked', None)
    memory.experiments.record(REPEAT, book, 'worked')
    assert [kind for kind, _ in memory.experiments.plan(set()) if kind == REPEAT] == [], 'once per flow'
    said = [c['claim'] for c in claims(memory) if c['type'] == 'behaviour']
    assert said == ['Doing Book seat twice in a row: first "Seat booked", then "You already have that seat"']
    assert 'Experiment: Book seat, run twice in a row: worked' in memory.site_summary()
    memory.close()


def test_the_first_flow_on_a_new_kind_of_component_comes_before_a_more_important_ordinary_one(tmp_path):
    from qa_agents.learning_agent.next_step_decider import RUN_FLOW, decide_next_step

    memory = LearningMemory(tmp_path, 'site')
    memory.remember_page_meaning('http://x/', 'Workshops')
    memory.see_page(
        'http://x/',
        'Workshops',
        [
            {'tag_name': 'button', 'ax_name': 'Pottery', 'role': 'tab'},
            {'tag_name': 'button', 'ax_name': 'Notes'},
            {'tag_name': 'button', 'ax_name': 'Done'},
            {'tag_name': 'a', 'ax_name': 'Sign in', 'attributes': {'href': '/signin'}},
        ],
    )
    memory.widgets.see('http://x/', [{'kind': 'tabs', 'name': 'Crafts', 'members': ['Woodworking', 'Pottery']}], [])
    memory.see_page('http://x/signin', 'Sign in', [])
    step = lambda name, tag='button': {'component': f'component:{tag}:{name.lower()}:', 'name': name, 'value': ''}
    memory.add_flow('http://x/', 'Open the Pottery tab of Crafts', 3, [step('Pottery')], 'structure', 'changes_content')
    memory.add_flow('http://x/', 'Read the notes', 4, [step('Notes')], 'llm')
    memory.add_flow(
        'http://x/', 'Navigate to the sign-in page', 5, [{'component': 'component:a:sign in:/signin', 'name': 'Sign in', 'value': ''}], 'llm'
    )
    memory.add_flow('http://x/', 'Something done before', 2, [step('Done')], 'llm')
    memory.finish_flow(next(f for f in memory.flows() if f.goal == 'Something done before'), 'done', 'ok', verdict='worked')
    memory.finish_run()
    order = []
    for _ in range(3):
        chosen = decide_next_step(memory, 'http://x/', [], set(), set())
        assert chosen.kind == RUN_FLOW
        order.append(chosen.flow.goal)
        memory.finish_flow(chosen.flow, 'done', 'ok', verdict='worked')
    assert order == ['Open the Pottery tab of Crafts', 'Read the notes', 'Navigate to the sign-in page'], order
    assert memory.coverage()['component_kinds_tried'] >= 2
    memory.close()


def test_a_table_cell_is_not_a_control_to_try():
    from qa_agents.learning_agent.browser_actions_kinds import is_plain_text

    assert is_plain_text({'tag_name': 'td', 'role': 'cell', 'ax_name': 'Mon 18:00', 'attributes': {}})
    assert not is_plain_text({'tag_name': 'td', 'role': 'cell', 'attributes': {'onclick': 'open()'}}), 'a handler says it acts'
    assert not is_plain_text({'tag_name': 'button', 'ax_name': 'Book'})
    assert not is_plain_text({'tag_name': 'div', 'role': 'button', 'ax_name': 'Menu'})


def test_discovery_interaction_and_confidence_are_measured_apart(tmp_path):
    from qa_agents.learning_agent.accuracy_score import score_learning
    from qa_agents.learning_agent.tests.sector_sites import AnswerKey

    memory = LearningMemory(tmp_path, 'site')
    memory.see_page(
        'http://x/', 'Home', [{'tag_name': 'a', 'ax_name': 'Help', 'attributes': {'href': '/help'}}, {'tag_name': 'button', 'ax_name': 'Add'}]
    )
    register, sign_in = _worked(memory, 'Register'), _worked(memory, 'Sign in')
    _ran(memory, register, {'email': 'me@example.com'}, ['POST /register 201'])
    _ran(memory, sign_in, {'email': 'me@example.com'}, ['POST /login 200'])
    _ran(memory, sign_in, {'email': 'me@example.com'}, ['POST /login 200'])
    score = score_learning(memory, AnswerKey(['/'], [], [], {}, {}), set())
    assert score['discovery'] == 50.0, '/ opened, /help only known'
    assert score['interaction'] == 0.0, 'nothing was clicked through the browser here'
    assert 0 < score['confidence'] < 100, 'what held twice is observed; what was seen once is not yet'
    memory.close()


def test_experiments_over_their_share_of_a_visit_wait_but_a_started_journey_or_repeat_finishes(tmp_path):
    from qa_agents.learning_agent.learning_agent import JOURNEY
    from qa_agents.learning_agent.llm_advisor import LlmAdvisor
    from qa_agents.learning_agent.understanding.experiments import COLD, REPEAT

    memory = LearningMemory(tmp_path, 'site')
    book, sign_in, cart = _worked(memory, 'Book'), _worked(memory, 'Sign in'), _worked(memory, 'Cart')
    agent = LearningAgent(FakeBrowser([]), memory, LlmAdvisor(None, memory), 'http://x/')
    agent.experiment_queue = [(REPEAT, book), (COLD, cart), (JOURNEY, sign_in)]
    agent.checking_budget, agent.checking_spent, agent.last_experiment = 10, 4, None
    agent._leave_checks_over_budget()
    assert len(agent.experiment_queue) == 3, 'within its share, nothing waits'
    agent.checking_spent, agent.last_experiment = 10, (REPEAT, book.id)
    agent._leave_checks_over_budget()
    assert [k for k, _ in agent.experiment_queue] == [REPEAT, JOURNEY], 'the repeat begun and the journey go ahead; the cold run waits'
    memory.close()


def test_two_ways_the_llm_words_one_sign_in_are_one_check(tmp_path):
    from qa_agents.learning_agent.next_step_decider import RUN_FLOW, decide_next_step

    memory = LearningMemory(tmp_path, 'site')
    memory.remember_page_meaning('http://x/signin', 'Sign in')
    form = lambda email: [
        {'component': 'email', 'name': 'Email', 'value': email},
        {'component': 'pw', 'name': 'Password', 'value': ''},
        {'component': 'component:button:sign in', 'name': 'Sign in', 'value': ''},
    ]
    memory.add_flow('http://x/signin', 'Log in with the demo account', 5, form('demo@x.test'), 'llm')
    memory.add_flow('http://x/signin', 'Sign in with the new account', 5, form('me@x.test'), 'llm')
    memory.add_flow('http://x/signin', 'Leave Email empty and use Sign in', 3, form(''), 'structure', 'shows_message', 'negative', 'error')
    memory.finish_flow(next(f for f in memory.flows() if f.goal == 'Log in with the demo account'), 'done', 'ok', verdict='worked')
    memory.finish_run()
    chosen = decide_next_step(memory, 'http://x/signin', [], set(), set())
    assert chosen.kind == RUN_FLOW and chosen.flow.goal == 'Leave Email empty and use Sign in', 'the 2nd wording of one sign-in waits'
    memory.close()


def test_the_page_prompt_names_the_sites_pages_and_whether_an_account_exists(tmp_path):
    from qa_agents.learning_agent.context_builder import ContextBuilder

    memory = LearningMemory(tmp_path, 'site')
    for url in ('http://x/', 'http://x/signin', 'http://x/workshops'):
        memory.see_page(url, 'Page', [])
    builder = ContextBuilder(memory, has_login=True)
    assert 'Pages this site has: /, /signin, /workshops' in builder.known_about_site('http://x/', [])
    assert 'No test account exists yet' in builder.session_so_far()
    memory.test_data.mark_creating('form')
    memory.test_data.made('register', 'form', {'email': 'me@example.com', 'password': 'pw'})
    assert 'A test account exists' in builder.session_so_far()
    memory.close()


def test_a_given_login_is_told_to_the_llm_instead_of_asking_for_a_sign_up_first(tmp_path):
    from qa_agents.learning_agent.context_builder import ContextBuilder

    memory = LearningMemory(tmp_path, 'site')
    told = ContextBuilder(memory, has_login=True, given_login=True).session_so_far()
    assert 'A test login for this site was given' in told and 'No test account exists yet' not in told
    memory.close()
