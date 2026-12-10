"""
The states a site can be in, as facts, and what each flow needs and changes. A fact is a name only, never a value:
"local:basket" holds something, "cookie:session" is set, "signed_in", or "accepted:POST /users/register". Each flow learns
what it produces (facts it added) and what it requires (facts present when it worked but missing when it failed), and
a requirement is confirmed or weakened by later evidence. A flow that requires a missing fact gets its producer run first.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from qa_agents.knowledge.memory_graph import page_type_of

SIGNED_IN = 'signed_in'
EMPTY_VALUES = ('', '0', '[]', '{}', 'null', 'false', 'undefined')  # a key holding these holds nothing
OWN_KEYS = ('__exploration',)  # what the agent itself keeps in the page, never part of the site's state
CONFIRMED = 2  # observations before a requirement counts as learned rather than guessed

SCHEMA = """
CREATE TABLE IF NOT EXISTS flow_state (
    website TEXT, flow TEXT, produces TEXT DEFAULT '[]', requires TEXT DEFAULT '[]', held INTEGER DEFAULT 0, failed INTEGER DEFAULT 0,
    failed_with TEXT, worked_with TEXT, touches TEXT DEFAULT '[]', PRIMARY KEY (website, flow)
);
CREATE TABLE IF NOT EXISTS server_facts (website TEXT, fact TEXT, run INTEGER, PRIMARY KEY (website, fact));
CREATE TABLE IF NOT EXISTS background_writes (website TEXT, fact TEXT, PRIMARY KEY (website, fact));
"""


def facts_from_storage(state: dict[str, Any]) -> set[str]:
    """Cookies and storage keys that hold something, from browser-use's storage reader. Names only, so a changing token is one fact."""
    facts = {f"cookie:{c.get('name')}" for c in state.get('cookies') or [] if str(c.get('value', '')).strip() not in EMPTY_VALUES}
    for origin in state.get('origins') or []:
        for kind in ('localStorage', 'sessionStorage'):
            prefix = 'local' if kind == 'localStorage' else 'session'
            facts |= {f"{prefix}:{item.get('name')}" for item in origin.get(kind) or []
                      if str(item.get('value', '')).strip() not in EMPTY_VALUES and not str(item.get('name')).startswith(OWN_KEYS)}
    return facts


WRITE_METHODS = ('POST', 'PUT', 'PATCH', 'DELETE')  # HTTP's unsafe methods. GET, HEAD, OPTIONS and QUERY only read


def accepted_write_facts(calls: list[dict[str, Any]], background: set[str] | frozenset[str] = frozenset()) -> set[str]:
    """A write the server accepted leaves something on the server, like a new account: one fact per kind of request. Writes the
    site makes by itself, like an analytics beacon on every page, are background and say nothing about what was done."""
    facts = {f"accepted:{c.get('method')} {page_type_of(urlsplit(str(c.get('url'))).path)}" for c in calls
             if str(c.get('method')).upper() in WRITE_METHODS and 200 <= (c.get('status') or 0) < 400}
    return facts - background


@dataclass
class FlowState:
    produces: list[str] = field(default_factory=list)
    requires: list[str] = field(default_factory=list)
    held: int = 0
    failed: int = 0

    @property
    def confirmed(self) -> bool:
        return bool(self.requires) and self.held >= CONFIRMED and self.held > self.failed


