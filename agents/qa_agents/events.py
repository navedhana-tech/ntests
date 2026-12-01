"""
What the agents tell a program that runs them, like the desktop app: one JSON object per line, in the shape of
docs/AGENT_PROTOCOL.md. Printed only when --json is given (QA_JSON_EVENTS=1), so a person at a terminal reads plain text.
"""

from __future__ import annotations

import json
import os
from typing import Any

ENV = 'QA_JSON_EVENTS'
# A case's status as the protocol's verdict of a flow
VERDICTS = {'passed': 'worked', 'failed': 'did_not_work'}
# The functional agent's severities in the protocol's three
SEVERITIES = {'critical': 'high', 'high': 'high', 'medium': 'medium', 'low': 'low'}


def turn_on() -> None:
    os.environ[ENV] = '1'  # in the environment, so a process this one starts prints them too


def on() -> bool:
    return os.environ.get(ENV) == '1'


def emit(kind: str, text: str, **fields: Any) -> None:
    if on():
        print(json.dumps({'type': kind, 'text': text, **{k: v for k, v in fields.items() if v not in (None, '', [])}}, ensure_ascii=False), flush=True)
