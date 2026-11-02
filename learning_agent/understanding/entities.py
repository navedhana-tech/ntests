"""
What a site deals in, read from web standards rather than guessed: schema.org types a page declares (JSON-LD @type,
microdata itemtype), the columns of its tables, and how many repeated items it lists. A shop's pages say Product and Offer,
a bank's tables say Account and Balance. Kept per page and given to the LLM with the rest of the site's evidence.
"""

from __future__ import annotations

import json
from typing import Any

from browser_use.knowledge.memory_graph import page_type_of

SCHEMA = """
CREATE TABLE IF NOT EXISTS page_entities (website TEXT, page TEXT, types TEXT, tables TEXT, items INTEGER, PRIMARY KEY (website, page));
"""


class Entities:
    def __init__(self, memory: Any):
        self.memory = memory
        self.db = memory.db
        self.website = memory.website
        self.db.executescript(SCHEMA)

    def see(self, url: str, found: dict[str, Any], items: int) -> None:
        types, tables = sorted(set(found.get('types') or [])), [t for t in found.get('tables') or [] if t]
        if not types and not tables and items < 3:
            return
        self.db.execute('INSERT OR REPLACE INTO page_entities VALUES (?, ?, ?, ?, ?)', (self.website, page_type_of(url), json.dumps(types), json.dumps(tables[:3]), items))
        self.db.commit()

    def on(self, url: str) -> dict[str, Any] | None:
        row = self.db.execute('SELECT * FROM page_entities WHERE website = ? AND page = ?', (self.website, page_type_of(url))).fetchone()
        return {'types': json.loads(row['types']), 'tables': json.loads(row['tables']), 'items': row['items']} if row else None

    @staticmethod
    def describe(page: str, entry: dict[str, Any]) -> str:
        parts = []
        if entry['types']:
            parts.append(f"declares {', '.join(entry['types'][:4])} (schema.org)")
        for columns in entry['tables'][:2]:
            parts.append(f"a table of {', '.join(columns[:6])}")
        if entry['items'] >= 3:
            parts.append(f"a list of {entry['items']} items")
        return f"{page}: {'; '.join(parts)}"

    def summary(self) -> list[str]:
        rows = self.db.execute('SELECT * FROM page_entities WHERE website = ? ORDER BY page', (self.website,)).fetchall()
        return ['Deals in: ' + self.describe(row['page'], {'types': json.loads(row['types']), 'tables': json.loads(row['tables']), 'items': row['items']}) for row in rows[:12]]
