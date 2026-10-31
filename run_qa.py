#!/usr/bin/env python
"""
Full QA pass on one website: explore it, generate and run tests, write manual test cases, audit it,
find bugs and report a verdict. Each site keeps its own knowledge, browser data and reports.

    python run_qa.py https://www.example.com/
    python run_qa.py https://staging.example.com/ --profile site.json --max-steps 100

Exit code: 0 PASS or PASS WITH ISSUES, 1 FAIL, 2 INCONCLUSIVE.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

WORKSPACE = Path(__file__).resolve().parent
sys.path.insert(0, str(WORKSPACE.parent))
os.environ.setdefault('ANONYMIZED_TELEMETRY', 'false')

from browser_use.agents.qa_run import FAIL, INCONCLUSIVE, render_report, run_qa
from browser_use.exploration.views import SiteProfile
from browser_use.knowledge import WebsiteKnowledgeStore


def explore(args: argparse.Namespace, site_dir: Path, report_dir: Path) -> int:
    """In its own process, so a browser crash or hang still leaves a report saying so."""
    command = [
        sys.executable, str(WORKSPACE / 'run_exploration.py'),
        '--url', args.url, '--mode', args.mode, '--max-steps', str(args.max_steps), '--max-states', str(args.max_states),
        '--export', str(report_dir / 'dataset.json'),
    ]
    if not args.visible:
        command.append('--headless')
    if args.profile:
        command += ['--profile', args.profile, '--allow-forms']
    with open(report_dir / 'exploration.log', 'w', encoding='utf-8') as log:
        try:
            return subprocess.run(
                command, stdout=log, stderr=subprocess.STDOUT, timeout=args.time_limit,
                env={**os.environ, 'BROWSER_USE_DATA_DIR': str(site_dir), 'PYTHONIOENCODING': 'utf-8'},
            ).returncode
        except subprocess.TimeoutExpired:
            log.write(f'\nStopped after the {args.time_limit}s time limit.\n')
            return 124


def main() -> int:
    parser = argparse.ArgumentParser(description='Run a full QA pass on a website.')
    parser.add_argument('url', help='Website to test. Only this host is visited.')
    parser.add_argument('--mode', choices=['fast', 'hybrid', 'llm'], default='fast', help='fast needs no LLM')
    parser.add_argument('--max-steps', type=int, default=60)
    parser.add_argument('--max-states', type=int, default=200)
    parser.add_argument('--profile', help='Site profile JSON: logins (env var names), field values, allowed actions')
    parser.add_argument('--visible', action='store_true', help='Show the browser while exploring')
    parser.add_argument('--time-limit', type=int, default=1800, help='Seconds before exploration is stopped')
    parser.add_argument('--workspace', default=str(WORKSPACE.parent / 'qa_workspace'), help='Folder for all sites')
    args = parser.parse_args()

    host = urlsplit(args.url).hostname
    if not host:
        parser.error('url must be absolute, like https://www.example.com/')
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')

    site_dir = (Path(args.workspace) / re.sub(r'[^\w.-]', '_', host)).resolve()
    report_dir = site_dir / 'reports' / datetime.now().strftime('%Y%m%d_%H%M%S')
    report_dir.mkdir(parents=True)

    print(f'Exploring {args.url} ({args.mode} mode, up to {args.max_steps} steps)...', flush=True)
    code = explore(args, site_dir, report_dir)
    if code != 0:
        print(f'Exploration exited with code {code}. See {report_dir / "exploration.log"}', flush=True)

    test_env = {}
    if args.profile:
        profile = SiteProfile.from_file(args.profile)
        for keyword, env_name in profile.credentials.items():
            if 'pass' in keyword.lower() and os.environ.get(env_name):
                test_env['TEST_PASSWORD'] = os.environ[env_name]

    print('Generating and running tests, writing test cases, looking for bugs...', flush=True)
    store = WebsiteKnowledgeStore(storage_dir=site_dir / 'knowledge', enable_vector=False)
    result = run_qa(store, host, args.url, report_dir, test_env, bool(args.profile))

    print('\n' + render_report(result))
    print(f'Report and test files: {report_dir}')
    return {FAIL: 1, INCONCLUSIVE: 2}.get(result.verdict, 0)


if __name__ == '__main__':
    sys.exit(main())
