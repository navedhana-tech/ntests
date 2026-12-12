"""Operations are modelled from what the agent saw, and test cases are designed from them by technique, each expected result
named by its source: the field's HTML, what the site said, or the requirements."""

from __future__ import annotations

from qa_agents.functional.cases import CONFIRMABLE, REVIEW, TYPED, build_cases
from qa_agents.functional.runner import FAILED, INCONCLUSIVE, PASSED, _against_oracle
from qa_agents.learning_agent.knowledge import KnowledgePackage, export
from qa_agents.learning_agent.learning_memory import LearningMemory, flow_id_of

NAME = {'tag_name': 'input', 'ax_name': 'Name', 'attributes': {'id': 'name', 'type': 'text', 'required': '', 'maxlength': '30'}, 'scope': 'save'}
CODE = {'tag_name': 'input', 'ax_name': 'Code', 'attributes': {'id': 'code', 'type': 'text', 'minlength': '3'}, 'scope': 'save'}
AGE = {'tag_name': 'input', 'ax_name': 'Age', 'attributes': {'id': 'age', 'type': 'number', 'min': '18', 'max': '99'}, 'scope': 'save'}
SAVE = {'tag_name': 'button', 'ax_name': 'Save', 'attributes': {'id': 'save', 'type': 'submit'}}
QUERY = {'tag_name': 'input', 'ax_name': 'Employee name', 'attributes': {'id': 'q', 'type': 'search'}, 'scope': 'search'}
SEARCH = {'tag_name': 'button', 'ax_name': 'Search', 'attributes': {'id': 'search', 'type': 'submit'}}
ID = {c['ax_name']: f"component:{c['tag_name']}:#{c['attributes']['id']}" + (f"@{c['scope']}" if c.get('scope') else '') for c in (NAME, CODE, AGE, SAVE, QUERY, SEARCH)}


def _site(tmp_path, read_back_seen=True, answer=None, search_calls=()):
    """An admin site: add an employee on /employees/add, the list on /employees shows them and has a search."""
    memory = LearningMemory(tmp_path, 'site')
    memory.see_page('http://x/employees/add', 'Add', [NAME, CODE, AGE, SAVE])
    memory.see_page('http://x/employees', 'Employees', [QUERY, SEARCH])
    steps = [{'component': ID[n], 'name': n, 'value': ''} for n in ('Name', 'Code', 'Age', 'Save')]
    memory.add_flow('http://x/employees/add', 'Fill in Name, Code, Age and use Save', 1, steps, 'structure', 'shows_message', 'normal')
    memory.add_flow('http://x/employees', 'Fill in Employee name and use Search', 1,
                    [{'component': ID['Employee name'], 'name': 'Employee name', 'value': ''}, {'component': ID['Search'], 'name': 'Search', 'value': ''}],
                    'structure', 'changes_content', 'normal')
    add, search = sorted(memory.flows(), key=lambda f: f.page != '/employees/add')
    for flow, calls in ((add, ['POST /api/employees 201']), (search, list(search_calls))):
        memory.finish_flow(flow, 'done', 'ok', verdict='worked')
        for _ in range(2):
            memory.observations.record(flow, {ID['Name']: 'Asha Rao 7'} if flow is add else {}, set(), set(), flow.page, ['Saved'], 'success', calls, 'worked', None)
    memory.api.record('GET', '/api/employees', None, answer or [{'id': 1, 'name': 'Asha Rao 7'}], 200, 'page load: /employees')
    memory.field_rules.learn(ID['Code'], ID['Save'], [('max_length', '8')], 'message')
    if read_back_seen:
        memory.observations.follow_values('/employees', 'Asha Rao 7 | Sales')
    package = KnowledgePackage(export(memory, tmp_path / 'knowledge'))
    memory.close()
    return package, add, search


def test_a_beacon_the_network_sends_after_a_click_is_not_what_the_form_sent(tmp_path):
    package, _, _ = _site(tmp_path, search_calls=['POST /cdn-cgi/rum 204'])
    search = next(op for op in package.read('behaviour/operations.json') if op['name'] == 'Search')
    assert search['kind'] == 'search' and search['submit']['request'] == ''


