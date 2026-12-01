"""
Makes sure the model answers before an agent starts, so a run never measures a dead server. A local server that is
down gets started with scripts/start_llm.ps1 and waited for. A hosted model is only checked, as there is nothing here
to start. Every run script calls ensure_llm_ready() before it opens a browser.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DEFAULT_BASE_URL = 'http://127.0.0.1:8080/v1'
START_SCRIPT = Path(__file__).resolve().parent.parent / 'scripts' / 'start_llm.ps1'
CHECK_SECONDS = 3  # each look: a server that is up answers in milliseconds
LOAD_SECONDS = 180  # how long a starting local server may take to load its model onto the GPU


class LlmNotReady(RuntimeError):
    pass


def is_local(base_url: str) -> bool:
    return '127.0.0.1' in base_url or 'localhost' in base_url


def llm_answers(base_url: str | None = None) -> bool:
    """One quick look. llama-server's /health says ok only once the model is loaded; a hosted API lists its models."""
    url = (base_url or os.getenv('LOCAL_LLM_BASE_URL', DEFAULT_BASE_URL)).rstrip('/')
    probe = url.removesuffix('/v1') + '/health' if is_local(url) else url + '/models'
    request = Request(probe, headers={'Authorization': f"Bearer {os.getenv('LOCAL_LLM_API_KEY', 'not-needed')}"})
    try:
        with urlopen(request, timeout=CHECK_SECONDS) as response:
            return response.status == 200
    except (HTTPError, URLError, OSError):
        return False


def ensure_llm_ready(base_url: str | None = None, vision: bool = False, start: bool = True) -> None:
    """Returns once the model answers, starting a local server if needed. Raises LlmNotReady with what to do otherwise."""
    url = base_url or os.getenv('LOCAL_LLM_BASE_URL', DEFAULT_BASE_URL)
    if llm_answers(url):
        return
    if not is_local(url):
        raise LlmNotReady(f'The hosted model at {url} does not answer. Check LOCAL_LLM_BASE_URL and LOCAL_LLM_API_KEY.')
    if not (start and sys.platform == 'win32' and START_SCRIPT.exists()):
        raise LlmNotReady(f'The local model at {url} does not answer. Start it with: powershell -File {START_SCRIPT}')
    print(f'The local model is not running, so starting it with {START_SCRIPT.name}', flush=True)
    subprocess.run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(START_SCRIPT), *(['-Vision'] if vision else [])], check=False)
    deadline = time.monotonic() + LOAD_SECONDS
    while time.monotonic() < deadline:
        if llm_answers(url):
            print('The local model is ready.', flush=True)
            return
        time.sleep(2)
    raise LlmNotReady(f'The local model at {url} did not become ready within {LOAD_SECONDS} seconds. Check {START_SCRIPT}.')
