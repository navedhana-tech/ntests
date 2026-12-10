"""The Project manager: requirements into a test plan, by the model or by the rules, questions, edits and sign off."""

import json
import queue
import shutil
import sys
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from ntests import manager, paths
from ntests.models import ProjectInput
from ntests.runner import Ended, PlanEnded
from ntests.store import Store

DEV = Path(__file__).resolve().parents[2] / 'dev'
REQUIREMENTS = """Checkout:
- A shopper can add a product to the cart and check out with a saved address
- The contact form sends a message
- Every page meets WCAG AA
- Users can log in and see their orders
- Login is not open to brute force attacks
"""


def test_the_rules_read_requirements_one_per_line():
    assert manager.split(REQUIREMENTS)[0].startswith('A shopper'), 'headings and bullets are left out'
    assert len(manager.split(REQUIREMENTS)) == 5
    assert len(manager.split('x' * 30 + '. ' + ('A long requirement sentence. ' * 10))) > 1, 'a long paragraph splits by sentence'
    assert [manager.kind_of(t) for t in manager.split(REQUIREMENTS)] == ['functional', 'functional', 'accessibility', 'functional', 'security']
    assert manager.needs_of('The contact form sends a message') == ['forms']
    assert manager.needs_of('Users can log in and see their orders') == ['login'], 'seeing orders sends nothing'
    assert manager.needs_of('A shopper can place an order') == ['forms']
    assert manager.needs_of('Products can be sorted in descending order') == [], 'an order of things is no order placed'
    assert manager.needs_of('Registered users see invoices') == [] and manager.needs_of('A visitor can register a new account') == ['forms']
    listed = 'Release 2.4 acceptance criteria\n- Search finds products\n- The cart keeps items\nThanks, the client team'
    assert manager.split(listed) == ['Search finds products', 'The cart keeps items'], 'a list: the lines around it are not requirements'


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv('NTESTS_HOME', str(tmp_path))
    monkeypatch.setenv('NTESTS_FAKE_DELAY', '0.01')
    store = Store(paths.app_db())
    settings = store.settings()
    settings.agent_dir, settings.python, settings.llm_url = str(DEV / 'fake-agent'), sys.executable, 'http://127.0.0.1:9/v1'
    store.save_settings(settings)
    project = store.create_project(ProjectInput(name='Shop', url='https://shop.test/', environment='staging'))
    yield store, project
    store.close()


def test_without_a_model_the_rules_plan_it_and_say_so(home):
    store, project = home
    plan = manager.plan_tests(store, project, REQUIREMENTS)
    assert plan.source == 'rules' and "didn't answer" in plan.said
    by = {r.kind: r for r in plan.requirements}
    assert by['functional'].agent == 'functional' and not by['functional'].partial
    assert by['accessibility'].agent == 'accessibility' and not by['accessibility'].partial, 'the Accessibility auditor takes it'
    assert by['security'].agent == 'security' and not by['security'].open_role
    assert [q.about for q in plan.questions] == ['forms', 'login']
    assert store.latest_test_plan(project.id).id == plan.id
    with pytest.raises(Exception, match='Write or paste'):
        manager.plan_tests(store, project, '  ')


class _Model(BaseHTTPRequestHandler):
    answer = ''

    def do_POST(self):
        self.rfile.read(int(self.headers['Content-Length']))
        body = json.dumps({'choices': [{'message': {'content': _Model.answer}}]}).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


