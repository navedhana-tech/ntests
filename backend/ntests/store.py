"""app.db: what the app manages itself. Projects, runs, plans, findings triage, notifications and settings. What the agents
learned stays in each site's own database and is only read (knowledge.py). Same schema as the Rust app's, so either opens it."""

from __future__ import annotations

import dataclasses
import itertools
import json
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from ntests import Error, paths
from ntests.models import Notification, Plan, Project, ProjectInput, Run, Settings, TestPlan, from_wire, wire

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL, environment TEXT NOT NULL, allow_forms INTEGER NOT NULL,
    field_values TEXT NOT NULL DEFAULT '{}', logins TEXT NOT NULL DEFAULT '[]', notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, status TEXT NOT NULL, visits INTEGER, actions INTEGER, headless INTEGER,
    allow_forms INTEGER, vision INTEGER, started_at TEXT, ended_at TEXT, exit_code INTEGER, pid INTEGER, log_path TEXT, summary TEXT DEFAULT '',
    agent_id TEXT NOT NULL DEFAULT 'learning', group_id TEXT NOT NULL DEFAULT '', plan_id TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS plans (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL, name TEXT NOT NULL, steps TEXT NOT NULL, schedule TEXT NOT NULL DEFAULT '',
    stop_on_failure INTEGER NOT NULL DEFAULT 1, last_started_at TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS triage (
    project_id TEXT, finding TEXT, status TEXT, note TEXT DEFAULT '', updated_at TEXT, PRIMARY KEY (project_id, finding)
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS test_plans (id TEXT PRIMARY KEY, project_id TEXT NOT NULL, data TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS gates (
    id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL, build TEXT NOT NULL, verdict TEXT NOT NULL, data TEXT NOT NULL, at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, tone TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '',
    project_id TEXT, run_id TEXT, read INTEGER NOT NULL DEFAULT 0
);
"""
# Columns added after the first release; an app.db made before gets them when opened
ADDED = [('runs', "agent_id TEXT NOT NULL DEFAULT 'learning'"), ('runs', "group_id TEXT NOT NULL DEFAULT ''"),
         ('runs', "plan_id TEXT NOT NULL DEFAULT ''"), ('triage', 'visit INTEGER NOT NULL DEFAULT 0'),
         ('projects', "platform TEXT NOT NULL DEFAULT 'web'"), ('runs', "build TEXT NOT NULL DEFAULT ''"),
         ('runs', "options TEXT NOT NULL DEFAULT ''"), ('plans', 'gate INTEGER NOT NULL DEFAULT 0')]
PLATFORMS = ('web', 'android', 'api')

_counter = itertools.count()


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def new_id(prefix: str) -> str:
    """A short id that sorts by creation time."""
    return f'{prefix}{time.time_ns() // 1_000_000:x}{next(_counter) % 256:02x}'


def _project(row: sqlite3.Row) -> Project:
    return Project(id=row['id'], name=row['name'], url=row['url'], environment=row['environment'], allow_forms=bool(row['allow_forms']),
                   field_values=_json(row['field_values'], {}), logins=_json(row['logins'], []), notes=row['notes'],
                   created_at=row['created_at'], platform=row['platform'])


def _run(row: sqlite3.Row) -> Run:
    return Run(id=row['id'], project_id=row['project_id'], agent_id=row['agent_id'], group_id=row['group_id'], plan_id=row['plan_id'],
               status=row['status'], visits=row['visits'], actions=row['actions'], headless=bool(row['headless']),
               allow_forms=bool(row['allow_forms']), vision=bool(row['vision']), started_at=row['started_at'], ended_at=row['ended_at'],
               exit_code=row['exit_code'], pid=row['pid'], log_path=row['log_path'], summary=row['summary'] or '', build=row['build'] or '',
               options=_json(row['options'], {}))


def _plan(row: sqlite3.Row) -> Plan:
    return Plan.from_wire({'id': row['id'], 'projectId': row['project_id'], 'name': row['name'], 'steps': _json(row['steps'], []),
                           'schedule': row['schedule'], 'stopOnFailure': bool(row['stop_on_failure']), 'gate': bool(row['gate']),
                           'lastStartedAt': row['last_started_at'], 'createdAt': row['created_at']})


def _dumps(value) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)  # as serde_json writes it


def _json(text: str, empty):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return empty


def _check(given: ProjectInput) -> None:
    if not given.name.strip():
        raise Error('invalid', 'Give the project a name.')
    if not given.url.startswith(('http://', 'https://')) or paths.host_of(given.url) is None:
        raise Error('invalid', 'The URL must be absolute, like https://staging.example.com/')
    if given.environment not in ('local', 'staging', 'production'):
        raise Error('invalid', 'Environment must be local, staging or production.')
    if given.platform not in PLATFORMS:
        raise Error('invalid', f"Platform must be {' or '.join(PLATFORMS)}.")


class Store:
    def __init__(self, path: Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        # ponytail: one connection per Store, as in the Rust app; the server decides how threads share it (step 4)
        self.db = sqlite3.connect(path, timeout=5, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode = WAL')
        self.db.executescript(SCHEMA)
        for table, column in ADDED:
            try:
                self.db.execute(f'ALTER TABLE {table} ADD COLUMN {column}')
            except sqlite3.OperationalError as e:
                if 'duplicate column' not in str(e):
                    raise

    @staticmethod
    def open_default() -> Store:
        return Store(paths.app_db())

    def close(self) -> None:
        self.db.close()

    def _one(self, sql: str, args, make, missing: str):
        row = self.db.execute(sql, args).fetchone()
        if row is None:
            raise Error('not_found', missing)
        return make(row)

    # --- projects ---------------------------------------------------------------------------------------------------

    def projects(self) -> list[Project]:
        return [_project(r) for r in self.db.execute('SELECT * FROM projects ORDER BY created_at DESC')]

    def project(self, id: str) -> Project:
        return self._one('SELECT * FROM projects WHERE id = ?', (id,), _project, f'No project {id}')

    def find_project(self, id_or_name: str) -> Project:
        """By id, or by name ignoring case, for the CLI."""
        try:
            return self.project(id_or_name)
        except Error:
            found = next((p for p in self.projects() if p.name.lower() == id_or_name.lower()), None)
            if found is None:
                raise Error('not_found', f'No project named {id_or_name}') from None
            return found

    def create_project(self, given: ProjectInput) -> Project:
        _check(given)
        project = Project(id=new_id('p'), name=given.name.strip(), url=given.url.strip(), environment=given.environment,
                          allow_forms=given.allow_forms, field_values=dict(given.field_values), logins=[], notes=given.notes,
                          created_at=now(), platform=given.platform)
        self.db.execute('INSERT INTO projects (id, name, url, environment, allow_forms, field_values, logins, notes, created_at, platform) '
                        "VALUES (?, ?, ?, ?, ?, ?, '[]', ?, ?, ?)",
                        (project.id, project.name, project.url, project.environment, int(project.allow_forms),
                         _dumps(project.field_values), project.notes, project.created_at, project.platform))
        return project

    def update_project(self, id: str, given: ProjectInput) -> Project:
        _check(given)
        changed = self.db.execute(
            'UPDATE projects SET name = ?, url = ?, environment = ?, allow_forms = ?, field_values = ?, notes = ?, platform = ? WHERE id = ?',
            (given.name.strip(), given.url.strip(), given.environment, int(given.allow_forms),
             _dumps(given.field_values), given.notes, given.platform, id)).rowcount
        if not changed:
            raise Error('not_found', f'No project {id}')
        return self.project(id)

    def set_logins(self, id: str, logins: list[str]) -> None:
        self.db.execute('UPDATE projects SET logins = ? WHERE id = ?', (_dumps(logins), id))

    def delete_project(self, id: str) -> None:
        for table, column in (('runs', 'project_id'), ('plans', 'project_id'), ('test_plans', 'project_id'), ('triage', 'project_id'), ('projects', 'id')):
            self.db.execute(f'DELETE FROM {table} WHERE {column} = ?', (id,))

    # --- runs -------------------------------------------------------------------------------------------------------

    def insert_run(self, run: Run) -> None:
        row = dataclasses.asdict(run)
        row.update(headless=int(run.headless), allow_forms=int(run.allow_forms), vision=int(run.vision), options=json.dumps(run.options))
        self.db.execute(f"INSERT INTO runs ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))

    def set_run_pid(self, id: str, pid: int) -> None:
        self.db.execute('UPDATE runs SET pid = ? WHERE id = ?', (pid, id))

    def finish_run(self, id: str, status: str, exit_code: int | None, summary: str) -> None:
        """Ends a run once. A run already ended, like one the user stopped, keeps its status."""
        self.db.execute("UPDATE runs SET status = ?, exit_code = ?, summary = ?, ended_at = ? WHERE id = ? AND status = 'running'",
                        (status, exit_code, summary, now(), id))

    def run(self, id: str) -> Run:
        return self._one('SELECT * FROM runs WHERE id = ?', (id,), _run, f'No run {id}')

    def runs(self, project_id: str | None, limit: int) -> list[Run]:
        return [_run(r) for r in self.db.execute(
            'SELECT * FROM runs WHERE (:p IS NULL OR project_id = :p) ORDER BY started_at DESC, id DESC LIMIT :n',
            {'p': project_id, 'n': limit})]

    def group(self, group_id: str) -> list[Run]:
        """Runs started together, in the order they started."""
        return [_run(r) for r in self.db.execute(
            "SELECT * FROM runs WHERE group_id = ? AND group_id != '' ORDER BY started_at, id", (group_id,))]

    def runs_of_build(self, project_id: str, build: str) -> list[Run]:
        return [_run(r) for r in self.db.execute('SELECT * FROM runs WHERE project_id = ? AND build = ? ORDER BY started_at, id', (project_id, build))]

    def set_run_build(self, id: str, build: str) -> None:
        self.db.execute('UPDATE runs SET build = ? WHERE id = ?', (build, id))

    def running(self) -> list[Run]:
        return [_run(r) for r in self.db.execute("SELECT * FROM runs WHERE status = 'running'")]

    # --- plans ------------------------------------------------------------------------------------------------------

    def plans(self, project_id: str | None) -> list[Plan]:
        return [_plan(r) for r in self.db.execute(
            'SELECT * FROM plans WHERE (:p IS NULL OR project_id = :p) ORDER BY created_at', {'p': project_id})]

    def plan(self, id: str) -> Plan:
        return self._one('SELECT * FROM plans WHERE id = ?', (id,), _plan, f'No plan {id}')

    def save_plan(self, plan: Plan) -> None:
        """Adds the plan, or replaces the one with its id. When it last started is kept by the app, not by an edit."""
        self.db.execute(
            'INSERT INTO plans (id, project_id, name, steps, schedule, stop_on_failure, gate, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) '
            'ON CONFLICT DO UPDATE SET name = excluded.name, steps = excluded.steps, schedule = excluded.schedule, '
            'stop_on_failure = excluded.stop_on_failure, gate = excluded.gate',
            (plan.id, plan.project_id, plan.name, _dumps(wire(plan.steps)), plan.schedule, int(plan.stop_on_failure), int(plan.gate), plan.created_at))

    # --- test plans (manager.py) -------------------------------------------------------------------------------------

    def save_test_plan(self, plan: TestPlan) -> None:
        self.db.execute('INSERT INTO test_plans VALUES (?, ?, ?, ?) ON CONFLICT DO UPDATE SET data = excluded.data',
                        (plan.id, plan.project_id, _dumps(wire(plan)), plan.created_at))

    def test_plan(self, id: str) -> TestPlan:
        return self._one('SELECT data FROM test_plans WHERE id = ?', (id,), lambda r: TestPlan.from_wire(_json(r['data'], {})),
                         f'No test plan {id}')

    def latest_test_plan(self, project_id: str) -> TestPlan | None:
        row = self.db.execute('SELECT data FROM test_plans WHERE project_id = ? ORDER BY created_at DESC, id DESC LIMIT 1',
                              (project_id,)).fetchone()
        return TestPlan.from_wire(_json(row['data'], {})) if row else None

    def test_plans(self, project_id: str) -> list[TestPlan]:
        return [TestPlan.from_wire(_json(r['data'], {})) for r in self.db.execute(
            'SELECT data FROM test_plans WHERE project_id = ? ORDER BY created_at DESC, id DESC', (project_id,))]

    # --- release gate (gate.py) --------------------------------------------------------------------------------------

    def save_gate(self, verdict) -> None:
        self.db.execute('INSERT INTO gates (project_id, build, verdict, data, at) VALUES (?, ?, ?, ?, ?)',
                        (verdict.project_id, verdict.build, verdict.verdict, _dumps(wire(verdict)), verdict.at or now()))

    def gates(self, project_id: str, limit: int = 50) -> list:
        """The verdicts on a project's builds, newest first."""
        from ntests.gate import Verdict
        return [Verdict.from_wire(_json(r['data'], {})) for r in self.db.execute(
            'SELECT data FROM gates WHERE project_id = ? ORDER BY id DESC LIMIT ?', (project_id, limit))]

    def gate_rules(self, project_id: str):
        """A client's own gate rules, or the defaults."""
        from ntests.gate import Rules
        row = self.db.execute('SELECT value FROM settings WHERE key = ?', (f'gate_rules:{project_id}',)).fetchone()
        saved = _json(row['value'], {}) if row else {}
        return from_wire(Rules, saved if isinstance(saved, dict) else {})

    def test_inbox(self, project_id: str) -> dict:
        """A project's test inbox: host, user and port. Its password is in the keychain."""
        row = self.db.execute('SELECT value FROM settings WHERE key = ?', (f'test_inbox:{project_id}',)).fetchone()
        saved = _json(row['value'], {}) if row else {}
        return saved if isinstance(saved, dict) else {}

    def save_test_inbox(self, project_id: str, inbox: dict) -> None:
        self.db.execute('INSERT INTO settings VALUES (?, ?) ON CONFLICT DO UPDATE SET value = excluded.value',
                        (f'test_inbox:{project_id}', _dumps(inbox)))

    def quarantine(self, project_id: str) -> dict[str, dict]:
        """A client's flaky cases, by gate item id: what the owner decided for each (gate.py)."""
        row = self.db.execute('SELECT value FROM settings WHERE key = ?', (f'quarantine:{project_id}',)).fetchone()
        listed = _json(row['value'], {}) if row else {}
        return listed if isinstance(listed, dict) else {}

    def save_quarantine(self, project_id: str, listed: dict[str, dict]) -> None:
        self.db.execute('INSERT INTO settings VALUES (?, ?) ON CONFLICT DO UPDATE SET value = excluded.value',
                        (f'quarantine:{project_id}', _dumps(listed)))

    def save_gate_rules(self, project_id: str, rules) -> None:
        self.db.execute('INSERT INTO settings VALUES (?, ?) ON CONFLICT DO UPDATE SET value = excluded.value',
                        (f'gate_rules:{project_id}', _dumps(wire(rules))))

    def delete_plan(self, id: str) -> None:
        self.db.execute('DELETE FROM plans WHERE id = ?', (id,))

    def set_plan_started(self, id: str, at: str) -> None:
        self.db.execute('UPDATE plans SET last_started_at = ? WHERE id = ?', (at, id))

    # --- triage -----------------------------------------------------------------------------------------------------

    def triage(self, project_id: str) -> dict[str, tuple[str, str, int]]:
        """Each triaged finding: its status, note, and the last visit it had been seen on when triaged."""
        return {r['finding']: (r['status'], r['note'], r['visit']) for r in self.db.execute(
            'SELECT finding, status, note, visit FROM triage WHERE project_id = ?', (project_id,))}

    def set_triage(self, project_id: str, finding: str, status: str, note: str, visit: int) -> None:
        if status not in ('open', 'not_a_bug', 'fixed'):
            raise Error('invalid', 'Status must be open, not_a_bug or fixed.')
        self.db.execute(
            'INSERT INTO triage (project_id, finding, status, note, updated_at, visit) VALUES (?, ?, ?, ?, ?, ?) '
            'ON CONFLICT DO UPDATE SET status = excluded.status, note = excluded.note, updated_at = excluded.updated_at, visit = excluded.visit',
            (project_id, finding, status, note, now(), visit))

    # --- notifications ----------------------------------------------------------------------------------------------

    def notify(self, tone: str, title: str, body: str, project_id: str | None = None, run_id: str | None = None) -> Notification:
        id = self.db.execute('INSERT INTO notifications (at, tone, title, body, project_id, run_id) VALUES (?, ?, ?, ?, ?, ?)',
                             (now(), tone, title, body, project_id, run_id)).lastrowid
        # Only the latest few hundred are kept: this is a list of what happened lately, not an archive
        self.db.execute('DELETE FROM notifications WHERE id <= (SELECT MAX(id) - 300 FROM notifications)')
        return next(n for n in self.notifications(1) if n.id == id)

    def notifications(self, limit: int) -> list[Notification]:
        return [Notification(id=r['id'], at=r['at'], tone=r['tone'], title=r['title'], body=r['body'], project_id=r['project_id'],
                             run_id=r['run_id'], read=bool(r['read']))
                for r in self.db.execute('SELECT * FROM notifications ORDER BY id DESC LIMIT ?', (limit,))]

    def mark_notifications_read(self) -> None:
        self.db.execute('UPDATE notifications SET read = 1 WHERE read = 0')

    def clear_notifications(self) -> None:
        self.db.execute('DELETE FROM notifications')

    # --- settings ---------------------------------------------------------------------------------------------------

    def settings(self) -> Settings:
        row = self.db.execute("SELECT value FROM settings WHERE key = 'settings'").fetchone()
        saved = _json(row['value'], {}) if row else {}
        # Fields added later keep their defaults
        return from_wire(Settings, {**wire(Settings()), **(saved if isinstance(saved, dict) else {})})

    def save_settings(self, settings: Settings) -> None:
        self.db.execute("INSERT INTO settings VALUES ('settings', ?) ON CONFLICT DO UPDATE SET value = excluded.value",
                        (_dumps(wire(settings)),))
