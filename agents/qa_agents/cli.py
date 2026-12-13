#!/usr/bin/env python
"""
qa: learn websites and test them, one project per website.

    qa project add orangehrm https://opensource-demo.orangehrmlive.com/web/index.php/auth/login --allow-forms
    qa project login orangehrm
    qa learn orangehrm
    qa knowledge orangehrm features
    qa test orangehrm --feature PIM
    qa report orangehrm

Run "qa <command> --help" for each command's options and examples. Runs are headless unless --watch is given.
A project is a folder in the workspace (QA_WORKSPACE, default <QA_HOME>/projects) holding project.json, the login, what was
learned and every test run. Exit codes: 0 done (no confirmed bugs), 1 confirmed bugs, 2 could not run.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import webbrowser
from datetime import datetime
from getpass import getpass
from pathlib import Path
from urllib.parse import urlsplit

from rich.console import Console
from rich.table import Column, Table

from qa_agents import events
from qa_agents.exploration.safety import is_local_dev_host
from qa_agents.exploration.views import SiteProfile
from qa_agents.functional import playwright_export, playwright_repair
from qa_agents.functional.bugs import write_bug_reports
from qa_agents.functional.cases import ACCESS, CONFIRMABLE, FEATURE, WORKFLOW, build_cases
from qa_agents.functional.report import write_report
from qa_agents.functional.runner import FAILED, CaseResult, browser_factory, copy_memory, run_case
from qa_agents.functional.triage import CONFIRMED, confirm, triage
from qa_agents.learning_agent import hints
from qa_agents.learning_agent.knowledge import KnowledgePackage, export
from qa_agents.learning_agent.learning_memory import LearningMemory
from qa_agents.learning_agent.lessons import Lessons, harvest_site, turn_on_by_default
from qa_agents.learning_agent.run import run_once
from qa_agents.llm.llm_readiness import LlmNotReady, ensure_llm_ready, llm_answers
from qa_agents.paths import AGENTS_DIR, DATA_HOME, python_path

HOME = Path(os.environ.get('QA_WORKSPACE') or DATA_HOME / 'projects').resolve()
DONE, BUGS, COULD_NOT = 0, 1, 2
CUT_SHORT = 75  # stopped part way for a reason outside the site, like the model server gone: resume it (EX_TEMPFAIL)
DEFAULT_ACTIONS = 150  # a business app has a dozen modules: opening their pages alone takes ~30 actions, and each feature needs several
SECONDS_PER_ACTION = 20  # an LLM call on a new page takes ~15 s on the local model


def visit_seconds(actions: int) -> int:
    return max(900, actions * SECONDS_PER_ACTION)
# The login's values reach the agents as these environment variables, set only inside this process. Password first: a field
# named "user-password" must get the password, and the profile tries its keywords in order
# A login given by the program that started this one, like the desktop app, which keeps it in the OS keychain: used, never saved
GIVEN_LOGIN = bool(os.environ.get('QA_LOGIN_USERNAME') and os.environ.get('QA_LOGIN_PASSWORD'))
LOGIN_ENV = {'password': 'QA_LOGIN_PASSWORD', 'user': 'QA_LOGIN_USERNAME', 'email': 'QA_LOGIN_USERNAME', 'login': 'QA_LOGIN_USERNAME'}
# Route parts that name no feature: what most sites put before the part that does
NOT_FEATURES = {'web', 'index.php', 'index', 'api', 'v1', 'v2', 'v3', 'app', 'html', 'php', 'www', 'view', 'page', 'pages', 'id'}
console = Console(highlight=False, soft_wrap=True)  # paths stay on one line, to copy


# ---------------------------------------------------------------------------------------------------------------- projects

class Project:
    def __init__(self, name: str):
        self.name, self.dir = name, HOME / name
        self.file = self.dir / 'project.json'

    @property
    def exists(self) -> bool:
        return self.file.exists()

    def load(self) -> dict:
        return json.loads(self.file.read_text(encoding='utf-8'))

    def save(self, config: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps(config, indent=1), encoding='utf-8')

    @property
    def login_file(self) -> Path:
        return self.dir / 'login.json'

    def login(self) -> dict:
        return json.loads(self.login_file.read_text(encoding='utf-8')) if self.login_file.exists() else {}

    def profile(self) -> SiteProfile | None:
        """The login and fixed field values as the agents take them. The login goes into this process's environment only:
        the agents type it, and hide it from the LLM, the logs and the reports."""
        config, login = self.load(), self.login()
        if login.get('username') and login.get('password'):
            os.environ['QA_LOGIN_USERNAME'], os.environ['QA_LOGIN_PASSWORD'] = login['username'], login['password']
        credentials = LOGIN_ENV if login or GIVEN_LOGIN else {}
        if not credentials and not config.get('field_values'):
            return None
        return SiteProfile(credentials=credentials, field_values=config.get('field_values') or {})

    @property
    def host(self) -> str:
        return self.load()['host']

    @property
    def knowledge(self) -> Path:
        return self.dir / 'website_knowledge'

    @property
    def runs_dir(self) -> Path:
        return self.dir / 'test_runs'

    def runs(self) -> list[Path]:
        return sorted((p for p in self.runs_dir.glob('*') if (p / 'results.json').exists()), key=lambda p: p.name)


def projects() -> list[Project]:
    return [Project(p.parent.name) for p in sorted(HOME.glob('*/project.json'))]


def need(name: str) -> Project:
    project = Project(name)
    if not project.exists:
        known = ', '.join(p.name for p in projects()) or 'none yet'
        raise SystemExit(f'No project "{name}". Projects: {known}. Add one with: qa project add {name} <url>')
    return project


def _valid_name(name: str) -> str:
    if not re.fullmatch(r'[A-Za-z0-9][\w.-]{0,40}', name):
        raise SystemExit(f'"{name}" is not a usable project name: use letters, digits, "-", "_" or "."')
    return name


def cmd_project_add(args: argparse.Namespace) -> int:
    project = Project(_valid_name(args.name))
    if project.exists:
        raise SystemExit(f'Project "{args.name}" already exists. Change it with: qa project edit {args.name}')
    host = urlsplit(args.url).hostname
    if not host:
        raise SystemExit('The url must be absolute, like https://www.example.com/')
    project.save({'name': args.name, 'url': args.url, 'host': host, 'allow_forms': args.allow_forms, 'no_accounts': args.no_accounts,
                  'upload_files': args.upload_file,
                  'field_values': {}, 'visits': args.visits, 'actions': args.actions, 'created': datetime.now().isoformat(timespec='seconds')})
    console.print(f'Added project [bold]{args.name}[/] for {args.url} (forms {"allowed" if args.allow_forms else "not allowed"}).')
    console.print(f'Next: qa project login {args.name}   (if the site needs a login), then: qa learn {args.name}')
    return DONE


def cmd_project_edit(args: argparse.Namespace) -> int:
    project = need(args.name)
    config = project.load()
    if args.url:
        config['url'], config['host'] = args.url, urlsplit(args.url).hostname or config['host']
    if args.allow_forms is not None:
        config['allow_forms'] = args.allow_forms
    if args.no_accounts is not None:
        config['no_accounts'] = args.no_accounts
    config['upload_files'] = [f for f in config.get('upload_files', []) + args.upload_file if f not in args.no_upload_file]
    for field in args.field or []:
        keyword, _, value = field.partition('=')
        config.setdefault('field_values', {})[keyword] = value
    for key in ('visits', 'actions'):
        if getattr(args, key) is not None:
            config[key] = getattr(args, key)
    project.save(config)
    return cmd_project_show(argparse.Namespace(name=args.name))


def _passwords(config: dict) -> bool:
    """May the agents type passwords, so make test accounts and sign in with them? Yes, unless the project says no accounts
    (forms on a site somebody else runs, say). A login the owner saved is typed either way: the profile carries it."""
    return not config.get('no_accounts')


def _given_password(args: argparse.Namespace) -> str:
    """The QA_PASSWORD environment variable is the way that leaves no trace; --password also works, but stays in the
    shell's history, so it is for throwaway test accounts only."""
    return getattr(args, 'password', None) or os.environ.get('QA_PASSWORD', '')