def test_a_form_becomes_an_operation_with_its_fields_request_and_where_it_shows(tmp_path):
    package, add, _ = _site(tmp_path)
    operations = {op['name']: op for op in package.read('behaviour/operations.json')}
    save = operations['Save']
    assert save['kind'] == 'create' and save['entity'] == 'employee' and save['submit']['request'] == 'POST /api/employees'
    name, code, age = save['fields']
    assert name['required'] and name['maxlength'] == '30' and name['from']['html'] == ['maxlength', 'required']
    assert code['minlength'] == '3' and code['rules'] == [['max_length', '8']] and code['from']['site'] == ['max_length']
    assert (age['min'], age['max']) == ('18', '99')
    assert {p for place in save['shows_in'] for p in place['pages']} == {'/employees'}
    assert save['success']['statuses'] == ['201'] and save['flows']['normal'] == [add.id]
    assert operations['Search']['kind'] == 'search', 'it worked and sent no write'


def test_cases_are_designed_by_technique_with_expectations_from_what_the_site_declares(tmp_path):
    package, add, _ = _site(tmp_path)
    cases = build_cases(package)
    designed = {c.title: c for c in cases if c.technique}
    required = designed['Required: Leave Name empty and use Save']
    assert required.oracle == {'refused': True} and required.weight == CONFIRMABLE, 'declared, so a bug even on the first visit'
    assert "the field's HTML" in required.expected
    plan = required.plans[0]
    assert required.flows == [plan['id']] == [flow_id_of(plan['url'], plan['steps'])]
    assert ID['Name'] not in [s['component'] for s in plan['steps']], 'left out, so the runner leaves it empty'
    assert 'Boundary: Enter 2 characters in Code (fewest 3) and use Save' in designed
    assert designed['Boundary: Enter 9 characters in Code (most 8) and use Save'].expected.endswith('what the site said before')
    assert 'Boundary: Enter 31 characters in Name (most 30) and use Save' not in designed, "HTML's maxlength stops the typing itself"
    assert designed['Boundary: Enter 30 characters in Name (most 30) and use Save'].weight == REVIEW, 'other fields may be taken already'
    assert {'Boundary: Enter 17 in Age (min 18) and use Save', 'Boundary: Enter 100 in Age (max 99) and use Save'} <= set(designed)
    saved = next(c for c in cases if c.technique == 'positive')
    assert saved.oracle == {'reads_back': ['http://x/employees']} and saved.flows == [add.id] and saved.weight == CONFIRMABLE
    found = next(c for c in cases if c.technique == 'workflow')
    assert found.flows[:-1] == [add.id] and found.plans[0]['steps'][0]['value'] == TYPED and found.oracle == {'shows_values_of': add.id}


def test_a_result_only_a_paged_answer_suggests_shows_somewhere_asks_for_review(tmp_path):
    package, _, _ = _site(tmp_path / 'paged', read_back_seen=False, answer={'page': 1, 'next': '/api/employees?page=2', 'items': [{'id': 1, 'name': 'A'}]})
    saved = next(c for c in build_cases(package) if c.technique == 'positive')
    assert saved.weight == REVIEW, 'a paged list may not show a new one first'
    package, _, _ = _site(tmp_path / 'whole', read_back_seen=False)
    saved = next(c for c in build_cases(package) if c.technique == 'positive')
    assert saved.weight == CONFIRMABLE, 'a page loading every such record must show the new one, from the first visit'


def test_requirements_add_what_the_site_never_declares(tmp_path):
    package, _, _ = _site(tmp_path)
    cases = build_cases(package, requirements={'save': {'age': {'required': True}}})
    required = next(c for c in cases if c.title == 'Required: Leave Age empty and use Save')
    assert required.expected.endswith('by the requirements')


def test_a_saved_record_must_read_back_where_such_records_show():
    case = build_cases.__globals__['TestCase'](kind='feature', title='t', flows=['a'], oracle={'reads_back': ['http://x/list']}, expected='')
    last = {'flow': 'a', 'verdict': 'worked', 'reply': ['Saved'], 'tone': 'success', 'typed': {'name': 'Asha Rao 7'}, 'calls': [], 'went_to': '', 'page': ''}
    shown = lambda text: _against_oracle(case, [last], last, None, None, {'read_back': {'http://x/list': text}})[0]
    assert shown('Asha Rao 7 | Sales') == PASSED
    assert shown('Nobody here') == FAILED, 'it said "Saved", but the record never showed: a bug the page tone would hide'
    assert _against_oracle(case, [{**last, 'typed': {'n': 'ab'}}], {**last, 'typed': {'n': 'ab'}}, None, None, {})[0] == INCONCLUSIVE


