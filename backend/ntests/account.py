"""Signing the app in to an ntests server, and what it tells that server. Optional: with no server set, nothing here runs
and the app works exactly as before. See docs/SERVER.md.

What goes up is only a heartbeat of named numbers and versions (`heartbeat_body`): never a web address, page text, test
data, a login or a file path. What comes down is a licence signed by the server, checked here with the server's public
key, which is pinned at sign-in so a server swapped in later can't hand out its own.

Where things are kept:
- `<data>/account.json`: the server address, this PC's device and org ids, the pinned key, the last licence and config.
- The OS keychain (secrets.py): the device's private key and the refresh token. Never written to a file.
- Memory only: the access token (an hour) and a sign-in's device code (ten minutes).

Sign-in is the OAuth device flow: `start_sign_in` gives a code the person approves on the website, and the screens call
`finish_sign_in` every few seconds until it says signed_in, denied or expired.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import platform
import re
import shutil
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from typing import Any

from ntests import Error, __version__, health, paths, secrets
from ntests.store import Store

CONTRACT = 1
HEARTBEAT_SECONDS = 900
TIMEOUT = 15
# The keychain entries, kept like a project's logins under an id no project has
_KEYCHAIN = '~account'
_DEVICE_KEY, _REFRESH = 'device key', 'refresh token'

_lock = threading.RLock()
_pending: dict[str, Any] = {}  # the sign-in being approved: device_code, user_code, server, expires_at, interval
_access: dict[str, Any] = {}  # token, expires_at (monotonic)


# --- where things are kept ---------------------------------------------------------------------------------------------

def _state_file():
    return paths.data_dir() / 'account.json'


def _state() -> dict[str, Any]:
    try:
        data = json.loads(_state_file().read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(state: dict[str, Any]) -> None:
    f = _state_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix('.tmp')
    tmp.write_text(json.dumps(state, indent=2), encoding='utf-8')
    os.replace(tmp, f)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def _device_key(create: bool):
    """This PC's Ed25519 key from the keychain; made on first sign-in."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    saved = secrets.read(_KEYCHAIN, _DEVICE_KEY)
    if saved:
        return Ed25519PrivateKey.from_private_bytes(_unb64(saved))
    if not create:
        return None
    from cryptography.hazmat.primitives import serialization
    key = Ed25519PrivateKey.generate()
    raw = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    secrets.save(_KEYCHAIN, _DEVICE_KEY, _b64(raw))
    return key


def _public(key) -> str:
    from cryptography.hazmat.primitives import serialization
    return _b64(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))


# --- talking to the server ---------------------------------------------------------------------------------------------

def check_server(url: str) -> str:
    """The server address, cleaned; https only, except on this PC for development."""
    url = url.strip().rstrip('/')
    host = paths.host_of(url)
    if not host or not url.startswith(('https://', 'http://')):
        raise Error('invalid', 'Enter the server address, like https://ntests.example.com')
    if url.startswith('http://') and host not in ('localhost', '127.0.0.1', '::1'):
        raise Error('invalid', 'The server address must start with https:// (plain http only works for a server on this PC)')
    return url


class _Http(Exception):
    def __init__(self, status: int, body: Any):
        super().__init__(f'HTTP {status}')
        self.status, self.body = status, body


def _call(server: str, method: str, path: str, body: Any = None, token: str | None = None, etag: str | None = None) -> tuple[int, Any, dict]:
    request = urllib.request.Request(f'{server}{path}', method=method, data=None if body is None else json.dumps(body).encode())
    request.add_header('Accept', 'application/json')
    request.add_header('X-Ntests-Contract', str(CONTRACT))
    request.add_header('User-Agent', f'ntests/{__version__}')
    if body is not None:
        request.add_header('Content-Type', 'application/json')
    if token:
        request.add_header('Authorization', f'Bearer {token}')
    if etag:
        request.add_header('If-None-Match', etag)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None, dict(response.headers)
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return 304, None, dict(e.headers)
        try:
            data = json.loads(e.read() or b'null')
        except ValueError:
            data = None
        raise _Http(e.code, data) from e
    except (OSError, ValueError) as e:
        raise Error('not_ready', f'Could not reach the server: {e}') from e


def _detail(e: _Http) -> str:
    d = e.body.get('detail') if isinstance(e.body, dict) else None
    if isinstance(d, dict):
        return str(d.get('message') or d.get('error') or e)
    return str(d or e)


# --- signing in --------------------------------------------------------------------------------------------------------