def _save_given_login(project: Project, args: argparse.Namespace) -> None:
    """A login given with the command is saved to the project, as `qa project login` would."""
    username, password = getattr(args, 'username', None), _given_password(args)
    if username and password:
        project.login_file.write_text(json.dumps({'username': username, 'password': password}), encoding='utf-8')


def _given_project(args: argparse.Namespace) -> Project:
    """The named project. With --url, as the desktop app runs it, the project is made or brought up to date first, so the
    program that owns the projects needs no separate step: its URL, whether forms may be sent, and fixed field values."""
    if not getattr(args, 'url', None):
        return need(args.name)
    project = Project(_valid_name(args.name))
    host = urlsplit(args.url).hostname
    if not host:
        raise SystemExit('The url must be absolute, like https://www.example.com/')
    config = project.load() if project.exists else {'name': args.name, 'upload_files': [], 'visits': 2, 'actions': DEFAULT_ACTIONS,
                                                    'created': datetime.now().isoformat(timespec='seconds')}
    fields = dict(item.split('=', 1) for item in args.field if '=' in item)
    project.save({**config, 'url': args.url, 'host': host, 'allow_forms': args.allow_forms, 'no_accounts': args.no_accounts,
                  'field_values': fields or config.get('field_values') or {}})
    return project


def cmd_project_login(args: argparse.Namespace) -> int:
    project = need(args.name)
    if args.clear:
        project.login_file.unlink(missing_ok=True)
        console.print(f'The login of {args.name} is removed.')
        return DONE
    username = args.username or input('Username or email: ').strip()
    password = _given_password(args) or getpass('Password (not shown): ')
    if not username or not password:
        raise SystemExit('Both a username and a password are needed.')
    # ponytail: kept in plain text on this machine, as agreed for the first release; encrypting it is the second release
    project.login_file.write_text(json.dumps({'username': username, 'password': password}), encoding='utf-8')
    console.print(f'Saved the login of {args.name} in {project.login_file}. The agents type it and hide it from the LLM and the reports.')
    return DONE


def _summary(project: Project) -> dict:
    manifest = project.knowledge / 'manifest.json'
    counts = json.loads(manifest.read_text(encoding='utf-8')).get('counts', {}) if manifest.exists() else {}
    runs = project.runs()
    last = json.loads((runs[-1] / 'results.json').read_text(encoding='utf-8')) if runs else None
    return {'pages': counts.get('structure/pages.json', 0), 'flows': counts.get('behaviour/flows.json', 0), 'apis': counts.get('application_data/api_catalog.json', 0),
            'learned': datetime.fromtimestamp(manifest.stat().st_mtime).strftime('%Y-%m-%d %H:%M') if manifest.exists() else 'never',
            'last_test': _result_line(last) if last else 'never', 'runs': len(runs)}


def _result_line(results: dict) -> str:
    statuses = [r['status'] for r in results['results']]
    confirmed = sum(b['status'] == CONFIRMED for b in results.get('bugs', []))
    parts = [f'{statuses.count(s)} {s}' for s in ('passed', 'failed', 'blocked', 'not run', 'inconclusive') if statuses.count(s)]
    return ', '.join(parts) + f'; {confirmed} bug{"s" * (confirmed != 1)}'


def cmd_project_list(args: argparse.Namespace) -> int:
    found = projects()
    if not found:
        console.print(f'No projects in {HOME}. Add one with: qa project add <name> <url>')
        return DONE
    table = Table('Project', Column('Site', overflow='fold'), 'Forms', 'Login', 'Pages', 'Learned', 'Last test')
    for project in found:
        config, info = project.load(), _summary(project)
        table.add_row(project.name, config['url'], 'yes' if config.get('allow_forms') else 'no', 'yes' if project.login() else 'no',
                      str(info['pages']), info['learned'], info['last_test'])
    console.print(table)
    return DONE


def cmd_project_show(args: argparse.Namespace) -> int:
    project = need(args.name)
    config, info = project.load(), _summary(project)
    rows = [('Site', config['url']), ('Forms', 'allowed' if config.get('allow_forms') else 'not allowed'), ('Test accounts', 'none' if config.get('no_accounts') else 'allowed'),
            ('Login', f"saved ({project.login().get('username')})" if project.login() else 'none'),
            ('Upload files', ', '.join(config.get('upload_files') or []) or 'none'),
            ('Fixed field values', ', '.join(f'{k}={v}' for k, v in (config.get('field_values') or {}).items()) or 'none'),
            ('Each learning', f"{config.get('visits', 2)} visits of up to {config.get('actions', DEFAULT_ACTIONS)} actions"),
            ('Known', f"{info['pages']} pages, {info['flows']} flows, {info['apis']} API endpoints (learned {info['learned']})"),
            ('Test runs', f"{info['runs']}; last: {info['last_test']}"), ('Folder', str(project.dir))]
    table = Table(show_header=False, box=None)
    for key, value in rows:
        table.add_row(f'[bold]{key}[/]', value)
    console.print(f'[bold]{project.name}[/]')
    console.print(table)
    return DONE


def cmd_project_import(args: argparse.Namespace) -> int:
    """A site folder the learning agent wrote before projects existed: copied, so the original stays as it was."""
    source = Path(args.folder).resolve()
    if not (source / 'site_memory.db').exists():
        raise SystemExit(f'{source} holds no site_memory.db, so there is nothing learned to import.')
    host = source.name
    project = Project(_valid_name(args.name or host.split('.')[0]))
    if project.exists:
        raise SystemExit(f'Project "{project.name}" already exists.')
    shutil.copytree(source, project.dir, ignore=shutil.ignore_patterns('*.db-shm', '*.db-wal', 'test_runs'), dirs_exist_ok=True)
    url = args.url or f'https://{host}/'
    if not (project.knowledge / 'manifest.json').exists():  # learned before packages were written: write it now
        memory = LearningMemory(project.dir, host, read_only=True)
        try:
            export(memory, project.knowledge)
        finally:
            memory.close()
    project.save({'name': project.name, 'url': url, 'host': host, 'allow_forms': args.allow_forms, 'upload_files': [], 'field_values': {},
                  'visits': 2, 'actions': DEFAULT_ACTIONS, 'created': datetime.now().isoformat(timespec='seconds'), 'imported_from': str(source)})
    console.print(f'Imported {source} as project [bold]{project.name}[/] ({url}).')
    return cmd_project_show(argparse.Namespace(name=project.name))


def cmd_project_remove(args: argparse.Namespace) -> int:
    project = need(args.name)
    target = HOME / 'archived' / f"{project.name}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(project.dir), str(target))
    console.print(f'Moved {project.name} to {target}. Nothing was deleted.')
    return DONE


# ---------------------------------------------------------------------------------------------------------------- learning

def _learn_options(project: Project, args: argparse.Namespace) -> argparse.Namespace:
    config = project.load()
    return argparse.Namespace(url=config['url'], actions=args.actions or config.get('actions', DEFAULT_ACTIONS), headless=not args.watch,
                              allow_forms=bool(config.get('allow_forms')) or is_local_dev_host(config['url']),
                              upload_file=config.get('upload_files') or [], vision=False, no_prompt_library=False, allow_test_passwords=_passwords(config),
                              keep_session=not getattr(args, 'fresh_browser', False), ask_before_risky=getattr(args, 'ask_before_risky', 0),
                              keyboard_only=getattr(args, 'keyboard_only', False), pace=getattr(args, 'pace', None))


