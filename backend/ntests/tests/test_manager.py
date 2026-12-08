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
    assert manager.needs_of('Registered users see invoices') == [] and manager.needs_of('A visitor can register') == ['forms']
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
    assert by['accessibility'].agent == 'learning' and by['accessibility'].partial and by['accessibility'].open_role == 'Accessibility auditor'
    assert by['security'].agent == '' and by['security'].open_role == 'Security reviewer', 'nobody covers it: said, not pretended'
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


def test_sign_off_starts_the_staff_in_order_after_the_questions(home):
    store, project = home
    plan = manager.plan_tests(store, project, REQUIREMENTS)
    with pytest.raises(Exception, match='questions first'):
        manager.sign_off(store, paths.app_db(), plan.id, lambda u: None)
    for q in plan.questions:
        q.answer = 'yes' if q.about == 'forms' else 'later'
    plan = manager.update(store, plan)
    updates = queue.Queue()
    signed = manager.sign_off(store, paths.app_db(), plan.id, updates.put)
    assert signed.status == 'signed_off' and signed.group_id and store.project(project.id).allow_forms, 'yes to forms turned them on'
    assert [s.agent for s in store.plan(signed.plan_id).steps] == ['learning', 'functional'], 'the analyst maps the site, then the tester'
    assert next(r for r in signed.requirements if 'log in' in r.text).note == 'Waits for a test login.'
    while not isinstance(update := updates.get(timeout=120), PlanEnded):
        pass
    assert update.ok, update.summary
    assert [r.agent_id for r in store.group(signed.group_id)] == ['learning', 'functional']
    with pytest.raises(Exception, match='signed off already'):
        manager.sign_off(store, paths.app_db(), plan.id, lambda u: None)