def start_sign_in(server: str, name: str | None = None) -> dict[str, Any]:
    server = check_server(server)
    key = _device_key(create=True)
    pc = re.sub(r'[^\w .()+,-]', '', name or platform.node() or 'This PC')[:100] or 'This PC'
    try:
        _, keys, _ = _call(server, 'GET', '/v1/keys')
        _, got, _ = _call(server, 'POST', '/v1/device/authorize', {'name': pc, 'os': _os_name(), 'public_key': _public(key)})
    except _Http as e:
        raise Error('invalid', f'The server refused: {_detail(e)}') from e
    with _lock:
        _pending.clear()
        _pending.update(server=server, device_code=got['device_code'], user_code=got['user_code'], interval=got.get('interval', 5),
                        expires_at=time.monotonic() + got['expires_in'], server_key=keys['public_key'])
    return {'userCode': got['user_code'], 'verificationUri': f"{got['verification_uri']}?code={got['user_code']}", 'expiresIn': got['expires_in'],
            'interval': got.get('interval', 5)}


def finish_sign_in() -> dict[str, Any]:
    """One poll: {'status': 'pending' | 'signed_in' | 'denied' | 'expired' | 'none'}."""
    with _lock:
        if not _pending:
            return {'status': 'none'}
        if time.monotonic() > _pending['expires_at']:
            _pending.clear()
            return {'status': 'expired'}
        pending = dict(_pending)
    try:
        _, tokens, _ = _call(pending['server'], 'POST', '/v1/device/token', {'device_code': pending['device_code']})
    except _Http as e:
        error = e.body.get('detail', {}).get('error') if isinstance(e.body, dict) and isinstance(e.body.get('detail'), dict) else None
        if error == 'authorization_pending':
            return {'status': 'pending'}
        with _lock:
            _pending.clear()
        return {'status': 'denied' if error == 'access_denied' else 'expired'}
    with _lock:
        _pending.clear()
        secrets.save(_KEYCHAIN, _REFRESH, tokens['refresh_token'])
        _access.update(token=tokens['access_token'], expires_at=time.monotonic() + tokens['expires_in'] - 60)
        _save({'server': pending['server'], 'device_id': tokens['device_id'], 'org_id': tokens['org_id'],
               'server_key': pending['server_key'], 'signed_in_at': _now()})
    with contextlib.suppress(Error):
        sync_now()
    return {'status': 'signed_in'}


def sign_out() -> None:
    """Tells the server (when it can be reached) and forgets everything here. Local projects and results are untouched."""
    state = _state()
    if state.get('server'):
        with contextlib.suppress(Error, _Http):
            token = _access_token(state)
            if token:
                _call(state['server'], 'POST', '/v1/device/sign-out', token=token)
    _forget()


def _forget(message: str | None = None) -> None:
    with _lock:
        _access.clear()
        _pending.clear()
        with contextlib.suppress(Error):
            secrets.delete(_KEYCHAIN, _REFRESH)
        with contextlib.suppress(Error):
            secrets.delete(_KEYCHAIN, _DEVICE_KEY)  # a new sign-in is a new device, with a new key
        state = _state()
        if message:
            _save({'server': state.get('server', ''), 'signed_out': message})
        else:
            _state_file().unlink(missing_ok=True)


def _access_token(state: dict[str, Any]) -> str | None:
    """A working access token, refreshed with a request signed by this PC's key when the last one ran out."""
    with _lock:
        if _access.get('token') and time.monotonic() < _access['expires_at']:
            return _access['token']
        refresh = secrets.read(_KEYCHAIN, _REFRESH)
        key = _device_key(create=False)
        if not refresh or key is None:
            return None
        stamp = int(time.time())
        signature = _b64(key.sign(f'ntests-refresh|{refresh}|{stamp}'.encode()))
        try:
            _, tokens, _ = _call(state['server'], 'POST', '/v1/device/refresh', {'refresh_token': refresh, 'timestamp': stamp, 'signature': signature})
        except _Http as e:
            if e.status == 401:
                _forget('This PC was signed out by the server. Sign in again to reconnect it.')
                return None
            raise Error('invalid', _detail(e)) from e
        secrets.save(_KEYCHAIN, _REFRESH, tokens['refresh_token'])
        _access.update(token=tokens['access_token'], expires_at=time.monotonic() + tokens['expires_in'] - 60)
        return tokens['access_token']


# --- what is sent, and what comes back ----------------------------------------------------------------------------------

def _os_name() -> str:
    """Like "Windows 11" or "Linux 6.8": only letters, digits and a few marks, as the server refuses anything else."""
    text = f'{platform.system()} {platform.release()}'
    if platform.system() == 'Windows':
        with contextlib.suppress(Exception):
            if int(platform.version().split('.')[-1]) >= 22000:
                text = 'Windows 11'
    return re.sub(r'[^\w .()+,-]', '', text)[:100] or 'unknown'


