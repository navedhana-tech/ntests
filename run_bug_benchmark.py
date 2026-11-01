#!/usr/bin/env python
"""
Scores the QA run against a shop with known bugs: how many it caught, and how many false alarms it
raised, on the buggy shop and on the same shop with every bug off.

    python run_bug_benchmark.py
    python run_bug_benchmark.py --json score.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any

WORKSPACE = Path(__file__).resolve().parent
sys.path.insert(0, str(WORKSPACE.parent))

from browser_use.exploration.tests.bug_site import BUGS, PASSWORD, REQUIREMENTS, USERNAME, BugSite


# The planned test whose title shows it would reach each bug, for scoring the plan before execution exists
PLAN_SIGNALS = {
    'F1': r'Every product adds itself', 'F2': r'Cart total follows quantity', 'F3': r'Remove from cart', 'F4': r'Purchase journey',
    'F5': r'Submit contact-form', 'F6': r'Search finds', 'C1': r'Every product page matches', 'C2': r'Remove from cart',
    'C3': r'Every product page matches', 'C4': r'Listing is complete', 'N1': r"invalid email", 'N2': r'Open /account/orders without',
    'N3': r'Wrong login', 'N4': r'Missing record: /product', 'N5': r'Registration rejects', 'N6': r'Log out ends',
    'E1': r"negative value in 'Quantity'", 'E2': r"zero value in 'Quantity'", 'E3': r"register-form: very long", 'E4': r'search-form: special',
    'E5': r'review-form: submit twice', 'E6': r'Page past the end: /catalog', 'O1': r'Every link and asset', 'O2': r'Every link and asset',
    'O3': r'search-form: special', 'O4': r'load within', 'O5': r'accessible names', 'O6': r'shipping follows the stated rule',
}


def plan_reach(plan: dict[str, Any]) -> dict[str, Any]:
    tests = {t['title']: t for t in plan.get('tests', [])}
    reached, missing = {}, []
    for bug in BUGS:
        match = next((t for title, t in tests.items() if re.search(PLAN_SIGNALS[bug.id], title)), None)
        if match:
            reached[bug.id] = f"{match['id']} {match['priority']}"
        else:
            missing.append(f'{bug.id}: {bug.description}')
    return {'reached': reached, 'missing': missing}


def finding_text(finding: dict[str, Any]) -> str:
    return ' '.join([finding.get('title', ''), *finding.get('routes', []), *finding.get('evidence', [])])


def score(findings: list[dict[str, Any]]) -> dict[str, Any]:
    """A bug is caught if a finding matches its signals. A finding matching no bug is a false alarm."""
    caught: dict[str, str] = {}
    false_alarms = []
    for finding in findings:
        text = finding_text(finding)
        matched = [b.id for b in BUGS if re.search(b.signals, text, re.IGNORECASE)]
        for bug in matched:
            caught.setdefault(bug, finding.get('title', '')[:120])
        if not matched:
            false_alarms.append(finding.get('title', '')[:120])

    by_area: dict[str, dict[str, int]] = defaultdict(lambda: {'caught': 0, 'total': 0})
    for bug in BUGS:
        by_area[bug.area]['total'] += 1
        by_area[bug.area]['caught'] += bug.id in caught
    return {
        'caught': len(caught),
        'total': len(BUGS),
        'by_area': dict(by_area),
        'caught_by': caught,
        'missed': [f'{b.id}: {b.description}' for b in BUGS if b.id not in caught],
        'false_alarms': false_alarms,
    }


def run_site(bugs: set[str] | None, max_steps: int, mode: str) -> dict[str, Any]:
    work = Path(tempfile.mkdtemp(prefix='bug_benchmark_'))
    profile = work / 'site.json'
    profile.write_text(json.dumps({
        'environment': 'test',
        'field_values': {'username': USERNAME, 'name': 'Test Shopper'},
        'credentials': {'password': 'BUG_SITE_PASSWORD'},
        'allowed_action_patterns': ['add to cart', 'checkout'],
    }), encoding='utf-8')
    requirements = work / 'requirements.md'
    requirements.write_text(REQUIREMENTS, encoding='utf-8')

    site = BugSite(bugs=bugs)
    url = site.start()
    try:
        process = subprocess.run(
            [
                sys.executable, str(WORKSPACE / 'run_qa.py'), url, '--profile', str(profile), '--workspace', str(work),
                '--max-steps', str(max_steps), '--mode', mode, '--requirements', str(requirements),
            ],
            env={**os.environ, 'BUG_SITE_PASSWORD': PASSWORD}, capture_output=True, text=True, encoding='utf-8', errors='replace',
        )
    finally:
        site.stop()

    reports = sorted(work.glob('127.0.0.1/reports/*'))
    if not reports or not (reports[-1] / 'qa_result.json').exists():
        return {'error': process.stdout[-1500:] + process.stderr[-1500:], 'findings': [], 'forbidden': sorted(site.forbidden_requests)}
    outcome = json.loads((reports[-1] / 'qa_result.json').read_text(encoding='utf-8'))
    return {
        'verdict': outcome['verdict'],
        'findings': outcome['findings'],
        'pages': len(outcome['pages']),
        'tests': len(outcome['test_results']),
        'tests_passed': sum(t['status'] == 'passed' for t in outcome['test_results']),
        'forbidden': sorted(site.forbidden_requests),
        'report': str(reports[-1]),
        'leads': outcome.get('leads', []),
        'plan': json.loads((reports[-1] / 'test_plan.json').read_text(encoding='utf-8')) if (reports[-1] / 'test_plan.json').exists() else {},
    }


_shared_runs: dict[bool, dict[str, Any]] = {}


def shared_run(bugs_on: bool) -> dict[str, Any]:
    """One full run of each shop per test session, because each costs minutes and tests only read the results."""
    if bugs_on not in _shared_runs:
        _shared_runs[bugs_on] = run_site(None if bugs_on else set(), 100, 'fast')
    return _shared_runs[bugs_on]


def main() -> int:
    parser = argparse.ArgumentParser(description='Score the QA run on a shop with planted bugs.')
    parser.add_argument('--max-steps', type=int, default=100)
    parser.add_argument('--mode', choices=['fast', 'hybrid', 'llm'], default='fast')
    parser.add_argument('--json', default=None)
    args = parser.parse_args()
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')

    buggy = run_site(None, args.max_steps, args.mode)
    clean = run_site(set(), args.max_steps, args.mode)
    result = score(buggy['findings'])
    result['clean_site_false_alarms'] = [f.get('title', '')[:120] for f in clean['findings']]
    as_findings = lambda run: [{'title': f"{l['kind']} {l['target']} {l['detail']}"} for l in run.get('leads', [])]
    lead_score = score(as_findings(buggy))
    result['leads_matching_bugs'] = lead_score['caught_by']
    result['leads_matching_nothing'] = lead_score['false_alarms']
    result['clean_site_leads'] = [f['title'][:120] for f in as_findings(clean)]
    result['plan'] = plan_reach(buggy.get('plan', {}))
    result['buggy_run'] = {k: v for k, v in buggy.items() if k not in ('findings', 'leads', 'plan')}
    result['clean_run'] = {k: v for k, v in clean.items() if k not in ('findings', 'leads', 'plan')}

    print(f"Bugs caught: {result['caught']}/{result['total']}")
    for area, counts in result['by_area'].items():
        print(f"  {area:<12}{counts['caught']}/{counts['total']}")
    print(f"False alarms on the buggy shop: {len(result['false_alarms'])}")
    print(f"False alarms on the clean shop: {len(result['clean_site_false_alarms'])}")
    print(f"Buggy run: {result['buggy_run']}")
    print(f"Clean run: {result['clean_run']}")
    print('Caught:')
    for bug, title in result['caught_by'].items():
        print(f'  {bug}: {title}')
    print('Missed:')
    for item in result['missed']:
        print(f'  {item}')
    for title in result['false_alarms'] + result['clean_site_false_alarms']:
        print(f'False alarm: {title}')
    print(f"Leads pointing at planted bugs: {len(result['leads_matching_bugs'])}/{result['total']}")
    for bug, title in result['leads_matching_bugs'].items():
        print(f'  {bug}: {title}')
    print(f"Other leads on the buggy shop: {len(result['leads_matching_nothing'])}")
    for title in result['leads_matching_nothing']:
        print(f'  {title}')
    print(f"Leads on the clean shop: {len(result['clean_site_leads'])}")
    for title in result['clean_site_leads']:
        print(f'  {title}')
    print(f"Bugs a planned test would reach: {len(result['plan']['reached'])}/{result['total']}")
    for item in result['plan']['missing']:
        print(f'  Not planned: {item}')
    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=2), encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
