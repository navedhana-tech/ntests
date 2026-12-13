"""Signing the app in to an ntests server, against a small stand-in for the server that speaks the same contract
(packages/contracts/openapi.json). The real server's own tests cover its side."""

import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from ntests import Error, account, secrets
from ntests.store import Store


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def jwt(key: Ed25519PrivateKey, claims: dict) -> str:
    head = b64(json.dumps({'alg': 'EdDSA', 'typ': 'JWT'}).encode())
    body = b64(json.dumps(claims).encode())
    return f'{head}.{body}.{b64(key.sign(f"{head}.{body}".encode()))}'


class FakeServer:
    """Answers like server/ntests_server/api/device.py, and records what the app sent."""

    def __init__(self):
        self.key = Ed25519PrivateKey.generate()
        self.public = b64(self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))
        self.approved = False
        self.heartbeats: list[dict] = []
        self.refreshes: list[dict] = []
        self.signed_out = False
        self.revoked = False
        self.token_fails = 0
        self.device_public = ''
        self.licence_exp = time.time() + 30 * 86400
        self.sign_with: Ed25519PrivateKey | None = None
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, status: int, body=None, headers=()):
                data = b'' if body is None else json.dumps(body).encode()
                self.send_response(status)
                self.send_header('Content-Type', 'application/json')
                for k, v in headers:
                    self.send_header(k, v)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def body(self) -> dict:
                return json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or b'{}')

            def authed(self) -> bool:
                if fake.revoked or self.headers.get('Authorization') != 'Bearer access-1':
                    self.reply(401, {'detail': 'Sign in again'})
                    return False
                return True

            def do_GET(self):
                if self.path == '/v1/keys':
                    return self.reply(200, {'kid': 'k', 'public_key': fake.public, 'algorithm': 'Ed25519', 'contract': 1})
                if self.path == '/v1/config' and self.authed():
                    if self.headers.get('If-None-Match') == '"e1"':
                        return self.reply(304, None, [('ETag', '"e1"')])
                    claims = {'iss': 'ntests', 'typ': 'licence', 'org': 'org-1', 'dev': 'dev-1', 'plan': 'team', 'seats': 5, 'features': ['web_testing', 'results_sync'],
                              'grace_days': 14, 'exp': fake.licence_exp, 'iat': time.time()}
                    return self.reply(200, {'licence': jwt(fake.sign_with or fake.key, claims), 'flags': {'beta_ui': True}, 'results_sync': True,
                                            'update_channel': 'stable', 'heartbeat_seconds': 900, 'contract': 1}, [('ETag', '"e1"')])
                return None

            def do_POST(self):
                body = self.body()
                if self.path == '/v1/device/authorize':
                    fake.device_public = body['public_key']
                    return self.reply(200, {'device_code': 'secret-code', 'user_code': 'ABCD-EFGH', 'verification_uri': 'https://srv.test/device',
                                            'expires_in': 600, 'interval': 5})
                if self.path == '/v1/device/token':
                    if fake.token_fails:
                        fake.token_fails -= 1
                        return self.reply(502, None)
                    if not fake.approved:
                        return self.reply(400, {'detail': {'error': 'authorization_pending', 'interval': 5}})
                    return self.reply(200, {'device_id': 'dev-1', 'org_id': 'org-1', 'access_token': 'access-1', 'refresh_token': 'refresh-1',
                                            'expires_in': 3600})
                if self.path == '/v1/device/refresh':
                    fake.refreshes.append(body)
                    if fake.revoked:
                        return self.reply(401, {'detail': 'Sign in again'})
                    Ed25519PublicKey.from_public_bytes(unb64(fake.device_public)).verify(
                        unb64(body['signature']), f"ntests-refresh|{body['refresh_token']}|{body['timestamp']}".encode())
                    return self.reply(200, {'device_id': 'dev-1', 'org_id': 'org-1', 'access_token': 'access-1', 'refresh_token': 'refresh-2',
                                            'expires_in': 3600})
                if self.path == '/v1/devices/heartbeat' and self.authed():
                    fake.heartbeats.append(body)
                    return self.reply(204)
                if self.path == '/v1/device/sign-out' and self.authed():
                    fake.signed_out = True
                    return self.reply(204)
                return None

        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.httpd.server_address[1]}'
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv('NTESTS_HOME', str(tmp_path))
    keychain: dict[str, str] = {}
    monkeypatch.setattr(secrets, '_set', lambda user, value: keychain.__setitem__(user, value))
    monkeypatch.setattr(secrets, '_get', lambda user: keychain.get(user))
    monkeypatch.setattr(secrets, '_delete', lambda user: keychain.pop(user, None))
    monkeypatch.setattr(account.health, 'model_answers', lambda _url: True)
    account._access.clear()
    account._pending.clear()
    yield tmp_path, keychain
    account._access.clear()
    account._pending.clear()


