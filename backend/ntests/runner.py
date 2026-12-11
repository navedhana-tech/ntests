"""Runs an agent for a project and follows it. The built-in agents are started through the agents' `qa` command line
(`python -m qa_agents.cli learn|test <project> --url ... --json`), added agents through their `agent.json`. Every line an
agent prints is saved to the run's log first, then handed on as an event, so a screen that reloads can rebuild the run from
the log. The contract is in docs/ARCHITECTURE.md."""

from __future__ import annotations

import base64
import dataclasses
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ntests import Error, agents, events, findings, health, outside, paths, secrets
from ntests.agents import Agent
from ntests.events import Event
from ntests.models import LEARNER, Project, Run, RunOptions, Settings, _camel, wire
from ntests.store import Store, new_id, now

CANCEL_GRACE = 30  # seconds a protocol 2 agent gets to stop by itself after a cancel, before it is killed
INBOX_NAME = re.compile(r'[a-z][a-z0-9-]{0,40}\.md')  # an inbox file's name: no folders, nothing hidden
CUT_SHORT = 75  # the exit code of an agent that stopped part way for a reason outside the site (qa_agents.cli)
SILENCE = 60  # seconds of silence after which an agent that sends heartbeats (every 15 s) is presumed stuck


@dataclass
class Line:
    run_id: str
    line: str
    event: Event | None


@dataclass
class Ended:
    run: Run


@dataclass
class PlanEnded:
    """A plan's last step ended, or it stopped early."""
    plan_id: str
    group_id: str
    ok: bool
    summary: str


Update = Line | Ended | PlanEnded
Listener = Callable[[Update], None]


def update_wire(update: Update) -> dict[str, Any]:
    """An update as the screens get it: its `type`, then its fields."""
    return {'type': type(update).__name__, **{_camel(k): wire(v) for k, v in vars(update).items()}}


def _write_profile(project: Project, logins: list[str] | None = None) -> Path | None:
    """The site profile an added agent reads: fixed field values, and logins (by keyword, the project's own unless given) as
    names of environment variables."""
    logins = project.logins if logins is None else logins
    if not project.field_values and not logins:
        return None
    profile = {'allowed_action_patterns': [], 'credentials': {k: secrets.env_name(n) for n, k in enumerate(logins)},
               'environment': 'production' if project.environment == 'production' else 'test',
               'field_values': dict(sorted(project.field_values.items()))}
    paths.profiles_dir().mkdir(parents=True, exist_ok=True)
    path = paths.profiles_dir() / f'{project.id}.json'
    path.write_text(json.dumps(profile, indent=2, sort_keys=True, ensure_ascii=False), encoding='utf-8')
    return path


def pid_alive(pid: int) -> bool:
    if sys.platform == 'win32':
        done = health.run_quietly(['tasklist', '/FI', f'PID eq {pid}', '/NH', '/FO', 'CSV'])
        return bool(done) and f'"{pid}"' in done.stdout.decode(errors='replace')
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def kill_tree(pid: int) -> None:
    """Stops a process and everything it started, which includes the agent's browser."""
    if sys.platform == 'win32':
        health.run_quietly(['taskkill', '/T', '/F', '/PID', str(pid)])
    else:
        health.run_quietly(['pkill', '-TERM', '-P', str(pid)])
        health.run_quietly(['kill', '-TERM', str(pid)])


class _Pipe:
    """The way to a running protocol 2 agent: its stdin, and the run's log, where what is sent to it is kept too. The listener
    hears what is sent that a person said, so a hint shows in the work order at once."""

    def __init__(self, stdin, log: _Log, listener: Listener | None = None):
        self.stdin, self.log, self.seq, self.listener = stdin, log, 0, listener


class _Log:
    """A run's log, written by both of its outputs and by what is sent to it."""

    def __init__(self, path: Path):
        self.file, self.lock = open(path, 'wb'), threading.Lock()  # noqa: SIM115 - open for the run's whole life, closed in close()

    def write(self, line: str) -> None:
        with self.lock:
            self.file.write(line.encode('utf-8') + b'\n')
            self.file.flush()


_lock = threading.Lock()
_watched: set[str] = set()  # runs this process follows; their end is recorded by their own watcher, which knows the exit code
_pipes: dict[str, _Pipe] = {}


