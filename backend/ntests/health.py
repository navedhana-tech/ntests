"""Is everything a run needs in place: Python, the agent folder, and a model that answers. Checked before every run, so a run
fails here with what to do, not minutes later inside Python."""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

from ntests import Error, paths
from ntests.models import Check, Health, Settings

AGENT_SCRIPT = 'qa_agents/cli.py'  # what marks the agents' folder: their command line, run as `python -m qa_agents.cli`
BUNDLED = Path(__file__).resolve().parent.parent.parent / 'agents'  # the repository's own agents/, next to this backend
QUIET = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0  # no console window flashing up on Windows


def agent_dir(settings: Settings) -> Path:
    """The agents' folder: the one set in Settings when it holds the agents, else the repository's own `agents/` folder next
    to this backend, so a checkout runs without setting anything."""
    chosen = Path(settings.agent_dir.strip())
    if not (chosen / AGENT_SCRIPT).is_file() and (BUNDLED / AGENT_SCRIPT).is_file():
        return BUNDLED
    return chosen


def python_path(agent_folder: Path) -> str:
    """`PYTHONPATH` for the agents: their package, and the browser-use library vendored beside it."""
    return os.pathsep.join([str(agent_folder), str(agent_folder / 'vendor')])


def run_quietly(command: list, timeout: float = 30) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(command, capture_output=True, creationflags=QUIET, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None


def python_for(settings: Settings) -> Path:
    """The Python to use: the one set in settings, else a virtual environment next to or above the agent folder, else `python`."""
    if settings.python.strip():
        return Path(settings.python.strip())
    agent = agent_dir(settings)
    inside = Path('Scripts/python.exe') if sys.platform == 'win32' else Path('bin/python')
    found = next((venv / inside for venv in (agent / '.venv', agent / '..' / '.venv', agent / 'venv') if (venv / inside).is_file()), None)
    return found or Path('python')


def python_runs(python: Path) -> str | None:
    """The version Python prints, or None when it can't be run."""
    done = run_quietly([str(python), '--version'])
    return done.stdout.decode(errors='replace').strip() if done and done.returncode == 0 else None


def _check_python(python: Path) -> Check:
    version = python_runs(python)
    if version is not None:
        return Check('Python', True, f'{version} at {python}', '')
    return Check('Python', False, f'Could not run {python}', "Set the Python of the agents' virtual environment in Settings.")


def check_agent(folder: Path) -> Check:
    ok = (folder / AGENT_SCRIPT).is_file()
    shown = '' if str(folder) == '.' else str(folder)
    return Check('Agents', ok, shown if ok else 'No agent folder set' if not shown else f'No {AGENT_SCRIPT} in {shown}',
                 '' if ok else "Set the agents folder (the repository's agents/, which holds qa_agents) in Settings.")


def is_local(llm_url: str) -> bool:
    return '127.0.0.1' in llm_url or 'localhost' in llm_url


def model_answers(llm_url: str) -> bool:
    """One quick look, as the agents do: a local llama-server's /health, or a hosted API's /models."""
    base = llm_url.rstrip('/')
    probe = f"{base.removesuffix('/v1')}/health" if is_local(base) else f'{base}/models'
    request = urllib.request.Request(probe)
    if os.environ.get('LOCAL_LLM_API_KEY') is not None:
        request.add_header('Authorization', f"Bearer {os.environ['LOCAL_LLM_API_KEY']}")
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            return response.status == 200
    except (OSError, ValueError):
        return False


def start_script(settings: Settings) -> Path | None:
    script = agent_dir(settings) / 'scripts' / 'start_llm.ps1'
    return script if script.is_file() else None


def start_model(settings: Settings, vision: bool) -> None:
    """Starts the local model with the agents' own script, without waiting for it to load."""
    script = start_script(settings)
    if script is None:
        raise Error('not_ready', 'No scripts/start_llm.ps1 in the agent folder.')
    subprocess.Popen(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script), *(['-Vision'] if vision else [])],
                     creationflags=QUIET)


def _check_model(settings: Settings) -> Check:
    ok = model_answers(settings.llm_url)
    can_start = is_local(settings.llm_url) and start_script(settings) is not None
    return Check('Model', ok, f'Answering at {settings.llm_url}' if ok else f'Not answering at {settings.llm_url}',
                 '' if ok else 'Start the local model. Runs also start it themselves, which takes up to 3 minutes.' if can_start
                 else 'Start your model server, or set its URL in Settings.')


def find_browser() -> str | None:
    """A Chrome, Edge or Chromium the web agents can drive, where Playwright looks for its channels and its own build, or None."""
    local = os.environ.get('LOCALAPPDATA', '')
    places = [r'C:\Program Files\Google\Chrome\Application\chrome.exe', r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
              rf'{local}\Google\Chrome\Application\chrome.exe', r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
              r'C:\Program Files\Microsoft\Edge\Application\msedge.exe', *glob.glob(rf'{local}\ms-playwright\chromium-*\chrome-win\chrome.exe')] \
        if sys.platform == 'win32' else []
    found = next((p for p in places if Path(p).is_file()), None)
    return found or next(filter(None, map(shutil.which, ('google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser', 'msedge'))), None)


def _check_browser() -> Check:
    found = find_browser()
    return Check('Browser', bool(found), f'Found {found}' if found else 'No Chrome, Edge or Chromium found',
                 '' if found else 'Install Google Chrome, or run: python -m playwright install chromium')


def check(settings: Settings) -> Health:
    python = python_for(settings)
    checks = [check_agent(agent_dir(settings)), _check_python(python), _check_browser(), _check_model(settings)]
    # The model isn't needed to start: a run starts a local model itself
    return Health(checks, all(c.ok for c in checks if c.name not in ('Model', 'Browser')), str(python), str(paths.data_dir()))
