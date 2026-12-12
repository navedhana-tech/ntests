"""
What the agent made on a site: one record per form the site accepted from a normal flow, with every value it sent, by field.
A flow that uses another's data (dependencies.py) types the values of that flow's latest live record. A record goes stale
when the site stops taking it, as demo sites reset their data, or a password reset may have changed it.

Accounts are the records of forms that create accounts, like a sign-up: a 409 Conflict or a sign-up that worked marks such a
form. Creating forms get a fresh email each time, so "already exists" doesn't block them, and other forms with a password, like
signing in, use the account made last with the password it was made with.
ponytail: kept in plain text in the local memory; protecting it is planned for the 2nd release.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

# A login a page offers to anyone: "Try the demo account: demo@x.test with password Demo-1", "Demo login: admin / admin123".
# Only where a word like demo or test says it is offered, so an email printed on a page is never taken for an account
_OFFERED = r'\b(?:demo|test|sample|guest|trial)\b[^\n]{0,80}?'
_LOGIN = re.compile(_OFFERED + r'([\w.+-]+@[\w-]+(?:\.[\w-]+)+|\b[\w.-]{3,}\b)\s*(?:/|,?\s*(?:with\s+)?(?:the\s+)?password\s*(?:is\s*)?:?)\s*(\S+)', re.IGNORECASE)

# Or labelled as a login form's own help shows it: "Username : Admin  Password : admin123", "Accepted usernames are: standard_user
# ... Password for all users: secret_sauce", "Enter tomsmith for the username and SuperSecretPassword! for the password"
_LABELLED = re.compile(r'\buser\s?names?\b(?:\s+are)?\s*:\s*([\w.@+-]{3,})[\s\S]{0,300}?\bpassword\b[^:\n]{0,20}:\s*(\S+)', re.IGNORECASE)
_SENTENCE = re.compile(r'\b(?:enter|use)\s+(\S{3,})\s+(?:for|as)\s+the\s+user\s?name\s+and\s+(\S+)\s+(?:for|as)\s+the\s+password', re.IGNORECASE)


def shown_credentials(text: str) -> tuple[str, str] | None:
    """(login, password) a page offers, or None."""
    for found in [*_LOGIN.finditer(text or ''), *_LABELLED.finditer(text or ''), *_SENTENCE.finditer(text or '')]:
        login, password = found.group(1), found.group(2).rstrip('.,;)"\'')
        if login.lower() not in ('account', 'login', 'user', 'username', 'email', 'credentials', 'with', 'password') and password:
            return login, password
    return None

SCHEMA = """
CREATE TABLE IF NOT EXISTS test_data (
    website TEXT, id INTEGER PRIMARY KEY AUTOINCREMENT, flow TEXT, form TEXT, run INTEGER, vals TEXT, live INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS creating_forms (website TEXT, form TEXT, PRIMARY KEY (website, form));
CREATE TABLE IF NOT EXISTS signing_in_forms (website TEXT, form TEXT, PRIMARY KEY (website, form));
"""


class TestData:
    __test__ = False  # not a pytest test class, despite the name

    def __init__(self, memory: Any):
        self.memory = memory
        self.db = memory.db
        self.website = memory.website
        self.db.executescript(SCHEMA)
        old = self.db.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'test_identities'").fetchone()
        if old is not None:
            # Memories from before records kept accounts only: each becomes a record of the form that made it
            columns = {row[1] for row in self.db.execute('PRAGMA table_info(test_identities)')}
            password = 'password' if 'password' in columns else "''"
            self.db.execute(f"INSERT INTO test_data (website, flow, form, run, vals) SELECT website, '', form, created_run, "
                            f"json_object('email', email, 'password', {password}) FROM test_identities ORDER BY created_run, rowid")
            self.db.execute('DROP TABLE test_identities')
            self.db.commit()

    def made(self, flow: str, form: str, values: dict[str, str]) -> None:
        """The site accepted these values from this flow's form: a record of what now exists there."""
        self.db.execute('INSERT INTO test_data (website, flow, form, run, vals) VALUES (?, ?, ?, ?, ?)',
                        (self.website, flow, form, self.memory.run, json.dumps(values)))
        self.db.commit()

    def _records(self, where: str = '', args: tuple = ()) -> list[dict[str, Any]]:
        rows = self.db.execute(f'SELECT * FROM test_data WHERE website = ? AND live = 1 {where} ORDER BY run DESC, id DESC', (self.website, *args))
        return [{**dict(row), 'vals': json.loads(row['vals'])} for row in rows]

    def latest_of(self, flow: str) -> dict[str, str] | None:
        """The values of the newest live record this flow made, by field."""
        records = self._records('AND flow = ?', (flow,))
        return records[0]['vals'] if records else None

    def values_ever(self, flow: str) -> set[str]:
        """Every value this flow's records held, live or stale."""
        rows = self.db.execute('SELECT vals FROM test_data WHERE website = ? AND flow = ?', (self.website, flow))
        return {str(v) for row in rows for v in json.loads(row['vals']).values() if v}

    def _is_password(self, field: str) -> bool:
        return field == 'password' or ((self.memory.node(field) or {}).get('props') or {}).get('type') == 'password'

    def _accounts(self) -> list[tuple[str, str]]:
        """(email, password) of each live record a creating form with a password made, newest first: a form that adds a person
        by email alone makes no account to sign in with."""
        accounts = []
        for record in self._records('AND form IN (SELECT form FROM creating_forms WHERE website = ?)', (self.website,)):
            email = next((v for v in record['vals'].values() if '@' in str(v)), None)
            if email and any(self._is_password(f) for f in record['vals']):
                accounts.append((email, next((v for f, v in record['vals'].items() if self._is_password(f)), '') or ''))
        return accounts

    def created(self, email: str, form: str, password: str = '') -> None:
        """A sign-up that worked: its form creates accounts. Its record is usually made already; one is added if not."""
        if self.signs_in(form):
            return  # a second sign-in in one session leaves no new cookie, so it can look like this
        self.mark_creating(form)
        if all(email != made for made, _ in self._accounts()):
            self.made('', form, {'email': email, 'password': password})

    def mark_creating(self, form: str) -> None:
        """A form the server answered 409 Conflict: what it sends must not exist already, so it creates things and needs fresh values."""
        if not self.signs_in(form):
            self.db.execute('INSERT OR IGNORE INTO creating_forms VALUES (?, ?)', (self.website, form))
            self.db.commit()

    def mark_signing_in(self, form: str) -> None:
        """A form whose success left a new session in the browser signs in: it never makes accounts, whatever it was taken for."""
        self.db.execute('INSERT OR IGNORE INTO signing_in_forms VALUES (?, ?)', (self.website, form))
        self.db.execute('DELETE FROM creating_forms WHERE website = ? AND form = ?', (self.website, form))
        self.db.commit()

    def signs_in(self, form: str) -> bool:
        return self.db.execute('SELECT 1 FROM signing_in_forms WHERE website = ? AND form = ?', (self.website, form)).fetchone() is not None

    def creates_accounts(self, form: str) -> bool:
        return self.db.execute('SELECT 1 FROM creating_forms WHERE website = ? AND form = ?', (self.website, form)).fetchone() is not None

    def forget(self, value: str) -> None:
        """Every record holding this value goes stale: the site no longer takes it, so signing in falls back to an older
        account, or with none left, the next sign-up makes a new one."""
        for record in self._records():
            if value in record['vals'].values():
                self.db.execute('UPDATE test_data SET live = 0 WHERE id = ?', (record['id'],))
        self.db.commit()

    def latest_account(self) -> tuple[str, str] | None:
        """The email and password of the account made last, to sign in with."""
        accounts = self._accounts()
        return accounts[0] if accounts else None

    def spare_email(self) -> str | None:
        """The email of an account other than the one signed in with, the oldest, for a form that may change what signs in, like
        a password reset: the account in use keeps working. None with one account or none."""
        accounts = self._accounts()
        return accounts[-1][0] if len(accounts) > 1 else None

    def is_account_email(self, value: str) -> bool:
        return any(value == email for email, _ in self._accounts())

    def latest_email(self) -> str | None:
        account = self.latest_account()
        return account[0] if account else None

    def fresh_suffix(self) -> str:
        """Different on every call, so two accounts made in one visit don't collide either, and with the time in it, so a memory
        started again from nothing doesn't make the email a real site still has from an earlier start."""
        made = self.db.execute('SELECT COUNT(*) FROM test_data WHERE website = ?', (self.website,)).fetchone()[0]
        self._calls = getattr(self, '_calls', 0) + 1
        return f'r{self.memory.run}n{made}c{self._calls}t{int(time.time())}'

    def summary(self) -> list[str]:
        rows = self.db.execute('SELECT vals, run FROM test_data WHERE website = ? AND live = 1 AND form IN (SELECT form FROM creating_forms WHERE website = ?) ORDER BY run',
                               (self.website, self.website)).fetchall()
        emails = [(next((v for v in json.loads(r['vals']).values() if '@' in str(v)), None), r['run']) for r in rows]
        return [f'Test account: {email} (made on visit {run})' for email, run in emails if email]