def send(run_id: str, kind: str, data: dict) -> bool:
    """Sends a message to a run's agent (docs/AGENT_PROTOCOL_V2.md) and keeps it in the run's log. False when the agent can't
    be reached: it speaks only version 1, or it has ended."""
    with _lock:
        pipe = _pipes.get(run_id)
        if pipe is None:
            return False
        pipe.seq += 1
        message = json.dumps({'v': 2, 'seq': pipe.seq, 'type': kind, 'id': new_id('m'), 'at': now(), 'data': data},
                             separators=(',', ':'), ensure_ascii=False)
        try:
            pipe.stdin.write(message.encode('utf-8') + b'\n')
            pipe.stdin.flush()
        except (OSError, ValueError):
            del _pipes[run_id]
            return False
    line = events.SENT + message
    pipe.log.write(line)
    said = events.sent(line)
    if said is not None and pipe.listener is not None:
        pipe.listener(Line(run_id, line, said))
    return True


HINT_LIMIT = 2000


def hint(store: Store, run_id: str, text: str) -> None:
    """A person's words to a staff member at work (docs/AGENT_PROTOCOL_V2.md `hint`): context they use from their next step."""
    text = text.strip()
    if not text:
        raise Error('invalid', 'Write something to tell them first.')
    if len(text) > HINT_LIMIT:
        raise Error('invalid', f'Keep it under {HINT_LIMIT} characters.')
    if store.run(run_id).status != 'running':
        raise Error('invalid', 'That work order has ended, so nobody is there to hear it.')
    if not send(run_id, 'hint', {'text': text}):
        raise Error('not_ready', "This staff member can't take messages while they work: only agents that speak protocol 2 can.")


ARTIFACT_TYPES = {'.jpg', '.jpeg', '.png', '.webp'}
ARTIFACT_MAX_BYTES = 4 * 1024 * 1024


def artifact(store: Store, run_id: str, path: str) -> str:
    """A picture a run's agent saved and named in an `artifact` event, as a data URL for the screens. Only a file the run named,
    inside its client's folder, of an image type."""
    run = store.run(run_id)
    named = {e.path for e in events.events_of(run) if e.kind == 'artifact' and e.path}
    file = Path(path)
    folder = paths.project_dir(run.project_id).resolve()
    try:
        real = file.resolve()
    except OSError:
        raise Error('not_found', 'No such picture') from None
    if path not in named or not real.is_relative_to(folder) or real.suffix.lower() not in ARTIFACT_TYPES or not real.is_file():
        raise Error('not_found', 'No such picture')
    if real.stat().st_size > ARTIFACT_MAX_BYTES:
        raise Error('invalid', 'That picture is too big to show')
    kind = 'jpeg' if real.suffix.lower() in ('.jpg', '.jpeg') else real.suffix.lower().lstrip('.')
    return f'data:image/{kind};base64,' + base64.b64encode(real.read_bytes()).decode('ascii')


def _talking(run_id: str) -> bool:
    with _lock:
        return run_id in _pipes


def recover(store: Store) -> None:
    """Runs nobody follows any more, left as running by an app or CLI that closed or crashed: still alive, or interrupted."""
    for run in store.running():
        with _lock:
            watched = run.id in _watched
        if not watched and not (run.pid and pid_alive(run.pid)):
            store.finish_run(run.id, 'interrupted', None, 'The app closed while it ran. What it learned so far is kept.')


def _agent_of(options: RunOptions) -> str:
    """The agent a run is for; empty options mean the site learner."""
    return options.agent or LEARNER


def check_can_start(store: Store, project: Project, options: RunOptions) -> Agent:
    """Whether a run can start, and the agent it runs."""
    id = _agent_of(options)
    settings = store.settings()
    agent = next((a for a in agents.list_agents(settings, False) if a.id == id), None)
    if agent is None:
        raise Error('not_found', f'No agent {id}. See the Agents page.')
    learner = id == LEARNER
    if learner and not (1 <= options.visits <= 10 and 1 <= options.actions <= 500):
        raise Error('invalid', 'Visits must be 1 to 10, and actions per visit 1 to 500.')
    wants_forms = options.allow_forms if learner else \
        any(o.needs_consent and options.values.get(o.name, o.default) is True for o in agent.options)
    if wants_forms and not project.allow_forms:
        raise Error('invalid', "This project doesn't allow submitting forms. Allow it in the project's settings first, only for a site you may test.")
    # The learner and the tester share one memory of the site, so only one of them runs on a project at a time
    shares_memory = lambda other: other == id or (agent.builtin and agents.is_builtin(other))
    if any(r.project_id == project.id and shares_memory(r.agent_id) and r.pid and pid_alive(r.pid) for r in store.running()):
        raise Error('conflict', f"{agent.name} can't start: an agent sharing its memory of the site is already running on this project.")
    if not agents.is_enabled(settings, id):
        raise Error('not_ready', f'{agent.name} is turned off. Turn it on in Agents.')
    checks = health.check(settings).checks if agent.builtin else agent.checks
    problem = next((c for c in checks if not c.ok and c.name != 'Model'), None)
    if problem:
        raise Error('not_ready', f'{agent.name}: {problem.name}: {problem.detail}. {problem.fix}')
    return agent


