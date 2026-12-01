"""
Dependencies between flows that no link joins, like signing in and registering. Found by rules from evidence, never from a
site's words or URLs, and kept as edges in the site's graph: "flow:B USES_DATA flow:A" with the fields B typed A's values in.

Shared value: flow A sent a value the site accepted, and flow B, sending another form, later typed that same value and
worked. B uses what A made. Only values that pick out one thing count, as a name like "John" typed in two forms says nothing:
an email, a password, or a value made unique for the site. The edge maps each of B's fields to A's, so B can type the values
of A's latest live record (test_data.py).

Shown back: flow B didn't fail and its page now shows a value A sent and the site accepted, which wasn't on the page before B
ran. B reads what A made, like a profile page showing the name registering sent. A value already on the page, like the
account's email in a header, says nothing about B.

Contradiction: B worked typing values in those fields that A never made, like signing in with another account. The link
weakens, and counts no more once evidence against outweighs evidence for.

Breaks: B failed typing A's values, and since B last worked another flow C sent one of them and the site accepted it, like a
password reset given the account's email. "flow:C INVALIDATES flow:A", and A's record goes stale; from then on, whenever the
site accepts C with values of A's live record, that record goes stale at once, before anything fails on it.
"""

from __future__ import annotations

import json
import re
from typing import Any

USES_DATA = 'USES_DATA'
INVALIDATES = 'INVALIDATES'
MIN_SHOWN = 6  # shorter values, like "Test", turn up on pages by chance
MADE_UNIQUE = re.compile(r'r\d+n\d+c\d+')  # the fresh suffix test_data adds


def _accepted(calls: list[str]) -> bool:
    """Calls are kept as "POST /users/register 201": any 2xx write means the site took what was sent."""
    return any(call.rsplit(' ', 1)[-1].isdigit() and 200 <= int(call.rsplit(' ', 1)[-1]) < 300 for call in calls)


