"""The agent side of docs/AGENT_PROTOCOL_V2.md: envelopes, hello, welcome and cancel on stdin, and plain lines for a person."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from qa_agents import events

AGENT = """
import sys, time
from qa_agents import events
events.turn_on()
events.start('probe', '9.9')
for _ in range(100):
    if events.cancelled():
        break
    time.sleep(0.05)
events.say('done', '  Stopped', granted=events.welcome.get('run'), stopped=events.cancelled())
"""


def test_an_agent_says_hello_takes_its_welcome_and_stops_when_cancelled():
    process = subprocess.run(
        [sys.executable, '-c', AGENT], cwd=Path(__file__).parents[2], capture_output=True, text=True, timeout=30,
        input='not json\n{"v": 1, "type": "cancel"}\n{"v": 2, "type": "welcome", "data": {"run": "r1"}}\n{"v": 2, "type": "cancel", "data": {}}\n',
    )
    lines = [json.loads(line) for line in process.stdout.splitlines()]
    assert [line['type'] for line in lines] == ['hello', 'done'], process.stdout + process.stderr
    assert lines[0]['data']['protocol'] == {'min': 1, 'max': 2} and lines[0]['data']['agentVersion'] == '9.9'
    assert lines[1]['data'] == {'text': 'Stopped', 'granted': 'r1', 'stopped': True}
    assert [line['seq'] for line in lines] == [1, 2] and all(line['v'] == 2 and line['id'] and line['at'] for line in lines)


def test_a_person_at_a_terminal_reads_the_line(capsys, monkeypatch):
    monkeypatch.delenv(events.ENV, raising=False)
    events.say('flow_started', '  Trying [3] Sign in', text='Sign in', importance=3)
    assert capsys.readouterr().out == '  Trying [3] Sign in\n'
    monkeypatch.setenv(events.ENV, '1')
    events.say('flow_started', '  Trying [3] Sign in', text='Sign in', importance=3, replay=False)
    sent = json.loads(capsys.readouterr().out)
    assert sent['type'] == 'flow_started' and sent['data'] == {'text': 'Sign in', 'importance': 3, 'replay': False}
