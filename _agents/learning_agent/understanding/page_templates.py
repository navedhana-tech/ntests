"""
Pages built from one template, like 30 category pages or 500 product pages, are one thing to understand and test. A page's
structure is the set of tag paths outside navigation (body>main>div>h3), fingerprinted with SimHash so similar structures
get similar fingerprints. Pages a few bits apart share a template. Once two opened pages under one parent path share one,
the rest under it are left for last, and coverage counts templates as well as controls.
"""

from __future__ import annotations

import hashlib
from typing import Any
from urllib.parse import urlsplit

from browser_use.knowledge.memory_graph import page_type_of

BITS = 64
SAME_TEMPLATE_BITS = 8  # out of 64: content differs between copies of a template, the structure barely does
KNOWN_AFTER = 2  # opened pages under one parent path, sharing a template, before the rest count as known

SCHEMA = """
CREATE TABLE IF NOT EXISTS page_templates (website TEXT, page TEXT, fingerprint TEXT, parent TEXT, PRIMARY KEY (website, page));
"""


def fingerprint(paths: list[str]) -> int:
    """SimHash of the set of tag paths: each path votes on each bit, and the majority sets it."""
    votes = [0] * BITS
    for path in set(paths):
        value = int(hashlib.sha1(path.encode()).hexdigest()[:16], 16)
        for bit in range(BITS):
            votes[bit] += 1 if value >> bit & 1 else -1
    return sum(1 << bit for bit in range(BITS) if votes[bit] > 0)


def same_template(a: int, b: int) -> bool:
    return bin(a ^ b).count('1') <= SAME_TEMPLATE_BITS


def parent_of(url: str) -> str:
    path = page_type_of(urlsplit(url).path or url)
    return path.rsplit('/', 1)[0] or '/'


class PageTemplates:
    def __init__(self, memory: Any):
        self.memory = memory
        self.db = memory.db
        self.website = memory.website
        self.db.executescript(SCHEMA)

    def see(self, url: str, paths: list[str]) -> None:
        if not paths:
            return
        self.db.execute('INSERT OR REPLACE INTO page_templates VALUES (?, ?, ?, ?)', (self.website, page_type_of(url), str(fingerprint(paths)), parent_of(url)))
        self.db.commit()

    def _rows(self) -> list[tuple[str, int, str]]:
        return [(row['page'], int(row['fingerprint']), row['parent']) for row in self.db.execute('SELECT * FROM page_templates WHERE website = ?', (self.website,))]

    def groups(self) -> list[list[str]]:
        """Pages grouped by template, in the order first seen."""
        groups: list[tuple[int, list[str]]] = []
        for page, mark, _ in self._rows():
            home = next((g for g in groups if same_template(g[0], mark)), None)
            if home:
                home[1].append(page)
            else:
                groups.append((mark, [page]))
        return [pages for _, pages in groups]

    def template_of(self, page: str) -> int:
        """The template a page belongs to, as the index of its group, or -1 if never opened."""
        return next((n for n, pages in enumerate(self.groups()) if page in pages), -1)

    def likely_known(self, url: str) -> bool:
        """An unopened page under a parent path where opened pages already share one template is probably another copy of it."""
        parent = parent_of(url)
        siblings = [(page, mark) for page, mark, p in self._rows() if p == parent and page != page_type_of(url)]
        return any(sum(same_template(mark, other) for _, other in siblings) >= KNOWN_AFTER for _, mark in siblings)

    def coverage(self, tried_pages: set[str]) -> dict[str, int]:
        groups = self.groups()
        return {'templates_seen': len(groups), 'templates_tried': sum(any(p in tried_pages for p in pages) for pages in groups)}
