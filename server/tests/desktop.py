"""A stand-in for the desktop app's sync client: key pair, device sign-in, signed refresh."""

import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from ntests_server.api.device import refresh_message
from ntests_server.keys import b64


class FakeDesktop:
    def __init__(self, name: str = 'QA-LAPTOP'):
        from ntests_server.main import create_app
        self.http = TestClient(create_app())
        self.key = Ed25519PrivateKey.generate()
        self.public = b64(self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))
        self.name = name
        self.tokens: dict = {}

    def start(self) -> dict:
        r = self.http.post('/v1/device/authorize', json={'name': self.name, 'os': 'Windows 11 24H2', 'public_key': self.public})
        assert r.status_code == 200, r.text
        self.pending = r.json()
        return self.pending

    def poll(self):
        return self.http.post('/v1/device/token', json={'device_code': self.pending['device_code']})

    def sign_in(self, approver, org_id) -> dict:
        self.start()
        r = approver.http.post(f'/api/device/{self.pending["user_code"]}/approve', json={'org_id': str(org_id)})
        assert r.status_code == 204, r.text
        r = self.poll()
        assert r.status_code == 200, r.text
        self.tokens = r.json()
        return self.tokens

    def auth(self) -> dict:
        return {'Authorization': f'Bearer {self.tokens["access_token"]}', 'X-Ntests-Contract': '1'}

    def refresh(self, token: str | None = None, key: Ed25519PrivateKey | None = None):
        token = token or self.tokens['refresh_token']
        ts = int(time.time())
        sig = b64((key or self.key).sign(refresh_message(token, ts)))
        return self.http.post('/v1/device/refresh', json={'refresh_token': token, 'timestamp': ts, 'signature': sig})

    def heartbeat(self, **extra):
        body = {'app_version': '1.0.0-rc.1', 'engine_version': '1.0.0-rc.1', 'agents_version': '1.0.0-rc.1', 'os': 'Windows 11 24H2',
                'model_up': True, 'disk_free_gb': 120.5, 'runs_24h': 4, 'failed_runs_24h': 1, 'projects': 2, **extra}
        return self.http.post('/v1/devices/heartbeat', json=body, headers=self.auth())