@pytest.fixture
def server():
    s = FakeServer()
    yield s
    s.httpd.shutdown()


def signed_in(server: FakeServer) -> None:
    account.start_sign_in(server.url, name='QA-LAPTOP')
    server.approved = True
    assert account.finish_sign_in() == {'status': 'signed_in'}


def test_not_signed_in_does_nothing(home):
    s = account.status()
    assert s['signedIn'] is False and s['licence']['state'] == 'none'
    assert account.sync_now()['signedIn'] is False


def test_sign_in_flow_keeps_secrets_in_the_keychain_only(home, server):
    tmp, keychain = home
    started = account.start_sign_in(server.url, name='QA/LAPTOP: C:\\Users\\me')
    assert started['userCode'] == 'ABCD-EFGH' and started['verificationUri'] == 'https://srv.test/device?code=ABCD-EFGH'
    assert account.finish_sign_in() == {'status': 'pending'}
    server.approved = True
    assert account.finish_sign_in() == {'status': 'signed_in'}

    s = account.status()
    assert s['signedIn'] and s['licence']['state'] == 'active' and s['licence']['plan'] == 'team' and s['resultsSync'] is True
    saved = (tmp / 'account.json').read_text()
    assert 'refresh-1' not in saved and 'access-1' not in saved and 'secret-code' not in saved
    assert set(keychain) == {'~account:device key', '~account:refresh token', '~account:server key'}
    assert 'server_key' not in saved, 'the pinned key is kept where a user cannot swap it'
    assert server.heartbeats, 'signing in syncs at once'


def test_heartbeat_carries_only_the_allowed_fields(home, server, tmp_path):
    signed_in(server)
    allowed = {'app_version', 'engine_version', 'agents_version', 'os', 'model_up', 'disk_free_gb', 'runs_24h', 'failed_runs_24h', 'projects'}
    beat = server.heartbeats[-1]
    assert set(beat) == allowed
    text = json.dumps(beat)
    assert '/' not in text and '\\\\' not in text and 'http' not in text
    assert beat['model_up'] is True and beat['projects'] == 0


def test_runs_are_counted(home, server):
    from ntests import api
    project = api.dispatch('create_project', {'input': {'name': 'Shop', 'url': 'https://shop.test/', 'environment': 'staging', 'allowForms': False}})
    store = Store.open_default()
    try:
        from ntests.models import Run
        from ntests.store import now
        store.insert_run(Run('r1', project['id'], 'completed', 1, 1, True, False, False, now(), ''))
        store.insert_run(Run('r2', project['id'], 'failed', 1, 1, True, False, False, now(), ''))
        body = account.heartbeat_body(store)
    finally:
        store.close()
    assert body['runs_24h'] == 2 and body['failed_runs_24h'] == 1 and body['projects'] == 1


def test_unchanged_config_costs_one_304(home, server):
    signed_in(server)
    before = account._state()['licence']
    account.sync_now()
    assert account._state()['licence'] == before and account._state()['etag'] == '"e1"'


