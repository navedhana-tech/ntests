"""Where things are: this package, the vendored browser-use, and the folder that keeps what the agents learn and produce."""

from __future__ import annotations

import os
from pathlib import Path

AGENTS_DIR = Path(__file__).resolve().parent.parent  # agents/: qa_agents/ and vendor/browser_use/
REPO_ROOT = AGENTS_DIR.parent
# Site memories, projects and bench results. Git-ignored; QA_HOME moves it, as the desktop app does to its own data folder
DATA_HOME = Path(os.environ.get('QA_HOME') or REPO_ROOT / 'workspace').resolve()


def python_path() -> str:
    """PYTHONPATH that makes `qa_agents` and `browser_use` importable, for a script started in another process."""
    return os.pathsep.join([str(AGENTS_DIR), str(AGENTS_DIR / 'vendor'), os.environ.get('PYTHONPATH', '')]).rstrip(os.pathsep)
