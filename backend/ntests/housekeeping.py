"""Looking after the app's own data: what it takes on disk, clearing old run logs, diagnostics for a bug report, and projects
moved between machines. Secrets never leave the keychain through any of these."""

from __future__ import annotations

import json
import os
import platform
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from ntests import Error, __version__, health, paths
from ntests.events import log_lines
from ntests.models import ProjectInput, from_wire, wire
from ntests.store import Store

VERSION = __version__


def size_of(path: Path) -> int:
    try:
        if path.is_symlink() or path.is_file():
            return path.lstat().st_size if path.is_file() else 0
        return sum(size_of(child) for child in path.iterdir())
    except OSError:
        return 0


@dataclass
class DiskUse:
    data_dir: str
    total_bytes: int
    run_logs_bytes: int
    run_logs: int
    sites: list[tuple[str, int]]  # (project name, bytes of what the agents keep about its site)


def disk_use(store: Store) -> DiskUse:
    runs = paths.runs_dir()
    return DiskUse(str(paths.data_dir()), size_of(paths.data_dir()), size_of(runs), len(os.listdir(runs)) if runs.is_dir() else 0,
                   [(p.name, size_of(paths.project_dir(p.id))) for p in store.projects()])


def delete_old_logs(store: Store, older_than_days: int) -> int:
    """Deletes the logs of ended runs older than the given days. The runs stay in the history, without their lines."""
    cutoff = datetime.now().astimezone() - timedelta(days=older_than_days)
    deleted = 0
    for run in store.runs(None, 2 ** 32 - 1):
        try:
            ended = datetime.fromisoformat(run.ended_at) if run.ended_at else None
        except ValueError:
            ended = None
        if run.status != 'running' and ended and ended.tzinfo and ended < cutoff:
            shutil.rmtree(paths.runs_dir() / f'{run.id}.inbox', ignore_errors=True)  # the notes left for it (runner._write_inbox)
            try:
                os.remove(run.log_path)
                deleted += 1
            except OSError:
                pass
    return deleted


def _os() -> str:
    return {'win32': 'windows', 'darwin': 'macos'}.get(sys.platform, sys.platform)


def diagnostics(store: Store) -> str:
    """What a bug report needs: versions, settings without secrets, readiness, and recent runs with their last lines. Logins
    aren't in it, as the app never holds them outside the keychain; which fields have one is shown, not values."""
    settings = store.settings()
    out = [f'ntests {VERSION} on {_os()} {platform.machine().lower().replace("amd64", "x86_64")}\nData folder: {paths.data_dir()}\n\n',
           f"Settings: {json.dumps(wire(settings), separators=(',', ':'), ensure_ascii=False)}\n\nReadiness:\n"]
    out += [f"- {'ok' if c.ok else 'NOT OK'} {c.name}: {c.detail}\n" for c in health.check(settings).checks]
    out.append('\nProjects:\n')
    out += [f"- {p.name} ({p.environment}) {p.url} forms={str(p.allow_forms).lower()} logins for: {', '.join(p.logins)}\n"
            for p in store.projects()]
    out.append('\nRecent runs:\n')
    for run in store.runs(None, 5):
        code = 'None' if run.exit_code is None else f'Some({run.exit_code})'
        out.append(f'- {run.started_at} {run.id} {run.status} exit={code}: {run.summary}\n')
        out += [f'    | {line}\n' for line in log_lines(run.log_path)[-12:]]
    return ''.join(out)


def export_projects(store: Store) -> str:
    """Projects as a file to share: settings only. Logins stay in each person's keychain, so only their keywords go along."""
    projects = store.projects()
    given = [wire(ProjectInput(p.name, p.url, p.environment, p.allow_forms, dict(sorted(p.field_values.items())), p.notes)) for p in projects]
    return json.dumps({'ntests': VERSION, 'projects': given, 'loginsNeeded': [p.logins for p in projects]}, indent=2, ensure_ascii=False)


def _projects_file(text: str) -> tuple[list[ProjectInput], list[list[str]]]:
    try:
        data = json.loads(text)
        if not isinstance(data, dict) or not isinstance(data.get('ntests'), str) or not isinstance(data.get('projects'), list):
            raise ValueError('it needs ntests and projects')
        inputs = []
        for p in data['projects']:
            if not isinstance(p, dict) or not all(isinstance(p.get(k), str) for k in ('name', 'url', 'environment')) \
                    or not isinstance(p.get('allowForms'), bool):
                raise ValueError('each project needs a name, url, environment and allowForms')
            inputs.append(from_wire(ProjectInput, p))
        needed = data.get('loginsNeeded', [])
        return inputs, needed if isinstance(needed, list) else []
    except ValueError as e:
        raise Error('invalid', f'Not an ntests projects file: {e}') from None


def import_projects(store: Store, text: str) -> int:
    """Adds the projects in a shared file, skipping any with the same name and address as one already here. Returns how many
    were added."""
    inputs, needed = _projects_file(text)
    existing = store.projects()
    added = 0
    for n, given in enumerate(inputs):
        if any(p.name.lower() == given.name.lower() and p.url == given.url for p in existing):
            continue
        project = store.create_project(given)
        keywords = needed[n] if n < len(needed) and isinstance(needed[n], list) else []
        if keywords:
            # Noted for the person to fill in; the values were never in the file
            note = f"{project.notes}{chr(10) if project.notes else ''}Needs a test login for: {', '.join(map(str, keywords))}"
            store.update_project(project.id, ProjectInput(given.name, given.url, given.environment, given.allow_forms, given.field_values, note))
        added += 1
    return added
