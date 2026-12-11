"""
The site's own API, as its pages use it: each endpoint (method and route) with the shape of what it takes and answers, the
statuses seen, and what calls it, a control or a page load. Shapes are field names and types, never values, so nothing
secret or personal is kept. From the answers come the entities the site deals in: objects with an id, their fields, and the
ids that point at other entities, like category_id at a category. All of it is seen in the API: evidence, not a guess.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qs

SCHEMA = """
CREATE TABLE IF NOT EXISTS api_endpoints (
    website TEXT, method TEXT, route TEXT, request TEXT DEFAULT 'null', response TEXT DEFAULT 'null', statuses TEXT DEFAULT '{}',
    called_by TEXT DEFAULT '[]', seen INTEGER DEFAULT 0, first_run INTEGER, last_run INTEGER, sent_as TEXT DEFAULT '',
    sessions TEXT DEFAULT '{}', PRIMARY KEY (website, method, route)
);
CREATE TABLE IF NOT EXISTS api_entities (
    website TEXT, name TEXT, fields TEXT DEFAULT '{}', refs TEXT DEFAULT '{}', endpoints TEXT DEFAULT '[]', seen INTEGER DEFAULT 0,
    first_run INTEGER, last_run INTEGER, PRIMARY KEY (website, name)
);
"""
MAX_ITEMS = 5  # of a list, enough to see its items' shape
MAX_KEYS = 60
MAX_CALLERS = 10
ID_KEYS = ('id', '_id', 'uuid')
REFERENCE = re.compile(r'^(.+?)(?:_id|Id|_uuid)$')


def shape(value: Any) -> Any:
    """Field names and types: {"name": "string", "items": [{"id": "number"}]}."""
    if isinstance(value, dict):
        return {str(k): shape(v) for k, v in list(value.items())[:MAX_KEYS]}
    if isinstance(value, list):
        merged = None
        for item in value[:MAX_ITEMS]:
            merged = merge(merged, shape(item))
        return [] if merged is None else [merged]
    return 'null' if value is None else 'boolean' if isinstance(value, bool) else 'number' if isinstance(value, (int, float)) else 'string'


def merge(a: Any, b: Any) -> Any:
    """Two shapes of the same thing seen at different times: every field either had, and both types where they differ."""
    if a is None or a == b:
        return b
    if b is None:
        return a
    if isinstance(a, dict) and isinstance(b, dict):
        return {k: merge(a.get(k), b.get(k)) for k in {**a, **b}}
    if isinstance(a, list) and isinstance(b, list):
        return [merge(a[0] if a else None, b[0] if b else None)] if a or b else []
    if isinstance(a, str) and isinstance(b, str):
        return '|'.join(sorted(set(a.split('|')) | set(b.split('|'))))
    return 'mixed'


def body_of(raw: str | None) -> Any:
    """A request body as data: JSON, or a form's fields."""
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        fields = parse_qs(raw, keep_blank_values=True)
        return {k: v[0] for k, v in fields.items()} if fields else None


def _singular(word: str) -> str:
    word = word.lower()
    if word.endswith('ies') and len(word) > 4:
        return word[:-3] + 'y'
    return word[:-1] if word.endswith('s') and not word.endswith('ss') and len(word) > 3 else word


def resource_of(route: str) -> str:
    """The thing a route is about: its last plural part, as /categories/tree, /users/me and /products/{id}/related are about
    categories, users and products; else its last part that isn't an id."""
    parts = [p for p in route.strip('/').split('/') if p and not p.startswith('{') and p not in ('api', 'v1', 'v2', 'v3')]
    plural = [p for p in parts if p.lower().endswith('s') and not p.lower().endswith('ss')]
    return _singular((plural or parts)[-1]) if parts else 'item'


def entities_in(value: Any, name: str) -> list[tuple[str, dict[str, Any], dict[str, str]]]:
    """(entity, its fields' shape, its references) for each object with an id, named by the key it sits under."""
    found = []
    if isinstance(value, list):
        for item in value[:MAX_ITEMS]:
            found += entities_in(item, name)
    elif isinstance(value, dict):
        if any(k in value for k in ID_KEYS):
            fields = {k: shape(v) for k, v in value.items() if not isinstance(v, (dict, list))}
            refs = {k: _singular(m.group(1)) for k in value if k not in ID_KEYS and (m := REFERENCE.match(k))}
            found.append((name, fields, refs))
        for key, inner in value.items():
            if isinstance(inner, (dict, list)) and key not in ('data', 'items', 'results'):
                found += entities_in(inner, _singular(key))
            elif isinstance(inner, (dict, list)):
                found += entities_in(inner, name)  # a wrapper, like {"data": [...]}, holds the route's own things
    return found


