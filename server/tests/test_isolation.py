"""An org admin must never see or change another org. Every admin route is called as Acme's admin with Beta's ids;
a route added later without a case here fails test_every_admin_route_is_covered."""

from desktop import FakeDesktop

from ntests_server.main import create_app

CASES = {
    ('GET', '/api/admin/orgs/{org_id}'),
    ('PATCH', '/api/admin/orgs/{org_id}'),
    ('DELETE', '/api/admin/orgs/{org_id}'),
    ('POST', '/api/admin/orgs/{org_id}/members'),
    ('PATCH', '/api/admin/orgs/{org_id}/members/{user_id}'),
    ('DELETE', '/api/admin/orgs/{org_id}/members/{user_id}'),
    ('PATCH', '/api/admin/licences/{licence_id}'),
    ('POST', '/api/admin/licences/{licence_id}/revoke'),
    ('GET', '/api/admin/devices/{device_id}'),
    ('PATCH', '/api/admin/devices/{device_id}'),
    ('POST', '/api/admin/devices/{device_id}/revoke'),
    ('PATCH', '/api/admin/users/{user_id}'),
    ('POST', '/api/admin/users/{user_id}/reset-link'),
}
LISTS = {'/api/admin/orgs', '/api/admin/users', '/api/admin/licences', '/api/admin/devices', '/api/admin/audit', '/api/admin/overview'}
CREATES = {('POST', '/api/admin/orgs'), ('POST', '/api/admin/licences')}

BODIES = {
    'PATCH /api/admin/orgs/{org_id}': {'name': 'Pwned'},
    'POST /api/admin/orgs/{org_id}/members': {'email': 'x@x.io', 'name': 'x', 'role': 'admin'},
    'PATCH /api/admin/orgs/{org_id}/members/{user_id}': {'role': 'client'},
    'PATCH /api/admin/licences/{licence_id}': {'seats': 1},
    'PATCH /api/admin/devices/{device_id}': {'update_channel': 'beta'},
    'PATCH /api/admin/users/{user_id}': {'status': 'suspended'},
}


def test_every_admin_route_is_covered():
    paths = create_app().openapi()['paths']
    routes = {(m.upper(), p) for p, ops in paths.items() if p.startswith('/api/admin') for m in ops}
    assert routes == CASES | {('GET', p) for p in LISTS} | CREATES


def test_org_admin_cannot_reach_another_org(world, db):
    from ntests_server.licences import active
    beta, acme_admin, beta_admin = world['beta'], world['acme_admin'], world['beta_admin']
    pc = FakeDesktop('BETA-PC')
    pc.sign_in(beta_admin, beta.id)
    ids = {'org_id': beta.id, 'user_id': beta_admin.id, 'licence_id': active(db, beta.id).id, 'device_id': pc.tokens['device_id']}
    for method, path in sorted(CASES):
        url = path.format(**ids)
        r = acme_admin.http.request(method, url, json=BODIES.get(f'{method} {path}'))
        assert r.status_code in (403, 404), f'{method} {url} gave {r.status_code}: {r.text}'

    for path in LISTS:
        body = acme_admin.http.get(path).text
        assert 'Beta' not in body and 'BETA-PC' not in body and 'admin@beta.io' not in body, path
    for method, path in CREATES:
        assert acme_admin.http.request(method, path, json={'name': 'X', 'org_id': str(beta.id), 'plan': 'team', 'seats': 1, 'days': 1}).status_code == 403

    # Nothing changed for Beta
    after = beta_admin.http.get(f'/api/admin/orgs/{beta.id}').json()
    assert after['org']['name'] == 'Beta Corp' and after['members'][0]['role'] == 'admin'
    assert beta_admin.http.get(f'/api/admin/devices/{pc.tokens["device_id"]}').json()['device']['revoked_at'] is None


def test_platform_admin_sees_everyone(world):
    names = {o['name'] for o in world['staff'].http.get('/api/admin/orgs').json()}
    assert names == {'Acme', 'Beta Corp'}
