"""The agent's printed lines, read as events. Any agent can print one JSON object per line, as described in
docs/AGENT_PROTOCOL.md, and is read without the app knowing its wording. The site learner prints text, so this is also the
one place that knows the wording of `run_learning_agent.py`'s output. A line nobody recognizes is still kept, as `output`,
so nothing the agent says is lost."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, fields
from typing import Any

from ntests.models import _camel

# The kinds of event, which are also the `type`s an agent may print
KINDS = ('visit', 'page_opened', 'page_understood', 'page_visited', 'flow_started', 'flow_result', 'understood', 'refused', 'surprise', 'experiment',
         'journey', 'overview', 'model', 'error', 'fatal', 'note', 'summary', 'done', 'output', 'finding',
         'approval_needed', 'approval_answered', 'artifact')
# What the app sent an agent is kept in the run's log after this mark (runner.send). A line an agent prints that starts with it
# is logged with a space in front, so only the app's own messages carry it, and an agent can't put words in a person's mouth.
SENT = '>>> '
# Messages of the protocol itself, which are not something that happened in the run
PROTOCOL_TYPES = ('hello', 'heartbeat', 'welcome', 'cancel')
VERDICTS = ('worked', 'did_not_work', 'unclear')


@dataclass
class Event:
    kind: str = ''  # one of KINDS; an agent's JSON names it `type`
    text: str = ''  # what happened in a sentence; a finding's title
    verdict: str | None = None
    importance: int | None = None
    rule: str | None = None  # a rule the model drew from a result, for `understood`
    replay: bool = False  # for flow_started: whether it is a known flow checked again
    number: int | None = None
    severity: str | None = None  # for a finding: high, medium or low
    page: str | None = None  # for a finding, or page_visited: where, like /checkout
    known: bool | None = None  # for page_visited: whether an earlier visit had seen the page
    evidence: str | None = None  # for a finding: what was seen
    next_step: str | None = None  # for a finding: what a tester should do to confirm it
    id: str | None = None  # for approval_needed: the question's id, to answer it
    path: str | None = None  # for an artifact: the file the agent saved, like a page's screenshot
    artifact: str | None = None  # for an artifact: what kind of file, like `screenshot`
    by: str | None = None  # for a hint: who sent it, when not the person watching, like the Project manager
    at: str | None = None  # when a version 2 agent sent it (its envelope's `at`); version 1 lines carry no time

    def wire(self) -> dict[str, Any]:
        """As the screens get it: fields with no value are left out."""
        return {_camel(f.name): getattr(self, f.name) for f in fields(self)
                if getattr(self, f.name) is not None and (f.name != 'replay' or self.replay)}


_TYPES = {f.name: f.type for f in fields(Event)}


def _event_from(value: Any) -> Event | None:
    """An Event from a JSON object, if every field it has is of the right type (as the Rust app read them); else None."""
    if not isinstance(value, dict) or ('type' in value and 'kind' in value):
        return None
    given: dict[str, Any] = {}
    for key, v in value.items():
        name = 'kind' if key == 'type' else re.sub(r'(?<!^)([A-Z])', r'_\1', key).lower()
        if name not in _TYPES or (_camel(name) != key and key != 'type'):
            continue
        kind = _TYPES[name]
        optional = '| None' in str(kind)
        if v is None and optional:
            continue
        if kind.startswith('int'):
            ok = isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 2 ** 32
        elif kind.startswith('bool'):
            ok = isinstance(v, bool)
        else:
            ok = isinstance(v, str)
        if not ok:
            return None
        given[name] = v
    return Event(**given)


def _unwrap_envelope(value: Any) -> Any:
    """A version 2 envelope (`{"v": 2, "type", "data": {...}}`, docs/AGENT_PROTOCOL_V2.md) as the flat object of version 1."""
    version = value.get('v') if isinstance(value, dict) else None
    if not isinstance(version, int) or isinstance(version, bool) or version < 2:
        return value
    data = value.get('data')
    at = value.get('at')
    return {**(data if isinstance(data, dict) else {}), 'type': value.get('type'), **({'at': at} if isinstance(at, str) else {})}


def is_hello(line: str) -> bool:
    """Whether a printed line is an agent's version 2 hello, after which its plain lines are only output."""
    line = line.strip()
    if not line.startswith('{'):
        return False
    try:
        value = json.loads(line)
    except ValueError:
        return False
    version = value.get('v') if isinstance(value, dict) else None
    return isinstance(version, int) and not isinstance(version, bool) and version >= 2 and value.get('type') == 'hello'


