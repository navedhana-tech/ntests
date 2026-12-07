"""
What a person said about a finding, read back into what the agent believes. The desktop app writes `corrections.json` in the
project folder whenever a finding is triaged; each visit reads it before anything runs.

Only a person can tell a site's mistake from the agent's own, or a rule the site breaks from one it never had. So:

- "Did not work" marked not a bug: a person did it by hand, so the failure was the agent's. The flow runs again, and failing
  again is unclear (the agent can't do it), never the site's failure.
- "Accepted what it should refuse" marked not a bug: the site takes that value on purpose. Accepting it again counts as worked.
- "Worked before, broken now" marked not a bug: the change was meant. A refusal that stopped is read as above; a flow that
  stopped working was removed on purpose, so it isn't run again.
- Marked fixed: the flow runs first on the next visit, so a fix that didn't hold shows up straight away.

A finding put back to open is no longer a correction, and the flow is judged on its own again.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from qa_agents.events import say
from qa_agents.learning_agent.flow_verdict import DID_NOT_WORK, UNCLEAR, WORKED

FILE_NAME = 'corrections.json'
NOT_A_BUG, FIXED = 'not_a_bug', 'fixed'
SCHEMA = """
CREATE TABLE IF NOT EXISTS corrections (
    website TEXT, finding TEXT, flow TEXT, kind TEXT, status TEXT, note TEXT DEFAULT '', applied_run INTEGER,
    done_then INTEGER DEFAULT 0, PRIMARY KEY (website, finding)
);
"""
# Finding kinds that are about one flow's verdict; the rest (page errors, data checks, journeys, surprises) are hidden by the
# triage itself and change nothing the agent believes
FLOW_KINDS = {'broken_flow', 'accepted_bad_input', 'regression'}


class Corrections:
    def __init__(self, memory: Any):
        self.memory = memory
        self.db = memory.db
        self.db.executescript(SCHEMA)

    def read_file(self, folder: Path) -> int:
        """Takes in what the app wrote. Returns how many corrections are new or changed on this visit."""
        path = Path(folder) / FILE_NAME
        try:
            given = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else []
        except (OSError, ValueError):
            say('note', f'  {FILE_NAME} could not be read, so earlier corrections stay as they were')
            return 0
        return self.apply([c for c in given if isinstance(c, dict)])

    def apply(self, given: list[dict[str, Any]]) -> int:
        website = self.memory.website
        wanted = {str(c.get('finding')): c for c in given if c.get('finding') and c.get('flow') and c.get('kind') in FLOW_KINDS and c.get('status') in (NOT_A_BUG, FIXED)}
        known = {row['finding']: row for row in self.db.execute('SELECT * FROM corrections WHERE website = ?', (website,))}
        for finding in set(known) - set(wanted):  # put back to open
            self.db.execute('DELETE FROM corrections WHERE website = ? AND finding = ?', (website, finding))
        changed = 0
        for finding, c in wanted.items():
            before = known.get(finding)
            if before and before['status'] == c['status'] and before['flow'] == c['flow']:
                continue
            changed += 1
            flow = next((f for f in self.memory.flows() if f.id == c['flow']), None)
            self.db.execute(
                'INSERT OR REPLACE INTO corrections VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                (website, finding, c['flow'], c['kind'], c['status'], str(c.get('note') or '')[:300], self.memory.run, flow.times_done if flow else 0),
            )
            self._act_on(c)
        self.db.commit()
        return changed

    def _act_on(self, c: dict[str, Any]) -> None:
        from qa_agents.learning_agent.learning_memory import DONE, DROPPED  # imported here: learning_memory imports this module

        flow = next((f for f in self.memory.flows() if f.id == c['flow']), None)
        if flow is None:
            return
        update = 'UPDATE learned_flows SET {} WHERE website = ? AND id = ?'
        if c['status'] == FIXED:
            self.db.execute(update.format('status = ?, failures = 0, importance = 5'), (DONE, self.memory.website, flow.id))
        elif self._accepted_on_purpose(c['kind'], flow.intent):
            self.db.execute(update.format('verdict = ?'), (WORKED, self.memory.website, flow.id))
        elif c['kind'] == 'regression':  # a normal flow that stopped working on purpose: the feature is gone
            self.db.execute(update.format('status = ?, verdict = ?'), (DROPPED, '', self.memory.website, flow.id))
        else:  # works by hand: the agent failed, so it tries again with nothing held against the flow
            self.db.execute(update.format('status = ?, failures = 0, verdict = ?'), (DONE, UNCLEAR, self.memory.website, flow.id))

    @staticmethod
    def _accepted_on_purpose(kind: str, intent: str) -> bool:
        return kind == 'accepted_bad_input' or (kind == 'regression' and intent == 'negative')

    def due(self, flows: list[Any]) -> list[Any]:
        """Flows a person asked about that haven't run since: one marked fixed, or one that works by hand. They run before
        anything else, as that is what the person is waiting to hear about. Once each: a flow that can't run any more is done
        with, as is one blocked or dropped."""
        rows = self.db.execute('SELECT flow, kind, status, done_then FROM corrections WHERE website = ?', (self.memory.website,)).fetchall()
        by_id = {f.id: f for f in flows}
        due = []
        for row in rows:
            flow = by_id.get(row['flow'])
            rerun = row['status'] == FIXED or not (self._accepted_on_purpose(row['kind'], flow.intent if flow else '') or row['kind'] == 'regression')
            if flow is not None and rerun and flow.times_done <= row['done_then'] and flow.status == 'done':
                due.append(flow)
        return sorted(due, key=lambda f: -f.importance)

    def of_flow(self, flow_id: str) -> dict[str, Any] | None:
        row = self.db.execute('SELECT * FROM corrections WHERE website = ? AND flow = ? ORDER BY applied_run DESC', (self.memory.website, flow_id)).fetchone()
        return dict(row) if row else None

    def judge(self, flow: Any, verdict: str, result: str) -> tuple[str, str]:
        """A verdict read against what a person said about this flow. Only "did not work" changes: the agent's own judgment of
        anything else stands, and a flow marked fixed is judged as any other, so a fix that didn't hold is a failure again."""
        c = self.of_flow(flow.id)
        if verdict != DID_NOT_WORK or not c or c['status'] != NOT_A_BUG:
            return verdict, result
        if self._accepted_on_purpose(c['kind'], flow.intent):
            return WORKED, f'{result} | accepted on purpose, as a person said'[:300]
        return UNCLEAR, f'{result} | a person did this by hand, so the agent, not the site, failed'[:300]

    def all(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self.db.execute(
            'SELECT finding, flow, kind, status, note, applied_run FROM corrections WHERE website = ? ORDER BY applied_run, finding', (self.memory.website,),
        )]
