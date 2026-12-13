"""
Lessons carried from one site to the next (docs/CROSS-SITE-LESSONS.md): facts about how websites behave in general, counted
over the sites the agents learned, and tried first on a new one. A site's own memory stays the record and always wins.

Step 1 holds message tones: what "That code is not right" means, asked of the LLM once on one site, is known on the next.
Messages are kept only as hashes, so the file holds no site text, and a site is a hash of its memory file and host: it holds
no client data.

Off unless NTESTS_LESSONS names the file. `qa` and the learning agent's own command set it to <QA_HOME>/lessons.db when it is
not set; the benches don't, so their results stay comparable, unless given --lessons. NTESTS_LESSONS=off turns it off.
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from qa_agents.paths import DATA_HOME

TONE = 'tone'
TONES = ('success', 'error')
MIN_SITES = 2  # one site could be the odd one out: a lesson is used once two sites agree

SCHEMA = """
CREATE TABLE IF NOT EXISTS lessons (
    kind TEXT, key TEXT, value TEXT, site TEXT, seen TEXT,
    PRIMARY KEY (kind, key, site)
);
"""


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:32]


def tone_key(message: str) -> str:
    """The key the judge keeps a message's tone under in a site's memory: lower case, digits as #."""
    return 'tone:' + re.sub(r'\d+', '#', message.lower())


def turn_on_by_default() -> None:
    """For a person's own runs: lessons live next to their sites, unless NTESTS_LESSONS says otherwise."""
    os.environ.setdefault('NTESTS_LESSONS', str(DATA_HOME / 'lessons.db'))


class Lessons:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.executescript(SCHEMA)

    @classmethod
    def from_env(cls) -> Lessons | None:
        where = os.environ.get('NTESTS_LESSONS', '')
        return cls(where) if where and where.lower() != 'off' else None

    def close(self) -> None:
        self.db.close()

    def tone(self, key: str) -> str | None:
        """The tone sites agree a message has, by its key (tone_key)."""
        return self._agreed(_hash(key))

    def _agreed(self, hashed: str) -> str | None:
        """The value at least MIN_SITES sites gave, with no more than a third of the sites that know it giving another."""
        counts = dict(self.db.execute('SELECT value, COUNT(*) FROM lessons WHERE kind = ? AND key = ? GROUP BY value', (TONE, hashed)).fetchall())
        best = max(counts, key=counts.__getitem__, default=None)
        if best is None or counts[best] < MIN_SITES or 2 * (sum(counts.values()) - counts[best]) > counts[best]:
            return None
        return best

    def harvest(self, memory_db: str | Path) -> int:
        """What a site memory file holds that other sites can use: every site in it, once each. Tones the judge took from
        lessons are never written to a site's memory, so a lesson is not counted as its own evidence. Gives the rows taken.
        ponytail: a lesson in use is not asked of the LLM again, so a site never contradicts it; a person's correction of a
        verdict is the check for now. Ask the LLM on a sample of lesson tones if wrong ones show up."""
        source = sqlite3.connect(f'file:{Path(memory_db).as_posix()}?mode=ro', uri=True)
        try:
            rows = source.execute("SELECT website, key, answer FROM answers WHERE key LIKE 'tone:%' AND answer IN (?, ?)", TONES).fetchall()
        except sqlite3.OperationalError:
            rows = []  # a memory file from before tones were kept
        finally:
            source.close()
        now = datetime.now(UTC).isoformat(timespec='seconds')
        here = Path(memory_db).resolve()  # each site has its own folder: two local apps both on 127.0.0.1 are two sites
        self.db.executemany('INSERT OR REPLACE INTO lessons VALUES (?, ?, ?, ?, ?)',
                            [(TONE, _hash(key), answer, site, now) for website, key, answer in rows for site in [_hash(f'{here}|{website}')]])
        self.db.commit()
        return len(rows)

    def rebuild(self, workspace: str | Path) -> int:
        """Lessons from nothing, from every site memory under the workspace: for after deleting a site, or a changed rule."""
        self.db.execute('DELETE FROM lessons')
        return sum(self.harvest(path) for path in sorted(Path(workspace).rglob('site_memory.db')))

    def summary(self) -> dict[str, int]:
        """How many lessons of each kind are known, and how many sites agree on enough to use."""
        known = self.db.execute('SELECT kind, key FROM lessons GROUP BY kind, key').fetchall()
        sites = self.db.execute('SELECT COUNT(DISTINCT site) FROM lessons').fetchone()[0]
        used = sum(1 for kind, key in known if kind == TONE and self._agreed(key) is not None)
        return {'sites': sites, 'tones known': sum(k == TONE for k, _ in known), 'tones used': used}


def harvest_site(memory_db: str | Path) -> None:
    """After a run: what it learned joins the lessons, when lessons are on."""
    lessons = Lessons.from_env()
    if lessons is not None:
        try:
            lessons.harvest(memory_db)
        finally:
            lessons.close()