class ApiCatalog:
    def __init__(self, memory: Any):
        self.memory = memory
        self.db = memory.db
        self.website = memory.website
        self.db.executescript(SCHEMA)
        for column in ("sent_as TEXT DEFAULT ''", "sessions TEXT DEFAULT '{}'"):  # added later: a catalog made before gets them
            try:
                self.db.execute(f'ALTER TABLE api_endpoints ADD COLUMN {column}')
            except Exception as e:
                if 'duplicate column' not in str(e):
                    raise

    def record(self, method: str, route: str, request: Any, response: Any, status: int | None, caller: str, sent_as: str = '',
               signed_in: bool | None = None) -> list[str]:
        """One call: its endpoint's shapes and statuses grow, and its answer's entities are kept. Returns the entities seen.
        sent_as is the body's content type; signed_in whether the session was, counted for the successes, so an endpoint that
        only ever answered a signed-in session is known."""
        row = self.db.execute('SELECT * FROM api_endpoints WHERE website = ? AND method = ? AND route = ?', (self.website, method, route)).fetchone()
        statuses = json.loads(row['statuses']) if row else {}
        statuses[str(status)] = statuses.get(str(status), 0) + 1
        callers = json.loads(row['called_by']) if row else []
        callers = callers if caller in callers else [*callers, caller][-MAX_CALLERS:]
        request_shape = merge(json.loads(row['request']) if row else None, shape(request) if request is not None else None)
        # Only a success shows what the endpoint gives; an error's answer is about the error
        ok = status is not None and 200 <= status < 300
        sessions = json.loads(row['sessions'] or '{}') if row else {}
        if ok and signed_in is not None:
            sessions['in' if signed_in else 'out'] = sessions.get('in' if signed_in else 'out', 0) + 1
        response_shape = merge(json.loads(row['response']) if row else None, shape(response) if ok and response is not None else None)
        self.db.execute(
            'INSERT INTO api_endpoints (website, method, route, request, response, statuses, called_by, seen, first_run, last_run, sent_as, sessions) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET request = excluded.request, response = excluded.response, '
            'statuses = excluded.statuses, called_by = excluded.called_by, seen = seen + 1, last_run = excluded.last_run, '
            "sent_as = CASE WHEN excluded.sent_as != '' THEN excluded.sent_as ELSE sent_as END, sessions = excluded.sessions",
            (self.website, method, route, json.dumps(request_shape), json.dumps(response_shape), json.dumps(statuses), json.dumps(callers),
             self.memory.run, self.memory.run, sent_as, json.dumps(sessions)),
        )
        names = []
        for name, fields, refs in entities_in(response, resource_of(route)) if ok else []:
            self._entity(name, fields, refs, f'{method} {route}')
            names.append(name)
        self.db.commit()
        return sorted(set(names))

    def _entity(self, name: str, fields: dict[str, Any], refs: dict[str, str], endpoint: str) -> None:
        row = self.db.execute('SELECT * FROM api_entities WHERE website = ? AND name = ?', (self.website, name)).fetchone()
        endpoints = json.loads(row['endpoints']) if row else []
        self.db.execute(
            'INSERT INTO api_entities VALUES (?, ?, ?, ?, ?, 1, ?, ?) ON CONFLICT DO UPDATE SET fields = excluded.fields, refs = excluded.refs, '
            'endpoints = excluded.endpoints, seen = seen + 1, last_run = excluded.last_run',
            (self.website, name, json.dumps(merge(json.loads(row['fields']) if row else None, fields)),
             json.dumps({**(json.loads(row['refs']) if row else {}), **refs}), json.dumps(endpoints if endpoint in endpoints else [*endpoints, endpoint]),
             self.memory.run, self.memory.run),
        )

    def endpoints(self) -> list[dict[str, Any]]:
        rows = self.db.execute('SELECT * FROM api_endpoints WHERE website = ? ORDER BY route, method', (self.website,))
        return [{**{k: r[k] for k in r.keys() if k != 'website'}, **{k: json.loads(r[k]) for k in ('request', 'response', 'statuses', 'called_by', 'sessions')}} for r in rows]

    def entities(self) -> list[dict[str, Any]]:
        rows = self.db.execute('SELECT * FROM api_entities WHERE website = ? ORDER BY name', (self.website,))
        return [{**{k: r[k] for k in r.keys() if k != 'website'}, **{k: json.loads(r[k]) for k in ('fields', 'refs', 'endpoints')}} for r in rows]

    def summary(self) -> list[str]:
        lines = [f"API: {e['method']} {e['route']} answered {', '.join(sorted(e['statuses']))}" for e in self.endpoints()[:12]]
        lines += [f"Entity from the API: {e['name']} with {', '.join(list(e['fields'])[:8])}" + (f"; points at {', '.join(sorted(set(e['refs'].values())))}" if e['refs'] else '')
                  for e in self.entities()[:8]]
        return lines
