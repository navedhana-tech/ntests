#!/usr/bin/env python
"""
The exploration agent learning a site over repeated runs, in a visible browser. Each run explores,
records flows and relationships in the graph, then the model picks which flows the next run should try.

    python run_learning.py https://www.example.com/ --runs 3 --steps 40
    python run_learning.py https://staging.example.com/ --runs 3 --profile site.json --headless
"""

from __future__ import annotations

import argparse
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

WORKSPACE = Path(__file__).resolve().parent
sys.path.insert(0, str(WORKSPACE.parent))
os.environ.setdefault('ANONYMIZED_TELEMETRY', 'false')

from browser_use.knowledge.flows import known_flows, possible_flows
from browser_use.knowledge.memory_graph import SiteMemory


def main() -> int:
    parser = argparse.ArgumentParser(description='Learn a website by exploring it repeatedly.')
    parser.add_argument('url')
    parser.add_argument('--runs', type=int, default=3)
    parser.add_argument('--steps', type=int, default=40)
    parser.add_argument('--mode', choices=['hybrid', 'fast'], default='hybrid', help='hybrid uses the local model to choose flows')
    parser.add_argument('--profile', help='Site profile JSON: logins (env var names), field values, allowed actions')
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--run-limit', type=int, default=600, help='Seconds allowed for each run')
    parser.add_argument('--workspace', default=str(WORKSPACE.parent / 'learning_workspace'))
    args = parser.parse_args()
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')

    host = urlsplit(args.url).hostname
    if not host:
        parser.error('url must be absolute, like https://www.example.com/')
    site_dir = (Path(args.workspace) / re.sub(r'[^\w.-]', '_', host)).resolve()
    site_dir.mkdir(parents=True, exist_ok=True)
    log = site_dir / 'exploration.log'

    for number in range(1, args.runs + 1):
        print(f'\n=== Run {number} of {args.runs}: exploring {args.url} ({args.steps} steps) ===', flush=True)
        command = [
            sys.executable, str(WORKSPACE / 'run_exploration.py'), '--url', args.url, '--mode', args.mode,
            '--max-steps', str(args.steps), '--max-states', '500', '--no-replay', '--clean-session',
            *(['--headless'] if args.headless else []), *(['--profile', args.profile, '--allow-forms'] if args.profile else []),
        ]
        with open(log, 'a', encoding='utf-8') as output:
            try:
                subprocess.run(
                    command, stdout=output, stderr=subprocess.STDOUT, timeout=args.run_limit,
                    env={**os.environ, 'BROWSER_USE_DATA_DIR': str(site_dir), 'PYTHONIOENCODING': 'utf-8'},
                )
            except subprocess.TimeoutExpired:
                print(f'Stopped after the {args.run_limit}s limit. What it learned so far is kept.')
        summarize(site_dir, host)

    print(f'\nEverything learned is in {site_dir / "knowledge"} and {site_dir / "site_knowledge.md"}')
    return 0


def summarize(site_dir: Path, host: str) -> None:
    db = site_dir / 'knowledge' / 'knowledge.db'
    if not db.exists():
        print('Nothing was stored. See exploration.log.')
        return
    row = sqlite3.connect(db).execute('SELECT id FROM websites WHERE domain = ?', (host,)).fetchone()
    if not row:
        print('Nothing was stored for this site. See exploration.log.')
        return
    memory = SiteMemory(site_dir / 'knowledge', row[0], read_only=True)
    stats = memory.stats()
    print(f"Known: {stats['pages_opened']} of {stats['pages']} pages opened, {stats['components_tried']} of {stats['components']} controls tried, "
          f"{stats['learned_relationships']} relationships, {stats['messages']} messages, {stats['apis']} APIs")
    understanding = memory.understanding()
    if understanding.get('purpose'):
        print(f"Understands the site as: {understanding['purpose']}")
    for flow in understanding.get('main_flows', [])[:8]:
        print(f'  Main flow: {flow}')
    flows = known_flows(memory)
    print(f'{len(flows)} distinct flows seen, for example:')
    for flow in flows[:6]:
        print(f'  {flow[:150]}')
    print(f'{len(possible_flows(memory))} possible flows left to try')
    (site_dir / 'site_knowledge.md').write_text(memory.report(), encoding='utf-8')
    memory.close()


if __name__ == '__main__':
    sys.exit(main())