async def learn(project: Project, args: argparse.Namespace) -> int:
    _save_given_login(project, args)
    options, profile = _learn_options(project, args), project.profile()
    visits = args.visits or project.load().get('visits', 2)
    for visit in range(1, visits + 1):
        if events.cancelled():
            break  # stopped by a person: what earlier visits learned is kept and exported
        console.print(f'\n[bold]Learning {project.name}: visit {visit} of {visits}[/] (up to {options.actions} actions{", headless" if options.headless else ""})')
        try:
            memory = await asyncio.wait_for(run_once(options, project.dir, project.host, profile), timeout=visit_seconds(options.actions))
        except LlmNotReady as e:
            console.print(f'[red]Stopped before opening the browser:[/] {e}')
            return COULD_NOT
        except TimeoutError:
            console.print(f'[yellow]Visit {visit} stopped after {visit_seconds(options.actions) // 60} minutes; what it learned is kept.[/]')
            memory = LearningMemory(project.dir, project.host)
        try:
            (project.dir / 'site_knowledge.md').write_text(memory.learning_report(), encoding='utf-8')
            (project.dir / 'llm_prompts.md').write_text(memory.prompts_report(), encoding='utf-8')
            export(memory, project.knowledge)
        finally:
            memory.close()
        harvest_site(memory.path)  # what other sites can use
    console.print()
    events.emit('done', f"Learned over {visits} visit{'s' if visits != 1 else ''}; the knowledge is in {project.knowledge}")
    return cmd_knowledge(argparse.Namespace(name=project.name, view='summary', limit=15))


def cmd_learn(args: argparse.Namespace) -> int:
    return asyncio.run(learn(_given_project(args), args))


# ---------------------------------------------------------------------------------------------------------------- knowledge

def _package(project: Project) -> KnowledgePackage:
    if not (project.knowledge / 'manifest.json').exists():
        raise SystemExit(f'Nothing is learned about {project.name} yet. Run: qa learn {project.name}')
    return KnowledgePackage(project.knowledge)


def _export_tests(project: Project, out: Path) -> dict:
    done = playwright_export.write(_package(project), project.load()['url'], out)
    events.say('note', f"{len(done['tests'])} Playwright test(s) written to {out / 'tests' / 'learned.spec.ts'}")
    for goal in done['tests']:
        console.print(f'  - {goal}', markup=False)
    if done['sign_in']:
        events.say('note', f"Signs in first with: {done['sign_in']} (the project's login, or QA_LOGIN_USERNAME and QA_LOGIN_PASSWORD)")
    for why in done['skipped']:
        events.say('note', f'  left out: {why}')
    return done


def cmd_export_tests(args: argparse.Namespace) -> int:
    project = _given_project(args)
    out = Path(args.out) if args.out else project.dir / 'playwright'
    done = _export_tests(project, out)
    events.emit('done', f"{len(done['tests'])} Playwright test(s) written to {out}", report=str(out / 'tests' / 'learned.spec.ts'))
    console.print(f'Run them: cd "{out}"; npm install; npx playwright test')
    return DONE


def _ready_to_run(project: Project, out: Path) -> str:
    """Writes the tests if there are none yet and installs Playwright beside them, so a repair needs no steps by hand. Gives
    what is missing, or nothing."""
    if not (out / 'playwright.config.ts').is_file():
        _export_tests(project, out)
    if (out / 'node_modules' / '@playwright' / 'test').is_dir():
        return ''
    npm = shutil.which('npm')
    if npm is None:
        return 'npm was not found: install Node.js to run the Playwright tests'
    events.say('note', f'Installing Playwright in {out} (npm install), once')
    done = subprocess.run([npm, 'install', '--no-audit', '--no-fund'], cwd=out, capture_output=True, text=True, encoding='utf-8', errors='replace')
    return '' if done.returncode == 0 else f"npm install failed: {(done.stderr or done.stdout).strip()[-400:]}"


def cmd_repair_tests(args: argparse.Namespace) -> int:
    project = _given_project(args)
    out = Path(args.out) if args.out else project.dir / 'playwright'
    if problem := _ready_to_run(project, out):
        events.emit('fatal', problem)
        console.print(f'[red]{problem}[/]')
        return COULD_NOT

    async def learn_once() -> int:
        return await learn(project, argparse.Namespace(**{**vars(args), 'visits': 1}))

    try:
        done = asyncio.run(playwright_repair.repair(project.dir, out, project.load()['url'], lambda: _package(project), learn_once))
    except RuntimeError as e:
        events.emit('fatal', str(e))
        console.print(f'[red]{e}[/]')
        return COULD_NOT
    if not done['failed']:
        events.say('done', 'Every Playwright test passed: nothing to repair.')
        return DONE

    def show(heading: str, items: list[dict]) -> None:
        events.say('note', heading)
        for f in items:
            console.print(f"  - {f['title']}: {f['error']}", markup=False)

    if done['needs_login']:
        show("Set the project's login, then repair again:", done['needs_login'])
    if done['repaired']:
        show(f"Repaired {len(done['repaired'])} test(s): the learner found their controls again and they pass now", done['repaired'])
    if done['still_failing']:
        show('Still failing (a control the learner could not find again, or a browser that did not open):', done['still_failing'])
    if done['likely_bugs']:
        show('Likely bugs, left as they are: the steps ran but the site answered differently', done['likely_bugs'])
    for bug in done['likely_bugs']:
        events.emit('finding', f"Playwright test fails: {bug['title']}", severity='medium', evidence=bug['error'],
                    nextStep='The steps still run but the site answers differently. Check it by hand; the test was left as it was.')
    counts = [f"{len(done[k])} {label}" for k, label in (('repaired', 'repaired'), ('still_failing', 'still failing'),
                                                         ('likely_bugs', 'likely bugs'), ('needs_login', 'need a login')) if done[k]]
    events.emit('done', f"{len(done['failed'])} Playwright test(s) failed: {', '.join(counts)}", report=str(out))
    # As with qa test, a driving program reads likely bugs as findings: finding them is the work done
    if events.on() and not done['still_failing'] and not done['needs_login']:
        return DONE
    return BUGS if done['likely_bugs'] else COULD_NOT if done['still_failing'] or done['needs_login'] else DONE


def features(package: KnowledgePackage) -> list[tuple[str, int]]:
    """The features there are cases for, named by the parts of the pages' routes, with how many cases each would test."""
    words: set[str] = set()
    for case in build_cases(package, None):
        for page in case.pages:
            # The first part that names something is the area of the site, like /pim/... or /account/...: deeper parts name pages
            parts = [w for w in re.split(r'[/{}]+', page.lower()) if len(w) > 2 and w.isalpha() and w not in NOT_FEATURES]
            words |= set(parts[:1])
    found = [(w, len(build_cases(package, w))) for w in sorted(words)]
    return sorted((f for f in found if f[1]), key=lambda f: -f[1])


