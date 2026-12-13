"""Everything the screens can ask for, in one place: the desktop window and `ntests serve` call these by name over HTTP
(`dispatch`). Arguments and answers are JSON-shaped, camelCase, as the Rust app's were."""

from __future__ import annotations

import contextlib
import json
import platform
import re
import shutil
from collections.abc import Callable
from dataclasses import fields
from pathlib import Path
from typing import Any

from ntests import Error, account, agents, findings, gate, health, housekeeping, manager, outside, paths, plans, report, runner, secrets
from ntests.events import parse_all
from ntests.knowledge import Site
from ntests.models import Plan, ProjectInput, RunOptions, Settings, TestData, TestPlan, from_wire, wire
from ntests.runner import Listener
from ntests.store import Store, now


class _Open:
    """The app's store for one command, closed after it."""

    def __enter__(self) -> Store:
        self.store = Store.open_default()
        return self.store

    def __exit__(self, *_):
        self.store.close()


def health_check(**_):
    with _Open() as store:
        return health.check(store.settings())


def start_model(vision=False, **_):
    with _Open() as store:
        health.start_model(store.settings(), vision)


def get_settings(**_):
    with _Open() as store:
        return store.settings()


def save_settings(settings: Settings, **_):
    with _Open() as store:
        store.save_settings(settings)
        return store.settings()


def list_projects(**_):
    with _Open() as store:
        runner.recover(store)
        running = store.running()
        summaries = []
        for project in store.projects():
            site = Site.open(project)
            last = store.runs(project.id, 1)
            summaries.append({
                'project': wire(project), 'overview': wire(site.overview()) if site else None, 'lastRun': wire(last[0]) if last else None,
                'running': wire(next((r for r in running if r.project_id == project.id), None)),
                'openFindings': sum(f.status == 'open' for f in findings.of_project(store, project))})
        return summaries


def get_project(id='', **_):
    with _Open() as store:
        return store.project(id)


def create_project(input: ProjectInput, **_):
    with _Open() as store:
        return store.create_project(input)


def update_project(input: ProjectInput, id='', **_):
    with _Open() as store:
        return store.update_project(id, input)


def delete_project(id='', forget_site=False, **_):
    """Deletes the project's records and logins. What the agents learned and their test runs go too only when asked."""
    with _Open() as store:
        project = store.project(id)
        if any(r.project_id == id for r in store.running()):
            raise Error('conflict', "Stop the project's run first.")
        for keyword in [*project.logins, secrets.IMAP_PASSWORD, secrets.TOTP_SECRET]:
            secrets.delete(id, keyword)
        store.delete_project(id)
        if forget_site:
            shutil.rmtree(paths.project_dir(project.id), ignore_errors=True)


def save_login(project_id='', keyword='', value='', **_):
    with _Open() as store:
        project = store.project(project_id)
        keyword = keyword.strip().lower()
        secrets.save(project_id, keyword, value)
        store.set_logins(project_id, project.logins + ([] if keyword in project.logins else [keyword]))
        return store.project(project_id)


def remove_login(project_id='', keyword='', **_):
    with _Open() as store:
        project = store.project(project_id)
        secrets.delete(project_id, keyword)
        store.set_logins(project_id, [k for k in project.logins if k != keyword])
        return store.project(project_id)


def test_data(project_id='', **_):
    with _Open() as store:
        store.project(project_id)
        inbox = store.test_inbox(project_id)
        return TestData(str(inbox.get('host') or ''), str(inbox.get('user') or ''), int(inbox.get('port') or 993),
                        secrets.read(project_id, secrets.IMAP_PASSWORD) is not None, secrets.read(project_id, secrets.TOTP_SECRET) is not None)


def save_test_data(project_id='', imap_host=None, imap_user=None, imap_port=None, imap_password=None, totp_secret=None, **_):
    """Sets what is given and keeps the rest. An empty password or secret removes it."""
    with _Open() as store:
        store.project(project_id)
        inbox = store.test_inbox(project_id)
        for key, value in (('host', imap_host), ('user', imap_user)):
            if value is not None:
                inbox[key] = str(value).strip()
        if imap_port is not None:
            inbox['port'] = int(imap_port or 993)
        store.save_test_inbox(project_id, inbox)
    if totp_secret is not None:
        secret = str(totp_secret).replace(' ', '').upper()
        if secret and not re.fullmatch(r'[A-Z2-7]+=*', secret):
            raise Error('invalid', 'An authenticator secret is base32: letters A to Z and digits 2 to 7.')
        secrets.save(project_id, secrets.TOTP_SECRET, secret) if secret else secrets.delete(project_id, secrets.TOTP_SECRET)
    if imap_password is not None:
        secrets.save(project_id, secrets.IMAP_PASSWORD, imap_password) if imap_password else secrets.delete(project_id, secrets.IMAP_PASSWORD)
    return test_data(project_id)