def _json_text(value: Any) -> str:
    return json.dumps(value, separators=(',', ':'), sort_keys=True, ensure_ascii=False)


def agent_command(agent: Agent, project: Project, options: RunOptions, python: Path) -> tuple[list[str], str]:
    """An added agent's command line from its agent.json, with its options as `--name value`, or `--name` for a bool that is on.
    Gives the command and the folder it runs in."""
    workspace = paths.work_dir(agent.id)
    workspace.mkdir(parents=True, exist_ok=True)
    fill = lambda part: part.replace('{python}', str(python)).replace('{url}', project.url).replace('{workspace}', str(workspace))
    command = [fill(p) for p in agent.command]
    for option in agent.options:
        value = options.values.get(option.name, option.default)
        if value is True:
            command.append(f'--{option.name}')
        elif value is False or value is None:
            continue
        else:
            command += [f'--{option.name}', value if isinstance(value, str) else _json_text(value)]
    return command, agent.folder


def _whole(value: Any) -> int | None:
    """A JSON whole number that isn't negative, as serde's as_u64 reads one."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def builtin_command(agent: Agent, settings: Settings, project: Project, options: RunOptions, python: Path) -> tuple[list[str], dict[str, str]]:
    """A built-in agent's command line: the agents' `qa` CLI, which makes or updates its own project from `--url`, so the app's
    project is the only one anybody edits. The learner takes RunOptions' own fields, the tester its values. Gives the command
    and the environment it adds."""
    values = options.values
    on = lambda name, default: values[name] if isinstance(values.get(name), bool) else default
    learner = agent.id == LEARNER
    if learner:
        subcommand = 'learn'
    elif agent.id == agents.PLAYWRIGHT:
        subcommand = 'repair-tests' if on('repair', True) else 'export-tests'
    else:
        subcommand = 'test-api' if agent.id == agents.API_TESTER else 'audit' if agent.id in agents.SPECIALISTS else 'test'
    folder = health.agent_dir(settings)
    command = [str(python), '-u', '-m', 'qa_agents.cli', subcommand, project.id, '--url', project.url, '--json']
    if subcommand == 'audit':
        env = {'PYTHONPATH': health.python_path(folder), 'QA_WORKSPACE': str(paths.projects_dir())}
        command += ['--only', agent.id]
        if options.build.strip():
            command += ['--build', options.build.strip()]
        if not on('headless', True):
            command.append('--watch')
        # Loading and probing a site is for a test environment only: never for one the client marked production
        if project.environment != 'production':
            command.append('--test-environment')
            users = _whole(values.get('loadUsers'))
            if agent.id == 'speed' and users:
                command += ['--load', str(min(max(users, 1), 50))]
            if agent.id == 'security' and on('allowProbes', False):
                command.append('--allow-probes')
        for option, flag in (('browsers', '--browsers'), ('locales', '--locales')):
            if isinstance(values.get(option), str) and values[option].strip():
                command += [flag, values[option].strip()]
        return command, env
    if options.build.strip() and subcommand in ('test', 'test-api'):
        command += ['--build', options.build.strip()]
    env = {'PYTHONPATH': health.python_path(folder), 'QA_WORKSPACE': str(paths.projects_dir())}
    headless, forms = (options.headless, options.allow_forms) if learner else (on('headless', True), on('allowForms', False))
    if forms:
        command.append('--allow-forms')
    for name, value in sorted(project.field_values.items()):
        command += ['--field', f'{name}={value}']
    if subcommand == 'export-tests':
        return command, env  # writes files only: no browser
    if subcommand == 'test-api':
        openapi = values.get('openapi')
        if isinstance(openapi, str) and openapi.strip():
            command += ['--openapi', openapi.strip()]
        if not on('confirm', True):
            command.append('--no-confirm')
        if not headless:
            command.append('--watch')
        return command, env
    if not headless:
        command.append('--watch')
    # Seconds a risky action waits for a person in the app before it counts as refused; 0 refuses it at once, as before
    if _whole(values.get('askBeforeRisky')):
        command += ['--ask-before-risky', str(values['askBeforeRisky'])]
    if subcommand == 'learn':
        command += ['--visits', str(options.visits), '--actions', str(options.actions)]
    elif subcommand == 'repair-tests':
        actions = _whole(values.get('actions'))
        if actions is not None and 1 <= actions <= 500:
            command += ['--actions', str(actions)]
    else:
        feature = values.get('feature')
        if isinstance(feature, str) and feature.strip():
            command += ['--feature', feature.strip()]
        if on('resume', False):
            command.append('--resume')
        suite = 'smoke' if on('smoke', False) else values.get('suite')
        if suite in ('smoke', 'full'):
            command += ['--suite', suite]
        if on('learnFirst', False):
            command.append('--learn-first')
        if not on('confirm', True):
            command.append('--no-confirm')
    return command, env


def test_data_env(store: Store, project: Project) -> dict[str, str]:
    """The project's test inbox and authenticator secret, as every agent takes them (agents/qa_agents/learning_agent/test_inbox.py).
    Secrets come from the OS keychain and go only into the agent's environment."""
    inbox, env = store.test_inbox(project.id), {}
    password = secrets.read(project.id, secrets.IMAP_PASSWORD)
    if inbox.get('host') and inbox.get('user') and password:
        env.update(
            NTESTS_IMAP_HOST=str(inbox['host']),
            NTESTS_IMAP_USER=str(inbox['user']),
            NTESTS_IMAP_PORT=str(inbox.get('port') or 993),
            NTESTS_IMAP_PASSWORD=password,
        )
    if secret := secrets.read(project.id, secrets.TOTP_SECRET):
        env['NTESTS_TOTP_SECRET'] = secret
    return env