def cmd_knowledge(args: argparse.Namespace) -> int:
    project = need(args.name)
    package = _package(project)
    read = package.read
    if args.view == 'summary':
        counts = json.loads((project.knowledge / 'manifest.json').read_text(encoding='utf-8')).get('counts', {})
        overview = read('website_profile.json') or {}
        flows = read('behaviour/flows.json')
        worked = sum(f.get('verdict') == 'worked' or (f.get('verdict') in ('', None) and f.get('last_visit')) for f in flows)
        claims = read('intelligence/claims.json')
        table = Table(show_header=False, box=None)
        for key, value in [
            ('Site', overview.get('purpose') or project.load()['url']),
            (
                'Pages',
                f"{counts.get('structure/pages.json', 0)} understood, {counts.get('structure/routes.json', 0)} routes, {counts.get('structure/page_templates.json', 0)} templates",
            ),
            ('Flows', f'{len(flows)} known, {worked} run'),
            ('API endpoints', str(counts.get('application_data/api_catalog.json', 0))),
            (
                'Components',
                f"{counts.get('components/widgets.json', 0)} lists, tabs, pagers and filters; {counts.get('components/component_inventory.json', 0)} controls",
            ),
            (
                'Claims',
                ', '.join(
                    f"{sum(c.get('status') == s for c in claims)} {s}" for s in ('observed', 'inferred', 'unverified', 'contradicted', 'stale')
                ),
            ),
            ('Read more', f"{project.dir / 'site_knowledge.md'}  and  {project.knowledge}"),
        ]:
            table.add_row(f'[bold]{key}[/]', str(value))
        console.print(table)
    elif args.view == 'features':
        found = features(package)
        table = Table('Feature', 'Test cases')
        for word, count in found:
            table.add_row(word, str(count))
        console.print(table if found else 'No features with test cases yet: learn more with qa learn.')
        if found:
            console.print(f'Test one with: qa test {project.name} --feature {found[0][0]}   (any words work, like "sign in")')
    elif args.view == 'pages':
        table = Table('Route', 'Opened')
        for route in read('structure/routes.json')[: args.limit]:
            table.add_row(route['route'], 'yes' if route.get('opened') else 'no')
        console.print(table)
    elif args.view == 'flows':
        table = Table('Page', 'What it does', 'Result')
        for flow in read('behaviour/flows.json')[: args.limit]:
            table.add_row(flow.get('page', ''), str(flow.get('goal', ''))[:80], flow.get('verdict') or 'not run')
        console.print(table)
    elif args.view == 'operations':
        operations = read('behaviour/operations.json') if 'behaviour/operations.json' in package.manifest.get('files', []) else []
        table = Table('Page', 'Operation', 'Kind', 'Fields', 'Request', 'Shows in')
        for op in operations[: args.limit]:
            fields = ', '.join(f['name'] + ('*' if f['required'] else '') for f in op['fields'])
            shown = ', '.join(p for place in op['shows_in'] for p in place['pages'])
            table.add_row(op['page'], op['name'], op['kind'], fields[:60], op['submit']['request'], shown[:40])
        console.print(table if operations else 'No operations known yet: learn more with qa learn.')
    elif args.view == 'apis':
        table = Table('Endpoint', 'Answers', 'Seen')
        for api in read('application_data/api_catalog.json')[: args.limit]:
            table.add_row(f"{api['method']} {api['route']}", ', '.join(map(str, api.get('statuses') or [])), str(api.get('seen', '')))
        console.print(table)
    elif args.view == 'gaps':
        gaps = read('intelligence/knowledge_gaps.json')
        for kind, title in [
            ('unopened_pages', 'Pages seen but not opened'),
            ('untested_pages', 'Pages opened but not tried'),
            ('uncertain', 'Results it is unsure of'),
            ('unverified_claims', 'Claims not yet checked'),
        ]:
            found = gaps.get(kind) or []
            console.print(f'[bold]{title}: {len(found)}[/]')
            for gap in found[: args.limit] if kind.endswith('pages') else []:
                console.print(f"  {gap.get('page')}" + (f" ({gap['label']})" if gap.get('label') else ''), markup=False)
    elif args.view == 'export':
        memory = LearningMemory(project.dir, project.host, read_only=True)
        try:
            console.print(f'Exported to {export(memory, Path(args.out).resolve() if args.out else project.knowledge)}')
        finally:
            memory.close()
    return DONE


# ---------------------------------------------------------------------------------------------------------------- testing


def _snapshot(project: Project, run_dir: Path) -> KnowledgePackage:
    """The knowledge as it is now, copied into the run: learning that happens later can't change what the cases came from."""
    memory = LearningMemory(project.dir, project.host, read_only=True)
    try:
        return KnowledgePackage(export(memory, run_dir / 'knowledge'))
    finally:
        memory.close()


def _assigned_first(cases: list) -> list:
    """The cases the Project manager's assignment names come first (hints.assignment), in their usual order; for a re-test,
    only those. Without an assignment, the cases as they are."""
    focus, only = hints.assignment()
    if not focus:
        return cases
    about = lambda case: len(focus & hints.stems(' '.join([case.title, *case.pages])))
    named = [c for c in cases if about(c)]
    events.say('note', f"My assignment names {len(named)} of {len(cases)} test cases: {'only those' if only and named else 'those first'}")
    return sorted(named, key=about, reverse=True) + ([] if only and named else [c for c in cases if not about(c)])


SMOKE_KINDS, SMOKE_MOST = (WORKFLOW, FEATURE, ACCESS), 15


def suite_of(cases: list, suite: str) -> list:
    """The smoke suite: the main journeys and features, and who may reach what, by what was seen working, at most 15 so it
    runs in minutes. Full, or none named, is every case. A requirement's suite is --feature in its words."""
    if suite != 'smoke':
        return cases
    # What was seen working first; room left goes to the features seen working once, so one sure login case never leaves
    # the rest of a site untested
    main = [c for c in cases if c.kind in SMOKE_KINDS]
    return (sorted(main, key=lambda c: c.weight != CONFIRMABLE) or cases)[:SMOKE_MOST]


CHECKPOINT = 'checkpoint.jsonl'  # one finished case per line, so a run cut short carries on from the next case


def unfinished_run(project: Project, slug: str) -> Path | None:
    """The newest test run of this feature that was cut short: its cases began, its results were never written."""
    name = re.compile(r'\d{8}-\d{6}' + (f'-{re.escape(slug)}' if slug else ''))
    runs = [p for p in project.runs_dir.glob('*') if name.fullmatch(p.name) and (p / 'knowledge').is_dir() and not (p / 'results.json').exists()]
    return max(runs, key=lambda p: p.name, default=None)


def read_checkpoint(run_dir: Path) -> list[CaseResult]:
    """The cases a run finished; a line half-written when it was killed is skipped, and that case runs again."""
    path, done = run_dir / CHECKPOINT, []
    for line in path.read_text(encoding='utf-8').splitlines() if path.exists() else []:
        try:
            done.append(CaseResult.model_validate_json(line))
        except ValueError:
            continue
    return done