def start_run(options: RunOptions, project_id='', listener: Listener = lambda u: None, **_):
    with _Open() as store:
        return runner.start(store, paths.app_db(), store.project(project_id), options, listener)


def resume_run(run_id='', listener: Listener = lambda u: None, **_):
    with _Open() as store:
        return runner.resume(store, paths.app_db(), run_id, listener)


def stop_run(run_id='', **_):
    with _Open() as store:
        return runner.stop(store, run_id)


def send_hint(run_id='', text='', **_):
    """A person's words to the staff member doing a work order, read from their next step."""
    with _Open() as store:
        runner.hint(store, run_id, text)


def artifact(run_id='', path='', **_):
    """A picture the run's agent saved, like its latest page, as a data URL."""
    with _Open() as store:
        return runner.artifact(store, run_id, path)


def plan_tests(project_id='', text='', **_):
    """The Project manager's draft test plan from a client's requirements (manager.py). Asks the model, so it can take a minute."""
    with _Open() as store:
        return manager.plan_tests(store, store.project(project_id), text)


def get_test_plan(project_id='', **_):
    """A client's latest test plan, or None."""
    with _Open() as store:
        store.project(project_id)
        plan = store.latest_test_plan(project_id)
        return manager.catch_up(store, plan) if plan else None


def update_test_plan(test_plan=None, **_):
    if test_plan is None:
        raise Error('invalid', 'A test plan to save is needed')
    with _Open() as store:
        return manager.update(store, test_plan)


def sign_off(id='', listener: Listener = lambda u: None, **_):
    """A person's go on a test plan: its staff start, in order, as a line."""
    with _Open() as store:
        return manager.sign_off(store, paths.app_db(), id, listener)


def list_runs(project_id='', project_id_filter=None, limit=None, **_):
    with _Open() as store:
        runner.recover(store)
        return store.runs(project_id_filter or project_id or None, 100 if limit is None else limit)


def get_run(run_id='', **_):
    with _Open() as store:
        runner.recover(store)
        run = store.run(run_id)
        project = store.project(run.project_id)
        lines = runner.log_lines(run)
        plan = None
        if run.plan_id:
            try:
                plan = store.plan(run.plan_id)
                plan.running = plans.is_running(plan.id)
            except Error:
                pass
        return {'run': wire(run), 'project': wire(project), 'lines': lines, 'events': wire(parse_all(lines)),
                'group': wire(store.group(run.group_id)), 'plan': wire(plan)}


def understanding(project_id='', **_):
    with _Open() as store:
        site = Site.open(store.project(project_id))
    if site is None:
        return None
    return {'overview': site.overview(), 'pages': site.pages(), 'flows': site.flows(), 'journeys': site.journeys(),
            'fieldRules': site.field_rules(), 'testAccounts': site.test_accounts(), 'dataFlow': site.data_flow(),
            'visits': site.visits(), 'dataChecks': site.data_checks(), 'changes': site.changes(), 'quality': site.page_quality()}


def observations(project_id='', limit=None, offset=None, **_):
    with _Open() as store:
        site = Site.open(store.project(project_id))
    return site.observations(50 if limit is None else limit, offset or 0) if site else []


def list_findings(project_id='', **_):
    with _Open() as store:
        return findings.of_project(store, store.project(project_id))


def _approvals(project_id: str) -> Path:
    with _Open() as store:
        return paths.project_dir(store.project(project_id).id) / 'approvals'


def pending_approvals(project_id='', **_):
    """What an agent run with `--ask-before-risky` is waiting for a person to allow (agents/qa_agents/learning_agent/approvals.py)."""
    folder = _approvals(project_id)
    pending = []
    for path in sorted(folder.glob('*.json')) if folder.is_dir() else []:
        with contextlib.suppress(OSError, ValueError):
            pending.append(json.loads(path.read_text(encoding='utf-8')))
    return pending


