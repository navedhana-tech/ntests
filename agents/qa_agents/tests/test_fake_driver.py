"""
A second driver, to show the agents need nothing of the web: an in-memory app with screens, sign-in, a list and a form to
add to it, behind the Driver contract. The learner learns its operations and the functional tester drafts and runs cases on
it, with no browser.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import time
from typing import Any

from qa_agents.drivers.base import Action, ActionResult, Capabilities, Control, Driver, Screen
from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate

HOME = 'http://app.test/'
TYPE = {'click': {'params': [], 'needs_control': True}, 'type': {'params': ['text'], 'needs_control': True}, 'back': {'params': [], 'needs_control': False}}


class OfficeApp:
    """The server: its staff list and who is signed in, shared by every driver session, as a real server is."""

    def __init__(self, keeps_what_is_added: bool = True):
        self.staff = ['Asha Rao']
        self.sessions: set[str] = set()
        self.keeps_what_is_added = keeps_what_is_added
        self.tokens = itertools.count(1)


class FakeDriver(Driver):
    """A scripted app: home, a sign-in form, a staff list and a form that adds to it, which needs a session."""

    platform = 'fake'

    def __init__(self, app: OfficeApp):
        self.app = app
        self.safety_gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['app.test'], allow_credentials=True, defer_ambiguous_submissions=False))
        self.allow_forms = True
        self.where, self.said = HOME, ''
        self.values: dict[str, str] = {}
        self.token = ''
        self.calls: list[dict[str, Any]] = []
        self.ids = itertools.count(1)
        self.closed = False
        self.pointer: list[str] = []  # where the pointer went: the control each action used, as a real driver's input events do

    def _call(self, method: str, path: str, status: int, body: dict[str, Any] | None = None) -> None:
        self.calls.append({'method': method, 'url': f'http://app.test{path}', 'fields': list(body or {}), 'status': status, 'id': str(next(self.ids)),
                           'at': time.time(), 'body': json.dumps(body) if body is not None else None, 'session': None, 'sent_as': 'application/json',
                           'type': 'application/json'})

    def _controls(self) -> list[Control]:
        link = lambda name, to: Control(f'link-{to}', 'link', name, attributes={'href': to})
        field = lambda key, name, form, kind='text': Control(key, 'textbox', name, self.values.get(key, ''), {'required': True},
                                                            attributes={'id': key, 'type': kind, 'form': form, 'container': form})
        button = lambda key, name, form: Control(key, 'button', name, attributes={'id': key, 'type': 'submit', 'form': form, 'container': form})
        menu = [link('Home', '/'), link('Sign in', '/signin'), link('Staff', '/staff')]
        screens = {
            '/': [],
            '/signin': [field('email', 'Email', 'signin', 'email'), field('password', 'Password', 'signin', 'password'), button('signin-btn', 'Sign in', 'signin')],
            '/staff': [link('Add staff member', '/staff/new')],
            '/staff/new': [field('full-name', 'Full name', 'add'), button('add-btn', 'Add staff member', 'add')],
        }
        return menu + screens[self.path]

    @property
    def path(self) -> str:
        return self.where.removeprefix('http://app.test') or '/'

    async def open(self, target: str) -> ActionResult:
        refusal = await self.gate(Action('open', None, target, self.where))
        if refusal is not None:
            return refusal
        path = target.removeprefix('http://app.test') or '/'
        if path not in ('/', '/signin', '/staff', '/staff/new'):
            return ActionResult(False, error='no such screen')
        self.where, self.said, self.values = f'http://app.test{path}', '', {}
        if path == '/staff':
            self._call('GET', '/api/staff', 200)
        return ActionResult(True)

    async def observe(self) -> Screen:
        lines = {'/': 'Office admin', '/signin': 'Sign in to Office admin', '/staff': 'Staff\n' + '\n'.join(self.app.staff),
                 '/staff/new': 'New staff member'}[self.path]
        return Screen(self.where, lines.split('\n')[0], '\n'.join(filter(None, [lines, self.said])), self._controls(),
                      details={'api_calls': list(self.calls), 'items': list(self.app.staff) if self.path == '/staff' else []})

    async def _act(self, action: Action) -> ActionResult:
        control = next((c for c in self._controls() if c.id == str((action.target or {}).get('index'))), None)
        if action.kind == 'back':
            return await self.open(HOME)
        if control is None:
            return ActionResult(False, error='not on the screen')
        self.pointer.append(control.id)
        if action.kind in ('type', 'clear'):
            self.values[control.id] = action.value if action.kind == 'type' else ''
            return ActionResult(True)
        if control.role == 'link':
            return await self.open(control.attributes['href'])
        if control.id == 'signin-btn':
            email, password = self.values.get('email', ''), self.values.get('password', '')
            if not email or not password:
                self.said = 'Email and password are required'
                self._call('POST', '/api/login', 422, {'email': email, 'password': password})
                return ActionResult(True)
            self.token = f'token-{next(self.app.tokens)}'
            self.app.sessions.add(self.token)
            self._call('POST', '/api/login', 200, {'email': email, 'password': password})
            await self.open('/staff')
            self.said = 'Welcome back'
            return ActionResult(True)
        if control.id == 'add-btn':
            name = self.values.get('full-name', '').strip()
            if self.token not in self.app.sessions:
                self.said = 'Please sign in first'
                self._call('POST', '/api/staff', 401, {'full_name': name})
                return ActionResult(True)
            if not name:
                self.said = 'Full name is required'
                self._call('POST', '/api/staff', 422, {'full_name': name})
                return ActionResult(True)
            self._call('POST', '/api/staff', 201, {'full_name': name})
            if self.app.keeps_what_is_added:
                self.app.staff.append(name)
            await self.open('/staff')
            self.said = f'Added {name}'
            return ActionResult(True)
        return ActionResult(True)

    def capabilities(self) -> Capabilities:
        return Capabilities(TYPE, ('network', 'timings'))

    def signals(self) -> dict[str, Any]:
        return {'network': list(self.calls), 'timings': {}}

    async def screenshot(self) -> str | None:
        return None

    async def sign_out(self) -> None:
        self.token = ''

    async def storage_state(self) -> dict[str, Any] | None:
        return {'cookies': [{'name': 'session', 'value': self.token}] if self.token else [], 'origins': []}

    async def session_state(self) -> str:
        return json.dumps(await self.storage_state(), sort_keys=True)

    async def close(self) -> None:
        self.closed = True


def _learn(tmp_path, app, actions=40):
    from qa_agents.learning_agent.flow_verdict import SUCCESS
    from qa_agents.learning_agent.learning_agent import LearningAgent
    from qa_agents.learning_agent.learning_memory import LearningMemory
    from qa_agents.learning_agent.llm_advisor import LlmAdvisor

    memory = LearningMemory(tmp_path / 'site', 'app.test')
    memory.remember_answer('tone:welcome back', SUCCESS)  # what the LLM said of it once; there is none here
    asyncio.run(LearningAgent(FakeDriver(app), memory, LlmAdvisor(None, memory), HOME, test_password='Made-up-1').run(actions))
    return memory


def test_the_gate_stands_above_any_driver():
    driver = FakeDriver(OfficeApp())
    away = asyncio.run(driver.open('https://elsewhere.test/'))
    assert away.refused, 'a screen off the site is refused before the driver goes there'
    assert driver.where == HOME
    assert asyncio.run(driver.act(Action('click', {'index': 'link-/signin', 'tag_name': 'a', 'attributes': {'href': '/signin'}, 'ax_name': 'Sign in'}, '', HOME))).succeeded
    assert driver.path == '/signin'


def test_the_learner_learns_the_apps_operations_with_no_browser(tmp_path):
    from qa_agents.learning_agent.understanding.site_state import SIGNED_IN

    memory = _learn(tmp_path, OfficeApp())
    worked = {f.goal for f in memory.flows() if f.verdict == 'worked' and f.intent == 'normal'}
    assert any('Password' in g and 'Sign in' in g for g in worked), worked
    assert any('Full name' in g and 'Add staff member' in g for g in worked), worked
    sign_in = next(f for f in memory.flows() if f.verdict == 'worked' and f.intent == 'normal' and 'Password' in f.goal)
    assert SIGNED_IN in memory.state.of(sign_in.id).produces
    memory.close()


def test_the_tester_drafts_and_runs_cases_on_it_and_finds_what_is_not_kept(tmp_path):
    from qa_agents.functional.cases import build_cases
    from qa_agents.functional.runner import FAILED, PASSED, copy_memory, run_case
    from qa_agents.learning_agent.knowledge import KnowledgePackage, export
    from qa_agents.learning_agent.learning_agent import LearningAgent
    from qa_agents.learning_agent.learning_memory import LearningMemory
    from qa_agents.learning_agent.llm_advisor import LlmAdvisor

    app = OfficeApp(keeps_what_is_added=False)
    memory = _learn(tmp_path, app)
    package = KnowledgePackage(export(memory, tmp_path / 'site' / 'website_knowledge'))
    memory.close()
    cases = build_cases(package)
    assert cases
    test_memory = LearningMemory(copy_memory(tmp_path / 'site', tmp_path / 'run'), 'app.test')

    drivers = []

    async def factory():
        driver = FakeDriver(app)
        drivers.append(driver)
        return LearningAgent(driver, test_memory, LlmAdvisor(None, test_memory), HOME, test_password='Made-up-1'), driver, driver.close

    results = [asyncio.run(run_case(case, test_memory, HOME, factory)) for case in cases]
    assert any(d.pointer for d in drivers), 'every action goes to a control through the pointer'
    statuses = {r.status for r in results}
    assert PASSED in statuses, [(r.title, r.status, r.actual) for r in results]
    assert not [r for r in results if r.status == 'not run'], [(r.title, r.actual) for r in results if r.status == 'not run']
    kept = [r for r in results if r.title.startswith('Saved and shown') and 'Add staff member' in r.title]
    assert kept and kept[0].status == FAILED, [(r.title, r.status, r.actual) for r in results]
    test_memory.close()


def test_every_page_a_visit_reaches_is_told_once_known_or_new(tmp_path, monkeypatch, capsys):
    """page_visited: once per page per visit, by its kind, with whether an earlier visit had seen it."""
    import json

    monkeypatch.setenv('QA_JSON_EVENTS', '1')
    visits = []
    for _ in range(2):
        _learn(tmp_path, OfficeApp(), actions=15).close()
        events = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith('{')]
        visits.append([e['data'] for e in events if e['type'] == 'page_visited'])
    first, second = visits
    assert first and all(not v['known'] for v in first[:1]), 'the first page of the first visit is new'
    assert len({v['page'] for v in first}) == len(first), 'once per page per visit'
    assert second and second[0]['page'] == first[0]['page'] and second[0]['known'], 'a known page is told again on the next visit'
    assert all('://' not in v['page'] for v in first + second), 'never a full address'