def _from_json(line: str) -> Event | None:
    """A line an agent printed as JSON. A type the app doesn't know yet still shows, as a note."""
    try:
        value = json.loads(line)
    except ValueError:
        return None
    event = _event_from(_unwrap_envelope(value))
    if event is None or not event.kind or event.kind in PROTOCOL_TYPES:
        return None
    if event.kind not in KINDS:
        event.text, event.kind = event.text or event.kind, 'note'
    if event.verdict not in VERDICTS:
        event.verdict = None
    return event


ANSI = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]')
VISIT = re.compile(r'^=== Run (\d+): (\S+) \(up to (\d+) actions\) ===$')
FLOW = re.compile(r'^(Trying|Checking) \[(\d+)\] (.+)$')
VERDICT = re.compile(r'^(.*?)\s*\[(worked|did_not_work|unclear)\]$')
PAGE_LLM = re.compile(r'^LLM on (\S+?): (.*)$')
JOURNEY = re.compile(r'^Journey (planned|step|worked|did not work): (.+)$')
EXPERIMENT = re.compile(r'^Experiment \((\w+)\): (.+)$')
# Plain lines the learner prints, by their start: the kind, and whether the event keeps only what follows
PREFIXES = [('Surprise: ', 'surprise'), ('Safety gate refused ', 'refused'), ('Opening a page not seen yet: ', 'page_opened'),
            ('Site overview: ', 'overview'), ('Stopped before opening the browser: ', 'fatal'), ('That step failed: ', 'error'),
            ('Everything learned: ', 'done')]


def _u32(digits: str) -> int | None:
    return int(digits) if int(digits) < 2 ** 32 else None


def parse_v2(raw: str) -> Event | None:
    """One printed line of an agent that said a version 2 hello: JSON is its events, and anything else is output, never guessed
    from its wording. A traceback is still an error, as a crash prints one whatever the agent meant to say."""
    text = ANSI.sub('', raw).strip()
    if not text:
        return None
    if text.startswith('{'):
        event = _from_json(text)
        if event is not None:
            return event
        try:
            json.loads(text)
            return None  # a protocol message, like a heartbeat
        except ValueError:
            pass
    return Event('error' if text.startswith('Traceback') else 'output', text)


def sent(line: str) -> Event | None:
    """A message the app sent the agent, as kept in the log: a person's hint is an event (`hint`, shown as theirs), the rest,
    like welcome and cancel, are the protocol's own."""
    if not line.startswith(SENT):
        return None
    try:
        value = json.loads(line[len(SENT):])
    except ValueError:
        return None
    data = value.get('data') if isinstance(value, dict) else None
    if value.get('type') != 'hint' or not isinstance(data, dict) or not isinstance(data.get('text'), str):
        return None
    at = value.get('at')
    by = data.get('from')  # who said it, when not the person watching: the Project manager's focus at start
    return Event(kind='hint', text=data['text'], at=at if isinstance(at, str) else None, by=by if isinstance(by, str) else None)


def parse_all(lines: Iterable[str]) -> list[Event]:
    """Every line of a run, read as version 2 once the agent said its hello, and as version 1 before."""
    v2, events = False, []
    for line in lines:
        if line.startswith(SENT):
            event = sent(line)
            if event is not None:
                events.append(event)
            continue
        v2 = v2 or is_hello(line)
        event = parse_v2(line) if v2 else parse(line)
        if event is not None:
            events.append(event)
    return events