async def test(project: Project, args: argparse.Namespace) -> int:
    _save_given_login(project, args)
    config = project.load()
    url, feature = config['url'], args.feature or ''
    allow_forms = bool(config.get('allow_forms')) or is_local_dev_host(url)
    profile = project.profile()
    suite = getattr(args, 'suite', None) or 'full'
    slug = re.sub(r'[^\w]+', '-', feature.lower()).strip('-') + ('-smoke' if suite == 'smoke' else '')
    slug = slug.strip('-')
    resumed = unfinished_run(project, slug) if getattr(args, 'resume', False) else None
    run_dir = resumed or project.runs_dir / (datetime.now().strftime('%Y%m%d-%H%M%S') + (f'-{slug}' if slug else ''))
    try:
        ensure_llm_ready()
    except LlmNotReady as e:
        events.emit('fatal', f'Stopped before testing: {e}')
        console.print(f'[red]Stopped before testing:[/] {e}')
        return COULD_NOT
    console.print(
        f"\n[bold]Testing {project.name}[/]{f' (feature: {feature})' if feature else ''}; forms {'allowed' if allow_forms else 'not allowed'}"
    )
    if resumed:
        events.say('note', f'Carrying on the run cut short in {resumed.name}, from the cases it had not finished')
    elif not (project.dir / 'site_memory.db').exists() or args.learn_first:
        if args.no_learning:
            console.print(f'Nothing is learned about {project.name} yet. Run: qa learn {project.name}')
            return COULD_NOT
        if await learn(project, args) == COULD_NOT:
            return COULD_NOT
    package = KnowledgePackage(run_dir / 'knowledge') if resumed else _snapshot(project, run_dir)
    requirements = json.loads(Path(args.requirements).read_text(encoding='utf-8')) if getattr(args, 'requirements', None) else None
    cases = build_cases(package, feature or None, requirements)
    if not cases and feature and not args.no_learning and not resumed:
        console.print(f'\nNothing known matches "{feature}": learning more first')
        await learn(project, args)
        package = _snapshot(project, run_dir)
        cases = build_cases(package, feature, requirements)
    if not cases:
        events.emit('fatal', f"No test cases: nothing known {'matches ' + repr(feature) if feature else 'can be tested yet'}")
        console.print(
            f"\nNo test cases: nothing known {'matches ' + repr(feature) if feature else 'can be tested yet'}. See: qa knowledge {project.name} features"
        )
        shutil.rmtree(run_dir, ignore_errors=True)
        return COULD_NOT

    cases = _assigned_first(suite_of(cases, suite))
    console.print(f"Test cases drafted: {write_report(cases, package, run_dir / 'test_cases.html', url, feature=feature)}")
    kept = run_dir / 'memory'
    memory = LearningMemory(kept if resumed and (kept / 'site_memory.db').exists() else copy_memory(project.dir, run_dir), project.host)
    factory = browser_factory(
        url,
        memory,
        project.dir,
        run_dir,
        headless=not args.watch,
        allow_forms=allow_forms, passwords=_passwords(config),
        profile=profile,
        keep_session=not getattr(args, 'fresh_browser', False),
        ask_before_risky=getattr(args, 'ask_before_risky', 0),
        keyboard_only=getattr(args, 'keyboard_only', False),
    )
    results = read_checkpoint(run_dir) if resumed else []
    finished = {r.case_id for r in results}
    try:
        for number, case in enumerate(cases, 1):
            if events.cancelled():
                break  # stopped by a person: the cases run so far are reported
            if case.id in finished:
                continue
            try:
                ensure_llm_ready()  # a model server that died mid-run is started again; one that can't be ends the run, to resume later
            except LlmNotReady as e:
                events.say('note', f'Stopped after {len(results)} of {len(cases)} cases, as the model stopped answering: {e}. Resume to carry on')
                return CUT_SHORT
            # A driving program reads each case as JSON lines; printing the text too would show every case twice
            if not events.on():
                console.print(f'\n[{number}/{len(cases)}] {case.kind}: {case.title[:90]}', markup=False)
            events.emit('flow_started', f'{case.kind}: {case.title}')
            result = await run_case(case, memory, url, factory, out_dir=run_dir, session=number)
            events.emit('flow_result', result.actual[:300], verdict=events.VERDICTS.get(result.status, 'unclear'))
            colour = {'passed': 'green', 'failed': 'red', 'inconclusive': 'yellow'}.get(result.status, 'magenta')
            if not events.on():
                console.print(f'    [{colour}]{result.status.upper()}[/]: {result.actual[:150]}')
            results.append(result)
            with (run_dir / CHECKPOINT).open('a', encoding='utf-8') as checkpoint:
                checkpoint.write(result.model_dump_json() + '\n')
        bugs = triage(results, cases)
        if bugs and not args.no_confirm:
            console.print(f'\nRe-running the shortest case of each of {len(bugs)} bugs in a clean browser')
            await confirm(bugs, cases, lambda case: run_case(case, memory, url, factory, out_dir=run_dir, session=len(results) + 1, attempt=2))
    finally:
        memory.close()

    write_bug_reports(bugs, run_dir, url, 'local development' if is_local_dev_host(url) else url)
    report = write_report(cases, package, run_dir / 'report.html', url, results, feature=feature, bugs=bugs)
    saved = {
        'project': project.name,
        'url': url,
        'feature': feature,
        'suite': suite,
        'build': getattr(args, 'build', None) or '',
        'results': [r.model_dump() for r in results],
        'bugs': [b.model_dump() for b in bugs],
    }
    (run_dir / 'results.json').write_text(json.dumps(saved, indent=1), encoding='utf-8')
    confirmed = [b for b in bugs if b.status == CONFIRMED]
    console.print(
        f'\n[bold]{len(cases)} test cases: {_result_line(saved)}[/] ({sum(r.status == FAILED for r in results)} failed cases, {len(bugs)} bugs found)'
    )
    for bug in bugs:
        console.print(f'  {bug.id} {bug.severity:8} {bug.status:22} {bug.title[:90]}', markup=False)
        if bug.status != 'not reproduced':
            events.emit(
                'finding',
                bug.title,
                severity=events.SEVERITIES.get(bug.severity, 'medium'),
                page=(bug.routes or [''])[0],
                evidence='; '.join([bug.actual, *bug.evidence][:3]),
                nextStep=f"{bug.status}. Steps: {' > '.join(bug.steps[:8])}",
                report=str(run_dir / 'bugs' / f'{bug.id}.md'),
            )
    events.emit('done', f'{len(cases)} test cases: {_result_line(saved)}. Report: {report}', report=str(report))
    console.print(f'Report: {report}\nOpen it with: qa report {project.name}')
    # Exit 1 lets a CI job stop on bugs. A driving program reads the findings instead: for it, finding bugs is the work done (docs/AGENT_PROTOCOL.md)
    return BUGS if confirmed and not events.on() else DONE


def cmd_test(args: argparse.Namespace) -> int:
    if args.all:
        worst = DONE
        for project in projects():
            worst = max(worst, asyncio.run(test(project, args)))
        return worst
    if not args.name:
        raise SystemExit('Name a project, or give --all')
    return asyncio.run(test(_given_project(args), args))


def cmd_run(args: argparse.Namespace) -> int:
    args.learn_first, args.no_learning, args.all = True, False, False
    return asyncio.run(test(_given_project(args), args))


# ---------------------------------------------------------------------------------------------------------------- results


