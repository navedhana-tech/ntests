"""
The accounts the agent has made on a site. A normal flow with a password that worked, and whose write the server accepted,
created one: its email is kept, and that form is known to create accounts. Creating forms get a fresh email each time, so
"already exists" doesn't block them, and other forms with a password, like signing in, use an account that exists.
The password is never kept here: it is the site's made-up one, or the profile's.
"""

from __future__ import annotations

import time
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS test_identities (website TEXT, email TEXT, form TEXT, created_run INTEGER, PRIMARY KEY (website, email));
CREATE TABLE IF NOT EXISTS creating_forms (website TEXT, form TEXT, PRIMARY KEY (website, form));
"""


class TestIdentities:
    __test__ = False  # not a pytest test class, despite the name

    def __init__(self, memory: Any):
        self.memory = memory
        self.db = memory.db
        self.website = memory.website
        self.db.executescript(SCHEMA)

    def created(self, email: str, form: str) -> None:
        self.db.execute('INSERT OR IGNORE INTO test_identities VALUES (?, ?, ?, ?)', (self.website, email, form, self.memory.run))
        self.db.execute('INSERT OR IGNORE INTO creating_forms VALUES (?, ?)', (self.website, form))
        self.db.commit()

    def mark_creating(self, form: str) -> None:
        """A form the server answered 409 Conflict: what it sends must not exist already, so it creates things and needs fresh values."""
        self.db.execute('INSERT OR IGNORE INTO creating_forms VALUES (?, ?)', (self.website, form))
        self.db.commit()

    def creates_accounts(self, form: str) -> bool:
        return self.db.execute('SELECT 1 FROM creating_forms WHERE website = ? AND form = ?', (self.website, form)).fetchone() is not None

    def latest_email(self) -> str | None:
        row = self.db.execute('SELECT email FROM test_identities WHERE website = ? ORDER BY created_run DESC, rowid DESC LIMIT 1', (self.website,)).fetchone()
        return row['email'] if row else None

    def fresh_suffix(self) -> str:
        """Different on every call, so two accounts made in one visit don't collide either, and with the time in it, so a memory
        started again from nothing doesn't make the email a real site still has from an earlier start."""
        made = self.db.execute('SELECT COUNT(*) FROM test_identities WHERE website = ?', (self.website,)).fetchone()[0]
        self._calls = getattr(self, '_calls', 0) + 1
        return f'r{self.memory.run}n{made}c{self._calls}t{int(time.time())}'

    def summary(self) -> list[str]:
        rows = self.db.execute('SELECT email, created_run FROM test_identities WHERE website = ? ORDER BY created_run', (self.website,)).fetchall()
        return [f"Test account: {row['email']} (made on visit {row['created_run']})" for row in rows]