def heartbeat_body(store: Store) -> dict[str, Any]:
    """Everything a heartbeat says. The server refuses any other field (server/ntests_server/api/device.py, HeartbeatIn)."""
    since = (datetime.now().astimezone() - timedelta(days=1)).isoformat(timespec='seconds')
    rows = store.db.execute('SELECT status FROM runs WHERE started_at >= ?', (since,)).fetchall()
    settings = store.settings()
    return {
        'app_version': __version__, 'engine_version': __version__, 'agents_version': __version__, 'os': _os_name(),
        'model_up': health.model_answers(settings.llm_url),
        'disk_free_gb': round(shutil.disk_usage(paths.data_dir() if paths.data_dir().exists() else paths.data_dir().anchor or '/').free / 1e9, 1),
        'runs_24h': len(rows), 'failed_runs_24h': sum(1 for r in rows if r['status'] in ('failed', 'interrupted')),
        'projects': len(store.projects()),
    }


def verify_licence(token: str, server_key: str) -> dict[str, Any] | None:
    """The licence's claims when the server's pinned key signed it, None otherwise. Works offline."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        head, body, signature = token.split('.')
        header, claims = json.loads(_unb64(head)), json.loads(_unb64(body))
        if header.get('alg') != 'EdDSA' or claims.get('typ') != 'licence' or claims.get('iss') != 'ntests':
            return None
        Ed25519PublicKey.from_public_bytes(_unb64(server_key)).verify(_unb64(signature), f'{head}.{body}'.encode())
        return claims
    except (ValueError, TypeError, InvalidSignature):
        return None


def licence_state(state: dict[str, Any], at: float | None = None) -> dict[str, Any]:
    """What the licence allows now: active until it expires, then the offline grace, then nothing."""
    at = time.time() if at is None else at
    claims = verify_licence(state.get('licence', ''), state.get('server_key', '')) if state.get('licence') else None
    if not claims or not claims.get('plan'):
        return {'state': 'none', 'plan': None, 'features': [], 'until': None}
    grace_end = claims['exp'] + claims.get('grace_days', 0) * 86400
    kind = 'active' if at < claims['exp'] else 'grace' if at < grace_end else 'expired'
    return {'state': kind, 'plan': claims['plan'], 'seats': claims.get('seats'), 'features': claims.get('features', []) if kind != 'expired' else [],
            'until': _iso(claims['exp'] if kind == 'active' else grace_end)}


def sync_now(store: Store | None = None) -> dict[str, Any]:
    """One heartbeat and one config check. Raises Error('not_ready') when the server can't be reached; the licence kept
    from last time still counts, within its grace."""
    state = _state()
    if not state.get('device_id'):
        return status()
    own = store is None
    store = store or Store.open_default()
    try:
        token = _access_token(state)
        if token is None:
            return status()
        body = heartbeat_body(store)
        try:
            _call(state['server'], 'POST', '/v1/devices/heartbeat', body, token=token)
            code, config, headers = _call(state['server'], 'GET', '/v1/config', token=token, etag=state.get('etag'))
        except _Http as e:
            if e.status == 401:
                _access.clear()
            _save({**_state(), 'last_error': _detail(e), 'last_try': _now()})
            raise Error('invalid', _detail(e)) from e
        state = _state()
        if code == 200 and config:
            if verify_licence(config['licence'], state['server_key']) is None:
                _save({**state, 'last_error': 'The licence from the server is not signed by the key pinned at sign-in', 'last_try': _now()})
                raise Error('invalid', 'The licence from the server is not signed by the key pinned at sign-in')
            state.update(licence=config['licence'], flags=config.get('flags', {}), results_sync=config.get('results_sync', False),
                         update_channel=config.get('update_channel', 'stable'), etag=headers.get('ETag') or headers.get('etag'))
        state.update(last_sync=_now(), last_error=None, last_try=_now())
        _save(state)
        return status()
    except Error as e:
        if e.code == 'not_ready':
            _save({**_state(), 'last_error': 'The server could not be reached', 'last_try': _now()})
        raise
    finally:
        if own:
            store.close()


def status() -> dict[str, Any]:
    state = _state()
    with _lock:
        pending = {'userCode': _pending['user_code']} if _pending else None
    return {
        'server': state.get('server', os.environ.get('NTESTS_SERVER_URL', '')),
        'signedIn': bool(state.get('device_id')),
        'deviceId': state.get('device_id'), 'orgId': state.get('org_id'),
        'licence': licence_state(state),
        'resultsSync': bool(state.get('results_sync')), 'updateChannel': state.get('update_channel'),
        'lastSync': state.get('last_sync'), 'lastError': state.get('last_error'), 'signedOut': state.get('signed_out'),
        'pending': pending,
    }


# --- in the background, while the app is open ---------------------------------------------------------------------------

_stop = threading.Event()


def start_background(every: int = HEARTBEAT_SECONDS) -> threading.Thread:
    """Syncs now and then every 15 minutes while the app is open. Errors are kept for Settings to show, never raised."""
    def loop() -> None:
        while not _stop.is_set():
            with contextlib.suppress(Exception):
                sync_now()
            _stop.wait(every)
    _stop.clear()
    thread = threading.Thread(target=loop, name='ntests-account', daemon=True)
    thread.start()
    return thread


def stop_background() -> None:
    _stop.set()


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).astimezone().isoformat(timespec='seconds')
