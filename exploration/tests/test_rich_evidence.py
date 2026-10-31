"""A real QA run on the buggy shop must store what analysis needs, and no secrets."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from browser_use.exploration.tests.bug_site import PASSWORD
from run_bug_benchmark import run_site


@pytest.fixture(scope='module')
def stored():
    run = run_site(None, 100, 'fast')
    assert 'report' in run, run.get('error')
    knowledge = Path(run['report']).parents[1] / 'knowledge'
    files = list((knowledge / 'snapshots').rglob('*.json'))
    return run, knowledge, files, [json.loads(f.read_text(encoding='utf-8')) for f in files]


def test_snapshots_hold_text_timing_positions_and_api_calls(stored):
    _, _, _, snapshots = stored
    assert any('Product Alpha' in s['page_text'] and '$10' in s['page_text'] for s in snapshots)
    assert all(s['load_ms'] is not None for s in snapshots if s['page_text'])
    assert any(e.get('bounds') for s in snapshots for e in s['interactive_elements'])
    calls = [c for s in snapshots for c in s['network_log'] if '/api/contact' in c['url']]
    assert calls, 'the contact form API call was not recorded'
    assert calls[0]['method'] == 'POST' and calls[0]['status'] == 500
    assert 'mail server down' in calls[0]['response']
    assert 'email' in calls[0]['fields']


def test_no_secret_is_stored_anywhere(stored):
    run, knowledge, files, _ = stored
    assert PASSWORD.encode() not in (knowledge / 'knowledge.db').read_bytes()
    for file in files:
        assert PASSWORD.encode() not in file.read_bytes()
    for file in Path(run['report']).glob('*.*'):
        assert PASSWORD.encode() not in file.read_bytes(), file.name


def test_response_keys_and_echoed_values_are_masked(tmp_path):
    from browser_use.knowledge.snapshot import SnapshotStorage
    snapshot = tmp_path / 's.json'
    snapshot.write_text('{}', encoding='utf-8')
    SnapshotStorage(tmp_path).merge_evidence(
        snapshot, [], [], page_text='Welcome hunter2',
        api_calls=[{'method': 'POST', 'url': 'http://x/a?token=abc123', 'status': 200, 'response': '{"token": "abc123", "total": 5}'}],
        secrets=['hunter2'],
    )
    data = snapshot.read_text(encoding='utf-8')
    assert 'hunter2' not in data and 'abc123' not in data
    assert '"total\\": 5' in data or '\\"total\\": 5' in data