def answer_approval(project_id='', id='', allowed=False, **_):
    """A person's answer to one of them. Only to a question the agent is still asking, by its id, so nothing else can be written."""
    if not re.fullmatch(r'[0-9A-Fa-f]{1,64}', id):
        raise Error('invalid', 'No such question')
    folder = _approvals(project_id)
    if not (folder / f'{id}.json').is_file():
        raise Error('not_found', 'The agent is no longer asking that')
    (folder / f'{id}.answer').write_text('yes' if allowed else 'no', encoding='utf-8')


def triage_finding(project_id='', finding_id='', status='', note='', **_):
    with _Open() as store:
        findings.triage(store, store.project(project_id), finding_id, status, note)


def agent_report(project_id='', **_):
    with _Open() as store:
        return Site.agent_report(store.project(project_id))


def release_gates(project_id='', **_):
    """The release gate's verdicts on a client's builds, newest first."""
    with _Open() as store:
        return store.gates(project_id)


def quarantine(project_id='', **_):
    """A client's flaky cases, by gate item id, with the owner's decision on each."""
    with _Open() as store:
        return store.quarantine(project_id)


def decide_quarantine(project_id='', item_id='', decision='', note='', **_):
    with _Open() as store:
        return gate.decide_quarantine(store, project_id, item_id, decision, note)


def judge_build(project_id='', build='', run_id='', **_):
    """The release gate's verdict on a build, from the runs tagged with it or the run named; kept in the build history."""
    with _Open() as store:
        return gate.judge(store, store.project(project_id), build, run_id=run_id)


def baselines(project_id='', **_):
    """The visual reviewer's changed screenshots waiting for a person's call (outside.py)."""
    with _Open() as store:
        return outside.baselines(store.project(project_id).id)


def decide_baseline(project_id='', key='', allowed=False, note='', **_):
    """Allowed, the new screenshot becomes the baseline; refused, the change stays a bug. `note` is who decided."""
    with _Open() as store:
        outside.decide_baseline(store.project(project_id).id, key, allowed, note)


def issue_tracker(project_id='', **_):
    with _Open() as store:
        return outside.tracker(store.project(project_id).id)


def save_issue_tracker(project_id='', kind='', repo='', site='', project_key='', email='', value=None, **_):
    """Where the project's bugs go: a GitHub repository or a Jira project; `value` is the token, kept in the keychain."""
    with _Open() as store:
        return outside.save_tracker(store.project(project_id).id, kind, repo, site, project_key, email, value)


def send_issue(project_id='', finding_id='', text='', note='', status='', **_):
    """A person sends one bug to the tracker: `note` is its title, `text` its body, `status` its severity."""
    with _Open() as store:
        return outside.send_issue(store.project(project_id).id, finding_id, note, text, status)


def roles(project_id='', **_):
    """Each role's login fields and what its latest run signed in as it reached."""
    with _Open() as store:
        project = store.project(project_id)
        return {'roles': outside.roles(project.id), 'results': outside.role_results(project.id, store.runs(project.id, 200))}


def save_role_login(project_id='', role='', keyword='', value='', **_):
    with _Open() as store:
        return outside.save_role_login(store.project(project_id).id, role, keyword, value)


def remove_role(project_id='', role='', **_):
    with _Open() as store:
        return outside.remove_role(store.project(project_id).id, role)


def report_markdown(project_id='', **_):
    with _Open() as store:
        return report.markdown(store, store.project(project_id))


def export_report(project_id='', **_):
    """Writes the report to the Downloads folder and returns where."""
    with _Open() as store:
        project = store.project(project_id)
        text = report.markdown(store, project)
    safe = ''.join(c if c.isalnum() or c == '-' else '-' for c in project.name)
    downloads = Path.home() / 'Downloads'
    path = (downloads if downloads.is_dir() else paths.data_dir()) / f'{safe}-test-report-{now()[:10]}.md'
    path.write_text(text, encoding='utf-8')
    return str(path)


def data_folder(**_):
    return str(paths.data_dir())


def notifications(limit=None, **_):
    with _Open() as store:
        return store.notifications(50 if limit is None else limit)


def mark_notifications_read(**_):
    with _Open() as store:
        store.mark_notifications_read()


def clear_notifications(**_):
    with _Open() as store:
        store.clear_notifications()


def about(**_):
    return {'version': housekeeping.VERSION, 'dataDir': str(paths.data_dir()),
            'os': f"{housekeeping._os()} {platform.machine().lower().replace('amd64', 'x86_64')}"}


def disk_use(**_):
    with _Open() as store:
        return housekeeping.disk_use(store)