def parse(raw: str) -> Event | None:
    """One printed line as an event, as version 1 agents print them. None for a blank line."""
    line = ANSI.sub('', raw).rstrip()
    if not line.strip():
        return None
    text = line.lstrip()
    indent = len(line) - len(text)
    if text.startswith('{'):
        event = _from_json(text)
        if event is not None:
            return event

    if m := VISIT.match(text):
        return Event('visit', f'Visit {m[1]} to {m[2]}', number=_u32(m[1]))
    if m := FLOW.match(text):
        return Event('flow_started', m[3], importance=_u32(m[2]), replay=m[1] == 'Checking')
    if text.startswith('Understood: '):
        meaning, _, rule = text.removeprefix('Understood: ').partition(' | rule: ')
        return Event('understood', meaning, rule=rule if _ else None)
    for prefix, kind in PREFIXES[:2]:
        if text.startswith(prefix):
            return Event(kind, text.removeprefix(prefix))
    if m := PAGE_LLM.match(text):
        return Event('page_understood', f'{m[1]}: {m[2]}')
    if text.startswith(PREFIXES[2][0]):
        return Event('page_opened', text.removeprefix(PREFIXES[2][0]))
    if m := JOURNEY.match(text):
        return Event('journey', f'{m[1]}: {m[2]}', verdict={'worked': 'worked', 'did not work': 'did_not_work'}.get(m[1]))
    if m := EXPERIMENT.match(text):
        return Event('experiment', f'{m[1]}: {m[2]}')
    if text.startswith(PREFIXES[3][0]):
        return Event('overview', text.removeprefix(PREFIXES[3][0]))
    if text.startswith('The local model'):
        return Event('model', text)
    for prefix, kind in PREFIXES[4:]:
        if text.startswith(prefix):
            return Event(kind, text.removeprefix(prefix))
    if text.startswith(('Discipline: ', 'Coverage: ', 'Run |')) or (' | ' in text and '0' <= text[0] <= '9'):
        return Event('summary', text)
    if text.startswith('Traceback') or ('Error:' in text and indent == 0):
        return Event('error', text)
    # The result of the flow just started: indented deeper, often ending with its verdict
    if indent >= 4:
        if m := VERDICT.match(text):
            return Event('flow_result', m[1], verdict=m[2])
        return Event('flow_result', text)
    if indent == 2:
        return Event('note', text)
    return Event('output', text)


def log_lines(log_path: str) -> list[str]:
    """A run's printed lines, from its log."""
    try:
        with open(log_path, 'rb') as f:
            text = f.read().decode('utf-8', errors='replace')
    except OSError:
        return []
    # As Rust's lines(): split at newlines only, a carriage return before one dropped, no empty line after the last
    lines = [line.removesuffix(chr(13)) for line in text.split(chr(10))]
    return lines[:-1] if lines and lines[-1] == '' else lines


def events_of(run) -> list[Event]:
    return parse_all(log_lines(run.log_path))


def ending(events: list[Event], exit_code: int | None, own_words: bool) -> str:
    """The sentence a run ends with, from its last events. `own_words` is for an agent whose visits are only a step of its
    work, like the Playwright tests' repair visit: it ends with what it said last, not with visits and flows."""
    fatal = next((e for e in reversed(events) if e.kind == 'fatal'), None)
    if fatal:
        return f'Stopped before opening the browser: {fatal.text}'

    def count(n: int, one: str, many: str) -> str:
        return f'{n} {one if n == 1 else many}'

    visits = count(sum(e.kind == 'visit' for e in events), 'visit', 'visits')
    flows = count(sum(e.kind == 'flow_started' for e in events), 'flow', 'flows')
    broken = sum(e.kind == 'flow_result' and e.verdict == 'did_not_work' for e in events)
    reported = sum(e.kind == 'finding' for e in events)
    found = f", {count(reported, 'finding reported', 'findings reported')}" if reported else ''
    # An agent that doesn't visit or try flows, like a checker, ends with its own words
    if own_words or not any(e.kind in ('visit', 'flow_started') for e in events):
        done = next((e.text for e in reversed(events) if e.kind == 'done'), 'Done')
        if exit_code == 0:
            return f'{done}{found}'
        return f'Ended with an error (exit code {exit_code}){found}' if exit_code is not None else f'Ended{found}'
    if exit_code == 0:
        return f'{visits}, {flows} run, {broken} did not work{found}'
    if exit_code is not None:
        return f'Ended with an error (exit code {exit_code}) after {visits} visits and {flows} flows'
    return f'Ended after {visits} visits and {flows} flows'
