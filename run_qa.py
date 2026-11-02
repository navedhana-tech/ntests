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

import requests
import sys
import threading
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

WORKSPACE = Path(__file__).resolve().parent
sys.path.insert(0, str(WORKSPACE.parent))
os.environ.setdefault('ANONYMIZED_TELEMETRY', 'false')

from browser_use.agents.inference import local_llm
from browser_use.agents.llm_readiness import ensure_llm_ready
from browser_use.agents.planning.planner import read_requirements
from browser_use.agents.qa_run import FAIL, INCONCLUSIVE, render_report, run_qa
from browser_use.exploration.views import SiteProfile
from browser_use.knowledge import WebsiteKnowledgeStore


def explore(args: argparse.Namespace, site_dir: Path, report_dir: Path, secrets: list[str]) -> int:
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
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace',
        env={**os.environ, 'BROWSER_USE_DATA_DIR': str(site_dir), 'PYTHONIOENCODING': 'utf-8'},
    )
    timer = threading.Timer(args.time_limit, process.kill)
    timer.start()
    # Browser Use logs the text it types, so secrets are removed before the log reaches the disk
    with open(report_dir / 'exploration.log', 'w', encoding='utf-8') as log:
        for line in process.stdout:
            for secret in secrets:
                line = line.replace(secret, '[REDACTED]')
            log.write(line)
        code = process.wait()
        if not timer.is_alive():
            log.write(f'\nStopped after the {args.time_limit}s time limit.\n')
            code = 124
    timer.cancel()
    return code


def main() -> int:
    parser = argparse.ArgumentParser(description='Run a full QA pass on a website.')
    parser.add_argument('url', help='Website to test. Only this host is visited.')
    parser.add_argument('--mode', choices=['auto', 'fast', 'hybrid', 'llm'], default='auto', help='auto uses the local model if it is running. fast needs no model')
    parser.add_argument('--max-steps', type=int, default=60)
    parser.add_argument('--max-states', type=int, default=200)
    parser.add_argument('--profile', help='Site profile JSON: logins (env var names), field values, allowed actions')
    parser.add_argument('--requirements', help='Requirements file: each list item or "REQ-1: text" line is one requirement')
    parser.add_argument('--llm', action='store_true', help='Ask the local LLM what the site and its pages are for (about 30 seconds)')
    parser.add_argument('--visible', action='store_true', help='Show the browser while exploring and testing')
    parser.add_argument('--time-limit', type=int, default=1800, help='Seconds before exploration is stopped')
    parser.add_argument('--workspace', default=str(WORKSPACE.parent / 'qa_workspace'), help='Folder for all sites')
    args = parser.parse_args()

    if args.mode == 'auto':
        try:
            args.mode = 'hybrid' if requests.get(os.getenv('LOCAL_LLM_BASE_URL', 'http://127.0.0.1:8080/v1').removesuffix('/v1') + '/health', timeout=3).ok else 'fast'
        except requests.RequestException:
            args.mode = 'fast'
    host = urlsplit(args.url).hostname
    if not host:
        parser.error('url must be absolute, like https://www.example.com/')
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')

    site_dir = (Path(args.workspace) / re.sub(r'[^\w.-]', '_', host)).resolve()
    report_dir = site_dir / 'reports' / datetime.now().strftime('%Y%m%d_%H%M%S')
    report_dir.mkdir(parents=True)

    credentials = SiteProfile.from_file(args.profile).credentials if args.profile else {}
    secrets = [os.environ[name] for name in credentials.values() if os.environ.get(name)]

    print(f'Exploring {args.url} ({args.mode} mode, up to {args.max_steps} steps)...', flush=True)
    code = explore(args, site_dir, report_dir, secrets)
    if code != 0 and not (report_dir / 'dataset.json').exists():
        # Usually Chrome failing to start on a busy machine, which is worth one more try
        print('Exploration stored nothing, so trying once more...', flush=True)
        (report_dir / 'exploration.log').replace(report_dir / 'exploration_attempt_1.log')
        code = explore(args, site_dir, report_dir, secrets)
    if code != 0:
        print(f'Exploration exited with code {code}. See {report_dir / "exploration.log"}', flush=True)

    test_env = {'QA_HEADED': '1'} if args.visible else {}
    for keyword, env_name in credentials.items():
        if 'pass' in keyword.lower() and os.environ.get(env_name):
            test_env['TEST_PASSWORD'] = os.environ[env_name]
    if args.profile:
        username = SiteProfile.from_file(args.profile).value_for('username')
        if username:
            test_env['TEST_USERNAME'] = username

    print('Generating and running tests, writing test cases, looking for bugs...', flush=True)
    store = WebsiteKnowledgeStore(storage_dir=site_dir / 'knowledge', enable_vector=False)
    llm = None
    if args.llm:
        ensure_llm_ready()
        llm = local_llm()
    result = run_qa(
        store, host, args.url, report_dir, test_env, bool(args.profile),
        environment=SiteProfile.from_file(args.profile).environment if args.profile else 'production',
        requirements=read_requirements(args.requirements) if args.requirements else None,
        llm=llm,
    )

    print('\n' + render_report(result))
    print(f'Report and test files: {report_dir}')
    return {FAIL: 1, INCONCLUSIVE: 2}.get(result.verdict, 0)


if __name__ == '__main__':
    sys.exit(main())
