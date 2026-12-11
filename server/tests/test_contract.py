"""The checked-in contract must match the server, so the desktop and admin site are typed against what really runs."""

import json
from pathlib import Path

from ntests_server import CONTRACT_VERSION
from ntests_server.main import create_app

CONTRACT = Path(__file__).resolve().parents[2] / 'packages' / 'contracts' / 'openapi.json'


def test_openapi_json_is_current():
    assert json.loads(CONTRACT.read_text(encoding='utf-8')) == create_app().openapi(), (
        'packages/contracts/openapi.json is stale: run python -m ntests_server.cli openapi ../packages/contracts/openapi.json, then pnpm generate there')


def test_every_desktop_route_is_versioned():
    paths = create_app().openapi()['paths']
    desktop = [p for p in paths if not p.startswith('/api/')]
    assert desktop and all(p.startswith(f'/v{CONTRACT_VERSION}/') for p in desktop)
