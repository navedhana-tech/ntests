"""
Dependencies between flows that no link joins, like signing in and registering. Found by rules from evidence, never from a
site's words or URLs, and kept as edges in the site's graph: "flow:B USES_DATA flow:A" with the fields B typed A's values in.

Shared value: flow A sent a value the site accepted, and flow B, sending another form, later typed that same value and
worked. B uses what A made. Only values that pick out one thing count, as a name like "John" typed in two forms says nothing:
an email, a password, or a value made unique for the site.
"""

from __future__ import annotations

import re
from typing import Any

USES_DATA = 'USES_DATA'
MADE_UNIQUE = re.compile(r'r\d+n\d+c\d+')  # the fresh suffix test_identities adds


def _accepted(calls: list[str]) -> bool:
    """Calls are kept as "POST /users/register 201": any 2xx write means the site took what was sent."""
    return any(call.rsplit(' ', 1)[-1].isdigit() and 200 <= int(call.rsplit(' ', 1)[-1]) < 300 for call in calls)


class Dependencies:
    def __init__(self, memory: Any):
        self.memory = memory

    def _identifying(self, field: str, value: str) -> bool:
        kind = ((self.memory.node(field) or {}).get('props') or {}).get('type')
        return bool(value) and ('@' in value or kind == 'password' or bool(MADE_UNIQUE.search(value)))

    def learn(self, observation: dict[str, Any]) -> list[str]:
        """Links the flow just observed to the flows that made the values it used. Returns the flows it was linked to."""
        if observation['intent'] != 'normal' or observation['verdict'] != 'worked' or not observation['controls']:
            return []
        form = observation['controls'][-1]
        made_by: dict[str, list[str]] = {}
        earlier = self.memory.observations._rows('AND id < ? AND intent = ?', (observation['id'], 'normal'))
        for field, value in observation['typed'].items():
            if not self._identifying(field, value):
                continue
            maker = next((o for o in earlier if value in o['typed'].values() and _accepted(o['calls'])), None)
            # The same form sent again, like a second sign-up, is the form itself and not something it depends on
            if maker is not None and maker['flow'] != observation['flow'] and maker['controls'] and maker['controls'][-1] != form:
                made_by.setdefault(maker['flow'], []).append(field)
        for flow, fields in made_by.items():
            self.memory._edge(f"flow:{observation['flow']}", USES_DATA, f'flow:{flow}', fields=sorted(set(fields)))
        self.memory.db.commit()
        return list(made_by)

    def uses_data_from(self, flow_id: str) -> list[str]:
        """The flows whose data this one uses, while evidence for each outweighs evidence against."""
        return [row['dst'].removeprefix('flow:') for row in self.memory.edges_from(f'flow:{flow_id}', USES_DATA) if row['support'] > row['contradict']]
