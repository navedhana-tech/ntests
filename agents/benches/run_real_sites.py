#!/usr/bin/env python
"""
Every kind of tester on public practice sites, politely: one short learning visit, the smoke suite, the API reads, the
accessibility, speed, visual and passive security reviews, and the main journeys in Chrome and Firefox. Then a report
per site of what each found, and every confirmed bug listed for the false-alarm review (real, demo quirk or false alarm).

Polite means: an action at most every QA_PACE_SECONDS (1.5 s here), a small action budget, no load and no active
security probes: those are for a test environment the client owns. Forms only with --forms, and then never an account:
no password is typed, so nothing is signed up for or signed in to, and no API writes. Runs in its own workspace, so
nothing touches the user's projects.

    python benches/run_real_sites.py --headless
    python benches/run_real_sites.py --sites saucedemo herokuapp --label retry
    python benches/run_real_sites.py --headless --forms --sites restfulbooker toolshop-bugs
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

AGENTS = Path(__file__).resolve().parents[1]
SITES = {
    'orangehrm': 'https://opensource-demo.orangehrmlive.com/web/index.php/auth/login',
    'toolshop': 'https://practicesoftwaretesting.com/',
    'parabank': 'https://parabank.parasoft.com/parabank/index.htm',
    'saucedemo': 'https://www.saucedemo.com/',
    'herokuapp': 'https://the-internet.herokuapp.com/',
    'restfulbooker': 'https://automationintesting.online/',  # a B&B with bugs left in on purpose
    'toolshop-bugs': 'https://with-bugs.practicesoftwaretesting.com/',  # the tool shop with its bugs switched on
}
PACE_SECONDS = 1.5
STEPS = [  # (what, the qa command after its project name); each step gets --url and --json
    ('learn', ['learn', '--visits', '1', '--actions', '25']),
    ('functional', ['test', '--suite', 'smoke', '--no-learning']),
    ('api', ['test-api']),
    ('accessibility', ['audit', '--only', 'accessibility']),
    ('speed', ['audit', '--only', 'speed']),
    ('visual', ['audit', '--only', 'visual']),
    ('security', ['audit', '--only', 'security']),
    ('compatibility', ['audit', '--only', 'compatibility', '--browsers', 'chrome,firefox']),
]
STEP_SECONDS = 1800  # a step that takes longer is stopped and reported as such


def run_step(name: str, url: str, command: list[str], workspace: Path, headless: bool, log: Path, forms: bool = False, accounts: bool = False) -> dict:
    env = {**os.environ, 'QA_WORKSPACE': str(workspace), 'QA_PACE_SECONDS': str(PACE_SECONDS), 'PYTHONIOENCODING': 'utf-8',
           'PYTHONPATH': os.pathsep.join([str(AGENTS), str(AGENTS / 'vendor')])}
    args = [sys.executable, '-u', '-m', 'qa_agents.cli', command[0], name, *command[1:], '--url', url, '--json']
    if forms:
        args += ['--allow-forms'] + ([] if accounts else ['--no-accounts'])
    if not headless:
        args.append('--watch')
    began = time.monotonic()
    with log.open('a', encoding='utf-8') as out:
        out.write(f'\n$ {" ".join(args)}\n')
        out.flush()
        try:
            code = subprocess.run(args, cwd=AGENTS, env=env, stdout=out, stderr=subprocess.STDOUT, timeout=STEP_SECONDS).returncode
        except subprocess.TimeoutExpired:
            code = None
    return {'exit': code, 'seconds': round(time.monotonic() - began)}


def results_of(workspace: Path, name: str) -> list[dict]:
    """Every results.json the steps wrote for this site, oldest first."""
    found = []
    for path in sorted((workspace / name).rglob('results.json'), key=lambda p: p.stat().st_mtime):
        try:
            found.append({'path': str(path), **json.loads(path.read_text(encoding='utf-8'))})
        except (OSError, ValueError):
            continue
    return found


def confirmed(saved: dict) -> list[dict]:
    """What a step reports as a bug: the testers' confirmed bugs, and the specialists' faults (each confirmed by a second look)."""
    bugs = [b for b in saved.get('bugs') or [] if b.get('status') in ('confirmed', 'confirmed on re-run')]
    return [{'kind': saved.get('kind') or saved.get('feature') or 'functional', 'title': b.get('title', ''), 'severity': b.get('severity', ''),
             'page': (b.get('routes') or [b.get('page', '')])[0] if b.get('routes') or b.get('page') else '',
             'evidence': '; '.join([str(b.get('actual', '')), *map(str, b.get('evidence') or [])])[:400], 'standard': b.get('standard', '')}
            for b in bugs]


def report(name: str, url: str, steps: dict[str, dict], saved: list[dict]) -> str:
    lines = [f'# {name}: {url}', '', '| Step | Exit | Seconds |', '|---|---|---|']
    lines += [f"| {step} | {s['exit'] if s['exit'] is not None else 'stopped (too long)'} | {s['seconds']} |" for step, s in steps.items()]
    lines += ['', '## What each found', '']
    for s in saved:
        results = s.get('results') or []
        counts: dict[str, int] = {}
        for r in results:
            counts[r.get('status', '?')] = counts.get(r.get('status', '?'), 0) + 1
        bugs = confirmed(s)
        lines.append(f"- **{s.get('kind') or s.get('feature') or 'functional'}**: {len(results)} cases or screens "
                     f"({', '.join(f'{k} {v}' for k, v in sorted(counts.items())) or 'none'}), {len(bugs)} confirmed")
        lines += [f"  - {b['severity']} {b['title'][:120]}{' on ' + b['page'] if b['page'] else ''}" for b in bugs]
        gaps = s.get('gaps') or []
        lines += [f'  - not covered: {g}' for g in gaps[:6]]
    return '\n'.join(lines) + '\n'


def main() -> int:
    parser = argparse.ArgumentParser(description='Every tester on the public practice sites, politely, with a report per site.')
    parser.add_argument('--sites', nargs='*', default=list(SITES), choices=list(SITES))
    parser.add_argument('--steps', nargs='*', default=[s for s, _ in STEPS], choices=[s for s, _ in STEPS])
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--out', help='Where the reports go (default: workspace/real_sites/<time>)')
    parser.add_argument('--label', default='')
    parser.add_argument('--accounts', action='store_true',
                        help='With --forms: sign in with the logins a site shows and sign up made-up accounts. Only where you may, like a test site')
    parser.add_argument('--visits', type=int, default=1, help='Learning visits per site (default 1)')
    parser.add_argument('--actions', type=int, default=25, help='Actions per learning visit (default 25)')
    parser.add_argument('--forms', action='store_true', help='Send forms with made-up values; still no accounts, no passwords, no API writes')
    args = parser.parse_args()
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    out = Path(args.out) if args.out else AGENTS.parent / 'workspace' / 'real_sites' / datetime.now().strftime('%Y%m%d-%H%M')
    out.mkdir(parents=True, exist_ok=True)
    workspace = Path(tempfile.mkdtemp(prefix='real_sites_'))
    summary = {}
    for name in args.sites:
        url, steps = SITES[name], {}
        print(f'== {name}: {url}', flush=True)
        for step, command in STEPS:
            if step in args.steps:
                if step == 'learn':
                    command = ['learn', '--visits', str(args.visits), '--actions', str(args.actions)]
                steps[step] = run_step(name, url, command, workspace, args.headless, out / f'{name}.log', args.forms, args.accounts)
                print(f"   {step:14} exit {steps[step]['exit']} in {steps[step]['seconds']} s", flush=True)
        saved = results_of(workspace, name)
        (out / f'{name}.md').write_text(report(name, url, steps, saved), encoding='utf-8')
        summary[name] = {'steps': steps, 'confirmed': [b for s in saved for b in confirmed(s)]}
    (out / 'confirmed.json').write_text(json.dumps(summary, indent=1), encoding='utf-8')
    with open(AGENTS.parent / 'workspace' / 'real_sites_results.jsonl', 'a', encoding='utf-8') as history:
        record = {'at': datetime.now(UTC).isoformat(), 'label': args.label, 'forms': args.forms, 'accounts': args.accounts, 'visits': args.visits, 'actions': args.actions}
        history.write(json.dumps({**record, 'out': str(out), 'summary': summary}) + '\n')
    total = sum(len(s['confirmed']) for s in summary.values())
    print(f'\n{total} confirmed findings across {len(summary)} sites, for review: {out / "confirmed.json"}\nReports: {out}', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