def delete_old_logs(days=0, **_):
    with _Open() as store:
        return housekeeping.delete_old_logs(store, days)


def diagnostics(**_):
    with _Open() as store:
        return housekeeping.diagnostics(store)


def export_projects(**_):
    with _Open() as store:
        return housekeeping.export_projects(store)


def import_projects(text='', **_):
    with _Open() as store:
        return housekeeping.import_projects(store, text)


def list_agents(quick=False, **_):
    """Every agent and whether it can run. `quick` skips asking the model, which takes up to 3 seconds when it is down."""
    with _Open() as store:
        return agents.list_agents(store.settings(), not quick)


def set_agent_enabled(id='', enabled=False, **_):
    with _Open() as store:
        settings = store.settings()
        settings.disabled_agents = [d for d in settings.disabled_agents if d != id] + ([] if enabled else [id])
        store.save_settings(settings)
        return agents.list_agents(settings, False)


def agents_folder(**_):
    """The folder new agents go in, made if missing, so the app can open it."""
    paths.agents_dir().mkdir(parents=True, exist_ok=True)
    return str(paths.agents_dir())


def list_plans(project_id='', **_):
    with _Open() as store:
        found = store.plans(project_id or None)  # every client's, when none is named
    for plan in found:
        plan.running = plans.is_running(plan.id)
    return found


def save_plan(plan: Plan, **_):
    with _Open() as store:
        return plans.save(store, plan)


def delete_plan(id='', **_):
    if plans.is_running(id):
        raise Error('conflict', 'The plan is running. Stop its run first.')
    with _Open() as store:
        store.delete_plan(id)


def run_plan(id='', listener: Listener = lambda u: None, **_):
    """Starts a plan and returns its first step's run."""
    with _Open() as store:
        return plans.start(store, paths.app_db(), store.plan(id), listener)


# --- the ntests server account (optional; see account.py) ---------------------------------------------------------------

def account_status(**_):
    return account.status()


def account_start_sign_in(server='', **_):
    return account.start_sign_in(server)


def account_finish_sign_in(**_):
    return account.finish_sign_in()


def account_cancel_sign_in(**_):
    account.cancel_sign_in()


def account_sync(**_):
    with _Open() as store:
        return account.sync_now(store)


def account_sign_out(**_):
    account.sign_out()
    return account.status()


COMMANDS: dict[str, Callable[..., Any]] = {
    'account_status': account_status, 'account_start_sign_in': account_start_sign_in, 'account_finish_sign_in': account_finish_sign_in,
    'account_cancel_sign_in': account_cancel_sign_in, 'account_sync': account_sync, 'account_sign_out': account_sign_out,
    'health': health_check, 'start_model': start_model, 'get_settings': get_settings, 'save_settings': save_settings,
    'list_projects': list_projects, 'get_project': get_project, 'create_project': create_project, 'update_project': update_project,
    'delete_project': delete_project, 'save_login': save_login, 'remove_login': remove_login, 'start_run': start_run,
    'plan_tests': plan_tests, 'get_test_plan': get_test_plan, 'update_test_plan': update_test_plan, 'sign_off': sign_off,
    'stop_run': stop_run,
    'resume_run': resume_run, 'send_hint': send_hint, 'artifact': artifact, 'list_runs': list_runs, 'get_run': get_run, 'understanding': understanding, 'observations': observations,
    'list_findings': list_findings, 'triage_finding': triage_finding, 'pending_approvals': pending_approvals,
    'answer_approval': answer_approval, 'agent_report': agent_report, 'report_markdown': report_markdown, 'release_gates': release_gates, 'judge_build': judge_build,
    'baselines': baselines, 'decide_baseline': decide_baseline,
    'issue_tracker': issue_tracker, 'save_issue_tracker': save_issue_tracker, 'send_issue': send_issue, 'roles': roles,
    'save_role_login': save_role_login, 'remove_role': remove_role, 'quarantine': quarantine,
    'decide_quarantine': decide_quarantine, 'test_data': test_data, 'save_test_data': save_test_data,
    'export_report': export_report, 'data_folder': data_folder, 'notifications': notifications,
    'mark_notifications_read': mark_notifications_read, 'clear_notifications': clear_notifications, 'about': about,
    'disk_use': disk_use, 'delete_old_logs': delete_old_logs, 'diagnostics': diagnostics, 'export_projects': export_projects,
    'import_projects': import_projects, 'list_agents': list_agents, 'list_plans': list_plans, 'save_plan': save_plan,
    'delete_plan': delete_plan, 'run_plan': run_plan, 'set_agent_enabled': set_agent_enabled, 'agents_folder': agents_folder,
}

