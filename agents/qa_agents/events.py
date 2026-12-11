"""
What the agents tell a program that runs them, like the desktop app, in the shape of docs/AGENT_PROTOCOL_V2.md: one JSON
envelope per line on stdout, and the orchestrator's messages (welcome, hint, cancel) on stdin. Only with --json
(QA_JSON_EVENTS=1); a person at a terminal reads plain text instead, from the same say() calls.
"""

from __future__ import annotations

import itertools
import json
import os
import sys
import threading
import time
import uuid
from datetime import UTC, datetime
from typing import Any

ENV = 'QA_JSON_EVENTS'
PROTOCOL = 2
HEARTBEAT_SECONDS = 15
# A case's status as the protocol's verdict of a flow
VERDICTS = {'passed': 'worked', 'failed': 'did_not_work'}
# The functional agent's severities in the protocol's three
SEVERITIES = {'critical': 'high', 'high': 'high', 'medium': 'medium', 'low': 'low'}

_lock = threading.Lock()  # the heartbeat prints from its own thread: lines must not interleave
_seq = itertools.count(1)
_cancel = threading.Event()
_hints: list[str] = []  # what a person said to the agent mid-run, not yet taken
HINT_LIMIT = 2000
_started = False
welcome: dict[str, Any] = {}  # what the orchestrator granted this run, once its welcome arrives


def turn_on() -> None:
    os.environ[ENV] = '1'  # in the environment, so a process this one starts prints them too


def on() -> bool:
    return os.environ.get(ENV) == '1'


def _send(kind: str, data: dict[str, Any]) -> None:
    line = json.dumps({'v': PROTOCOL, 'seq': next(_seq), 'type': kind, 'id': uuid.uuid4().hex, 'at': datetime.now(UTC).isoformat(timespec='seconds'),
                       'data': data}, ensure_ascii=False)
    with _lock:
        print(line, flush=True)


def emit(kind: str, text: str, **fields: Any) -> None:
    if on():
        _send(kind, {'text': text, **{k: v for k, v in fields.items() if v not in (None, '', [])}})


def say(kind: str, line: str, text: str | None = None, **fields: Any) -> None:
    """One thing that happened: the line for a person at a terminal, or for a program an event whose text is the line's
    words, or `text`."""
    if on():
        emit(kind, line.strip() if text is None else text, **fields)
    else:
        print(line, flush=True)


def start(agent: str, version: str) -> None:
    """Introduces the agent, then keeps saying it is alive and listens for the orchestrator. Once per process, with --json."""
    global _started
    if not on() or _started:
        return
    _started = True
    _send('hello', {'agent': agent, 'agentVersion': version, 'protocol': {'min': 1, 'max': PROTOCOL}})
    threading.Thread(target=_heartbeat, daemon=True, name='heartbeat').start()
    if _readable(sys.stdin):
        threading.Thread(target=_listen, daemon=True, name='orchestrator').start()


def _readable(stream: Any) -> bool:
    """A pipe from a program, not a person's terminal, nor a stand-in that can't be read, like pytest's."""
    try:
        return stream is not None and not stream.isatty() and stream.readable()
    except (OSError, ValueError, AttributeError):
        return False


def _heartbeat() -> None:
    while True:
        time.sleep(HEARTBEAT_SECONDS)
        if not on():
            return  # JSON was turned off, as between tests in one process
        _send('heartbeat', {})


def _listen() -> None:
    """The orchestrator's lines. Anything not a version 2 message is ignored: stdin is not trusted to be anything else."""
    try:
        for line in (_pipe_lines() if sys.platform == 'win32' else sys.stdin):
            _take(line)
    except (OSError, ValueError):
        return  # stdin closed, or not readable at all: there is no orchestrator to hear


def _pipe_lines():
    """stdin's lines on Windows, read only once they have arrived. A read left waiting on the pipe blocks every other
    thread that asks Windows about the standard handles, which a DLL does as it loads (numpy's did, inside browser-use's
    start), so the agent froze before opening its browser. Peeking first means no read is ever left waiting."""
    assert sys.platform == 'win32'
    import ctypes
    import msvcrt
    from ctypes import wintypes
    handle = msvcrt.get_osfhandle(sys.stdin.fileno())
    peek = ctypes.windll.kernel32.PeekNamedPipe
    peek.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    waiting, pending = wintypes.DWORD(0), b''
    while True:
        if not peek(handle, None, 0, None, ctypes.byref(waiting), None):
            break  # the orchestrator closed the pipe, or stdin is not a pipe
        if not waiting.value:
            time.sleep(0.2)
            continue
        chunk = os.read(sys.stdin.fileno(), waiting.value)
        if not chunk:
            break
        *lines, pending = (pending + chunk).split(b'\n')
        for line in lines:
            yield line.decode('utf-8', errors='replace')
    if pending:
        yield pending.decode('utf-8', errors='replace')


def _take(line: str) -> None:
    try:
        message = json.loads(line)
    except ValueError:
        return
    if not isinstance(message, dict) or message.get('v') != PROTOCOL or not isinstance(message.get('data', {}), dict):
        return
    if message.get('type') == 'welcome':
        welcome.update(message.get('data') or {})
    elif message.get('type') == 'cancel':
        _cancel.set()
    elif message.get('type') == 'hint':
        text = (message.get('data') or {}).get('text')
        if isinstance(text, str) and text.strip():
            with _lock:
                _hints.append(text.strip()[:HINT_LIMIT])


def take_hints() -> list[str]:
    """What a person said to the agent since it last asked, oldest first. Each hint is given once."""
    with _lock:
        taken = _hints[:]
        _hints.clear()
    return taken


def cancelled() -> bool:
    """A person stopped the run: finish the step at hand, keep what was learned, and end."""
    return _cancel.is_set()
