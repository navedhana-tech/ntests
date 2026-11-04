"""
Dependencies between flows that no link joins, like signing in and registering. Found by rules from evidence, never from a
site's words or URLs, and kept as edges in the site's graph: "flow:B USES_DATA flow:A" with the fields B typed A's values in.

Shared value: flow A sent a value the site accepted, and flow B, sending another form, later typed that same value and
worked. B uses what A made. Only values that pick out one thing count, as a name like "John" typed in two forms says nothing:
an email, a password, or a value made unique for the site. The edge maps each of B's fields to A's, so B can type the values
of A's latest live record (test_data.py).

Shown back: flow B worked and its page now shows a value A sent and the site accepted, which wasn't on the page before B
ran. B reads what A made, like a profile page showing the name registering sent. A value already on the page, like the
account's email in a header, says nothing about B.
"""

from __future__ import annotations

import json
import re
from typing import Any

USES_DATA = 'USES_DATA'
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
        for flow, fields in made_by.items():
            self.memory._edge(f"flow:{observation['flow']}", USES_DATA, f'flow:{flow}', fields=fields)
        self.memory.db.commit()
        return list(made_by)

    def learn_shown(self, observation: dict[str, Any], before: str, after: str) -> list[str]:
        """Links the flow just observed to the flows whose accepted values its page now shows. Returns the flows it was linked to."""
        if observation['intent'] != 'normal' or observation['verdict'] != 'worked':
            return []
        before, after = before.lower(), after.lower()
        own = set(observation['typed'].values())
        makers: dict[str, list[str]] = {}
        for earlier in self.memory.observations._rows('AND id < ? AND intent = ?', (observation['id'], 'normal')):
            if earlier['flow'] == observation['flow'] or not _accepted(earlier['calls']):
                continue
            for field, value in earlier['typed'].items():
                text = str(value).lower()
                if len(text) >= MIN_SHOWN and value not in own and text in after and text not in before and not self._is_password(field):
                    makers.setdefault(earlier['flow'], []).append(field)
        new = [flow for flow, fields in makers.items() if self.memory._edge(f"flow:{observation['flow']}", USES_DATA, f'flow:{flow}', shown=sorted(set(fields)))]
        self.memory.db.commit()
        return new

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
