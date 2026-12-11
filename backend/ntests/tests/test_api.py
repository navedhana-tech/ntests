"""The commands the screens call, by name with JSON arguments, and the HTTP server that carries them (ported from the Rust
tests of api.rs and serve.rs)."""

import http.client
import json
import sys

import pytest

from ntests import Error, __version__, api, paths
from ntests.models import Run
from ntests.runner import Ended
from ntests.server import Backend, new_token
from ntests.store import now


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv('NTESTS_HOME', str(tmp_path))
    return tmp_path


def _project(name='Shop'):
    return api.dispatch('create_project', {'input': {'name': name, 'url': 'https://shop.test/', 'environment': 'staging', 'allowForms': False}})


def test_commands_answer_json_and_refuse_what_is_wrong(home):
    shop = _project()
    assert shop['name'] == 'Shop' and shop['allowForms'] is False and shop['fieldValues'] == {}
    summaries = api.dispatch('list_projects', {})
    assert summaries[0]['project']['id'] == shop['id'] and summaries[0]['overview'] is None and summaries[0]['openFindings'] == 0
    assert api.dispatch('understanding', {'projectId': shop['id']}) is None
    assert api.dispatch('list_runs', {}) == [] and api.dispatch('notifications', {}) == []
    settings = api.dispatch('get_settings', {})
    settings['defaultVisits'] = 4
    assert api.dispatch('save_settings', {'settings': settings})['defaultVisits'] == 4
    assert api.dispatch('about', {})['version'] == __version__
    assert [a['id'] for a in api.dispatch('list_agents', {'quick': True})][:4] == ['learning', 'functional', 'api', 'playwright']
    assert 'learning' in api.dispatch('set_agent_enabled', {'id': 'learning', 'enabled': False})[0]['id']
    assert api.dispatch('get_settings', {})['disabledAgents'] == ['learning']

    with pytest.raises(Error) as e:
        api.dispatch('no_such_thing', {})
    assert e.value.code == 'not_found'
    with pytest.raises(Error, match='Missing input'):
        api.dispatch('create_project', {})
    with pytest.raises(Error, match='wrong type'):
        api.dispatch('get_project', {'id': 5})
    with pytest.raises(Error, match='wrong type'):
        api.dispatch('create_project', {'input': {'name': 1, 'url': 'x', 'environment': 'local', 'allowForms': False}})
    with pytest.raises(Error) as e:
        api.dispatch('get_project', {'id': 'nope'})
    assert e.value.code == 'not_found'

    plan = api.dispatch('save_plan', {'plan': {'projectId': shop['id'], 'name': 'Nightly', 'steps': [{'visits': 1, 'actions': 5}]}})
    assert api.dispatch('list_plans', {'projectId': shop['id']})[0]['id'] == plan['id'] and plan['stopOnFailure'] is True
    assert [p['id'] for p in api.dispatch('list_plans', {})] == [plan['id']]  # every client's, for the Floor's coming up
    api.dispatch('delete_plan', {'id': plan['id']})
    shared = api.dispatch('export_projects', {})
    api.dispatch('delete_project', {'id': shop['id'], 'forgetSite': True})
    assert api.dispatch('import_projects', {'text': shared}) == 1


def test_a_risky_action_is_answered_only_while_the_agent_asks_it_by_its_id(home):
    shop = _project()
    approvals = paths.project_dir(shop['id']) / 'approvals'
    approvals.mkdir(parents=True)
    (approvals / 'ab12.json').write_text('{"id": "ab12", "action": "delete"}', encoding='utf-8')
    for bad in ('', '../ab12', 'ab12/../x', 'zz', 'cd34'):
        with pytest.raises(Error):
            api.dispatch('answer_approval', {'projectId': shop['id'], 'id': bad, 'allowed': True})
    assert len(api.dispatch('pending_approvals', {'projectId': shop['id']})) == 1
    api.dispatch('answer_approval', {'projectId': shop['id'], 'id': 'ab12', 'allowed': False})
    assert (approvals / 'ab12.answer').read_text() == 'no'


def test_a_run_shows_its_lines_events_and_group(home):
    shop = _project()
    log = home / 'r1.log'
    log.write_bytes(b'=== Run 1: https://shop.test/ (up to 5 actions) ===\r\n  Trying [3] Save\n')
    from ntests.store import Store
    store = Store(paths.app_db())
    store.insert_run(Run(id='r1', project_id=shop['id'], group_id='r1', status='completed', visits=1, actions=5, headless=True,
                         allow_forms=False, vision=False, started_at=now(), log_path=str(log)))
    store.close()
    detail = api.dispatch('get_run', {'runId': 'r1'})
    assert detail['lines'] == ['=== Run 1: https://shop.test/ (up to 5 actions) ===', '  Trying [3] Save']
    assert [e['kind'] for e in detail['events']] == ['visit', 'flow_started'] and detail['events'][1]['importance'] == 3
    assert [r['id'] for r in detail['group']] == ['r1'] and detail['plan'] is None


