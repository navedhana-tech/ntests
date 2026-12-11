from conftest import make_user
from desktop import FakeDesktop


def test_seats_limit_members(world, db):
    acme = world['acme']
    r = world['staff'].http.patch(f'/api/admin/licences/{_licence(world, acme)}', json={'seats': 2})
    assert r.status_code == 200
    r = world['acme_admin'].http.post(f'/api/admin/orgs/{acme.id}/members', json={'email': 'three@acme.io', 'name': 'Three', 'role': 'client'})
    assert r.status_code == 409 and 'seats' in r.json()['detail']


def _licence(world, org) -> str:
    return world['staff'].http.get(f'/api/admin/orgs/{org.id}').json()['licences'][0]['id']


def test_org_keeps_an_admin(world):
    acme, admin = world['acme'], world['acme_admin']
    r = admin.http.patch(f'/api/admin/orgs/{acme.id}/members/{admin.id}', json={'role': 'client'})
    assert r.status_code == 409
    assert admin.http.delete(f'/api/admin/orgs/{acme.id}/members/{admin.id}').status_code == 409


def test_removing_a_member_signs_out_their_pcs(world):
    acme, dev = world['acme'], world['acme_dev']
    pc = FakeDesktop()
    pc.sign_in(dev, acme.id)
    assert world['acme_admin'].http.delete(f'/api/admin/orgs/{acme.id}/members/{dev.id}').status_code == 204
    assert pc.heartbeat().status_code == 401


def test_licences_are_platform_only(world):
    acme = world['acme']
    lic = _licence(world, acme)
    assert world['acme_admin'].http.patch(f'/api/admin/licences/{lic}', json={'seats': 500}).status_code == 403
    assert world['acme_admin'].http.post(f'/api/admin/licences/{lic}/revoke').status_code == 403
    r = world['staff'].http.patch(f'/api/admin/licences/{lic}', json={'extend_days': 30})
    assert r.status_code == 200
    r = world['staff'].http.post(f'/api/admin/licences/{lic}/revoke')
    assert r.json()['state'] == 'revoked'
    r = world['staff'].http.post('/api/admin/licences', json={'org_id': str(acme.id), 'plan': 'enterprise', 'seats': 50, 'days': 365})
    assert r.status_code == 201 and 'sso' in r.json()['features'] and r.json()['state'] == 'active'


def test_org_admin_cannot_suspend_but_can_turn_off_sync(world):
    acme = world['acme']
    assert world['acme_admin'].http.patch(f'/api/admin/orgs/{acme.id}', json={'status': 'suspended'}).status_code == 403
    r = world['acme_admin'].http.patch(f'/api/admin/orgs/{acme.id}', json={'results_sync': False})
    assert r.status_code == 200 and r.json()['results_sync'] is False
    pc = FakeDesktop()
    pc.sign_in(world['acme_dev'], acme.id)
    assert pc.http.get('/v1/config', headers=pc.auth()).json()['results_sync'] is False


def test_actions_land_in_the_audit_log(world):
    acme = world['acme']
    world['acme_admin'].http.post(f'/api/admin/orgs/{acme.id}/members', json={'email': 'qa@acme.io', 'name': 'QA', 'role': 'project_manager'})
    events = world['acme_admin'].http.get('/api/admin/audit').json()
    added = next(e for e in events if e['action'] == 'member.added')
    assert added['actor'] == 'admin@acme.io' and added['target'] == 'qa@acme.io' and added['org_name'] == 'Acme'
    # Platform-wide events (no org) are for staff only
    world['staff'].http.post('/api/admin/orgs', json={'name': 'Gamma'})
    assert not any(e['action'] == 'org.created' for e in world['acme_admin'].http.get('/api/admin/audit').json())
    assert any(e['action'] == 'org.created' for e in world['staff'].http.get('/api/admin/audit').json())


def test_overview_counts_only_what_you_can_see(world, db):
    pc = FakeDesktop()
    pc.sign_in(world['acme_dev'], world['acme'].id)
    pc.heartbeat()
    other = FakeDesktop()
    other.sign_in(world['beta_admin'], world['beta'].id)
    other.heartbeat(model_up=False, app_version='0.9.0')
    acme = world['acme_admin'].http.get('/api/admin/overview').json()
    assert acme['orgs'] == 1 and acme['devices'] == 1 and acme['model_down'] == 0 and acme['app_versions'] == [{'label': '1.0.0-rc.1', 'count': 1}]
    everyone = world['staff'].http.get('/api/admin/overview').json()
    assert everyone['devices'] == 2 and everyone['model_down'] == 1 and everyone['runs_24h'] == 8


def test_existing_account_joins_without_invite(world, db):
    make_user(db, 'free@agent.io', sign_in=False)
    r = world['acme_admin'].http.post(f'/api/admin/orgs/{world["acme"].id}/members', json={'email': 'free@agent.io', 'name': 'F', 'role': 'developer'})
    assert r.status_code == 201 and r.json()['invite_link'] is None


def test_device_filters(world):
    pc = FakeDesktop()
    pc.sign_in(world['acme_dev'], world['acme'].id)
    idle = FakeDesktop('IDLE')
    idle.sign_in(world['acme_dev'], world['acme'].id)
    pc.heartbeat()
    online = world['acme_admin'].http.get('/api/admin/devices?state=online').json()
    offline = world['acme_admin'].http.get('/api/admin/devices?state=offline').json()
    assert [d['name'] for d in online] == ['QA-LAPTOP'] and [d['name'] for d in offline] == ['IDLE']
