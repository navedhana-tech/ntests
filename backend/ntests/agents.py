"""The agents the app can run. Three are built in, the agents of this repository's `agents/` folder, run through their `qa`
command line: the site learner (`qa learn`), the functional tester (`qa test`), the API tester (`qa test-api`) and the Playwright
tests (`qa export-tests`, `qa repair-tests`). Any other agent describes itself in an `agent.json` in a folder under `<data folder>/agents`, so adding
one means adding a folder, not changing the app."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from ntests import health, paths
from ntests.models import LEARNER, Check, Settings

TESTER, API_TESTER, PLAYWRIGHT, MANIFEST = 'functional', 'api', 'playwright', 'agent.json'
# The specialists: each fills its open role, runs `qa audit --only KIND` on the screens the learner knows, and takes that kind
SPECIALISTS = {'accessibility': 'Accessibility auditor', 'speed': 'Performance analyst', 'visual': 'Visual reviewer', 'security': 'Security reviewer',
               'compatibility': 'Compatibility tester', 'mobile': 'Mobile web tester', 'localization': 'Localization tester'}


@dataclass
class AgentOption:
    """One setting a run of the agent takes, shown as a field in the run dialog."""
    name: str
    label: str
    kind: str  # int, bool or text
    default: Any = None
    help: str = ''
    needs_consent: bool = False  # for a bool: allowed only when the project allows it, like submitting forms


@dataclass
class Protocol:
    """The protocol versions an agent speaks (docs/AGENT_PROTOCOL_V2.md). An `agent.json` without it speaks version 1 only."""
    min: int = 1
    max: int = 1


PROTOCOL = Protocol(1, 2)  # the newest version ntests speaks, and the oldest it still runs


@dataclass
class Agent:
    id: str
    name: str
    command: list[str]  # run in the agent's folder; `{python}`, `{url}` and `{workspace}` are filled in
    description: str = ''
    version: str = ''
    options: list[AgentOption] = field(default_factory=list)
    needs: list[str] = field(default_factory=list)  # what it needs to run: python, llm, browser
    protocol: Protocol = field(default_factory=Protocol)
    folder: str = ''
    builtin: bool = False
    enabled: bool = False
    checks: list[Check] = field(default_factory=list)
    ready: bool = False
    role: str = ''  # the job title it works under in the app, like `Accessibility auditor`; its name when empty
    desk: str = ''  # the kind of work it does, which groups the roster
    platforms: list[str] = field(default_factory=lambda: ['web'])  # what it can test: web, android
    kinds: list[str] = field(default_factory=list)  # the kinds of testing it covers (manager.KINDS); the manager staffs by these


def _option(name, label, kind, default, help='', needs_consent=False) -> AgentOption:
    return AgentOption(name, label, kind, default, help, needs_consent)


FORMS = _option('allowForms', 'Submit forms', 'bool', False, 'Only for a site you may test', True)
HIDE = _option('headless', 'Hide the browser', 'bool', True)


def _builtin(id, name, description, command, options, kinds, platforms=('web',), role='') -> Agent:
    # Shown on the Agents page; the runner builds the real command line (runner.builtin_command)
    return Agent(id, name, ['{python}', '-m', 'qa_agents.cli', command, '{project}', '--url', '{url}', '--json'], description,
                 options=options, needs=['python', 'llm', 'browser'], protocol=replace(PROTOCOL), builtin=True, enabled=True,
                 platforms=list(platforms), kinds=kinds, role=role)


def _builtins() -> list[Agent]:
    return [
        # The learner's options are RunOptions' own fields; the dialog shows them itself
        _builtin(LEARNER, 'Site learner', 'Explores the site like a senior QA, learns its pages, flows, rules and dependencies, and finds '
                 'what broke since the last visit.', 'learn', [
                     _option('visits', 'Visits', 'int', 2, 'Visits in a row; each one learns from the ones before'),
                     _option('actions', 'Actions per visit', 'int', 40, 'Most actions in each visit'),
                     replace(HIDE, default=False), replace(FORMS)],
                 # The last three only by the checks it runs on each page it reads: a contractor in the role goes deeper
                 ['journey', 'discovery', 'accessibility', 'speed', 'visual']),
        # The tester's options arrive in RunOptions' values, like an added agent's
        _builtin(TESTER, 'Functional tester', 'Designs test cases from what the learner knows, runs them in a real browser, and re-runs '
                 'each failure in a clean one to confirm the bug.', 'test', [
                     _option('feature', 'Feature', 'text', '', 'Only this feature, in your words: "sign in", "checkout". Empty tests everything known'),
                     _option('learnFirst', 'Learn first', 'bool', False, 'Learn the site before testing it'),
                     _option('smoke', 'Smoke suite only', 'bool', False, 'Only the main journeys seen working, at most 15 cases: minutes, not hours'),
                     _option('confirm', 'Confirm bugs', 'bool', True, 'Re-run each failure in a clean browser before calling it a bug'),
                     replace(HIDE), replace(FORMS)], ['functional']),
        _builtin(API_TESTER, 'API tester', "Tests the site's API straight on the server: each endpoint's answer against what was learned (or an "
                 'OpenAPI file), sign-in, required fields, wrong types, limits and read-back, and no server errors or stack traces.', 'test-api', [
                     _option('openapi', 'OpenAPI file', 'text', '', 'A path to the API description, if there is one. Empty uses what was learned'),
                     _option('confirm', 'Confirm bugs', 'bool', True, 'Re-run each failure in a clean session before calling it a bug'),
                     replace(FORMS)], ['api'], ('web', 'api'), 'API tester'),
        _builtin(PLAYWRIGHT, 'Playwright tests', 'Writes the flows that worked as Playwright tests that run without a model, and repairs '
                 'them: a test whose control moved is replayed by the learner, a changed result is reported as a likely bug.', 'repair-tests', [
                     _option('repair', 'Run and repair', 'bool', True, 'Run the tests and repair those whose controls moved. Off only writes them'),
                     _option('actions', 'Actions for the repair visit', 'int', 40, 'Most actions while the learner replays the broken flows'),
                     replace(HIDE), replace(FORMS)], ['automation']),
        _builtin('accessibility', 'Accessibility auditor', 'Checks every screen the learner knows against WCAG 2.2 A and AA: labels, names, '
                 'contrast, language, landmarks, a visible focus, and what the keyboard alone cannot do. A critical failure on a P0 screen '
                 'stops the release.', 'audit', [replace(HIDE)], ['accessibility'], role=SPECIALISTS['accessibility']),
        _builtin('speed', 'Performance analyst', "Measures each screen's Core Web Vitals (LCP, CLS, INP, TTFB) and weight against the "
                 "budgets, Google's good lines by default, and on a test environment a light load of a few users at once.", 'audit', [
                     replace(HIDE), _option('loadUsers', 'Users at once for the load', 'int', 0,
                                            '0 runs no load. 10 to 50 users read the pages at once, on a test environment only')],
                 ['speed'], role=SPECIALISTS['speed']),
        _builtin('visual', 'Visual reviewer', 'Compares each screen at desktop and mobile size with its approved picture, with times, '
                 'ads and the agent pointer masked. A changed screen waits for your approval.', 'audit', [replace(HIDE)], ['visual'],
                 role=SPECIALISTS['visual']),
        _builtin('security', 'Security reviewer', 'Reads what each screen shows a visitor: security headers, cookie flags, mixed content, '
                 'keys in pages and scripts, stack traces, folder listings. Probes for IDOR and injection only on a test environment, '
                 'when allowed.', 'audit', [replace(HIDE), _option('allowProbes', 'Allow security probes', 'bool', False,
                                                                     'IDOR, reflected input and SQL error probes, reads only, on a test environment only')],
                 ['security'], role=SPECIALISTS['security']),
        _builtin('compatibility', 'Compatibility tester', 'Repeats the flows that worked in Chrome, Edge, Firefox and Safari (WebKit), step '
                 'by step. A flow that works in one and not another is that browser\'s bug.', 'audit', [replace(HIDE),
                     _option('browsers', 'Browsers', 'text', 'chrome,msedge,firefox,webkit', 'The one the flows passed in first')],
                 ['compatibility'], role=SPECIALISTS['compatibility']),
        _builtin('mobile', 'Mobile web tester', 'Looks at every screen on a phone and a tablet: sideways scrolling, targets too small to '
                 'tap, text too small to read, fixed bars over the content, a page not sized for the screen.', 'audit', [replace(HIDE)],
                 ['mobile'], role=SPECIALISTS['mobile']),
        _builtin('localization', 'Localization tester', 'Compares every screen in German, Arabic and Japanese with the first language: '
                 'text left untranslated or cut off, right to left not mirrored, dates and numbers written another way.', 'audit', [
                     replace(HIDE), _option('locales', 'Languages', 'text', 'de-DE,ar-SA,ja-JP', 'Locales to compare with the first')],
                 ['localization'], role=SPECIALISTS['localization']),
    ]


def is_builtin(id: str) -> bool:
    return id in (LEARNER, TESTER, API_TESTER, PLAYWRIGHT, *SPECIALISTS)


def _read_manifest(folder: Path) -> Agent:
    """The agent an `agent.json` describes; raises ValueError with what is wrong."""
    try:
        data = json.loads((folder / MANIFEST).read_text(encoding='utf-8'))
    except OSError as e:
        raise ValueError(str(e)) from None
    if not isinstance(data, dict):
        raise ValueError('it is not a JSON object')
    texts = lambda v: isinstance(v, list) and all(isinstance(x, str) for x in v)
    if not isinstance(data.get('id'), str) or not isinstance(data.get('name'), str) or not texts(data.get('command')):
        raise ValueError('id, name and command (a list of words) are required')
    for key in ('description', 'version', 'role', 'desk'):
        if not isinstance(data.get(key, ''), str):
            raise ValueError(f'{key} must be text')
    for key in ('role', 'desk'):
        if len(data.get(key, '')) > 40:
            raise ValueError(f'{key} must be at most 40 characters')
    for key in ('needs', 'platforms', 'kinds'):
        if not texts(data.get(key, [])):
            raise ValueError(f'{key} must be a list of words')
    options = []
    for o in data.get('options', []) if isinstance(data.get('options', []), list) else [None]:
        if not isinstance(o, dict) or not all(isinstance(o.get(k), str) for k in ('name', 'label', 'kind')):
            raise ValueError('each option needs a name, label and kind')
        options.append(AgentOption(o['name'], o['label'], o['kind'], o.get('default'), str(o.get('help', '')), o.get('needsConsent') is True))
    protocol = data.get('protocol', {'min': 1, 'max': 1})
    if not isinstance(protocol, dict) or not all(isinstance(protocol.get(k), int) and protocol[k] >= 0 for k in ('min', 'max')):
        raise ValueError('protocol needs a min and a max version')
    agent = Agent(data['id'], data['name'], data['command'], data.get('description', ''), data.get('version', ''), options,
                  data.get('needs', []), Protocol(protocol['min'], protocol['max']),
                  role=data.get('role', '').strip(), desk=data.get('desk', '').strip(), platforms=data.get('platforms') or ['web'],
                  kinds=data.get('kinds', []))
    if not re.fullmatch(r'[A-Za-z0-9_-]+', agent.id):
        raise ValueError('id must be letters, digits, - or _')
    if not agent.name.strip() or not agent.command:
        raise ValueError('name and command are required')
    return agent


def _broken(folder: Path, problem: str) -> Agent:
    """An agent folder whose description can't be read still shows, with why, so it doesn't vanish silently."""
    return Agent(folder.name, folder.name, [], folder=str(folder),
                 checks=[Check('Description', False, f'{MANIFEST}: {problem}', f'Fix {MANIFEST} in this folder.')])


def _check(agent: Agent, settings: Settings, model_ok: bool | None) -> None:
    folder = Path(agent.folder)
    checks = [Check('Folder', folder.is_dir(), agent.folder, "Set the agents folder (the repository's agents/) in Settings."
                    if agent.builtin else 'The folder is gone. Add it again.')]
    if agent.builtin and folder.is_dir() and not (folder / health.AGENT_SCRIPT).is_file():
        checks[0] = replace(checks[0], ok=False, detail=f'No {health.AGENT_SCRIPT} in {agent.folder}')
    if '{python}' in agent.command:
        python = health.python_for(settings)
        ok = health.python_runs(python) is not None
        checks.append(Check('Python', ok, str(python), '' if ok else "Set the agents' Python in Settings."))
    if 'llm' in agent.needs and model_ok is not None:
        # A run starts a local model itself, so a model that's down is shown, not counted against being ready
        checks.append(Check('Model', model_ok, settings.llm_url, '' if model_ok else 'Start the model, or let a run start it.'))
    for c in checks:
        if c.ok:
            c.fix = ''
    agent.ready = all(c.ok for c in checks if c.name != 'Model')
    agent.checks = checks


def list_agents(settings: Settings, look_at_model: bool) -> list[Agent]:
    """Every agent: the built-in ones first, then the added ones by name. `look_at_model` asks the model once, which takes up
    to 3 seconds when it's down."""
    folder = str(health.agent_dir(settings))
    agents = [replace(a, folder=folder) for a in _builtins()]
    added = []
    root = paths.agents_dir()
    for path in sorted(root.iterdir()) if root.is_dir() else []:
        if not path.is_dir():
            continue
        try:
            agent = _read_manifest(path)
        except ValueError as e:
            added.append(_broken(path, str(e)))
            continue
        p = agent.protocol
        if is_builtin(agent.id):
            added.append(_broken(path, f'id "{agent.id}" is a built-in agent\'s'))
        elif p.min > PROTOCOL.max or p.max < PROTOCOL.min or p.min > p.max:
            added.append(_broken(path, f'speaks protocol {p.min} to {p.max}, and ntests {PROTOCOL.min} to {PROTOCOL.max}'))
        else:
            added.append(replace(agent, folder=str(path)))
    agents += sorted(added, key=lambda a: a.name.lower())
    wants_model = look_at_model and any('llm' in a.needs for a in agents)
    model_ok = health.model_answers(settings.llm_url) if wants_model else None
    for agent in agents:
        if not agent.command:
            continue  # a broken description, already says why
        agent.enabled = agent.id not in settings.disabled_agents
        _check(agent, settings, model_ok)
    return agents


def is_enabled(settings: Settings, id: str) -> bool:
    return id not in settings.disabled_agents