def _logins(project: Project, role: str) -> dict[str, str]:
    """The login a run signs in with, by field keyword: the role's own, for a run signed in as a role, or the project's."""
    if role:
        return outside.role_logins(project, role)
    return {k: v for k in project.logins if (v := secrets.read(project.id, k)) is not None}


def _login_env(project: Project, role: str = '') -> dict[str, str]:
    """A project's login as the `qa` agents take it: a keyword naming a password field gives the password, any other the
    username. Values come from the OS keychain and go only into the agent's environment."""
    env = {}
    for keyword, value in _logins(project, role).items():
        if value is not None:
            env['QA_LOGIN_PASSWORD' if 'pass' in keyword.lower() else 'QA_LOGIN_USERNAME'] = value
    return env


class _Heard:
    """What both of a run's outputs know about it: whether the agent said a version 2 hello, and when it last printed."""

    def __init__(self):
        self.v2, self.last = False, time.monotonic()


def _follow(source, run_id: str, log: _Log, seen: list[Event], listener: Listener, heard: _Heard) -> threading.Thread:
    def read() -> None:
        for raw in iter(source.readline, b''):
            line = raw.decode('utf-8', errors='replace').rstrip('\r\n')
            if line.startswith(events.SENT):
                line = ' ' + line  # only the app's own messages carry the mark (events.SENT)
            log.write(line)
            heard.last = time.monotonic()
            heard.v2 = heard.v2 or events.is_hello(line)
            event = events.parse_v2(line) if heard.v2 else events.parse(line)
            if event is not None:
                seen.append(event)
            listener(Line(run_id, line, event))

    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    return thread


def _write_inbox(run_id: str, project: Project, files: dict[str, str]) -> Path | None:
    """The run's inbox (docs/AGENT_PROTOCOL_V2.md): files every agent reads at start, from a terminal too, through
    NTESTS_INBOX. The client's notes for the staff, from its Brief, as notes.md, and the files its work order leaves, like the
    Project manager's brief.md and assignment.md; None when there is nothing to leave."""
    files = {name: text for name, text in files.items() if INBOX_NAME.fullmatch(name) and name != 'notes.md'}
    if project.notes.strip():
        files['notes.md'] = project.notes.strip()
    if not files:
        return None
    inbox = paths.runs_dir() / f'{run_id}.inbox'
    inbox.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (inbox / name).write_text(text.strip() + '\n', encoding='utf-8')
    return inbox