@pytest.mark.skipif(sys.platform != 'win32', reason='uses the Windows Credential Manager')
def test_a_login_is_kept_in_the_keychain_and_only_its_keyword_in_the_project(home):
    shop = _project()
    project = api.dispatch('save_login', {'projectId': shop['id'], 'keyword': ' Password ', 'value': 's3cret'})
    try:
        assert project['logins'] == ['password'] and 's3cret' not in json.dumps(project)
    finally:
        assert api.dispatch('remove_login', {'projectId': shop['id'], 'keyword': 'password'})['logins'] == []


def test_a_test_inbox_and_an_authenticator_secret_reach_the_agents_but_only_their_presence_the_screens(home):
    from ntests import runner
    from ntests.store import Store
    shop = _project()
    try:
        saved = api.dispatch('save_test_data', {'projectId': shop['id'], 'imapHost': 'imap.mail.test', 'imapUser': 'qa@shop.test',
                                                'imapPassword': 'inbox-pass', 'totpSecret': 'jbsw y3dp ehpk 3pxp'})
        assert saved == {'imapHost': 'imap.mail.test', 'imapUser': 'qa@shop.test', 'imapPort': 993, 'hasImapPassword': True, 'hasTotpSecret': True}
        assert 'inbox-pass' not in json.dumps(saved) and 'JBSW' not in json.dumps(saved)
        store = Store.open_default()
        try:
            env = runner.test_data_env(store, store.project(shop['id']))
        finally:
            store.close()
        assert env == {'NTESTS_IMAP_HOST': 'imap.mail.test', 'NTESTS_IMAP_USER': 'qa@shop.test', 'NTESTS_IMAP_PORT': '993',
                       'NTESTS_IMAP_PASSWORD': 'inbox-pass', 'NTESTS_TOTP_SECRET': 'JBSWY3DPEHPK3PXP'}
        with pytest.raises(Error):
            api.dispatch('save_test_data', {'projectId': shop['id'], 'totpSecret': 'not base32!'})
        assert api.dispatch('save_test_data', {'projectId': shop['id'], 'totpSecret': ''})['hasTotpSecret'] is False
    finally:
        api.dispatch('save_test_data', {'projectId': shop['id'], 'imapPassword': '', 'totpSecret': ''})


def test_tokens_are_random():
    assert len(new_token()) == 32 and new_token() != new_token()


def _ask(backend, method, path, body=None, headers=None):
    connection = http.client.HTTPConnection('127.0.0.1', backend.port, timeout=10)
    connection.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers or {})
    response = connection.getresponse()
    data = response.read()
    connection.close()
    return response.status, dict(response.getheaders()), data


def test_the_server_answers_only_with_its_token_from_an_allowed_origin_and_serves_the_screens(home):
    screens = home / 'dist'
    (screens / 'assets').mkdir(parents=True)
    (screens / 'index.html').write_text('<!doctype html><title>ntests</title>', encoding='utf-8')
    (screens / 'assets' / 'app.js').write_text('console.log(1)', encoding='utf-8')
    (home / 'secret.txt').write_text('no', encoding='utf-8')
    backend = Backend(0, allowed=['http://localhost:1420'], screens=screens)
    backend.start(scheduler=False)
    try:
        token = {'X-Ntests': backend.token}
        assert _ask(backend, 'POST', '/api/about', {})[0] == 401
        status, _, body = _ask(backend, 'POST', '/api/about', {}, token)
        assert status == 200 and json.loads(body)['ok']['version'] == __version__
        status, _, body = _ask(backend, 'POST', '/api/get_project', {'id': 'nope'}, token)
        assert status == 404 and json.loads(body)['error']['code'] == 'not_found'
        assert _ask(backend, 'POST', '/api/about', {}, {**token, 'Origin': 'https://evil.test'})[0] == 403
        status, headers, _ = _ask(backend, 'OPTIONS', '/api/about', headers={'Origin': 'http://localhost:1420'})
        assert status == 204 and headers['Access-Control-Allow-Origin'] == 'http://localhost:1420'
        assert _ask(backend, 'POST', '/api/about', {}, {**token, 'Origin': backend.url})[0] == 200, 'its own screens may call it'

        status, headers, body = _ask(backend, 'GET', '/assets/app.js')
        assert status == 200 and headers['Content-Type'] == 'text/javascript' and body == b'console.log(1)'
        assert b'<title>ntests</title>' in _ask(backend, 'GET', '/projects/p1')[2], "the app's own routes get its page"
        assert _ask(backend, 'GET', '/../secret.txt')[2] != b'no' and b'<title>' in _ask(backend, 'GET', '/%2e%2e/secret.txt')[2]

        # Run updates reach a page listening on the event stream
        connection = http.client.HTTPConnection('127.0.0.1', backend.port, timeout=10)
        connection.request('GET', f'/api/events?token={backend.token}')
        stream = connection.getresponse()
        assert stream.status == 200 and stream.getheader('Content-Type') == 'text/event-stream'
        import time
        time.sleep(0.2)
        backend.publish(Ended(Run(id='r9', project_id='p', status='completed', visits=1, actions=1, headless=True,
                                  allow_forms=False, vision=False, started_at='t', log_path='x')))
        line = stream.fp.readline().decode()
        assert line.startswith('data: ') and json.loads(line[6:])['type'] == 'Ended' and json.loads(line[6:])['run']['id'] == 'r9'
        connection.close()
    finally:
        backend.stop()


