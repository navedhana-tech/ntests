#!/usr/bin/env python3
"""
The release gate end to end, as CI runs it, with no model: the admin bench site with its API bugs planted, the API tester
on it from an OpenAPI file and tagged with a build, then `ntests gate` on that build, writing JUnit XML and a report. The
bugs are planted, so the right verdict is No-go (exit 3); this bench passes only when the gate says so and names a bug.

    python benches/run_gate_bench.py --out gate-out
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from xml.etree import ElementTree as ET

AGENTS = Path(__file__).resolve().parents[1]
BACKEND = AGENTS.parent / 'backend'
sys.path[:0] = [str(AGENTS), str(BACKEND)]

from qa_agents.learning_agent.tests.sector_sites import AdminSite, RunningSite

STAFF = {'type': 'object', 'required': ['id', 'name', 'email', 'role'],
         'properties': {'id': {'type': 'integer'}, 'name': {'type': 'string'}, 'email': {'type': 'string'}, 'role': {'type': 'string'}}}
OPENAPI = {'openapi': '3.0.0', 'info': {'title': 'Office admin', 'version': '1'}, 'paths': {
    '/api/staff': {'get': {'responses': {'200': {'content': {'application/json': {'schema': {
        'type': 'object', 'required': ['total', 'staff'],
        'properties': {'total': {'type': 'integer'}, 'staff': {'type': 'array', 'items': STAFF}}}}}}}}}}}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0].strip())
    parser.add_argument('--out', default='gate-out', help='Where the JUnit XML, the report and the logs go')
    parser.add_argument('--build', default=os.environ.get('GITHUB_SHA', 'local')[:12])
    args = parser.parse_args()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    home = Path(tempfile.mkdtemp(prefix='gate_bench_'))
    env = {**os.environ, 'NTESTS_HOME': str(home), 'PYTHONIOENCODING': 'utf-8',
           'PYTHONPATH': os.pathsep.join([str(AGENTS), str(AGENTS / 'vendor'), str(BACKEND)])}
    spec = home / 'openapi.json'
    spec.write_text(json.dumps(OPENAPI), encoding='utf-8')
    site = AdminSite()
    site.bugs = set(AdminSite.API_BUGS)
    running = RunningSite(site)
    url = running.start()
    try:
        def ntests(*a: str) -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, '-m', 'ntests', *a], cwd=BACKEND, env=env, capture_output=True, text=True, encoding='utf-8')
        made = ntests('project', 'add', '--name', 'Office admin', '--url', url, '--env', 'local')
        project_id = made.stdout.strip().rsplit('(', 1)[-1].rstrip(')')  # Added Office admin (<id>)
        # The API tester writes where the app keeps a project's runs, under its id, as a run of the app would
        tested = subprocess.run([sys.executable, '-m', 'qa_agents.cli', 'test-api', project_id, '--url', url, '--openapi', str(spec),
                                 '--build', args.build],
                                cwd=AGENTS, env={**env, 'QA_WORKSPACE': str(home / 'projects')}, capture_output=True, text=True, encoding='utf-8')
        (out / 'api-tester.log').write_text(tested.stdout + tested.stderr, encoding='utf-8')
        gated = ntests('gate', project_id, '--build', args.build, '--junit', str(out / 'gate.xml'), '--report', str(out / 'gate.md'))
        (out / 'gate.log').write_text(gated.stdout + gated.stderr, encoding='utf-8')
    finally:
        running.stop()
    print(gated.stdout)
    if gated.returncode != 3 or not (out / 'gate.xml').exists():
        print(f'Expected No-go (exit 3) on a build with planted bugs; got exit {gated.returncode}. API tester exit {tested.returncode}; logs in {out}')
        return 1
    failed = [c.get('name') for c in ET.parse(out / 'gate.xml').getroot().iter('testcase') if c.find('failure') is not None]
    print(f'Gate said No-go on build {args.build}, as it should: {len(failed)} failing testcases in {out / "gate.xml"}')
    return 0 if 'Verdict: No-go' in failed and len(failed) > 1 else 1


if __name__ == '__main__':
    sys.exit(main())