def start(store: Store, db_path: Path, project: Project, options: RunOptions, listener: Listener) -> Run:
    """Starts a run and returns at once. The listener hears every line, then the end."""
    agent = check_can_start(store, project, options)
    role = str(options.values.get('role') or '').strip().lower()
    if role:
        outside.role_logins(project, role)  # a role with no saved login stops the run before it starts
    settings = store.settings()
    python = health.python_for(settings)
    run_id = new_id('r')
    paths.runs_dir().mkdir(parents=True, exist_ok=True)
    paths.projects_dir().mkdir(parents=True, exist_ok=True)
    log_path = paths.runs_dir() / f'{run_id}.log'
    inbox = _write_inbox(run_id, project, options.files)

    if agent.builtin:
        command, env = builtin_command(agent, settings, project, options, python)
        env.update(_login_env(project, role))
        folder = str(health.agent_dir(settings))
    else:
        command, folder = agent_command(agent, project, options, python)
        env = {}
        logins = _logins(project, role)
        profile = _write_profile(project, list(logins))
        if profile:
            env['NTESTS_PROFILE'] = str(profile)
        for n, value in enumerate(logins.values()):
            env[secrets.env_name(n)] = value
    env.update(test_data_env(store, project))
    env.update(PYTHONUNBUFFERED='1', PYTHONIOENCODING='utf-8', LOCAL_LLM_BASE_URL=settings.llm_url)
    if inbox is not None:
        env['NTESTS_INBOX'] = str(inbox)
    try:
        # stdin stays open only for an agent that reads the orchestrator's messages: a version 1 agent reading it would wait forever
        child = subprocess.Popen(
            command,
            cwd=folder,
            env={**os.environ, **env},
            creationflags=health.QUIET,
            stdin=subprocess.PIPE if agent.protocol.max >= 2 else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as e:
        raise Error('not_ready', f'Could not start {command[0] if command else agent.id}: {e}') from None

    learner = agent.id == LEARNER
    run = Run(
        id=run_id,
        project_id=project.id,
        agent_id=_agent_of(options),
        group_id=options.group_id or run_id,
        plan_id=options.plan_id,
        status='running',
        visits=options.visits if learner else 0,
        actions=options.actions if learner else 0,
        headless=options.headless,
        allow_forms=options.allow_forms,
        vision=options.vision,
        started_at=now(),
        pid=child.pid,
        log_path=str(log_path),
        build=options.build.strip(),
        options=dataclasses.asdict(options),
    )
    store.insert_run(run)
    with _lock:
        _watched.add(run_id)

    log, seen, heard = _Log(log_path), [], _Heard()
    if child.stdin is not None:
        with _lock:
            _pipes[run_id] = _Pipe(child.stdin, log, listener)
        send(
            run_id,
            'welcome',
            {
                'run': run_id,
                'project': project.id,
                'protocol': agents.PROTOCOL.max,
                'dataTag': f'ntests-{run_id}',
                **({'paths': {'inbox': str(inbox)}} if inbox is not None else {}),
            },
        )
        if options.focus.strip():
            send(run_id, 'hint', {'text': options.focus.strip()[:HINT_LIMIT], 'from': 'Project manager'})
    readers = [_follow(child.stdout, run_id, log, seen, listener, heard), _follow(child.stderr, run_id, log, seen, listener, heard)]
    _watch_silence(run_id, log, seen, listener, heard)
    own_words = agent.id == agents.PLAYWRIGHT

    def wait() -> None:
        code = child.wait()
        with _lock:
            _pipes.pop(run_id, None)
        for reader in readers:
            reader.join()
        log.file.close()
        summary = events.ending(seen, code, own_words)
        status = 'completed' if code == 0 else 'interrupted' if cut_short(seen, code, log_path) else 'failed'
        if status == 'interrupted':
            summary = f'Cut short before it finished (exit code {code}). Resume it to carry on: what it did so far is kept.'
        ended_store = Store(db_path)
        try:
            ended_store.finish_run(run_id, status, code, summary)
            with _lock:
                _watched.discard(run_id)
            ended = ended_store.run(run_id)
            _notify_end(ended_store, ended)
            listener(Ended(ended))
        finally:
            ended_store.close()

    threading.Thread(target=wait, daemon=True).start()
    return run


def cut_short(seen: list[Event], code: int | None, log_path: Path) -> bool:
    """An agent killed from outside, like by a crash of the machine or a person ending its process, or one that said it stopped
    part way (exit 75): it never said it was done or why it could not start, and did not fail in its own code (a traceback)."""
    if code == CUT_SHORT:
        return True
    if any(e.kind in ('done', 'fatal') for e in seen):
        return False
    try:
        return 'Traceback (most recent call last)' not in log_path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return True


RESUMABLE = ('stopped', 'interrupted', 'failed')


def resume(store: Store, db_path: Path, run_id: str, listener: Listener) -> Run:
    """Carries on a run that ended early, as a new run in its group: a tester from the cases it had not finished, the learner
    with the visits it had left. Others start again, as their work is short."""
    old = store.run(run_id)
    if old.status not in RESUMABLE:
        raise Error('conflict', f'Only a run that stopped early can be resumed; this one is {old.status}.')
    if not old.options:
        raise Error('invalid', 'This run is older than resuming: start it again instead.')
    options = RunOptions(**old.options)
    if old.agent_id == LEARNER:
        options.visits = max(1, options.visits - sum(e.kind == 'visit' for e in events_of(old)))
    else:
        options.values = {**options.values, 'resume': True}
    options.group_id, options.after = old.group_id, None
    return start(store, db_path, store.project(old.project_id), options, listener)


def _watch_silence(run_id: str, log: _Log, seen: list[Event], listener: Listener, heard: _Heard) -> None:
    """Says once in the run when an agent that sends heartbeats has been silent too long, as it is then likely stuck. It isn't
    killed for that: a person can stop it, and its deadline ends it anyway."""

    def watch() -> None:
        while _talking(run_id):
            time.sleep(5)
            quiet = time.monotonic() - heard.last
            if heard.v2 and quiet > SILENCE and _talking(run_id):
                line = json.dumps(
                    {
                        'v': 2,
                        'type': 'error',
                        'data': {
                            'source': 'ntests',
                            'text': f'The agent has said nothing for {int(quiet)} s, not even its heartbeat, so it may be stuck',
                        },
                    },
                    separators=(',', ':'),
                )
                log.write(line)
                event = events.parse_v2(line)
                if event is not None:
                    seen.append(event)
                listener(Line(run_id, line, event))
                return

    threading.Thread(target=watch, daemon=True).start()


def _notify_end(store: Store, run: Run) -> None:
    """A notification for a run that ended by itself: what broke since the last visit first, as that is what to act on."""
    if run.status == 'stopped':
        return  # the user did it, so there's nothing to tell them
    try:
        project = store.project(run.project_id)
        found = findings.of_project(store, project)
    except Error:
        return
    # An added agent's run is named after it, so runs started together can be told apart
    who = project.name if run.agent_id == LEARNER else f'{project.name} ({run.agent_id})'
    regressions = [f.title for f in found if f.kind == 'regression' and f.status == 'open' and f.agent == run.agent_id]
    if run.status != 'completed':
        tone, title, body = 'fail', f'{who}: the run failed', run.summary
    elif regressions:
        tone, title, body = (
            'fail',
            f"{who}: {len(regressions)} flow{'' if len(regressions) == 1 else 's'} broke since an earlier visit",
            '\n'.join(regressions),
        )
    else:
        tone, title, body = 'pass', f'{who}: run finished', run.summary
    store.notify(tone, title, body, project.id, run.id)


def stop(store: Store, run_id: str) -> Run:
    run = store.run(run_id)
    if run.status != 'running':
        return run
    store.finish_run(run_id, 'stopped', None, 'Stopped by you. What it learned so far is kept.')
    if run.pid:
        # A version 2 agent is asked to stop, so it ends its step and saves what it learned; killed only if it doesn't
        if send(run_id, 'cancel', {'reason': 'stopped by a person', 'graceSeconds': CANCEL_GRACE}):

            def kill_late() -> None:
                time.sleep(CANCEL_GRACE)
                if _talking(run_id) and run.pid:
                    kill_tree(run.pid)

            threading.Thread(target=kill_late, daemon=True).start()
        else:
            kill_tree(run.pid)
    return store.run(run_id)


def log_lines(run: Run) -> list[str]:
    return events.log_lines(run.log_path)


def events_of(run: Run) -> list[Event]:
    return events.events_of(run)
