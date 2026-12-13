import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from desktop import FakeDesktop

from ntests_server.keys import unb64


def test_desktop_signs_in_and_gets_a_licence_it_can_check_offline(world):
    pc = FakeDesktop()
    pending = pc.start()
    assert pc.poll().json()['detail']['error'] == 'authorization_pending'
    shown = world['acme_dev'].http.get(f'/api/device/{pending["user_code"].lower()}')
    assert shown.json()['name'] == 'QA-LAPTOP'
    assert world['acme_dev'].http.post(f'/api/device/{pending["user_code"]}/approve', json={'org_id': str(world['acme'].id)}).status_code == 204
    tokens = pc.poll().json()
    assert tokens['org_id'] == str(world['acme'].id)
    pc.tokens = tokens
    assert pc.poll().json()['detail']['error'] == 'invalid_grant'  # a device code is good once

    config = pc.http.get('/v1/config', headers=pc.auth())
    assert config.status_code == 200
    key = pc.http.get('/v1/keys').json()['public_key']
    claims = jwt.decode(config.json()['licence'], Ed25519PublicKey.from_public_bytes(unb64(key)), algorithms=['EdDSA'])
    assert claims['plan'] == 'team' and claims['seats'] == 10 and claims['grace_days'] == 14 and claims['dev'] == tokens['device_id']
    assert config.json()['results_sync'] is True

    again = pc.http.get('/v1/config', headers={**pc.auth(), 'If-None-Match': config.headers['ETag']})
    assert again.status_code == 304


def test_only_members_can_approve_into_an_org(world):
    pc = FakeDesktop()
    pending = pc.start()
    r = world['beta_admin'].http.post(f'/api/device/{pending["user_code"]}/approve', json={'org_id': str(world['acme'].id)})
    assert r.status_code == 403


def test_denied_sign_in_tells_the_desktop(world):
    pc = FakeDesktop()
    pending = pc.start()
    world['acme_dev'].http.post(f'/api/device/{pending["user_code"]}/deny')
    assert pc.poll().json()['detail']['error'] == 'access_denied'


def test_heartbeat_takes_only_allow_listed_fields(world):
    pc = FakeDesktop()
    pc.sign_in(world['acme_dev'], world['acme'].id)
    assert pc.heartbeat().status_code == 204
    leaked = pc.heartbeat(last_url='https://intranet.acme.io/payroll')
    assert leaked.status_code == 422
    assert pc.heartbeat(app_version='1.0 /home/user/secret').status_code == 422
    assert pc.heartbeat(os='Windows https://intranet.acme.io/x').status_code == 422
    device = world['acme_admin'].http.get('/api/admin/devices').json()[0]
    assert device['online'] and device['app_version'] == '1.0.0-rc.1' and device['runs_24h'] == 4


def test_refresh_is_signed_by_the_device_and_good_once(world, db):
    pc = FakeDesktop()
    pc.sign_in(world['acme_dev'], world['acme'].id)
    first = pc.tokens['refresh_token']
    assert pc.refresh(key=Ed25519PrivateKey.generate()).status_code == 401  # a copied token on another PC is useless
    r = pc.refresh()
    assert r.status_code == 200
    pc.tokens = r.json()
    assert pc.heartbeat().status_code == 204
    # Retried at once (its answer lost on the network): answered again
    assert pc.refresh(token=first).status_code == 200
    # Used again later: a copy exists, so the device is signed out
    _age_refresh_tokens(db, minutes=5)
    assert pc.refresh(token=first).status_code == 401
    assert pc.heartbeat().status_code == 401


def _age_refresh_tokens(db, minutes: int) -> None:
    from datetime import timedelta

    from sqlalchemy import update

    from ntests_server.db import now
    from ntests_server.models import RefreshToken
    db.execute(update(RefreshToken).where(RefreshToken.used_at.is_not(None)).values(used_at=now() - timedelta(minutes=minutes)))
    db.commit()


def test_suspension_does_not_burn_the_refresh_token(world, db):
    pc = FakeDesktop()
    pc.sign_in(world['acme_dev'], world['acme'].id)
    org = f'/api/admin/orgs/{world["acme"].id}'
    world['staff'].http.patch(org, json={'status': 'suspended'})
    assert pc.refresh().status_code == 403
    _age_refresh_tokens(db, minutes=60)
    world['staff'].http.patch(org, json={'status': 'active'})
    assert pc.refresh().status_code == 200


def test_removed_member_cannot_finish_a_sign_in(world):
    pc = FakeDesktop()
    pending = pc.start()
    world['acme_dev'].http.post(f'/api/device/{pending["user_code"]}/approve', json={'org_id': str(world['acme'].id)})
    world['acme_admin'].http.delete(f'/api/admin/orgs/{world["acme"].id}/members/{world["acme_dev"].id}')
    assert pc.poll().json()['detail']['error'] == 'access_denied'


def test_absurd_timestamp_is_refused_not_crashed(world):
    pc = FakeDesktop()
    pc.sign_in(world['acme_dev'], world['acme'].id)
    r = pc.http.post('/v1/device/refresh', json={'refresh_token': pc.tokens['refresh_token'], 'timestamp': 10**400, 'signature': 'x'})
    assert r.status_code == 422


def test_revoked_device_and_suspended_org_are_cut_off(world):
    pc = FakeDesktop()
    pc.sign_in(world['acme_dev'], world['acme'].id)
    device_id = pc.tokens['device_id']
    assert world['acme_admin'].http.post(f'/api/admin/devices/{device_id}/revoke').status_code == 200
    assert pc.http.get('/v1/config', headers=pc.auth()).status_code == 401
    assert pc.refresh().status_code == 401

    pc2 = FakeDesktop()
    pc2.sign_in(world['acme_dev'], world['acme'].id)
    world['staff'].http.patch(f'/api/admin/orgs/{world["acme"].id}', json={'status': 'suspended'})
    assert pc2.http.get('/v1/config', headers=pc2.auth()).status_code == 403


def test_old_contract_is_told_to_update(world):
    pc = FakeDesktop()
    pc.sign_in(world['acme_dev'], world['acme'].id)
    r = pc.http.get('/v1/config', headers={**pc.auth(), 'X-Ntests-Contract': '7'})
    assert r.status_code == 426


def test_no_licence_means_no_features(world, db):
    from conftest import make_org, make_user
    org = make_org(db, 'Unpaid', seats=None)
    person = make_user(db, 'u@unpaid.io', orgs={org.id: 'admin'})
    pc = FakeDesktop()
    pc.sign_in(person, org.id)
    config = pc.http.get('/v1/config', headers=pc.auth()).json()
    claims = jwt.decode(config['licence'], options={'verify_signature': False})
    assert claims['plan'] is None and claims['features'] == [] and config['results_sync'] is False


def test_bad_public_key_is_refused(world):
    pc = FakeDesktop()
    r = pc.http.post('/v1/device/authorize', json={'name': 'x', 'os': 'y', 'public_key': 'not-a-key'})
    assert r.status_code == 400


def test_the_app_can_sign_its_own_pc_out(world):
    pc = FakeDesktop()
    pc.sign_in(world['acme_dev'], world['acme'].id)
    assert pc.http.post('/v1/device/sign-out', headers=pc.auth()).status_code == 204
    assert pc.heartbeat().status_code == 401
    assert pc.refresh().status_code == 401
