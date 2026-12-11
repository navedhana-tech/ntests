from conftest import client, make_user
from sqlalchemy import select

from ntests_server.models import AuditEvent


def test_wrong_password_is_refused_and_logged(world, db):
    r = client().post('/api/auth/sign-in', json={'email': 'admin@acme.io', 'password': 'nope'})
    assert r.status_code == 401
    r = client().post('/api/auth/sign-in', json={'email': 'nobody@acme.io', 'password': 'nope'})
    assert r.status_code == 401
    assert r.json()['detail'] == 'Wrong email or password'  # the same answer, so emails can't be discovered
    actions = db.scalars(select(AuditEvent.action).where(AuditEvent.action == 'sign_in.failed')).all()
    assert len(actions) == 2


def test_two_factor_is_asked_for_and_checked(world):
    staff = world['staff']
    r = client().post('/api/auth/sign-in', json={'email': staff.email, 'password': staff.password})
    assert r.status_code == 401 and r.json()['detail']['code'] == 'totp_required'
    r = client().post('/api/auth/sign-in', json={'email': staff.email, 'password': staff.password, 'totp': '000000'})
    assert r.status_code == 401


def test_admin_calls_need_the_custom_header(world):
    r = world['staff'].http.get('/api/admin/orgs', headers={'X-Ntests-Admin': ''})
    assert r.status_code == 403
    assert world['staff'].http.get('/api/admin/orgs').status_code == 200


def test_platform_admin_without_two_factor_is_held_at_setup(db):
    p = make_user(db, 'new-staff@ntests.io', platform=True)
    assert p.http.get('/api/admin/overview').status_code == 403
    setup = p.http.post('/api/auth/totp/setup').json()
    import pyotp
    r = p.http.post('/api/auth/totp/enable', json={'secret': setup['secret'], 'code': pyotp.TOTP(setup['secret']).now()})
    assert r.status_code == 200 and r.json()['totp_on']
    assert p.http.get('/api/admin/overview').status_code == 200


def test_member_without_admin_role_cannot_use_admin_site(world):
    assert world['acme_dev'].http.get('/api/admin/orgs').status_code == 403
    assert world['acme_dev'].http.get('/api/auth/me').status_code == 200


def test_invite_link_works_once(world):
    r = world['acme_admin'].http.post(f'/api/admin/orgs/{world["acme"].id}/members', json={'email': 'New@Acme.io', 'name': 'New', 'role': 'client'})
    assert r.status_code == 201, r.text
    token = r.json()['invite_link'].split('#', 1)[1]
    c = client()
    assert c.post('/api/auth/set-password', json={'token': token, 'password': 'a long new password'}).status_code == 200
    assert c.get('/api/auth/me').json()['email'] == 'new@acme.io'
    assert client().post('/api/auth/set-password', json={'token': token, 'password': 'another long password'}).status_code == 400


def test_session_ends_when_user_is_suspended(world):
    dev = world['acme_dev']
    r = world['staff'].http.patch(f'/api/admin/users/{dev.id}', json={'status': 'suspended'})
    assert r.status_code == 200
    assert dev.http.get('/api/auth/me').status_code == 401


def test_sign_in_guesses_are_limited(world):
    c = client()
    for _ in range(10):
        c.post('/api/auth/sign-in', json={'email': 'admin@acme.io', 'password': 'nope'})
    assert c.post('/api/auth/sign-in', json={'email': 'admin@acme.io', 'password': 'correct horse battery'}).status_code == 429