def test_refresh_is_signed_by_this_pc(home, server):
    signed_in(server)
    account._access.clear()  # the hour is up
    account.sync_now()
    assert server.refreshes and server.refreshes[-1]['refresh_token'] == 'refresh-1'
    assert secrets.read('~account', 'refresh token') == 'refresh-2'


def test_licence_signed_by_another_key_is_refused(home, server):
    signed_in(server)
    server.sign_with = Ed25519PrivateKey.generate()
    account._save({**account._state(), 'etag': None})  # so the server sends a new config rather than "unchanged"
    with pytest.raises(Error, match='not signed by the key pinned'):
        account.sync_now()
    assert account.status()['licence']['state'] == 'active', 'the good licence from before is kept'


def test_offline_grace_then_expiry(home, server):
    server.licence_exp = time.time() + 60
    signed_in(server)
    state = account._state()
    assert account.licence_state(state)['state'] == 'active'
    assert account.licence_state(state, at=time.time() + 5 * 86400)['state'] == 'grace'
    late = account.licence_state(state, at=time.time() + 15 * 86400)
    assert late['state'] == 'expired' and late['features'] == []


def test_server_unreachable_keeps_the_licence(home, server):
    signed_in(server)
    server.httpd.shutdown()
    server.httpd.server_close()
    account._access.clear()
    with pytest.raises(Error):
        account.sync_now()
    s = account.status()
    assert s['signedIn'] and s['licence']['state'] == 'active' and s['lastError']


def test_signed_out_by_an_admin(home, server):
    _tmp, keychain = home
    signed_in(server)
    server.revoked = True
    account._access.clear()
    account.sync_now()
    s = account.status()
    assert not s['signedIn'] and 'signed out by the server' in s['signedOut']
    assert keychain == {}


def test_sign_out_tells_the_server_and_forgets(home, server):
    tmp, keychain = home
    signed_in(server)
    account.sign_out()
    assert server.signed_out and keychain == {} and not (tmp / 'account.json').exists()


def test_plain_http_only_to_this_pc(home):
    with pytest.raises(Error, match='https'):
        account.check_server('http://ntests.example.com')
    assert account.check_server(' https://ntests.example.com/ ') == 'https://ntests.example.com'
    assert account.check_server('http://localhost:8090') == 'http://localhost:8090'
    with pytest.raises(Error):
        account.check_server('https://ntests.example.com/?x=1')


def test_a_server_blip_while_waiting_keeps_the_code(home, server):
    account.start_sign_in(server.url)
    server.approved, server.token_fails = True, 1
    assert account.finish_sign_in() == {'status': 'pending'}
    assert account.status()['pending']['verificationUri'] == 'https://srv.test/device?code=ABCD-EFGH'
    assert account.finish_sign_in() == {'status': 'signed_in'}


def test_cancel_drops_the_code(home, server):
    account.start_sign_in(server.url)
    account.cancel_sign_in()
    server.approved = True
    assert account.finish_sign_in() == {'status': 'none'} and account.status()['pending'] is None


def test_a_licence_copied_from_another_pc_does_not_count(home, server):
    signed_in(server)
    account._save({**account._state(), 'device_id': 'dev-2'})
    assert account.status()['licence']['state'] == 'none'


def test_a_refused_sync_is_shown(home, server):
    signed_in(server)
    server.sign_with = Ed25519PrivateKey.generate()
    account._save({**account._state(), 'etag': None})
    with pytest.raises(Error):
        account.sync_now()
    assert 'not signed' in account.status()['lastError']


def test_a_sync_after_sign_out_leaves_no_file(home, server):
    tmp, _ = home
    signed_in(server)
    device = account._state()['device_id']
    account.sign_out()
    account._note(device, last_sync='now')
    assert not (tmp / 'account.json').exists()


def test_commands_are_offered_to_the_screens(home):
    from ntests import api
    assert api.dispatch('account_status', {})['signedIn'] is False


def test_the_screens_can_start_a_sign_in(home, server):
    from ntests import api
    assert api.dispatch('account_start_sign_in', {'server': server.url})['userCode'] == 'ABCD-EFGH'
