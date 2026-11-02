"""
Experiments: flows run in a planned situation to test a guess, as a QA engineer would, instead of waiting for an accident.

- cold: a flow that worked while the session held something (a token, a basket) runs first in a fresh visit, before anything
  sets that up. Failing shows what it needs; working shows it doesn't need those things.
- confirm: a need seen only once runs again early, with what produces it run first, so it is confirmed or dropped.

A few per visit, the most important first, and each cold test once.
"""

from __future__ import annotations

from typing import Any

from browser_use.learning_agent.understanding.site_state import SIGNED_IN

COLD, CONFIRM = 'cold', 'confirm'
MAX_PER_RUN = 2
SESSION_FACTS = ('cookie:', 'local:', 'session:', SIGNED_IN)  # what a fresh browser doesn't have; the server's facts it keeps

SCHEMA = """
CREATE TABLE IF NOT EXISTS experiments (website TEXT, flow TEXT, kind TEXT, run INTEGER, verdict TEXT, PRIMARY KEY (website, flow, kind, run));
"""


class Experiments:
    def __init__(self, memory: Any):
        self.memory = memory
        self.db = memory.db
        self.website = memory.website
        self.db.executescript(SCHEMA)

    def plan(self, facts: set[str]) -> list[tuple[str, Any]]:
        """The experiments for this visit, as (kind, flow), in order. Called at the start, while the session is still fresh."""
        state = self.memory.state
        flows = sorted((f for f in self.memory.flows() if f.status == 'done' and f.intent == 'normal'), key=lambda f: -f.importance)
        tested_cold = {row['flow'] for row in self.db.execute('SELECT flow FROM experiments WHERE website = ? AND kind = ?', (self.website, COLD))}
        planned: list[tuple[str, Any]] = []
        cold: list[Any] = []
        for flow in flows:
            known = state.of(flow.id)
            if known.requires and not known.confirmed and flow.verdict in ('worked', 'did_not_work'):
                planned.append((CONFIRM, flow))
                continue
            held_then = {f for f in state.worked_with(flow.id) if f.startswith(SESSION_FACTS)}
            if flow.verdict == 'worked' and not known.requires and flow.id not in tested_cold and held_then - facts:
                cold.append(flow)
        # A flow the site answered in place says more about the session than one that only opened a page, so it is tested first
        cold.sort(key=lambda f: f.last_result.startswith('goes to'))
        return (planned + [(COLD, f) for f in cold])[:MAX_PER_RUN]

    def record(self, kind: str, flow: Any, verdict: str) -> None:
        self.db.execute('INSERT OR REPLACE INTO experiments VALUES (?, ?, ?, ?, ?)', (self.website, flow.id, kind, self.memory.run, verdict))
        self.db.commit()

    def summary(self, goals: dict[str, str]) -> list[str]:
        rows = self.db.execute('SELECT flow, kind, verdict FROM experiments WHERE website = ? ORDER BY run DESC LIMIT 8', (self.website,)).fetchall()
        what = {COLD: 'run in a fresh visit', CONFIRM: 'run again to confirm what it needs'}
        return [f"Experiment: {goals.get(r['flow'], '?')[:50]}, {what[r['kind']]}: {r['verdict'] or 'not judged'}" for r in rows]
