"""Journeys must catch the flow and consistency bugs on the buggy shop, and stay quiet on the clean one."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from browser_use.agents.inference import Inference
from run_bug_benchmark import score, shared_run


@pytest.fixture(scope='module')
def buggy():
    run = shared_run(True)
    assert 'report' in run, run.get('error')
    return run


def test_flow_and_consistency_bugs_are_caught(buggy):
    caught = score(buggy['findings'])['caught_by']
    assert {'F1', 'F2', 'F3', 'F4', 'F6', 'C1', 'C2', 'C3', 'C4', 'O1', 'O6', 'N6'} <= set(caught), caught
    titles = ' | '.join(f['title'] for f in buggy['findings'])
    assert 'Checkout total' in titles


def test_each_failed_check_says_what_was_expected_and_seen(buggy):
    failed = [f for f in buggy['findings'] if f['kind'] == 'journey_failed']
    assert failed
    assert all(any(e.startswith('Expected:') for e in f['evidence']) and any(e.startswith('Actual:') for e in f['evidence']) for f in failed)
    assert (Path(buggy['report']) / 'test_execution.md').exists()
    assert not buggy['forbidden']


def test_bugs_are_confirmed_and_reported_in_full(buggy):
    report = Path(buggy['report'])
    bugs = [f for f in buggy['findings'] if f['kind'] == 'journey_failed']
    assert all(f['status'] == 'confirmed' and f['reproduced'] == '2 of 2' for f in bugs), bugs
    assert {f['severity'] for f in bugs} >= {'critical', 'medium'}
    charlie = next(f for f in bugs if 'Charlie' in f['title'])
    assert any('Add to cart' in step for step in charlie['steps'])
    text = (report / 'bugs' / f"{charlie['id']}.md").read_text(encoding='utf-8')
    for section in ('## Steps to reproduce', '## Expected', '## Actual', '| Severity |', '## Screenshot'):
        assert section in text
    assert (report / 'bugs' / f"{charlie['id']}.png").stat().st_size > 1000
    contact = next(f for f in bugs if 'api/contact' in f['title'])
    assert any('/api/contact returned 500' in entry for entry in contact['network'])
    assert (report / 'observations.md').exists()
    gaps = (report / 'requirement_gaps.md').read_text(encoding='utf-8')
    assert 'REQ-2' in gaps


def test_error_that_returns_is_confirmed_and_one_that_does_not_is_dismissed(tmp_path):
    from browser_use.agents.bug_finder.agent import BugFinding
    from browser_use.agents.bug_finder.confirm import revisit_findings
    from browser_use.exploration.tests.bug_site import BugSite

    site = BugSite(bugs={'O2'})
    url = site.start()
    try:
        kept, dismissed = revisit_findings([
            BugFinding(kind='failed_request', severity='medium', title=f'HTTP 404 {url}shipping', routes=['/shipping']),
            BugFinding(kind='js_error', severity='medium', title='console.error: gone', routes=['/terms']),
            BugFinding(kind='wrong_outcome', severity='high', title='Action did not have its expected effect', routes=['/']),
        ], tmp_path, url, {})
    finally:
        site.stop()
    assert {f.title.split()[0]: f.status for f in kept} == {'HTTP': 'confirmed', 'Action': 'needs review'}
    assert [f.title for f in dismissed] == ['console.error: gone']


def test_flaky_failure_is_labelled_intermittent():
    from browser_use.agents.bug_finder.confirm import confirm_journey_checks
    from browser_use.agents.journeys.runner import JourneyCheck

    def check(passed):
        return JourneyCheck(journey='j', check='c', passed=passed, expected='e', actual='a', route='/')
    assert confirm_journey_checks([check(False)], [check(True)])[0].status == 'intermittent'
    assert confirm_journey_checks([check(False)], [check(False)])[0].status == 'confirmed'
    assert confirm_journey_checks([check(False)], [])[0].status == 'needs review'
    assert confirm_journey_checks([check(True)], [check(False)]) == []


def test_negative_flows_catch_what_they_should(buggy):
    caught = score(buggy['findings'])['caught_by']
    assert {'N1', 'N2', 'N3', 'N4', 'N5'} <= set(caught), caught
    orders = next(f for f in buggy['findings'] if '/account/orders opens without login' in f['title'])
    assert orders['severity'] == 'critical' and orders['status'] == 'confirmed'


def test_edge_cases_catch_what_they_should(buggy):
    caught = score(buggy['findings'])['caught_by']
    assert {'E1', 'E2', 'E3', 'E4', 'E5', 'E6', 'O3'} <= set(caught), caught
    long_text = next(f for f in buggy['findings'] if 'Very long text' in f['title'])
    assert any('characters' in step for step in long_text['steps']), 'the 5000 characters must not fill the report'
    assert all('aaaaaaaaaa' not in step for step in long_text['steps'])


def test_refusing_a_logged_out_user_is_not_a_bug():
    from browser_use.agents.bug_finder.agent import _classify_browser_error

    assert _classify_browser_error('HTTP 401 https://api.example.com/users/me') is None
    assert _classify_browser_error('HTTP 403 https://example.com/admin') is None
    assert _classify_browser_error('HTTP 500 https://example.com/x')[1] == 'high'


def test_a_test_group_with_nothing_to_run_is_an_empty_result(tmp_path, monkeypatch):
    import json as json_module
    import subprocess

    from browser_use.agents.automation import runner

    monkeypatch.setattr(runner, '_install_playwright', lambda output: None)
    report = json_module.dumps({'errors': [{'message': 'Error: No tests found.'}], 'suites': []})
    class Process:
        def __init__(self, *a, stdout=None, **k):
            stdout.write(report)

        def wait(self, timeout=None):
            return 1

    monkeypatch.setattr(subprocess, 'Popen', Process)
    assert runner.execute_playwright(tmp_path, 'http://x/', {}, 'edge/') == []


def test_forms_without_an_id_are_still_tested():
    import sqlite3

    from browser_use.agents.journeys.runner import _negative_config
    from browser_use.agents.understanding.model import SCHEMA

    class Model:
        db = sqlite3.connect(':memory:')

        def query(self, sql, *params):
            self.db.row_factory = sqlite3.Row
            return [dict(r) for r in self.db.execute(sql, params)]

    model = Model()
    model.db.executescript(SCHEMA)
    model.db.execute("INSERT INTO page_types (template, kind) VALUES ('/signup', 'register')")
    model.db.execute("INSERT INTO pages (url, template, state_id) VALUES ('http://x/signup', '/signup', 's')")
    form = model.db.execute("INSERT INTO forms (template) VALUES ('/signup')").lastrowid
    for name, kind in (('Email', 'email'), ('Go', 'submit'), ('Upload', 'file')):
        model.db.execute('INSERT INTO fields VALUES (?, ?, ?, ?, 1)', (form, name, name, kind))
    forms = _negative_config(model)['negative_forms']
    assert forms[0]['selector'] is None and forms[0]['name'] == 'form 1 on /signup'
    assert [f['label'] for f in forms[0]['fields']] == ['Email']

    # A filter box is not a form to attack, and a widget on every page is tested once
    model.db.execute("INSERT INTO page_types (template, kind) VALUES ('/other', 'form')")
    model.db.execute("INSERT INTO pages (url, template, state_id) VALUES ('http://x/other', '/other', 'o')")
    same = model.db.execute("INSERT INTO forms (template) VALUES ('/other')").lastrowid
    model.db.execute("INSERT INTO fields VALUES (?, 'Email', 'Email', 'email', 1)", (same,))
    filters = model.db.execute("INSERT INTO forms (template) VALUES ('/other')").lastrowid
    model.db.execute("INSERT INTO fields VALUES (?, 'Red', 'Red', 'checkbox', 0)", (filters,))
    assert len(_negative_config(model)['negative_forms']) == 1


def test_only_pages_the_site_guards_are_expected_to_need_login():
    from browser_use.agents.journeys.runner import _needs_login

    assert _needs_login('/account', ['/account']) and _needs_login('/account/orders', ['/account'])
    assert not _needs_login('/app', ['/account']) and not _needs_login('/accounting', ['/account'])


def test_clean_shop_gets_no_journey_failures():
    clean = shared_run(False)
    assert clean['verdict'] == 'PASS', clean['findings']
    assert not [f for f in clean['findings'] if f['kind'] == 'journey_failed']
    assert not list(Path(clean['report'], 'bugs').glob('*.md'))


def test_model_answers_are_cached_and_failures_give_none(tmp_path):
    import asyncio

    from pydantic import BaseModel

    class Answer(BaseModel):
        value: int

    class Llm:
        model = 'fake'
        calls = 0

        async def ainvoke(self, messages, output_format=None):
            Llm.calls += 1
            if 'fail' in messages[0].text:
                raise ValueError('no')
            return type('R', (), {'completion': Answer(value=1)})

    inference = Inference(Llm(), tmp_path)
    assert asyncio.run(inference.ask('q', Answer)).value == 1
    assert asyncio.run(inference.ask('q', Answer)).value == 1
    assert Llm.calls == 1 and inference.cache_hits == 1
    assert asyncio.run(inference.ask('fail', Answer)) is None