async def test_api(project: Project, args: argparse.Namespace) -> int:
    """The API tester: cases per endpoint of the learned API catalog (and an OpenAPI file), sent straight to the server. Signed-in
    cases use the session the learned sign-in makes in a browser, or the headers given (a token, for an API with no pages)."""
    from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
    from qa_agents.functional.api_tests import Sessions, browser_sign_in, draft, endpoints_from, read_openapi, run_all

    _save_given_login(project, args)
    config = project.load()
    url = config['url']
    allow_forms = bool(config.get('allow_forms')) or is_local_dev_host(url)
    run_dir = project.runs_dir / (datetime.now().strftime('%Y%m%d-%H%M%S') + '-api')
    if not (project.dir / 'site_memory.db').exists() and not args.openapi:
        console.print(f'Nothing is learned about {project.name} yet, and no --openapi file. Run: qa learn {project.name}')
        return COULD_NOT
    package = _snapshot(project, run_dir) if (project.dir / 'site_memory.db').exists() else None
    catalog = package.read('application_data/api_catalog.json') if package else []
    operations = package.read('behaviour/operations.json') if package and 'behaviour/operations.json' in package.manifest.get('files', []) else []
    endpoints = endpoints_from(catalog, read_openapi(args.openapi) if args.openapi else None)
    allow_forms = allow_forms and _passwords(config)  # ponytail: no accounts means no API writes at all; skip only sign-up endpoints if writes are wanted
    cases = draft(endpoints, operations, allow_writes=allow_forms)
    if not cases:
        events.emit('fatal', 'No API test cases: no endpoint is known. Learn the site, or give --openapi')
        console.print('No API test cases: no endpoint is known. Learn the site, or give --openapi')
        shutil.rmtree(run_dir, ignore_errors=True)
        return COULD_NOT
    console.print(
        f"\n[bold]API testing {project.name}[/]: {len(endpoints)} endpoints, {len(cases)} cases; writes {'allowed' if allow_forms else 'not allowed'}"
    )
    parts = urlsplit(url)
    gate = ExplorationSafetyGate(
        DomainPolicyConfig(
            authorized_hostnames=[parts.hostname],
            allow_custom_ports=parts.port is not None,
            defer_ambiguous_submissions=not allow_forms,
            allow_credentials=True,
        )
    )
    headers = dict(h.split(':', 1) for h in args.header or [] if ':' in h)
    headers = {k.strip(): v.strip() for k, v in headers.items()}
    memory = LearningMemory(copy_memory(project.dir, run_dir), project.host) if package else None
    sign_in = None  # pyright: ignore[reportAssignmentType]
    if package and not headers:
        factory = browser_factory(url, memory, project.dir, run_dir, headless=not args.watch, allow_forms=allow_forms, profile=project.profile(),
                                  passwords=_passwords(config))
        learned_way = browser_sign_in(package, factory)

        async def sign_in() -> dict | None:
            try:
                ensure_llm_ready()
            except LlmNotReady as e:
                console.print(f'[yellow]Not signing in:[/] {e}')
                return None
            console.print('Signing in as learned, in a browser, for the cases that need a session')
            return await learned_way()

    def show(case, result) -> None:
        events.emit('flow_result', f'{case.title}: {result.actual[:250]}', verdict=events.VERDICTS.get(result.status, 'unclear'))
        if not events.on():
            colour = {'passed': 'green', 'failed': 'red', 'inconclusive': 'yellow'}.get(result.status, 'magenta')
            console.print(f'  [{colour}]{result.status.upper():12}[/] {case.title[:90]}', markup=True)
            if result.status != 'passed':
                console.print(f'               {result.actual[:150]}', markup=False)

    sessions = Sessions(url, endpoints, gate, sign_in, allow_writes=allow_forms, allow_delete=bool(config.get('allow_delete')), headers=headers)
    try:
        results, bugs = await run_all(cases, sessions, confirm_bugs=not args.no_confirm, on_result=show)
    finally:
        if memory is not None:
            memory.close()
    write_bug_reports(bugs, run_dir, url, 'local development' if is_local_dev_host(url) else url)
    report = write_report(cases, package, run_dir / 'report.html', url, results, feature='API', bugs=bugs) if package else None
    saved = {
        'project': project.name,
        'url': url,
        'feature': 'API',
        'kind': 'api',
        'build': args.build or '',
        'results': [r.model_dump() for r in results],
        'bugs': [b.model_dump() for b in bugs],
    }
    (run_dir / 'results.json').write_text(json.dumps(saved, indent=1), encoding='utf-8')
    confirmed = [b for b in bugs if b.status == CONFIRMED]
    console.print(f'\n[bold]{len(cases)} API cases: {_result_line(saved)}[/] ({len(bugs)} bugs found)')
    for bug in bugs:
        console.print(f'  {bug.id} {bug.severity:8} {bug.status:22} {bug.title[:90]}', markup=False)
        if bug.status != 'not reproduced':
            events.emit(
                'finding',
                bug.title,
                severity=events.SEVERITIES.get(bug.severity, 'medium'),
                page=(bug.routes or [''])[0],
                evidence='; '.join([bug.actual, *bug.evidence][:3]),
                nextStep=f"{bug.status}. Steps: {' > '.join(bug.steps[:8])}",
                report=str(run_dir / 'bugs' / f'{bug.id}.md'),
            )
    events.emit('done', f'{len(cases)} API cases: {_result_line(saved)}' + (f'. Report: {report}' if report else ''), report=str(report or run_dir))
    console.print(f'Results: {run_dir}')
    return BUGS if confirmed and not events.on() else DONE


def cmd_test_api(args: argparse.Namespace) -> int:
    return asyncio.run(test_api(_given_project(args), args))


def _run_dir(project: Project, run: str | None) -> Path:
    runs = project.runs()
    if not runs:
        raise SystemExit(f'{project.name} has no test runs yet. Run: qa test {project.name}')
    if not run or run == 'latest':
        return runs[-1]
    matching = [r for r in runs if r.name.startswith(run)]
    if not matching:
        raise SystemExit(f'No run {run}. See: qa runs {project.name}')
    return matching[-1]


def cmd_audit(args: argparse.Namespace) -> int:
    from qa_agents.specialists.command import run_audit

    return asyncio.run(run_audit(_given_project(args), args, say=lambda text: console.print(text, markup=False)))


def cmd_baselines(args: argparse.Namespace) -> int:
    from qa_agents.specialists.command import run_baselines

    return run_baselines(need(args.name), args, say=lambda text: console.print(text, markup=False))


def cmd_runs(args: argparse.Namespace) -> int:
    project = need(args.name)
    table = Table('Run', 'Feature', 'Cases', 'Result')
    for run in project.runs()[-args.limit :]:
        saved = json.loads((run / 'results.json').read_text(encoding='utf-8'))
        table.add_row(run.name, saved.get('feature') or 'everything', str(len(saved['results'])), _result_line(saved))
    console.print(table if project.runs() else f'No test runs yet. Run: qa test {project.name}')
    return DONE


def cmd_report(args: argparse.Namespace) -> int:
    run = _run_dir(need(args.name), args.run)
    page = run / ('test_cases.html' if args.cases else 'report.html')
    console.print(f'Opening {page}')
    webbrowser.open(page.as_uri())
    return DONE


def cmd_bugs(args: argparse.Namespace) -> int:
    project = need(args.name)
    table = Table('Run', 'Bug', 'Severity', 'Status', 'What', 'Report')
    found = 0
    for run in project.runs():
        for bug in json.loads((run / 'results.json').read_text(encoding='utf-8')).get('bugs', []):
            if args.all or bug['status'] == CONFIRMED:
                found += 1
                table.add_row(run.name, bug['id'], bug['severity'], bug['status'], bug['title'][:70], str(run / 'bugs' / f"{bug['id']}.md"))
    console.print(table if found else f"No {'' if args.all else 'confirmed '}bugs in {len(project.runs())} runs.")
    return BUGS if found else DONE


# ---------------------------------------------------------------------------------------------------------------- tools


def _script(name: str, *args: str) -> int:
    """One of the bench or check scripts in agents/benches, with the packages importable."""
    env = {**os.environ, 'PYTHONPATH': python_path()}
    return subprocess.run([sys.executable, str(AGENTS_DIR / 'benches' / name), *args], cwd=AGENTS_DIR, env=env, check=False).returncode


def cmd_bench(args: argparse.Namespace) -> int:
    watch = [] if args.watch else ['--headless']
    script = {'functional': 'run_functional_bench.py', 'learning': 'run_accuracy_check.py', 'sites': 'run_site_bench.py'}[args.kind]
    return _script(script, '--runs', str(args.runs), *watch, *args.extra)


def cmd_check(args: argparse.Namespace) -> int:
    return _script('run_release_checks.py', *(['--quick'] if args.quick else []))


def cmd_llm(args: argparse.Namespace) -> int:
    if args.action == 'status':
        up = llm_answers()
        console.print('The local LLM is running.' if up else 'The local LLM is not running. Start it with: qa llm start')
        return DONE if up else COULD_NOT
    if args.action == 'start':
        try:
            ensure_llm_ready(start=True)
        except LlmNotReady as e:
            console.print(f'[red]{e}[/]')
            return COULD_NOT
        console.print('The local LLM is running.')
        return DONE
    import psutil

    stopped = [p.pid for p in psutil.process_iter(['name']) if (p.info['name'] or '').lower().startswith('llama-server') and not p.kill()]
    console.print(f'Stopped the local LLM ({len(stopped)} process).' if stopped else 'The local LLM was not running.')
    return DONE


