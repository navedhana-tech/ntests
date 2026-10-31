#!/usr/bin/env python
"""
Runs the agents that work from stored exploration data and writes their results to a folder.

    python run_agents.py --domain www.saucedemo.com --out results
    python run_agents.py --domain www.saucedemo.com --out results --run-tests https://www.saucedemo.com/
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parent
sys.path.insert(0, str(WORKSPACE.parent))

from browser_use.agents.bug_finder.agent import FunctionalBugAgent
from browser_use.agents.manual.agent import manual_cases_to_csv, manual_cases_to_markdown
from browser_use.agents.automation.runner import run_suite, write_suite
from browser_use.knowledge import WebsiteKnowledgeStore


def main() -> int:
    parser = argparse.ArgumentParser(description='Generate tests, manual cases, an audit and bug findings from exploration data.')
    parser.add_argument('--domain', required=True, help='Domain that was explored')
    parser.add_argument('--out', required=True, help='Folder for the results')
    parser.add_argument('--storage', default=None, help='Knowledge folder (default: <data dir>/knowledge)')
    parser.add_argument('--run-tests', metavar='BASE_URL', default=None, help='Also run the generated tests against this URL')
    args = parser.parse_args()

    data_dir = Path(os.getenv('BROWSER_USE_DATA_DIR', str(WORKSPACE.parent / 'browser_use_data')))
    store = WebsiteKnowledgeStore(storage_dir=args.storage or data_dir / 'knowledge', enable_vector=False)
    dataset = store.export_observation_dataset(args.domain)
    website_id = dataset.website.id
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    specs = store.get_automation_agent(website_id).generate_test_suite()
    if args.run_tests:
        results = run_suite(specs, out / 'playwright', args.run_tests, store=store)
        passed = sum(r.status == 'passed' for r in results)
        print(f'Automated tests: {len(specs)} generated, {len(results)} run, {passed} passed')
    else:
        results = []
        written = write_suite(specs, out / 'playwright', dataset.website.origin)
        print(f'Automated tests: {len(specs)} generated, {len(written)} written, not run')

    cases = store.get_manual_testing_agent(website_id).generate_test_cases()
    (out / 'manual_test_cases.md').write_text(manual_cases_to_markdown(cases), encoding='utf-8')
    (out / 'manual_test_cases.csv').write_text(manual_cases_to_csv(cases), encoding='utf-8', newline='')
    print(f"Manual test cases: {sum(c.source == 'observed' for c in cases)} observed, {sum(c.source == 'suggested' for c in cases)} suggested")

    audit = store.get_website_analyzer_agent(website_id).audit_website()
    (out / 'site_audit.json').write_text(audit.model_dump_json(indent=2), encoding='utf-8')
    print(f'Site audit: {audit.fact_count} facts, {audit.heuristic_count} heuristic findings')

    findings = FunctionalBugAgent(website_id, store).find_bugs(results)
    (out / 'bug_findings.json').write_text(json.dumps([f.model_dump() for f in findings], indent=2), encoding='utf-8')
    print(f'Bug findings: {len(findings)}')
    for finding in findings[:10]:
        print(f'  [{finding.severity}] {finding.kind}: {finding.title[:110]} ({finding.occurrences}x, {", ".join(finding.routes[:3])})')
    return 0


if __name__ == '__main__':
    sys.exit(main())