class Dependencies:
    def __init__(self, memory: Any):
        self.memory = memory

    def _is_password(self, field: str) -> bool:
        return ((self.memory.node(field) or {}).get('props') or {}).get('type') == 'password'

    def _identifying(self, field: str, value: str) -> bool:
        return bool(value) and ('@' in value or self._is_password(field) or bool(MADE_UNIQUE.search(value)))

    def learn(self, observation: dict[str, Any]) -> list[str]:
        """Links the flow just observed to the flows that made the values it used. Returns the flows it was linked to."""
        if observation['intent'] != 'normal' or observation['verdict'] != 'worked' or not observation['controls']:
            return []
        form = observation['controls'][-1]
        made_by: dict[str, dict[str, str]] = {}
        earlier = self.memory.observations._rows('AND id < ? AND intent = ?', (observation['id'], 'normal'))
        for field, value in observation['typed'].items():
            if not self._identifying(field, value):
                continue
            maker = next((o for o in earlier if value in o['typed'].values() and _accepted(o['calls'])), None)
            their_field = next((f for f, v in maker['typed'].items() if v == value), '') if maker else ''
            # The same form sent again, like a second sign-up, is the form itself and not something it depends on
            if maker is not None and maker['flow'] != observation['flow'] and maker['controls'] and maker['controls'][-1] != form:
                made_by.setdefault(maker['flow'], {})[field] = their_field
        known = dict(self._mapped(observation['flow']))
        for flow, fields in made_by.items():
            # A run that typed fewer fields, as one box was already filled, keeps what earlier runs showed about the others
            self.memory._edge(f"flow:{observation['flow']}", USES_DATA, f'flow:{flow}', fields={**known.get(flow, {}), **fields})
        for maker, mapping in self._mapped(observation['flow']):
            typed = {observation['typed'].get(field) for field in mapping} - {None, ''}
            if maker not in made_by and typed and not typed & self.memory.test_data.values_ever(maker):
                self.memory._edge(f"flow:{observation['flow']}", USES_DATA, f'flow:{maker}', held=False)
        self.memory.db.commit()
        return list(made_by)

    def _mapped(self, flow_id: str) -> list[tuple[str, dict[str, str]]]:
        """(maker, {this flow's field: the maker's field}) for each link learned from shared values."""
        rows = self.memory.edges_from(f'flow:{flow_id}', USES_DATA)
        return [(row['dst'].removeprefix('flow:'), json.loads(row['props']).get('fields') or {}) for row in rows if json.loads(row['props']).get('fields')]

    def learn_breaks(self, observation: dict[str, Any]) -> list[tuple[str, str]]:
        """After a flow failed on another's data: (breaker, maker) for each flow found to have made that data unusable."""
        if observation['intent'] != 'normal' or observation['verdict'] != 'did_not_work':
            return []
        rows = self.memory.observations._rows('AND id < ? AND intent = ?', (observation['id'], 'normal'))
        last_worked = max((o['id'] for o in rows if o['flow'] == observation['flow'] and o['verdict'] == 'worked'), default=0)
        # Sending the same form, like a second sign-in flow, is using the data, never what broke it
        form = observation['controls'][-1] if observation['controls'] else ''
        rows = [o for o in rows if not o['controls'] or o['controls'][-1] != form]
        found = []
        for maker, mapping in self._mapped(observation['flow']):
            record = self.memory.test_data.latest_of(maker) or {}
            used = {value for field, value in observation['typed'].items() if value and record.get(mapping.get(field, '')) == value}
            breaker = next((o for o in reversed(rows) if o['id'] > last_worked and o['flow'] not in (observation['flow'], maker)
                            and _accepted(o['calls']) and used & set(o['typed'].values())), None)
            if breaker is not None:
                self.memory._edge(f"flow:{breaker['flow']}", INVALIDATES, f'flow:{maker}')
                for value in used:
                    self.memory.test_data.forget(value)
                found.append((breaker['flow'], maker))
        self.memory.db.commit()
        return found

    def apply_breaks(self, observation: dict[str, Any]) -> list[str]:
        """A flow known to break another's data was just accepted with values of it: those records go stale now. Returns the makers."""
        if observation['intent'] != 'normal' or not _accepted(observation['calls']):
            return []
        broken = []
        for row in self.memory.edges_from(f"flow:{observation['flow']}", INVALIDATES):
            maker = row['dst'].removeprefix('flow:')
            hit = set(observation['typed'].values()) & set((self.memory.test_data.latest_of(maker) or {}).values()) - {''}
            for value in hit:
                self.memory.test_data.forget(value)
            if hit:
                broken.append(maker)
        return broken

    def learn_shown(self, observation: dict[str, Any], before: str, after: str) -> list[str]:
        """Links the flow just observed to the flows whose accepted values its page now shows. Returns the flows it was linked to."""
        if observation['intent'] != 'normal' or observation['verdict'] == 'did_not_work' or observation['tone'] == 'error':
            return []
        before, after = before.lower(), after.lower()
        own = set(observation['typed'].values())
        form = observation['controls'][-1] if observation['controls'] else ''
        makers: dict[str, list[str]] = {}
        for earlier in self.memory.observations._rows('AND id < ? AND intent = ?', (observation['id'], 'normal')):
            # Another flow sending the same form, like a second sign-in, used the data like this one; it didn't make it
            if earlier['flow'] == observation['flow'] or not _accepted(earlier['calls']) or (earlier['controls'] and earlier['controls'][-1] == form):
                continue
            for field, value in earlier['typed'].items():
                text = str(value).lower()
                if len(text) >= MIN_SHOWN and value not in own and text in after and text not in before and not self._is_password(field):
                    makers.setdefault(earlier['flow'], []).append(field)
        new = [flow for flow, fields in makers.items() if self.memory._edge(f"flow:{observation['flow']}", USES_DATA, f'flow:{flow}', shown=sorted(set(fields)))]
        self.memory.db.commit()
        return new

    def summary(self, goals: dict[str, str]) -> list[str]:
        """Lines for the site summary and the page prompt: what uses whose data, and what breaks it."""
        lines = []
        for row in self.memory.db.execute('SELECT * FROM edges WHERE website = ? AND relation IN (?, ?) ORDER BY support DESC',
                                          (self.memory.website, USES_DATA, INVALIDATES)):
            src, dst = (goals.get(node.removeprefix('flow:'), '?')[:50] for node in (row['src'], row['dst']))
            if row['relation'] == INVALIDATES:
                lines.append(f'Breaks data: {src} makes what {dst} made unusable')
            elif row['support'] > row['contradict']:
                against = f", against {row['contradict']}x" if row['contradict'] else ''
                lines.append(f"Depends on data: {src} uses what {dst} made (seen {row['support']}x{against})")
        return lines

    def value_for(self, flow_id: str, field: str) -> str | None:
        """What to type in this field of this flow: the value of the field it maps to in its maker's latest live record."""
        for row in self.memory.edges_from(f'flow:{flow_id}', USES_DATA):
            their_field = (json.loads(row['props']).get('fields') or {}).get(field)
            record = self.memory.test_data.latest_of(row['dst'].removeprefix('flow:')) if their_field and row['support'] > row['contradict'] else None
            if record and record.get(their_field):
                return record[their_field]
        return None

    def uses_data_from(self, flow_id: str) -> list[str]:
        """The flows whose data this one uses, while evidence for each outweighs evidence against."""
        return [row['dst'].removeprefix('flow:') for row in self.memory.edges_from(f'flow:{flow_id}', USES_DATA) if row['support'] > row['contradict']]