@pytest.fixture
def model():
    server = HTTPServer(('127.0.0.1', 0), _Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f'http://127.0.0.1:{server.server_port}/v1'
    server.shutdown()


def test_the_models_reading_is_checked_before_it_is_used(model):
    _Model.answer = '<think>hmm</think> Sure: {"requirements": [{"text": "Search finds products", "kind": "made-up", "passing": "Results show"},' \
                    ' {"text": "x"}, {"kind": "speed"}, {"text": "Pages load fast", "kind": "speed"}]}'
    read = manager._ask_model(model, 'whatever')
    assert [(r['text'], r['kind'], r['passing']) for r in read] == [('Search finds products', 'functional', 'Results show'), ('Pages load fast', 'speed', '')]
    _Model.answer = 'I cannot help with that'
    assert manager._ask_model(model, 'whatever') is None
    assert manager._ask_model('http://127.0.0.1:9/v1', 'whatever') is None


def test_the_model_reads_a_word_match_against_passes_when_before_it_passes(model, monkeypatch):
    from types import SimpleNamespace
    from ntests.events import Event
    from ntests.models import Requirement
    r = Requirement('R1', 'Searching for a product shows matching results', 'functional', 'functional', passing='The results match the words searched')
    monkeypatch.setattr(manager, 'events_of', lambda run: [Event('flow_started', 'workflow: Sort the search results by price'),
                                                           Event('flow_result', 'sorted from high to low', verdict='worked')])
    monkeypatch.setattr(manager.findings, 'of_events', lambda agent, events: [])
    run = SimpleNamespace(id='run1', agent_id='functional', status='completed', summary='')
    judged = lambda: manager._from_run(r, run, manager.words(r.text), {}, lambda r, worked: manager._check(model, r, worked))

    _Model.answer = '{"shows": false, "why": "Sorting the results is not searching"}'
    r.status, r.evidence = judged()
    assert r.status == 'blocked' and r.evidence[0].text == "What they tried doesn't show it passes: Sorting the results is not searching."
    assert r.evidence[1].text == 'Worked: Sort the search results by price' and manager._unreached(r), 'mapped and tried again, like one not reached'
    _Model.answer = '{"shows": true, "why": "The results were searched and sorted."}'
    status, evidence = judged()
    assert status == 'passed' and evidence[-1].text == 'Checked against "passes when": The results were searched and sorted.'
    _Model.answer = 'no idea'
    assert judged() == ('passed', [evidence[0]]), "the word match stands when the model can't say"

    monkeypatch.setattr(manager, 'events_of', lambda run: [Event('flow_started', 'workflow: Search for a product by name'),
                                                           Event('flow_result', 'shows Tape Measure 5m; page errors: HTTP 401', verdict='did_not_work')])
    _Model.answer = '{"shows": true, "why": "Only tape products came back; the 401 is another request"}'
    status, evidence = judged()
    assert status == 'blocked' and evidence[0].text.startswith('Marked as not working, but what the tester saw looks like it passes')
    _Model.answer = '{"shows": false, "why": "Nothing came back"}'
    assert judged()[0] == 'failed', 'the tester and the model agree: it failed'

    monkeypatch.setattr(manager, 'events_of', lambda run: [Event('flow_started', 'workflow: Search for a product by name'),
                                                           Event('flow_result', "entered 'tape' | shows Tape Measure 5m", verdict='unclear')])
    _Model.answer = '{"shows": true, "why": "Only tape products came back for tape"}'
    status, evidence = judged()
    assert status == 'passed' and evidence[0].text.startswith("The tester couldn't tell") and "entered 'tape'" in evidence[1].text
    _Model.answer = '{"shows": false, "why": "It entered nothing"}'
    r.status, r.evidence = judged()
    assert r.status == 'blocked' and manager._unreached(r), 'unclear, and nothing it saw shows it: mapped and tried again'
    _Model.answer = 'no idea'
    r.status, r.evidence = judged()
    assert r.status == 'blocked' and not manager._unreached(r), 'unclear, and nobody could say more'


def test_the_model_reads_every_matching_flow_closest_first(monkeypatch):
    from types import SimpleNamespace
    from ntests.events import Event
    from ntests.models import Requirement
    r = Requirement('R1', 'Products can be sorted by price from high to low', 'functional', 'functional', passing='Most expensive first')
    monkeypatch.setattr(manager, 'events_of', lambda run: [
        Event('flow_started', 'Verify that sorting products by price from high to low works'), Event('flow_result', "used sort, Search; entered 'Test'", verdict='worked'),
        Event('flow_started', 'Sort the tools by price'), Event('flow_result', "used Sort products; entered 'Price (High - Low)'", verdict='worked')])
    monkeypatch.setattr(manager.findings, 'of_events', lambda agent, events: [])
    seen = []
    run = SimpleNamespace(id='run1', agent_id='functional', status='completed', summary='')
    manager._from_run(r, run, manager.words(r.text), {}, lambda r, worked: seen.extend(f for f, _, _ in worked) or (True, 'Sorted.'))
    assert seen == ['Verify that sorting products by price from high to low works', 'Sort the tools by price'], \
        'the one that really sorted scores lower on words, and the model still reads it'


def test_a_pass_stands_when_a_later_work_order_only_could_not_show_it(monkeypatch):
    from types import SimpleNamespace
    from ntests.models import Evidence, Requirement
    r = Requirement('R1', 'Products can be sorted by price', 'functional', 'functional')
    runs = [SimpleNamespace(id=i, agent_id='functional', status='completed', summary='') for i in ('first', 'retest-for-R2')]
    said = {'first': ('passed', [Evidence('Worked: Sort by price', 'first')]), 'retest-for-R2': ('blocked', [Evidence("doesn't show it", 'retest-for-R2')])}
    monkeypatch.setattr(manager, '_from_run', lambda r, run, want, found, check=None: said[run.id])
    assert manager._judge(r, runs, {})[0] == 'passed', 'the follow-up was for another requirement'
    said['retest-for-R2'] = ('failed', [Evidence("Didn't work: Sort by price", 'retest-for-R2')])
    assert manager._judge(r, runs, {})[0] == 'failed', 'a later fail still counts'


def test_the_flows_are_read_one_at_a_time_and_one_that_shows_it_is_enough(monkeypatch):
    from ntests.models import Requirement
    r = Requirement('R1', 'Products can be sorted by price', 'functional', 'functional', passing='Most expensive first')
    answers = {'junk': (False, 'It searched for Test.'), 'real': (True, 'It chose Price (High - Low).'), 'silent': None}
    asked = []
    monkeypatch.setattr(manager, '_check_one', lambda url, r, flow: asked.append(flow[0]) or answers[flow[0]])
    assert manager._check('u', r, [('junk', 'worked', ''), ('real', 'worked', ''), ('junk', 'worked', '')]) == (*answers['real'], 'real')
    assert asked == ['junk', 'real'], 'stops at the first that shows it'
    assert manager._check('u', r, [('silent', 'worked', ''), ('junk', 'worked', '')]) == answers['junk']
    assert manager._check('u', r, [('silent', 'worked', '')]) is None


def test_the_model_takes_a_second_look_at_what_worked_but_shares_one_word(monkeypatch):
    from types import SimpleNamespace
    from ntests.events import Event
    from ntests.models import Requirement
    r = Requirement('R2', 'When a user enters a search term, the system displays only the products that match it', 'functional', 'functional',
                    passing='Only matching products are shown')
    monkeypatch.setattr(manager, 'events_of', lambda run: [
        Event('flow_started', 'validation: Refuses: Use Search with nothing filled in'), Event('flow_result', 'nothing visible', verdict='worked'),
        *[e for kind in ('Hand Tools', 'Power Tools', 'Other', 'Price', 'Brand') for e in (  # share only "search", did nothing to it
            Event('flow_started', f'feature: Works: Filter the search by {kind}'), Event('flow_result', f'used {kind}; entered nothing', verdict='worked'))],
        Event('flow_started', 'feature: Works: Search for a specific power tool to see if results appear'),
        Event('flow_result', "used Search; entered 'Drill' | 4 products found for 'Drill'", verdict='worked'),
        Event('flow_started', 'Open the cart'), Event('flow_result', 'goes to cart', verdict='worked')])
    monkeypatch.setattr(manager.findings, 'of_events', lambda agent, events: [])
    run = SimpleNamespace(id='run1', agent_id='functional', status='completed', summary='')
    asked = []
    check = lambda r, flows: asked.extend(f for f, _, _ in flows) or (True, 'Only drills came back for Drill.', flows[0][0])
    assert manager._from_words(r, run, manager.words(r.text), {}, check) is None, 'one shared word: the words alone say nothing'
    status, evidence = manager._from_run(r, run, manager.words(r.text), {}, check)
    assert status == 'passed' and evidence[0].text == 'Worked: Search for a specific power tool to see if results appear'
    assert asked[0] == 'feature: Works: Search for a specific power tool to see if results appear', 'what it did ranks it first, not the filters'
    assert len(asked) == manager.CHECK_FLOWS and not any('Refuses' in a or 'cart' in a for a in asked), 'not a refusal check, not the cart'
    assert manager._from_run(r, run, manager.words(r.text), {}, lambda r, flows: (False, 'No.')) is None, "only the model's yes counts"


def test_a_testers_case_result_outranks_the_flow_it_replays():
    from ntests.events import Event
    events = [Event('flow_started', 'feature: Works: Search for a product'), Event('flow_started', 'Search for a product'),
              Event('flow_result', "entered 'tape' | reveals Tape Measure 5m", verdict='did_not_work'),
              Event('flow_result', 'did not work: Chisels (expected only from what the LLM inferred: review, not a bug)', verdict='unclear'),
              Event('flow_started', 'Open the cart'), Event('flow_result', 'goes to cart', verdict='worked'),
              Event('flow_started', 'feature: Works: Sort by price'), Event('flow_started', 'Sort by price'),
              Event('flow_result', 'value entered', verdict='worked')]  # the line ended before the case said its result
    assert manager._flows(events) == [
        ('feature: Works: Search for a product', 'unclear', "did not work: Chisels (expected only from what the LLM inferred: review, not a bug) | entered 'tape' | reveals Tape Measure 5m"),
        ('Open the cart', 'worked', 'goes to cart'),  # a Site analyst's flow, with no case around it
        ('feature: Works: Sort by price', 'worked', 'value entered')]
    assert manager._name('feature: Works: Search for a product.') == 'Search for a product'


def test_a_contractor_hired_under_an_open_role_takes_its_requirements(home):
    store, project = home
    installed = paths.agents_dir() / 'example-checker'
    installed.mkdir(parents=True)
    for file in ('agent.json', 'check.py'):
        shutil.copy(DEV / 'example-agent' / file, installed / file)
    plan = manager.plan_tests(store, project, 'Every page meets WCAG AA')
    assert (plan.requirements[0].agent, plan.requirements[0].partial) == ('example-checker', False)


def test_a_person_edits_the_draft_and_answers(home):
    store, project = home
    plan = manager.plan_tests(store, project, REQUIREMENTS)
    edited = replace(plan, requirements=[replace(r) for r in plan.requirements], questions=[replace(q) for q in plan.questions])
    edited.requirements[0].agent = ''  # left out of the work
    edited.requirements[2].kind = 'functional'  # another kind: the rules reassign it
    edited.requirements[4].text = ''  # removed
    edited.questions[0].answer = 'yes'
    got = manager.update(store, edited)
    assert len(got.requirements) == 4 and got.requirements[0].agent == '' and got.requirements[0].note.startswith('You left')
    assert got.requirements[2].agent == 'functional' and not got.requirements[2].partial
    assert [(q.about, q.answer) for q in got.questions] == [('forms', 'yes'), ('login', '')]
    edited.questions[1].answer = 'sure'
    with pytest.raises(Exception, match='No such answer'):
        manager.update(store, edited)
    edited.questions[1].answer = ''
    edited.requirements[1].agent = 'nobody'
    with pytest.raises(Exception, match='no staff member'):
        manager.update(store, edited)


def test_sign_off_starts_the_staff_in_order_after_the_questions(home, monkeypatch):
    store, project = home
    settings = store.settings()
    settings.default_visits = 1  # the fake learner breaks a flow from its second visit on; here only the tester does
    settings.disabled_agents = ['accessibility', 'speed', 'visual', 'security', 'compatibility', 'mobile', 'localization']  # switched off: the analyst covers a11y partly, security nobody
    store.save_settings(settings)
    monkeypatch.setenv('NTESTS_FAKE_BREAK', 'register')
    plan = manager.plan_tests(store, project, REQUIREMENTS.replace('The contact form sends a message', 'A visitor can register a new account'))
    with pytest.raises(Exception, match='questions first'):
        manager.sign_off(store, paths.app_db(), plan.id, lambda u: None)
    for q in plan.questions:
        q.answer = 'yes' if q.about == 'forms' else 'later'
    plan = manager.update(store, plan)
    updates = queue.Queue()
    signed = manager.sign_off(store, paths.app_db(), plan.id, updates.put)
    assert signed.status == 'signed_off' and signed.group_id and store.project(project.id).allow_forms, 'yes to forms turned them on'
    steps = store.plan(signed.plan_id).steps
    assert [s.agent for s in steps] == ['learning', 'functional'], 'the analyst maps the site, then the tester'
    assert [s.after for s in steps] == [[], [0]], 'the built-in staff share a memory of the site: one after another'
    assert steps[1].focus.startswith('Focus on: A shopper can add a product') and 'register a new account' in steps[1].focus
    assert 'Passes when:' in steps[1].files['assignment.md'] and 'R5 (security, nobody yet)' in steps[1].files['brief.md']
    assert next(r for r in signed.requirements if 'log in' in r.text).note == 'Waits for a test login.'
    with pytest.raises(Exception, match='signed off already'):
        manager.sign_off(store, paths.app_db(), plan.id, lambda u: None)

    heard = []
    while not isinstance(update := updates.get(timeout=180), PlanEnded):
        heard.append(update)
    assert 'Requirements: ' in update.summary, 'the line ends once the Project manager has reported back'
    runs = store.group(signed.group_id)
    assert [r.agent_id for r in runs] == ['learning', 'functional', 'learning', 'functional'], \
        'the analyst mapped what the tester had nothing for, then both were tried again, once'
    hints = [u.event for u in heard if getattr(u, 'event', None) and u.event.kind == 'hint']
    assert hints and all(h.by == 'Project manager' for h in hints), 'each staff member heard their focus from the manager'
    assert (paths.runs_dir() / f'{runs[1].id}.inbox' / 'assignment.md').exists()
    done = store.test_plan(plan.id)
    status = {r.text.split()[1]: r for r in done.requirements}
    assert status['visitor'].status == 'failed' and status['visitor'].retested
    assert status['visitor'].evidence[0].text == 'It failed again when tried a second time.'
    assert any(e.finding_id for e in status['visitor'].evidence), 'a failure links its ticket'
    assert status['shopper'].status == 'blocked' and 'nothing they tried matches' in status['shopper'].evidence[0].text and status['shopper'].retested
    assert status['page'].status == 'passed' and 'Partly' in status['page'].evidence[0].text  # Every page meets WCAG AA
    assert status['can'].status == 'blocked' and status['can'].evidence[0].text == 'Waits for a test login.'  # Users can log in
    assert status['is'].status == 'not_covered'  # Login is not open to brute force
    assert done.ended_at and done.report.startswith('## Requirements (1 failed, 2 blocked, 1 passed, 1 not covered by the team)')
    assert '### Failed' in done.report and done.report.index('### Failed') < done.report.index('### Passed')
    from ntests import report
    assert report.markdown(store, store.project(project.id)).count('## Requirements') == 1, 'the export starts with it'


def test_a_job_that_ended_while_the_app_was_closed_is_judged_when_looked_at(home):
    store, project = home
    plan = manager.plan_tests(store, project, 'Every page meets WCAG AA')
    plan.status, plan.group_id, plan.signed_at = 'signed_off', 'g-gone', '2026-12-08'
    store.save_test_plan(plan)
    got = manager.catch_up(store, plan)
    assert got.requirements[0].status == 'blocked' and "didn't get to it" in got.requirements[0].evidence[0].text
    assert got.ended_at and manager.catch_up(store, got) is got


def test_steps_start_when_the_steps_they_wait_for_end(home):
    store, project = home
    from ntests import plans
    from ntests.models import Plan, RunOptions
    with pytest.raises(Exception, match='only wait for steps before it'):
        plans.check(Plan(project.id, 'x', [RunOptions(agent='learning'), RunOptions(agent='functional', after=[1])]))
    with pytest.raises(Exception, match='waits for no other step'):
        plans.check(Plan(project.id, 'x', [RunOptions(agent='learning', after=[0])]))
    line = Plan(project.id, 'x', [RunOptions(agent='a'), RunOptions(agent='b', after=[]), RunOptions(agent='c', after=[0, 1]), RunOptions(agent='d')])
    assert [plans.waits_for(line, n) for n in range(4)] == [[], [], [0, 1], [2]], 'no after: the step just before'


def test_a_flow_counts_for_a_requirement_only_when_it_is_about_it():
    want = manager.words('A visitor can successfully create a new account using the registration form.')
    assert manager._about(want, 'Sign in successfully using the test credentials') == 0, 'one shared word is not enough'
    assert manager._about(want, 'Register a new account with all required fields') == 2, 'registration and register are one'
    assert manager._about(manager.words('Products can be sorted by price'), 'Sort the products by Price (High - Low)') == 3


def test_the_manager_staffs_by_kind_and_the_projects_platform(home):
    store, project = home
    assert project.platform == 'web', 'a project is for the web unless it says otherwise'
    staff = manager._staff(store)
    web = {kind: manager.assign(kind, 'web', staff)[:3] for kind in manager.KINDS}
    assert web == {'functional': ('functional', '', False), 'journey': ('learning', '', False), 'discovery': ('learning', '', False),
                   'automation': ('playwright', '', False), 'accessibility': ('accessibility', '', False),
                   'speed': ('speed', '', False), 'visual': ('visual', '', False),
                   'security': ('security', '', False), 'api': ('api', '', False), 'compatibility': ('compatibility', '', False),
                   'mobile': ('mobile', '', False), 'localization': ('localization', '', False)}, 'each kind has its own specialist on the web'
    assert manager.assign('api', 'api', staff)[0] == 'api', 'an API-only project has its API tested'
    assert manager.kind_of('The orders endpoint answers 401 without a token') == 'api'
    agent, _, _, why = manager.assign('functional', 'android', staff)
    assert agent == '' and 'on android' in why, 'no built-in agent tests android yet'
    folder = paths.agents_dir() / 'android-tester'
    folder.mkdir(parents=True)
    (folder / 'agent.json').write_text(json.dumps({'id': 'android-tester', 'name': 'Android tester', 'command': ['run'],
                                                   'platforms': ['android'], 'kinds': ['functional', 'journey']}), encoding='utf-8')
    staff = manager._staff(store)
    assert manager.assign('functional', 'android', staff)[0] == 'android-tester'
    assert manager.assign('functional', 'web', staff)[0] == 'functional', 'an Android agent takes nothing on the web'
    phone = store.create_project(ProjectInput(name='App', url='https://app.test/', environment='staging', platform='android'))
    assert store.project(phone.id).platform == 'android'
    plan = manager.plan_tests(store, phone, 'Users can log in and see their orders')
    assert plan.requirements[0].agent == 'android-tester'
    with pytest.raises(Exception, match='Platform'):
        store.create_project(ProjectInput(name='X', url='https://x.test/', environment='staging', platform='fridge'))


def test_the_specialists_fill_their_open_roles_fully_and_run_qa_audit(home):
    from pathlib import Path

    from ntests import agents, runner
    from ntests.models import RunOptions, Settings

    store, _ = home
    staff = manager._staff(store)
    without = [a for a in staff if a.id not in agents.SPECIALISTS]
    assert manager.assign('speed', 'web', without)[:3] == ('learning', 'Performance analyst', True), 'without the specialist, the learner covers it partly'
    security = next(a for a in staff if a.id == 'security')
    for env, probes in (('staging', True), ('production', False)):
        made = store.create_project(ProjectInput(name=f'Shop {env}', url='http://127.0.0.1:8000/', environment=env))
        command, _env = runner.builtin_command(security, Settings(), made, RunOptions(agent='security', values={'allowProbes': True}), Path('python'))
        assert command[4:6] == ['audit', made.id] and command[command.index('--only') + 1] == 'security'
        assert ('--allow-probes' in command) is probes and ('--test-environment' in command) is probes, 'never probe production'


def test_the_rules_read_browsers_phones_and_languages_as_their_kinds():
    assert manager.kind_of('The shop works the same in Firefox and Safari') == 'compatibility'
    assert manager.kind_of('Pages are usable on a phone') == 'mobile'
    assert manager.kind_of('Every page is translated into German and Arabic') == 'localization'
    assert manager.kind_of('The layout looks right') == 'visual'
