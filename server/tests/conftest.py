"""Tests run against a real PostgreSQL (NTESTS_TEST_DATABASE_URL), because org isolation and locking are PostgreSQL's.

Locally: a throwaway database is enough, for example
  NTESTS_TEST_DATABASE_URL=postgresql+psycopg://ntests:ntests@localhost:5432/ntests_test
"""

import os
import tempfile
import uuid
from collections.abc import Iterator
from dataclasses import dataclass

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

URL = os.environ.get('NTESTS_TEST_DATABASE_URL', 'postgresql+psycopg://ntests:ntests@localhost:5432/ntests_test')
# Set before anything reads the settings (they are cached on first use)
_TMP = tempfile.mkdtemp(prefix='ntests-server-tests-')
os.environ['NTESTS_DATABASE_URL'] = URL
os.environ['NTESTS_SIGNING_KEY_PATH'] = os.path.join(_TMP, 'signing-key.pem')
os.environ['NTESTS_CREATE_SIGNING_KEY'] = '1'
os.environ['NTESTS_ADMIN_DIST'] = os.path.join(_TMP, 'no-admin-build')


@pytest.fixture(scope='session', autouse=True)
def _schema() -> Iterator[None]:
    from ntests_server import models  # noqa: F401
    from ntests_server.db import Base, engine
    Base.metadata.drop_all(engine())
    Base.metadata.create_all(engine())
    yield
    engine().dispose()


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    yield
    from ntests_server import limits
    from ntests_server.db import Base, engine
    with engine().begin() as c:
        c.execute(text('TRUNCATE ' + ', '.join(t.name for t in Base.metadata.sorted_tables) + ' RESTART IDENTITY CASCADE'))
    limits.sign_in.seen.clear()
    limits.user_codes.seen.clear()


@pytest.fixture
def db():
    from ntests_server.db import _sessions
    with _sessions()() as s:
        yield s


def client() -> TestClient:
    from ntests_server.main import create_app
    return TestClient(create_app(), headers={'X-Ntests-Admin': '1'})


@dataclass
class Person:
    id: uuid.UUID
    email: str
    password: str
    totp: str | None
    http: TestClient

    def code(self) -> str:
        assert self.totp
        return pyotp.TOTP(self.totp).now()


def make_user(db, email: str, *, platform: bool = False, totp: bool = False, orgs: dict | None = None, sign_in: bool = True) -> Person:
    from ntests_server.keys import hash_password
    from ntests_server.models import Membership, User
    secret = pyotp.random_base32() if totp else None
    user = User(email=email, name=email.split('@')[0], password_hash=hash_password('correct horse battery'), totp_secret=secret, is_platform_admin=platform)
    db.add(user)
    db.flush()
    for org_id, role in (orgs or {}).items():
        db.add(Membership(org_id=org_id, user_id=user.id, role=role))
    db.commit()
    person = Person(user.id, email, 'correct horse battery', secret, client())
    if sign_in:
        body = {'email': email, 'password': person.password}
        if secret:
            body['totp'] = person.code()
        r = person.http.post('/api/auth/sign-in', json=body)
        assert r.status_code == 200, r.text
    return person


def make_org(db, name: str, *, seats: int | None = 10, plan: str = 'team'):
    from datetime import timedelta

    from ntests_server import licences
    from ntests_server.db import now
    from ntests_server.models import Licence, Org
    org = Org(name=name, slug=name.lower().replace(' ', '-'))
    db.add(org)
    db.flush()
    if seats:
        db.add(Licence(org_id=org.id, plan=plan, seats=seats, features=licences.PLANS[plan], expires_at=now() + timedelta(days=30)))
    db.commit()
    return org


@pytest.fixture
def world(db):
    """Two customer orgs with an admin and a member each, plus a platform admin with two-factor on."""
    a = make_org(db, 'Acme')
    b = make_org(db, 'Beta Corp')
    return {
        'acme': a, 'beta': b,
        'staff': make_user(db, 'staff@ntests.io', platform=True, totp=True),
        'acme_admin': make_user(db, 'admin@acme.io', orgs={a.id: 'admin'}),
        'acme_dev': make_user(db, 'dev@acme.io', orgs={a.id: 'developer'}),
        'beta_admin': make_user(db, 'admin@beta.io', orgs={b.id: 'admin'}),
    }
