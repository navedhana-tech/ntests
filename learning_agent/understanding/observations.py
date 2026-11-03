"""
The observation log: one row per flow run, never edited, holding everything seen before and after it. The site model, replies
that depend on state, and data that travels between pages are all read from it, so a better reading later needs no new visit.

- Observation: what was done (page, controls, every value typed, passwords too), the state facts before and after, where it
  went, what the site said and in which tone, the writes the server answered, the verdict, the run before it in this visit,
  and what the LLM made of it.
- Site model: for each (page, controls) the places it led to, replies, facts it changed and verdicts, over every run.
- Replies that depend on state: one action answering differently, like "Your basket is empty" and "Basket ready with 2
  items", with a fact always present for one answer and never for the other. That fact is what the fuller answer needs.
- Data flow: a value typed on one page seen later on another, like the name given at sign-up showing in the header. It shows
  which pages share data, by evidence.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

MIN_FOLLOWED = 6  # shorter values, like "Test", turn up on pages by chance
SAME_RULE = 0.5  # rules sharing this share of their words say the same thing
CONFIRMED_RULE = 2  # results that showed a rule before it counts as learned rather than a guess
# A rule about what a site ought to do is an opinion, not something seen; the LLM is asked in English, so these words mark it
PRESCRIPTIVE = re.compile(r'\b(should|ought to)\b|^a working site', re.IGNORECASE)

SCHEMA = """
CREATE TABLE IF NOT EXISTS observations (
    website TEXT, id INTEGER PRIMARY KEY AUTOINCREMENT, run INTEGER, flow TEXT, goal TEXT, intent TEXT, page TEXT, controls TEXT,
    typed TEXT, facts_before TEXT, facts_after TEXT, went_to TEXT, reply TEXT, tone TEXT, calls TEXT, verdict TEXT, previous INTEGER,
    explanation TEXT DEFAULT '', belief TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS data_flow (
    website TEXT, field TEXT, from_page TEXT, to_page TEXT, seen INTEGER DEFAULT 1, PRIMARY KEY (website, field, from_page, to_page)
);
"""


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r'[a-z]+', text.lower()) if len(w) > 3}


def same_rule(one: str, other: str) -> bool:
    a, b = _words(one), _words(other)
    return bool(a and b) and len(a & b) / len(a | b) >= SAME_RULE


def reply_shape(reply: list[str]) -> str:
    """A reply with its numbers taken out, so "1 items" and "2 items" are one answer."""
    return re.sub(r'\d+', '#', (reply or [''])[0].strip().lower())[:120]


class Observations:
    def __init__(self, memory: Any):
        self.memory = memory
        self.db = memory.db
        self.website = memory.website
        self.db.executescript(SCHEMA)

    def record(self, flow: Any, typed: dict[str, str], before: set[str], after: set[str], went_to: str, reply: list[str], tone: str,
               calls: list[str], verdict: str, previous: int | None) -> int:
        cursor = self.db.execute(
            'INSERT INTO observations (website, run, flow, goal, intent, page, controls, typed, facts_before, facts_after, went_to, reply, '
            'tone, calls, verdict, previous) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            (self.website, self.memory.run, flow.id, flow.goal, flow.intent, flow.page, json.dumps([s.get('component') for s in flow.steps]),
             json.dumps(typed), json.dumps(sorted(before)), json.dumps(sorted(after)), went_to, json.dumps(reply[:5]), tone, json.dumps(calls[:8]),
             verdict, previous),
        )
        self.db.commit()
        return int(cursor.lastrowid or 0)

    def _rows(self, where: str = '', args: tuple = ()) -> list[dict[str, Any]]:
        rows = self.db.execute(f'SELECT * FROM observations WHERE website = ? {where} ORDER BY id', (self.website, *args)).fetchall()
        decoded = []
        for row in rows:
            item = dict(row)
            for key in ('controls', 'typed', 'facts_before', 'facts_after', 'reply', 'calls'):
                item[key] = json.loads(item[key] or 'null') or ([] if key != 'typed' else {})
            decoded.append(item)
        return decoded

    def get(self, observation_id: int) -> dict[str, Any] | None:
        return next(iter(self._rows('AND id = ?', (observation_id,))), None)

    def trail(self, before_id: int, length: int = 5) -> list[dict[str, Any]]:
        """What this visit did just before an observation, oldest first: the path that led here."""
        return self._rows('AND run = ? AND id < ?', (self.memory.run, before_id))[-length:]

    def explain(self, observation_id: int, meaning: str, belief: str) -> str:
        """Keeps what the LLM made of a result. A rule already believed in other words counts as that rule seen again, and an
        opinion about what the site ought to do is dropped. Returns the rule kept, or ''."""
        belief = belief.strip()
        if PRESCRIPTIVE.search(belief) or belief.lower().strip('.') in ('', 'none', 'n/a', 'no'):
            belief = ''
        belief = next((known for known in self.beliefs(limit=1000) if same_rule(known, belief)), belief) if belief else ''
        self.db.execute('UPDATE observations SET explanation = ?, belief = ? WHERE id = ?', (meaning[:400], belief[:200], observation_id))
        self.db.commit()
        return belief

    def explained_before(self, observation: dict[str, Any]) -> bool:
        """The same flow, answer and verdict was already explained: asking again would only repeat it."""
        return any(row['id'] != observation['id'] and row['explanation'] and reply_shape(row['reply']) == reply_shape(observation['reply'])
                   and row['verdict'] == observation['verdict'] for row in self._rows('AND flow = ?', (observation['flow'],)))

    def beliefs(self, limit: int = 8) -> list[str]:
        """Rules the results showed, those seen in most results first."""
        return [belief for belief, _ in self.belief_support().most_common(limit)]

    def belief_support(self) -> Counter:
        return Counter(row['belief'] for row in self.db.execute("SELECT belief FROM observations WHERE website = ? AND belief != ''", (self.website,)))

    def follow_values(self, page: str, text: str) -> list[tuple[str, str]]:
        """Values typed on other pages that this page now shows: (field, page it was typed on). Recorded as data flow."""
        found: dict[tuple[str, str], None] = {}
        lowered = text.lower()
        for row in self._rows("AND typed != '{}'"):
            for field, value in row['typed'].items():
                if row['page'] != page and len(str(value)) >= MIN_FOLLOWED and str(value).lower() in lowered:
                    found[(field, row['page'])] = None
        for field, source in found:
            self.db.execute('INSERT INTO data_flow VALUES (?, ?, ?, ?, 1) ON CONFLICT DO UPDATE SET seen = seen + 1', (self.website, field, source, page))
        self.db.commit()
        return list(found)

    def data_flow(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.execute('SELECT field, from_page, to_page, seen FROM data_flow WHERE website = ? ORDER BY seen DESC', (self.website,))]

    def state_dependent(self) -> list[tuple[str, str, str, str, int]]:
        """(flow, fact, reply with it, reply without it, times seen on the rarer side) for one action that answers in two ways,
        split cleanly by a fact: present before every run giving one answer and before none giving the other."""
        found = []
        by_flow: dict[str, list[dict[str, Any]]] = {}
        for row in self._rows("AND intent = 'normal' AND reply != '[]'"):
            by_flow.setdefault(row['flow'], []).append(row)
        for flow, rows in by_flow.items():
            answers: dict[str, list[dict[str, Any]]] = {}
            for row in rows:
                answers.setdefault(reply_shape(row['reply']), []).append(row)
            if len(answers) != 2:
                continue
            (one, ones), (other, others) = answers.items()
            for with_it, without, said_with, said_without in ((ones, others, one, other), (others, ones, other, one)):
                common = set.intersection(*(set(r['facts_before']) for r in with_it)) - set().union(*(set(r['facts_before']) for r in without))
                if len(common) == 1:  # two facts splitting it the same way can't say which one matters
                    found.append((flow, common.pop(), said_with, said_without, min(len(with_it), len(without))))
        return found

    def site_model(self) -> list[dict[str, Any]]:
        """Each (page, controls) with everything its runs did: where they went, what the site said, facts gained, verdicts."""
        model: dict[tuple[str, str], dict[str, Any]] = {}
        for row in self._rows():
            entry = model.setdefault((row['page'], json.dumps(row['controls'])), {
                'page': row['page'], 'goal': row['goal'], 'runs': 0, 'went_to': Counter(), 'replies': Counter(), 'gained': Counter(), 'verdicts': Counter(),
            })
            entry['runs'] += 1
            entry['went_to'][row['went_to']] += 1
            if row['reply']:
                entry['replies'][f"{row['reply'][0][:60]} ({row['tone'] or 'unread'})"] += 1
            entry['gained'].update(set(row['facts_after']) - set(row['facts_before']))
            entry['verdicts'][row['verdict'] or 'unjudged'] += 1
        return list(model.values())

    def summary(self, field_names: dict[str, str]) -> list[str]:
        lines = []
        for flow, fact, said_with, said_without, times in self.state_dependent():
            goal = next((r['goal'] for r in self._rows('AND flow = ?', (flow,))), '?')
            lines.append(f'Answer depends on {fact} (seen {times}x): {goal[:45]} says "{said_with[:40]}" with it, "{said_without[:40]}" without')
        for item in self.data_flow()[:6]:
            lines.append(f"Data flows: {field_names.get(item['field'], item['field'])[:30]} typed on {item['from_page']} shows on {item['to_page']} ({item['seen']}x)")
        # A rule from one result is a guess; results agreeing on it make it something learned
        lines += [f'Learned from what happened (seen {times}x): {belief}' if times >= CONFIRMED_RULE else f'Guess from one result: {belief}'
                  for belief, times in self.belief_support().most_common(8)]
        return lines
