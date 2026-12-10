"""
Checks on what a page shows, not only on what it says: properties that hold on any site, so they need no LLM.

- reorder: the same items back in a new order was a sort, so the list must be in order, by its numbers or its words
- results: a list that appears after typing a word should mention that word somewhere
- reload: being signed in must survive reloading the page
- refuses: what a check sends to be refused, like a required field left empty, must not be accepted

A failed check decides a flow that was unclear. On a flow that worked it is kept as a finding, as a site may sort by
relevance or match words it doesn't show.
"""

from __future__ import annotations

import itertools
import re
from typing import Any

MIN_ITEMS = 3
REORDER, RESULTS, RELOAD, REFUSES = 'reorder', 'results', 'reload', 'refuses'

SCHEMA = """
CREATE TABLE IF NOT EXISTS data_checks (website TEXT, flow TEXT, kind TEXT, passed INTEGER, detail TEXT, run INTEGER, PRIMARY KEY (website, flow, kind));
"""


def first_number(text: str) -> float | None:
    match = re.search(r'\d+(?:[.,]\d+)?', text)
    return float(match.group().replace(',', '.')) if match else None


def in_order(values: list[Any]) -> bool:
    pairs = list(itertools.pairwise(values))
    return all(a <= b for a, b in pairs) or all(a >= b for a, b in pairs)


def check_reorder(before: list[str], after: list[str]) -> tuple[bool, str] | None:
    """Only when the same items came back in a new order. None means this wasn't a sort, so there's nothing to judge."""
    if len(after) < MIN_ITEMS or sorted(before) != sorted(after) or before == after:
        return None
    numbers = [first_number(item) for item in after]
    if all(n is not None for n in numbers) and in_order(numbers):
        return True, 'the list came back in order of its numbers'
    words = [item.lower() for item in after]
    if in_order(words):
        return True, 'the list came back in alphabetical order'
    return False, f'the list was reordered but is in no order: {"; ".join(item[:30] for item in after[:4])}'


def check_results(typed: list[str], before: list[str], after: list[str]) -> tuple[bool, str] | None:
    """Only for a word that was typed and a list that changed after it."""
    words = [t for t in typed if re.fullmatch(r'[^\W\d_]{3,}', t.strip())]
    if len(typed) != 1:
        return None  # a search is one word in one box; a form like signing up, with a name among its fields, isn't one
    if not words or len(after) < MIN_ITEMS or after == before:
        return None
    if any(word.lower() in item.lower() for word in words for item in after):
        return True, f'the results mention {words[0]!r}'
    return False, f'none of the {len(after)} results mention {words[0]!r}'


class DataChecks:
    def __init__(self, memory: Any):
        self.memory = memory
        self.db = memory.db
        self.website = memory.website
        self.db.executescript(SCHEMA)

    def record(self, flow_id: str, kind: str, passed: bool, detail: str) -> None:
        self.db.execute('INSERT OR REPLACE INTO data_checks VALUES (?, ?, ?, ?, ?, ?)', (self.website, flow_id, kind, int(passed), detail, self.memory.run))
        self.db.commit()

    def done(self, flow_id: str, kind: str) -> bool:
        return self.db.execute('SELECT 1 FROM data_checks WHERE website = ? AND flow = ? AND kind = ?', (self.website, flow_id, kind)).fetchone() is not None

    def findings(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self.db.execute('SELECT flow, kind, detail FROM data_checks WHERE website = ? AND passed = 0', (self.website,))]

    def summary(self, goals: dict[str, str]) -> list[str]:
        rows = self.db.execute('SELECT flow, kind, passed, detail FROM data_checks WHERE website = ? ORDER BY passed, run DESC LIMIT 10', (self.website,)).fetchall()
        return [f"Data check ({'passed' if r['passed'] else 'FAILED'}): {(goals.get(r['flow']) or r['flow'])[:50]}: {r['detail'][:100]}" for r in rows]
