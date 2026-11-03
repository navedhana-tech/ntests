"""
Journeys: chains of flows across pages that reach a goal, like register, then sign in, then see orders. Built from evidence by
working back from a goal flow: what it needs (site_state) and what it used that another flow created on the server, like an
account. One journey runs end to end per visit, the least recently run first, and works only if every step works.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

MAX_STEPS = 5
MIN_GOAL_IMPORTANCE = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS journeys (
    website TEXT, id TEXT, goal TEXT, steps TEXT, verdict TEXT DEFAULT '', failed_at TEXT DEFAULT '', last_run INTEGER DEFAULT 0, times_run INTEGER DEFAULT 0,
    PRIMARY KEY (website, id)
);
"""


def _family(path: str) -> str:
    """The resource a request works on: its path without the last part, /users for /users/login and /users/register."""
    return path.rstrip('/').rsplit('/', 1)[0] or '/'


@dataclass
class Journey:
    id: str
    goal: str
    steps: list[str]  # flow ids, in order
    verdict: str = ''
    failed_at: str = ''
    last_run: int = 0
    times_run: int = 0


class Journeys:
    def __init__(self, memory: Any):
        self.memory = memory
        self.db = memory.db
        self.website = memory.website
        self.db.executescript(SCHEMA)

    def _before(self, flow: Any, flows: list[Any]) -> list[Any]:
        """Flows that must come before this one: producers of what it needs, and creators of server facts it worked with."""
        state = self.memory.state
        # A server fact counts only if this flow sent its own requests to the same resource, like /users/login after /users/register.
        # Being visited after a message was sent doesn't make a flow use it
        families = {_family(path) for path in state.touches(flow.id)}
        # A flow that makes the same thing itself, like a second booking after a first, works on its own and needs nothing earlier
        made_here = set(state.of(flow.id).produces)
        used = {f for f in state.worked_with(flow.id) if f.startswith('accepted:') and _family(f.split(' ', 1)[-1]) in families and f not in made_here}
        wanted = set(state.of(flow.id).requires) | used
        earlier = []
        for fact in sorted(wanted):
            producer = state.producer_for(fact, [f for f in flows if f.id != flow.id and f.verdict == 'worked'])
            if producer is not None and producer not in earlier:
                earlier.append(producer)
        return earlier

    def _chain(self, goal: Any, flows: list[Any], seen: set[str]) -> list[Any]:
        steps: list[Any] = []
        for earlier in self._before(goal, flows):
            if earlier.id not in seen and len(steps) < MAX_STEPS - 1:
                seen.add(earlier.id)
                steps += [s for s in self._chain(earlier, flows, seen) if s not in steps]
        return [*steps, goal][-MAX_STEPS:]

    def build(self) -> list[Journey]:
        """Every chain of two or more flows that reaches a goal, kept whole: one that is the start of a longer one is dropped."""
        flows = [f for f in self.memory.flows() if f.intent == 'normal' and f.verdict == 'worked']
        chains = []
        for goal in sorted(flows, key=lambda f: -f.importance):
            if goal.importance >= MIN_GOAL_IMPORTANCE:
                chain = [f.id for f in self._chain(goal, flows, {goal.id})]
                if len(chain) >= 2:
                    chains.append((goal, chain))
        kept = [(g, c) for g, c in chains if not any(other != c and other[:len(c)] == c for _, other in chains)]
        for goal, chain in kept:
            journey_id = hashlib.sha256(json.dumps(chain).encode()).hexdigest()[:16]
            self.db.execute('INSERT OR IGNORE INTO journeys (website, id, goal, steps) VALUES (?, ?, ?, ?)', (self.website, journey_id, goal.goal[:200], json.dumps(chain)))
        self.db.commit()
        return self.all()

    def all(self) -> list[Journey]:
        return [Journey(r['id'], r['goal'], json.loads(r['steps']), r['verdict'], r['failed_at'], r['last_run'], r['times_run'])
                for r in self.db.execute('SELECT * FROM journeys WHERE website = ?', (self.website,))]

    def next_to_run(self) -> Journey | None:
        """The journey run least recently, so each gets its turn across visits."""
        candidates = [j for j in self.build() if j.last_run < self.memory.run]
        return min(candidates, key=lambda j: (j.times_run, j.last_run), default=None)

    def finish(self, journey: Journey, verdicts: list[str]) -> str:
        failed = next((journey.steps[n] for n, v in enumerate(verdicts) if v != 'worked'), '')
        verdict = 'worked' if len(verdicts) == len(journey.steps) and not failed else 'did_not_work'
        self.db.execute(
            'UPDATE journeys SET verdict = ?, failed_at = ?, last_run = ?, times_run = times_run + 1 WHERE website = ? AND id = ?',
            (verdict, failed, self.memory.run, self.website, journey.id),
        )
        self.db.commit()
        return verdict

    def summary(self, goals: dict[str, str]) -> list[str]:
        lines = []
        for j in self.all():
            path = ' -> '.join(goals.get(s, '?')[:35] for s in j.steps)
            state = f'{j.verdict} on visit {j.last_run}' if j.verdict else 'not run end to end yet'
            lines.append(f'Journey ({state}): {path}' + (f' (stopped at {goals.get(j.failed_at, "?")[:35]})' if j.failed_at else ''))
        return lines
