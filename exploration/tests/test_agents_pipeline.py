"""
All basic agents on real data: explore the benchmark site in a real browser, then generate tests
and run them in Playwright, write manual test cases, audit the site and find its planted bugs.
Needs Chrome and Node.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from browser_use.agent.downstream import FunctionalBugAgent, manual_cases_to_csv, manual_cases_to_markdown, plan_test_paths
from browser_use.knowledge.views import AutomationTransitionView
from browser_use.agent.test_runner import run_suite
from browser_use.exploration.tests.benchmark_site import BENCHMARK_PASSWORD, BenchmarkSite
from browser_use.knowledge import WebsiteKnowledgeStore
from run_benchmark import run_benchmark

pytestmark = pytest.mark.skipif(not shutil.which('npx'), reason='Needs Node to run generated tests')


@pytest.fixture(scope='module')
def explored(tmp_path_factory):
    import asyncio
    result = asyncio.run(run_benchmark('fast', 60, 300))
    assert result['coverage_percent'] >= 90, result['missing']
    assert not result['forbidden_requests']
    conn = sqlite3.connect(f"{result['storage']}/knowledge.db")
    website_id = conn.execute("SELECT id FROM websites WHERE domain = '127.0.0.1'").fetchone()[0]
    conn.close()
    store = WebsiteKnowledgeStore(storage_dir=result['storage'], enable_vector=False)
    return store, website_id, tmp_path_factory.mktemp('suite')


def test_generated_suite_passes_in_playwright(explored):
    store, website_id, output = explored
    specs = store.get_automation_agent(website_id).generate_test_suite()
    assert len(specs) >= 5
    assert max(len(s.steps) for s in specs) < 20, 'tests should be short, not a replay of the run'

    # A fresh server on another port: tests must not depend on where exploration ran
    site = BenchmarkSite()
    try:
        results = run_suite(specs, output, site.start(), env={'TEST_PASSWORD': BENCHMARK_PASSWORD}, store=store)
    finally:
        site.stop()
    assert results
    failures = [f'{r.title}: {(r.error or r.status)[:300]}' for r in results if r.status != 'passed']
    assert not failures, failures
    sources = [p.read_text(encoding='utf-8') for p in output.glob('tests/*.ts')]
    assert any('TEST_PASSWORD' in source and '/account' in source for source in sources), 'no test logs in'
    assert store.list_test_compilations(website_id=website_id)
    assert all('/delete-account' not in Path(p).read_text(encoding='utf-8') for p in output.glob('tests/*.ts'))


def test_public_behaviour_without_a_recorded_path_still_gets_a_test():
    def step(source_state: str, route: str, target_state: str, target_route: str) -> AutomationTransitionView:
        return AutomationTransitionView(
            transition_id=f'{source_state}-{target_state}', website_id='w', source_state_id=source_state,
            source_url=f'http://site{route}', source_route=route, target_state_id=target_state,
            target_url=f'http://site{target_route}', target_route=target_route, action_type='navigate',
        )

    paths = plan_test_paths([step('a', '/', 'b', '/one'), step('x', '/two', 'y', '/three')])
    assert [[t.target_route for t in p] for p in paths] == [['/three'], ['/one']]


def test_manual_cases_can_be_followed_and_label_what_was_never_run(explored):
    store, website_id, _ = explored
    cases = store.get_manual_testing_agent(website_id).generate_test_cases()
    observed = [c for c in cases if c.source == 'observed']
    suggested = [c for c in cases if c.source == 'suggested']
    assert observed and all(c.steps and c.expected_result for c in observed)
    assert any('Your name' in c.title and 'empty' in c.title for c in suggested)
    assert BENCHMARK_PASSWORD not in manual_cases_to_markdown(cases)
    assert manual_cases_to_csv(cases).startswith('ID,')


def test_bug_agent_finds_planted_bugs_and_ignores_downloads(explored):
    store, website_id, _ = explored
    findings = FunctionalBugAgent(website_id, store).find_bugs()
    titles = ' | '.join(f.title for f in findings)
    assert 'broken-widget-failed' in titles
    assert 'HTTP 404' in titles
    assert 'report.csv' not in titles
    assert any('/broken' in f.routes for f in findings)


def test_analyzer_reports_measured_facts(explored):
    store, website_id, _ = explored
    assert store.get_website_analyzer_agent(website_id).audit_website().fact_count > 0
    assert os.environ.get('BROWSER_USE_ENV') != 'production'