class SiteState:
    """Reads and learns the facts each flow needs and changes. Owns its tables in the site's database."""

    def __init__(self, memory: Any):
        self.memory = memory
        self.db = memory.db
        self.website = memory.website
        self.db.executescript(SCHEMA)
        columns = {row['name'] for row in self.db.execute('PRAGMA table_info(flow_state)')}
        if 'worked_with' not in columns:
            self.db.execute('ALTER TABLE flow_state ADD COLUMN worked_with TEXT')
        if 'touches' not in columns:
            self.db.execute("ALTER TABLE flow_state ADD COLUMN touches TEXT DEFAULT '[]'")

    def of(self, flow_id: str) -> FlowState:
        row = self.db.execute('SELECT * FROM flow_state WHERE website = ? AND flow = ?', (self.website, flow_id)).fetchone()
        return FlowState(json.loads(row['produces']), json.loads(row['requires']), row['held'], row['failed']) if row else FlowState()

    def _save(self, flow_id: str, state: FlowState, failed_with: list[str] | None = None, keep_failed_with: bool = True) -> None:
        self.db.execute(
            'INSERT INTO flow_state (website, flow, produces, requires, held, failed, failed_with) VALUES (?, ?, ?, ?, ?, ?, ?) '
            'ON CONFLICT DO UPDATE SET produces = excluded.produces, requires = excluded.requires, held = excluded.held, failed = excluded.failed'
            + (', failed_with = COALESCE(excluded.failed_with, failed_with)' if keep_failed_with else ', failed_with = excluded.failed_with'),
            (self.website, flow_id, json.dumps(sorted(state.produces)), json.dumps(sorted(state.requires)), state.held, state.failed,
             json.dumps(sorted(failed_with)) if failed_with is not None else None),
        )
        self.db.commit()

    def learn(self, flow_id: str, verdict: str, before: set[str], after: set[str], refused_unauthorised: bool = False, refused_input: bool = False) -> None:
        """What one run of a flow says about the state it needs and leaves behind. A failure where the site refused what was sent,
        like a file of the wrong type, says nothing about state: it is neither a need learned when it later works, nor against one."""
        state = self.of(flow_id)
        gained = after - before
        if gained:
            state.produces = sorted(set(state.produces) | gained)
        if verdict == 'did_not_work' and refused_input and not refused_unauthorised:
            self._save(flow_id, state)
            return
        if verdict == 'did_not_work':
            if refused_unauthorised and SIGNED_IN not in before:
                # 401 or 403 means the server wants to know who is asking, whatever language the page is in
                state.requires, state.held = sorted(set(state.requires) | {SIGNED_IN}), max(state.held, 1)
            elif state.requires and set(state.requires) <= before:
                state.failed += 1  # it had everything it supposedly needs and still failed, so that guess weakens
                if state.failed > state.held:
                    state.requires, state.held, state.failed = [], 0, 0
            self._save(flow_id, state, failed_with=sorted(before))
            return
        if verdict != 'worked':
            self._save(flow_id, state)
            return
        self.db.execute('INSERT OR IGNORE INTO flow_state (website, flow) VALUES (?, ?)', (self.website, flow_id))
        self.db.execute('UPDATE flow_state SET worked_with = ? WHERE website = ? AND flow = ?', (json.dumps(sorted(before)), self.website, flow_id))
        row = self.db.execute('SELECT failed_with FROM flow_state WHERE website = ? AND flow = ?', (self.website, flow_id)).fetchone()
        failed_with = set(json.loads(row['failed_with'])) if row and row['failed_with'] else None
        if failed_with is not None:
            # Worked with facts it lacked when it failed: those are what it needs. A second such observation keeps only what both agree on
            lacked = before - failed_with
            agreed = set(state.requires) & lacked
            if agreed:
                state.requires, state.held = sorted(agreed), state.held + 1
            elif lacked:
                state.requires, state.held, state.failed = sorted(lacked), 1, 0
            self._save(flow_id, state, failed_with=None, keep_failed_with=False)
            return
        if state.requires and set(state.requires) <= before:
            state.held += 1  # worked again with what it needs present: the requirement holds
        self._save(flow_id, state)

    def need_from_answers(self, flow_id: str, fact: str, times: int) -> None:
        """A flow that answers fully only with this fact needs it, though its other answer, like "Your basket is empty", isn't an
        error. Seen on both sides that many times; a need learned from failing first is kept."""
        state = self.of(flow_id)
        if state.requires and state.requires != [fact]:
            return
        state.requires, state.held = [fact], max(state.held, times)
        self._save(flow_id, state)

    def note_touched(self, flow_id: str, paths: set[str]) -> None:
        """The API paths a flow itself sent writes to, whatever the answer: the resources it works on."""
        if not paths:
            return
        self.db.execute('INSERT OR IGNORE INTO flow_state (website, flow) VALUES (?, ?)', (self.website, flow_id))
        row = self.db.execute('SELECT touches FROM flow_state WHERE website = ? AND flow = ?', (self.website, flow_id)).fetchone()
        merged = sorted(set(json.loads(row['touches'] or '[]')) | paths)
        self.db.execute('UPDATE flow_state SET touches = ? WHERE website = ? AND flow = ?', (json.dumps(merged), self.website, flow_id))
        self.db.commit()

    def touches(self, flow_id: str) -> set[str]:
        row = self.db.execute('SELECT touches FROM flow_state WHERE website = ? AND flow = ?', (self.website, flow_id)).fetchone()
        return set(json.loads(row['touches'] or '[]')) if row else set()

    def worked_with(self, flow_id: str) -> set[str]:
        """The state the flow was last in when it worked."""
        row = self.db.execute('SELECT worked_with FROM flow_state WHERE website = ? AND flow = ?', (self.website, flow_id)).fetchone()
        return set(json.loads(row['worked_with'])) if row and row['worked_with'] else set()

    def producer_for(self, fact: str, flows: list[Any]) -> Any | None:
        """A flow seen to produce this fact, the most important first, so a missing need can be set up."""
        known = [f for f in flows if fact in self.of(f.id).produces and f.status in ('todo', 'done')]
        return max(known, key=lambda f: (f.verdict == 'worked', f.importance), default=None)

    def missing_for(self, flow_id: str, facts: set[str]) -> list[str]:
        return [f for f in self.of(flow_id).requires if f not in facts]

    def remember_server_facts(self, facts: set[str], run: int) -> None:
        """Facts the server keeps after the browser is gone, like an account, so the next visit starts with them."""
        for fact in facts:
            self.db.execute('INSERT OR IGNORE INTO server_facts VALUES (?, ?, ?)', (self.website, fact, run))
        self.db.commit()

    def server_facts(self) -> set[str]:
        return {row['fact'] for row in self.db.execute('SELECT fact FROM server_facts WHERE website = ?', (self.website,))} - self.background()

    def note_background(self, facts: set[str]) -> None:
        """Writes seen after an action that sent nothing, like clicking a link: the site makes them by itself, on every page."""
        for fact in facts:
            self.db.execute('INSERT OR IGNORE INTO background_writes VALUES (?, ?)', (self.website, fact))
        self.db.commit()

    def background(self) -> set[str]:
        return {row['fact'] for row in self.db.execute('SELECT fact FROM background_writes WHERE website = ?', (self.website,))}

    def summary(self, goals: dict[str, str]) -> list[str]:
        """Lines for the site summary: what each flow needs, confirmed or guessed."""
        lines = []
        for row in self.db.execute("SELECT flow FROM flow_state WHERE website = ? AND requires != '[]'", (self.website,)):
            state = self.of(row['flow'])
            seen = f'seen {state.held} times' if state.confirmed else 'seen once, not confirmed'
            lines.append(f"Needs state ({seen}): {goals.get(row['flow'], '?')[:50]} needs {', '.join(state.requires)}")
        return lines
