"""Where ntests keeps its files. One data folder, shared by the desktop app and the CLI: `NTESTS_HOME` if set, otherwise
the user's data folder (the same one the Rust app used)."""

import os
import sys
import tempfile
from pathlib import Path


def _user_data() -> Path:
    if sys.platform == 'win32':
        return Path(os.environ.get('APPDATA') or tempfile.gettempdir())
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support'
    return Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local' / 'share')


def data_dir() -> Path:
    home = os.environ.get('NTESTS_HOME')
    return Path(home) if home else _user_data() / 'ntests'


def app_db() -> Path:
    return data_dir() / 'app.db'


def projects_dir() -> Path:
    """The agents' workspace (their `QA_WORKSPACE`): one folder per project, named by its id."""
    return data_dir() / 'projects'


def project_dir(project_id: str) -> Path:
    return projects_dir() / project_id


def knowledge_dir(project_id: str) -> Path:
    """The package the agents export after every visit: what the app reads to show what they learned."""
    return project_dir(project_id) / 'website_knowledge'


def runs_dir() -> Path:
    return data_dir() / 'runs'


def agents_dir() -> Path:
    """Agents added besides the built-in ones, one folder each with an `agent.json`."""
    return data_dir() / 'agents'


def work_dir(agent_id: str) -> Path:
    """The folder an added agent may write to, its `{workspace}`."""
    return data_dir() / 'work' / agent_id


def profiles_dir() -> Path:
    return data_dir() / 'profiles'


def host_of(url: str) -> str | None:
    """The host of an absolute URL, or None."""
    if '://' not in url:
        return None
    rest = url.split('://', 1)[1]
    for stop in '/?#':
        rest = rest.split(stop, 1)[0]
    host = rest.rsplit('@', 1)[-1]
    host = host[1:].split(']', 1)[0] if host.startswith('[') else host.split(':', 1)[0]
    return host.lower() or None