def cmd_lessons(args: argparse.Namespace) -> int:
    lessons = Lessons.from_env()
    if lessons is None:
        console.print('Lessons are off (NTESTS_LESSONS=off).')
        return 0
    try:
        if args.action == 'rebuild':
            console.print(f'{lessons.rebuild(DATA_HOME)} answer(s) taken from the site memories under {DATA_HOME}')
        for what, count in lessons.summary().items():
            console.print(f'  {what}: {count}')
        console.print(f'Kept in {lessons.path}')
    finally:
        lessons.close()
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    checks = [('Python', sys.version_info >= (3, 11), f'{sys.version.split()[0]} (3.11 or newer needed)')]
    HOME.mkdir(parents=True, exist_ok=True)
    checks.append(('Workspace', os.access(HOME, os.W_OK), str(HOME)))
    checks.append(('Local LLM', llm_answers(), 'running' if llm_answers() else 'not running: qa llm start (the commands also start it)'))

    async def browser_starts() -> str:
        """The browser the agents would use, by name, or '' when none starts."""
        from qa_agents.drivers.web_playwright import start_playwright_driver

        try:
            driver = await asyncio.wait_for(start_playwright_driver('about:blank', None), timeout=90)
        except Exception:
            return ''
        await driver.close()
        return driver.browser_name

    started = asyncio.run(browser_starts())
    checks.append(('Browser', bool(started), f'{started} starts headless' if started else 'did not start: install Chrome, or run: python -m playwright install chromium'))
    checks.append(('Projects', True, ', '.join(p.name for p in projects()) or 'none yet: qa project add <name> <url>'))
    table = Table('Check', 'OK', 'Detail')
    for name, ok, detail in checks:
        table.add_row(name, '[green]yes[/]' if ok else '[red]no[/]', detail)
    console.print(table)
    return DONE if all(ok for name, ok, _ in checks if name != 'Local LLM') else COULD_NOT


# ---------------------------------------------------------------------------------------------------------------- parser