def test_judge_build_needs_results_and_a_name(home):
    shop = _project()
    with pytest.raises(Error, match='No results for build 42'):
        api.dispatch('judge_build', {'projectId': shop['id'], 'build': '42'})
    with pytest.raises(Error, match='Name the build'):
        api.dispatch('judge_build', {'projectId': shop['id'], 'build': ' '})


@pytest.fixture
def keychain(monkeypatch):
    """A dict in place of the OS keychain."""
    from ntests import secrets
    kept: dict[str, str] = {}
    monkeypatch.setattr(secrets, '_set', lambda user, value: kept.__setitem__(user, value))
    monkeypatch.setattr(secrets, '_get', lambda user: kept.get(user))
    monkeypatch.setattr(secrets, '_delete', lambda user: kept.pop(user, None))
    return kept


def test_a_changed_screenshot_is_approved_or_rejected(home):
    shop = _project()
    folder = paths.project_dir(shop['id']) / 'baselines' / 'desktop'
    folder.mkdir(parents=True)
    for which in ('approved', 'candidate'):
        (folder / f'cart.{which}.png').write_bytes(which.encode())
    (folder.parent / 'index.json').write_text(json.dumps({'desktop/cart': {'approved': {}, 'candidate': {'change': 0.05, 'build': '7'}}}))
    waiting = api.dispatch('baselines', {'projectId': shop['id']})
    assert [(w['key'], w['page'], w['change']) for w in waiting] == [('desktop/cart', 'cart', 0.05)] and waiting[0]['candidate']
    api.dispatch('decide_baseline', {'projectId': shop['id'], 'key': 'desktop/cart', 'allowed': True, 'note': 'Dana'})
    assert (folder / 'cart.approved.png').read_bytes() == b'candidate' and not (folder / 'cart.candidate.png').exists()
    assert api.dispatch('baselines', {'projectId': shop['id']}) == []
    with pytest.raises(Error, match='no longer waiting'):
        api.dispatch('decide_baseline', {'projectId': shop['id'], 'key': '../../x', 'allowed': True})


def test_a_bug_goes_to_the_tracker_once(home, keychain, monkeypatch):
    from ntests import outside
    shop = _project()
    with pytest.raises(Error, match='issue tracker first'):
        api.dispatch('send_issue', {'projectId': shop['id'], 'findingId': 'f1', 'note': 'Cart broken', 'text': 'Steps'})
    with pytest.raises(Error, match='owner/name'):
        api.dispatch('save_issue_tracker', {'projectId': shop['id'], 'kind': 'github', 'repo': 'nope'})
    saved = api.dispatch('save_issue_tracker', {'projectId': shop['id'], 'kind': 'github', 'repo': 'acme/shop', 'value': 'tok'})
    assert saved['hasToken'] and 'tok' not in json.dumps(saved)
    posted = []
    monkeypatch.setattr(outside, '_post', lambda url, body, headers: posted.append((url, body, headers)) or {'html_url': 'https://github.com/acme/shop/issues/3', 'number': 3})
    issue = api.dispatch('send_issue', {'projectId': shop['id'], 'findingId': 'f1', 'note': 'Cart broken', 'text': 'Steps'})
    again = api.dispatch('send_issue', {'projectId': shop['id'], 'findingId': 'f1', 'note': 'Cart broken', 'text': 'Steps'})
    assert issue['key'] == '#3' and again == issue and len(posted) == 1
    assert posted[0][0] == 'https://api.github.com/repos/acme/shop/issues' and posted[0][2]['Authorization'] == 'Bearer tok'


def test_a_run_signed_in_as_a_role_uses_its_login(home, keychain):
    from ntests import outside, runner
    from ntests.store import Store
    shop = _project()
    api.dispatch('save_role_login', {'projectId': shop['id'], 'role': 'Viewer', 'keyword': 'email', 'value': 'v@shop.test'})
    api.dispatch('save_role_login', {'projectId': shop['id'], 'role': 'viewer', 'keyword': 'password', 'value': 'pw'})
    assert api.dispatch('roles', {'projectId': shop['id']})['roles'] == {'viewer': ['email', 'password']}
    store = Store.open_default()
    project = store.project(shop['id'])
    store.close()
    assert runner._login_env(project, 'viewer') == {'QA_LOGIN_USERNAME': 'v@shop.test', 'QA_LOGIN_PASSWORD': 'pw'}
    assert runner._login_env(project) == {}
    with pytest.raises(Error, match='No login is saved for the role admin'):
        outside.role_logins(project, 'admin')
    assert api.dispatch('remove_role', {'projectId': shop['id'], 'role': 'viewer'}) == {} and keychain == {}
