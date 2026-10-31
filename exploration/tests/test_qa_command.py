"""The one-command QA run, and the rules that decide its verdict. Needs Chrome and Node."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from browser_use.agents.automation.runner import TestResult
from browser_use.agents.bug_finder.agent import BugFinding
from browser_use.agents.qa_run import FAIL, INCONCLUSIVE, ISSUES, PASS, QAResult, decide_verdict
from browser_use.exploration.tests.benchmark_site import BENCHMARK_PASSWORD, BENCHMARK_USERNAME, BenchmarkSite

PAGES = ['/', '/about']
PASSED = [TestResult(title='t', file='f', status='passed')]


def result(**fields) -> QAResult:
    return QAResult(**{'url': 'http://x/', 'verdict': '', 'run_status': 'completed', 'pages': PAGES, 'test_results': PASSED, **fields})


def finding(severity: str) -> BugFinding:
    return BugFinding(kind='js_error', severity=severity, title='t')


def test_verdict_never_passes_without_enough_testing():
    assert decide_verdict(result())[0] == PASS
    assert decide_verdict(result(findings=[finding('medium')]))[0] == ISSUES
    assert decide_verdict(result(findings=[finding('high')]))[0] == FAIL
    assert decide_verdict(result(test_results=[TestResult(title='t', file='f', status='failed')]))[0] == ISSUES
    assert decide_verdict(result(findings=[BugFinding(kind='wrong_outcome', severity='high', title='t', status='needs review')]))[0] == ISSUES
    assert decide_verdict(result(test_results=[]))[0] == INCONCLUSIVE
    assert decide_verdict(result(pages=['/']))[0] == INCONCLUSIVE
    assert decide_verdict(result(journeys_run=True))[0] == INCONCLUSIVE
    assert decide_verdict(result(test_results=[], test_run_error='no node'))[0] == INCONCLUSIVE
    assert decide_verdict(result(run_status='failed', pages=[], test_results=[]))[0] == INCONCLUSIVE


@pytest.mark.skipif(not shutil.which('npx'), reason='Needs Node to run generated tests')
def test_one_command_tests_a_site_end_to_end(tmp_path):
    profile = tmp_path / 'site.json'
    profile.write_text(json.dumps({
        'environment': 'test',
        'field_values': {'username': BENCHMARK_USERNAME},
        'credentials': {'password': 'QA_TEST_PASSWORD'},
    }), encoding='utf-8')
    site = BenchmarkSite()
    url = site.start()
    try:
        process = subprocess.run(
            [sys.executable, str(Path(__file__).resolve().parents[2] / 'run_qa.py'), url, '--profile', str(profile), '--workspace', str(tmp_path)],
            env={**os.environ, 'QA_TEST_PASSWORD': BENCHMARK_PASSWORD},
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=500,
        )
    finally:
        site.stop()

    assert not site.forbidden_requests
    assert process.returncode == 0, process.stdout[-2000:]  # the benchmark's planted faults are medium severity
    reports = list(tmp_path.glob('127.0.0.1/reports/*'))
    assert len(reports) == 1
    outcome = json.loads((reports[0] / 'qa_result.json').read_text(encoding='utf-8'))
    assert outcome['verdict'] == ISSUES
    assert len(outcome['test_results']) >= 5
    assert outcome['journeys_run']
    assert all(t['status'] == 'passed' for t in outcome['test_results'])
    assert '/account/orders' in outcome['pages']
    assert any('broken-widget-failed' in f['title'] for f in outcome['findings'])
    for name in ('qa_report.md', 'manual_test_cases.md', 'manual_test_cases.csv', 'site_audit.json', 'bug_findings.json'):
        assert BENCHMARK_PASSWORD not in (reports[0] / name).read_text(encoding='utf-8')