def test_a_designed_flow_joins_the_test_runs_memory_and_types_what_the_flow_before_it_typed(tmp_path):
    import asyncio
    from types import SimpleNamespace

    from qa_agents.functional.runner import run_case

    package, add, search = _site(tmp_path / 'site')
    case = next(c for c in build_cases(package) if c.technique == 'workflow')
    memory = LearningMemory(tmp_path / 'run', 'site')
    for flow in (add, search):
        memory.add_flow(flow.url, flow.goal, 1, flow.steps, 'structure', flow.expect, flow.intent)
    ran = []

    class Agent:
        async def run_flows(self, ids, open_start=True):
            for flow in (f for f in memory.flows() if f.id in ids):
                ran.append(flow)
                typed = {s['component']: s['value'] for s in flow.steps if s.get('value')} or {ID['Name']: 'Asha Rao 7'}
                memory.observations.record(flow, typed, set(), set(), flow.page, [], 'success', [], 'worked', None)

    class Browser:
        url = 'http://x/employees'

        def signals(self):
            return {'network': []}

        async def open_url(self, url):
            self.url = url

        async def current_url(self):
            return self.url

        async def settle(self):
            pass

        async def read_page(self):
            return SimpleNamespace(url=self.url, text='Asha Rao 7 | Sales' if len(ran) > 1 else '', items=[], widgets=[], errors=[], controls=[])

    async def start():
        async def close():
            pass
        return Agent(), Browser(), close

    done = asyncio.run(run_case(case, memory, 'http://x/', start))
    assert [f.goal for f in ran] == [add.goal, case.plans[0]['goal']]
    assert ran[-1].steps[0]['value'] == 'Asha Rao 7', 'the search typed what the record was made with'
    assert done.status == PASSED, done.actual
    memory.close()


def test_a_value_typed_before_proves_nothing_when_a_new_one_is_missing():
    """The name is planned the same each time, so it shows for a record made earlier; the fresh email is this record's own."""
    case = build_cases.__globals__['TestCase'](kind='feature', title='t', flows=['a'], oracle={'reads_back': ['http://x/list']}, expected='')
    last = {'flow': 'a', 'verdict': 'worked', 'reply': [], 'tone': 'success', 'typed': {'name': 'Alice Johnson', 'email': 'alice+r3@example.com'},
            'calls': [], 'went_to': '', 'page': ''}
    judged = lambda before: _against_oracle(case, [last], last, None, None, {'read_back': {'http://x/list': 'Alice Johnson alice@example.com'}, 'typed_before': before})[0]
    assert judged({'Alice Johnson'}) == FAILED and judged(set()) == PASSED


def test_an_add_is_counted_where_the_list_is_whole_or_states_its_total(tmp_path):
    from qa_agents.functional.cases import listing
    from qa_agents.functional.runner import count_of
    assert listing([{'id': 'number'}]) == ('', '')
    assert listing({'total': 'number', 'staff': [{'id': 'number'}]}) == ('staff', 'total')
    assert listing({'page': 'number', 'items': [{'id': 'number'}]}) is None, 'paged with no count: its size is not shown'
    assert listing({'page': 'number', 'count': 'number', 'items': [{'id': 'number'}]}) == ('items', 'count')
    assert count_of({'total': 3, 'staff': [{}, {}, {}, {}]}, {'items': 'staff', 'total': 'total'}) == 3
    assert count_of([{}, {}], {'items': '', 'total': ''}) == 2
    package, add, _ = _site(tmp_path)
    counted = next(c for c in build_cases(package) if c.title.startswith('Counted:'))
    assert counted.oracle == {'counts': {'endpoint': 'GET /api/employees', 'items': '', 'total': ''}} and counted.flows == [add.id]
    last = {'flow': 'a', 'verdict': 'worked', 'reply': ['Saved'], 'tone': 'success', 'typed': {}, 'calls': [], 'went_to': '', 'page': ''}
    judged = lambda before, after: _against_oracle(counted, [last], last, None, None, {'count_before': before, 'count_after': after})
    assert judged(3, 4)[0] == PASSED and judged(3, 3)[0] == FAILED and judged(None, 4)[0] == INCONCLUSIVE
    assert 'went from 3 to 3' in judged(3, 3)[1]