EXAMPLES = {
    'project': 'qa project add shop https://practicesoftwaretesting.com/ --allow-forms\n  qa project login shop\n  qa project list\n  qa project show shop',
    'learn': 'qa learn shop\n  qa learn shop --visits 3 --actions 60 --watch',
    'knowledge': 'qa knowledge shop\n  qa knowledge shop features\n  qa knowledge shop apis --limit 50',
    'export-tests': 'qa export-tests shop\n  qa export-tests shop --out ../shop-e2e',
    'repair-tests': 'qa repair-tests shop\n  qa repair-tests shop --watch',
    'test': 'qa test shop\n  qa test shop --feature "sign in"\n  qa test shop --feature checkout --learn-first\n  qa test --all',
    'run': 'qa run shop --feature search',
    'report': 'qa report shop\n  qa report shop 20261106-2152 --cases',
    'bench': 'qa bench functional\n  qa bench learning --runs 3',
}


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog='qa',
        description='Learn websites and test them, one project per website.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='Start: qa doctor, then qa project add <name> <url>, qa learn <name>, qa test <name>.',
    )
    commands = root.add_subparsers(dest='command', required=True, metavar='command')

    def command(name: str, help: str, func, parent=commands) -> argparse.ArgumentParser:
        p = parent.add_parser(
            name,
            help=help,
            description=help,
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog=f'Examples:\n  {EXAMPLES[name]}' if name in EXAMPLES else None,
        )
        if func:
            p.set_defaults(func=func)
        return p

    def watch(p: argparse.ArgumentParser) -> None:
        p.add_argument('--watch', action='store_true', help='Show the browser (runs are headless without it)')
        p.add_argument(
            '--fresh-browser',
            action='store_true',
            help="Start signed out, with no cookies or storage. Without it the browser keeps the project's last session, so a login carries over",
        )
        p.add_argument(
            '--ask-before-risky',
            type=int,
            default=0,
            metavar='SECONDS',
            help='Ask before deleting, paying, publishing or changing security settings instead of refusing, waiting this long (no answer is a no)',
        )

    def driven(p: argparse.ArgumentParser) -> None:
        """What a program that runs the agents, like the desktop app, passes instead of keeping a qa project up to date itself."""
        p.add_argument('--url', help='Make the project, or update it, with this start URL first')
        p.add_argument('--allow-forms', action='store_true', help='With --url: the site may be sent forms')
        p.add_argument('--no-accounts', action='store_true', help='No test accounts: never type a password, so no sign-ups and no signing in, unless you saved a login')
        p.add_argument('--field', action='append', default=[], metavar='NAME=VALUE', help='With --url: a value a field must get. Repeat for more')
        p.add_argument('--json', action='store_true', help='Also print what happens as JSON lines (docs/AGENT_PROTOCOL.md)')

    project = command('project', 'Add, change, list and remove projects', None)
    sub = project.add_subparsers(dest='action', required=True, metavar='action')
    p = command('add', 'Add a project for a website', cmd_project_add, sub)
    p.add_argument('name')
    p.add_argument('url', help='Where the agents start, like the home or sign-in page')
    p.add_argument('--allow-forms', action='store_true', help='Let the agents send forms and make test accounts. Only for sites you may test')
    p.add_argument('--no-accounts', action='store_true', help='No test accounts: never type a password, so no sign-ups and no signing in, unless you saved a login')
    p.add_argument('--upload-file', action='append', default=[], help='A file the agents may upload, like a photo. Repeat for more')
    p.add_argument('--visits', type=int, default=2, help='Visits per qa learn (default 2)')
    p.add_argument('--actions', type=int, default=DEFAULT_ACTIONS, help=f'Most actions per visit (default {DEFAULT_ACTIONS})')
    p = command('edit', 'Change a project', cmd_project_edit, sub)
    p.add_argument('name')
    p.add_argument('--url')
    p.add_argument('--allow-forms', dest='allow_forms', action='store_true', default=None)
    p.add_argument('--no-forms', dest='allow_forms', action='store_false')
    p.add_argument('--no-accounts', dest='no_accounts', action='store_true', default=None)
    p.add_argument('--accounts', dest='no_accounts', action='store_false')
    p.add_argument('--upload-file', action='append', default=[])
    p.add_argument('--no-upload-file', action='append', default=[])
    p.add_argument('--field', action='append', help='A value to type in fields matching a keyword: --field "phone=5550100"')
    p.add_argument('--visits', type=int)
    p.add_argument('--actions', type=int)
    p = command('login', "Save the site's test login (asked for, the password hidden as you type)", cmd_project_login, sub)
    p.add_argument('name')
    p.add_argument('--username', help='Given here instead of asked for')
    p.add_argument('--password', help='Stays in shell history: prefer the QA_PASSWORD environment variable')
    p.add_argument('--clear', action='store_true', help='Remove the saved login')
    command('list', 'List the projects', cmd_project_list, sub)
    p = command('show', "Show a project's settings and what is known", cmd_project_show, sub)
    p.add_argument('name')
    p = command('import', 'Make a project from a site folder the learning agent wrote before', cmd_project_import, sub)
    p.add_argument('folder')
    p.add_argument('--name')
    p.add_argument('--url', help="Where the agents start (default: the first page it learned)")
    p.add_argument('--allow-forms', action='store_true')
    p = command('remove', 'Move a project to the archive (nothing is deleted)', cmd_project_remove, sub)
    p.add_argument('name')

    p = command('learn', 'Let the learning agent learn the site', cmd_learn)
    p.add_argument('name')
    p.add_argument('--username', help='Test login username (saved to project)')
    p.add_argument('--password', help='Test login password (saved to project). Stays in shell history: prefer the QA_PASSWORD environment variable')
    p.add_argument('--visits', type=int, help="Visits (default: the project's, 2)")
    p.add_argument('--actions', type=int, help=f"Most actions per visit (default: the project's, {DEFAULT_ACTIONS})")
    p.add_argument(
        '--keyboard-only', action='store_true', help='Reach and use every control with the keyboard only; what it cannot is an accessibility finding'
    )
    p.add_argument('--pace', choices=['fast', 'human'], help="The agent's pointer and typing speed (default: human when watched, else fast)")
    watch(p)
    driven(p)

    p = command('knowledge', 'Show what is known about the site', cmd_knowledge)
    p.add_argument('name')
    p.add_argument('view', nargs='?', default='summary', choices=['summary', 'features', 'pages', 'flows', 'operations', 'apis', 'gaps', 'export'])
    p.add_argument('--limit', type=int, default=30)
    p.add_argument('--out', help='For export: where to write the package')

    p = command('export-tests', 'Write the flows that worked as Playwright tests, to rerun without a model', cmd_export_tests)
    p.add_argument('name')
    p.add_argument('--out', help="Where to write the Playwright project (default: the project's playwright folder)")
    driven(p)

    p = command('repair-tests', 'Run the exported Playwright tests and let the learner repair those whose controls moved', cmd_repair_tests)
    p.add_argument('name')
    p.add_argument('--out', help="Where the Playwright project is (default: the project's playwright folder)")
    p.add_argument('--actions', type=int, help=f"Most actions for the learner's visit (default: the project's, {DEFAULT_ACTIONS})")
    watch(p)
    driven(p)

    for name, help, func in [
        ('test', 'Test the site, or one feature of it, from what is known', cmd_test),
        ('run', 'Learn the site, then test it', cmd_run),
    ]:
        p = command(name, help, func)
        p.add_argument('name', nargs='?' if name == 'test' else None)
        p.add_argument('--username', help='Test login username (saved to project)')
        p.add_argument(
            '--password', help='Test login password (saved to project). Stays in shell history: prefer the QA_PASSWORD environment variable'
        )
        p.add_argument('--feature', help='Only this feature, in your words: "sign in", "PIM", "checkout"')
        p.add_argument('--visits', type=int, help='Visits when it learns first')
        p.add_argument('--actions', type=int)
        p.add_argument('--no-confirm', action='store_true', help="Don't re-run each bug in a clean browser to confirm it")
        p.add_argument('--suite', choices=('smoke', 'full'), help='smoke: the main journeys only, at most 15 cases; full: every case (default)')
        p.add_argument('--resume', action='store_true', help='Carry on the last run of this feature that was cut short, from the cases it had not finished')
        p.add_argument(
            '--requirements',
            help='A JSON file of what fields must hold, by operation and field name, checked as well as what '
            'the site declares: {"Add Employee": {"First Name": {"required": true, "maxlength": 30}}}',
        )
        watch(p)
        driven(p)
        if name == 'test':
            p.add_argument('--all', action='store_true', help='Test every project')
            p.add_argument('--learn-first', action='store_true', help='Learn the site before testing')
            p.add_argument('--no-learning', action='store_true', help="Never learn, even when nothing is known")
            p.add_argument('--build', help='The build these results are for, as the release gate reads them')

    p = command('test-api', "Test the site's API: each endpoint by contract, sign-in, required fields, types, limits and read-back", cmd_test_api)
    p.add_argument('name')
    p.add_argument('--openapi', help='An OpenAPI file (JSON or YAML) of the API: its endpoints, required fields and limits join what was learned')
    p.add_argument(
        '--header', action='append', help='A header for signed-in cases, like "Authorization: Bearer <token>", instead of signing in as learned'
    )
    p.add_argument('--no-confirm', action='store_true', help="Don't re-run each bug in a clean session to confirm it")
    p.add_argument('--build', help='The build these results are for, as the release gate reads them')
    p.add_argument('--username', help='Test login username (saved to project)')
    p.add_argument('--password', help='Test login password (saved to project)')
    watch(p)
    driven(p)

    p = command(
        'audit',
        'The specialists on the screens the learner knows: accessibility (WCAG 2.2 A and AA), speed (Core Web Vitals, light load), visual (baselines) and security (passive; probes opt-in)',
        cmd_audit,
    )
    p.add_argument('name')
    p.add_argument('--only', help='Which specialists, comma separated; all by default')
    p.add_argument(
        '--test-environment', action='store_true', help='The site is a test environment the client owns: only then may it be loaded or probed'
    )
    p.add_argument('--load', type=int, default=0, metavar='USERS', help='With --test-environment: that many users at once (10 to 50), reads only')
    p.add_argument('--load-seconds', type=float, default=20, help='How long the load lasts (at most 60)')
    p.add_argument('--browsers', help='compatibility: the browsers, the one the flows passed in first (default chrome,msedge,firefox,webkit)')
    p.add_argument('--locales', help='localization: the languages to compare with the first (default de-DE,ar-SA,ja-JP)')
    p.add_argument(
        '--allow-probes',
        action='store_true',
        help='With --test-environment: the security reviewer probes for IDOR, reflected input and SQL errors, reads only',
    )
    p.add_argument('--build', help='The build these results are for, as the release gate reads them')
    watch(p)
    driven(p)

    p = command('baselines', "The visual reviewer's changed pictures waiting for a call, or approve or reject one", cmd_baselines)
    p.add_argument('name')
    p.add_argument('--approve', metavar='KEY', help='The candidate becomes the baseline')
    p.add_argument('--reject', metavar='KEY', help='The candidate is dropped and the change stays a fault')
    p.add_argument('--by', help='Who decided, for the record')

    p = command('runs', 'List the test runs', cmd_runs)
    p.add_argument('name')
    p.add_argument('--limit', type=int, default=20)
    p = command('report', 'Open a test report in the browser', cmd_report)
    p.add_argument('name')
    p.add_argument('run', nargs='?', help='A run, or the start of its name (default: the latest)')
    p.add_argument('--cases', action='store_true', help='Open the drafted test cases instead')
    p = command('bugs', 'List the confirmed bugs of every run', cmd_bugs)
    p.add_argument('name')
    p.add_argument('--all', action='store_true', help='Also the bugs that were not confirmed')

    p = command('bench', 'Measure the agents on sites with known answers', cmd_bench)
    p.add_argument(
        'kind',
        choices=['functional', 'learning', 'sites'],
        help='functional: planted bugs on a local site; learning: local sites; sites: Toolshop and ParaBank',
    )
    p.add_argument('--runs', type=int, default=2)
    p.add_argument('extra', nargs=argparse.REMAINDER, help='Passed on to the bench')
    watch(p)
    p = command('check', 'Run the tests of the agents themselves', cmd_check)
    p.add_argument('--quick', action='store_true', help='Skip what opens a browser')
    p = command('llm', 'Start, stop or check the local LLM', cmd_llm)
    p.add_argument('action', choices=['start', 'stop', 'status'])
    p = command('lessons', 'Show or rebuild what the agents carry from one site to the next', cmd_lessons)
    p.add_argument('action', choices=['show', 'rebuild'], nargs='?', default='show')
    command('doctor', 'Check that everything needed is in place', cmd_doctor)
    return root


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version('ntests-agents')
    except PackageNotFoundError:
        return '0'


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')  # type: ignore[union-attr]
    # On Windows a browser's pipes closed at exit print "I/O operation on closed pipe" tracebacks that mean nothing: hidden
    default_hook = sys.unraisablehook
    sys.unraisablehook = lambda u: None if 'closed pipe' in str(u.exc_value) else default_hook(u)
    args = parser().parse_args(argv)
    turn_on_by_default()  # a person's own runs keep and use lessons; the benches don't, unless asked
    if getattr(args, 'json', False):
        events.turn_on()
        events.start(f'qa {args.command}', _version())
    try:
        return args.func(args)
    except KeyboardInterrupt:
        console.print('\nStopped. What was learned or tested so far is kept.')
        return COULD_NOT


if __name__ == '__main__':
    sys.exit(main())