# The arguments a command may take, by their camelCase name, with the type each must have (None: any JSON)
_TEXT = ('text', 'path', 'id', 'projectId', 'runId', 'build', 'findingId', 'keyword', 'value', 'status', 'note', 'imapHost', 'imapUser', 'imapPassword', 'totpSecret',
         'kind', 'repo', 'site', 'projectKey', 'email', 'role', 'key', 'server')
_FLAGS = ('vision', 'forgetSite', 'enabled', 'allowed', 'quick')
_COUNTS = ('days', 'limit', 'offset', 'imapPort')
_SHAPES = {'input': ProjectInput, 'options': RunOptions, 'settings': Settings}


def _typed(cls: type, data: Any, what: str):
    """A dataclass from JSON, refusing a field of the wrong type as the Rust app did, so nothing wrong reaches the store."""
    if not isinstance(data, dict):
        raise Error('invalid', f'Arguments: {what} must be an object')
    for f in fields(cls):
        key = re.sub(r'_([a-z])', lambda m: m[1].upper(), f.name)
        if key not in data:
            continue
        value, kind = data[key], str(f.type)
        ok = (value is None and 'None' in kind) or (
            isinstance(value, bool) if kind.startswith('bool') else
            isinstance(value, int) and not isinstance(value, bool) and value >= 0 if kind.startswith('int') else
            isinstance(value, str) if kind.startswith('str') else
            isinstance(value, dict) and (kind.endswith('Any]') or all(isinstance(v, str) for v in value.values())) if kind.startswith('dict') else
            isinstance(value, list) if kind.startswith('list') else True)
        if not ok:
            raise Error('invalid', f'Arguments: {what}.{key} has the wrong type')
    return from_wire(cls, data)


def _arguments(args: Any) -> dict[str, Any]:
    if not isinstance(args, dict):
        raise Error('invalid', 'Arguments: must be an object')
    given: dict[str, Any] = {}
    for key, value in args.items():
        name = re.sub(r'(?<!^)([A-Z])', r'_\1', key).lower()
        if key in _TEXT:
            ok = isinstance(value, str)
        elif key in _FLAGS:
            ok = isinstance(value, bool)
        elif key in _COUNTS:
            ok = (value is None and key != 'days') or (isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 2 ** 32)
        elif key in _SHAPES:
            if value is not None:
                value = _typed(_SHAPES[key], value, key)
            ok = True
        elif key == 'plan':
            if value is not None:
                value = _typed(Plan, value, key)
                value.steps = [_typed(RunOptions, s, 'plan.steps') for s in value.steps]
            ok = True
        elif key == 'testPlan':
            if value is not None:
                if not isinstance(value, dict) or not all(isinstance(value.get(k, []), list) for k in ('requirements', 'questions')):
                    raise Error('invalid', 'Arguments: testPlan must be an object')
                value = TestPlan.from_wire(value)
                for r in value.requirements:
                    if not all(isinstance(getattr(r, k), str) for k in ('id', 'text', 'kind', 'agent', 'passing')):
                        raise Error('invalid', 'Arguments: testPlan.requirements has the wrong type')
                for q in value.questions:
                    if not all(isinstance(getattr(q, k), str) for k in ('id', 'answer')):
                        raise Error('invalid', 'Arguments: testPlan.questions has the wrong type')
            ok = True
        elif key == 'projectIdFilter':
            ok = value is None or isinstance(value, str)
        else:
            continue  # unknown arguments are ignored
        if not ok:
            raise Error('invalid', f'Arguments: {key} has the wrong type')
        if value is not None:
            given[name] = value
    return given


def dispatch(name: str, args: Any, listener: Listener = lambda u: None) -> Any:
    """One command by name, with its JSON arguments; gives its answer as JSON-shaped values. Raises Error."""
    command = COMMANDS.get(name)
    if command is None:
        raise Error('not_found', f'No command {name}')
    given = _arguments(args)
    for needed, what in (('input', 'input'), ('options', 'options'), ('settings', 'settings'), ('plan', 'plan')):
        if needed in command.__code__.co_varnames[:command.__code__.co_argcount] and needed not in given:
            raise Error('invalid', f'Missing {what}')
    try:
        return wire(command(**given, listener=listener))
    except OSError as e:
        raise Error('internal', f'File: {e}') from e
