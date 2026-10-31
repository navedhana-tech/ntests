"""Journeys must catch the flow and consistency bugs on the buggy shop, and stay quiet on the clean one."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from browser_use.agents.inference import Inference
from run_bug_benchmark import run_site, score


@pytest.fixture(scope='module')
def buggy():
    run = run_site(None, 100, 'fast')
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


def test_only_pages_the_site_guards_are_expected_to_need_login():
    from browser_use.agents.journeys.runner import _needs_login

    assert _needs_login('/account', ['/account']) and _needs_login('/account/orders', ['/account'])
    assert not _needs_login('/app', ['/account']) and not _needs_login('/accounting', ['/account'])


def test_clean_shop_gets_no_journey_failures():
    clean = run_site(set(), 100, 'fast')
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
