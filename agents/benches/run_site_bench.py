#!/usr/bin/env python
"""
Runs the learning agent on real sites it was never tuned against and scores it against hand-checked answer keys in
learning_agent/site_keys/, after every visit. --repeat starts each site again from nothing, as results vary between runs.
Forms are allowed only on sites the user approved.

    python benches/run_site_bench.py --runs 2 --headless
    python benches/run_site_bench.py --sites toolshop --runs 3 --repeat 2 --label after-change
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from run_accuracy_check import COLUMNS, score_visit

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[1] / 'vendor')]  # agents/ and the vendored browser-use
from qa_agents.learning_agent.run import run_once
from qa_agents.paths import AGENTS_DIR, DATA_HOME

from qa_agents.llm.llm_readiness import LlmNotReady, ensure_llm_ready
from qa_agents.learning_agent.tests.sector_sites import AnswerKey

KEYS = AGENTS_DIR / 'qa_agents' / 'learning_agent' / 'site_keys'
APPROVED_FOR_FORMS = {'practicesoftwaretesting.com', 'parabank.parasoft.com', 'opensource-demo.orangehrmlive.com'}  # the user approved forms and test accounts on these only
UNDERSTOOD = ('journeys_known', 'journeys_worked', 'state_needs', 'field_rules', 'data_findings', 'controls_tried', 'controls_seen', 'component_kinds_tried', 'component_kinds_seen', 'llm_calls')


def load_key(path: Path) -> tuple[str, AnswerKey]:
    data = json.loads(path.read_text(encoding='utf-8'))
    key = AnswerKey(data['pages'], data['messages'], [tuple(r) for r in data['relationships']], data['outcomes'], data['purposes'],
                    journeys=[tuple(j) for j in data.get('journeys', [])])
    return data['url'], key


async def bench_site(name: str, args: argparse.Namespace) -> list[list[dict]]:
    url, key = load_key(KEYS / f'{name}.json')
    host = urlsplit(url).hostname
    repeats = []
    for repeat in range(args.repeat):
        site_dir = Path(tempfile.mkdtemp(prefix=f'bench_{name}_{repeat}_')) / host
        options = argparse.Namespace(url=url, actions=args.actions, headless=args.headless, allow_forms=host in APPROVED_FOR_FORMS, allow_scripts=False,
                                     upload_file=[], vision=False, no_prompt_library=False, allow_test_passwords=True)
        visits = []
        for _ in range(args.runs):
            (await run_once(options, site_dir, host, None)).close()
            visits.append(score_visit(site_dir, host, key, set()))
        repeats.append(visits)
    return repeats


def print_table(results: dict[str, list[list[dict]]]) -> None:
    shown = [c for c in COLUMNS if c != 'relationships']
    print('\n site      rep visit | ' + ' | '.join(f'{c[:10]:>10}' for c in [*shown, *UNDERSTOOD]))
    for name, repeats in results.items():
        for r, visits in enumerate(repeats, 1):
            for v, visit in enumerate(visits, 1):
                cells = [('n/a' if visit[c] is None else f'{visit[c]}%') for c in shown] + [str(visit[c]) for c in UNDERSTOOD]
                print(f' {name:9} {r:>3} {v:>5} | ' + ' | '.join(f'{cell:>10}' for cell in cells))
            mistakes = {k: n for k, n in visits[-1]['discipline'].items() if k not in ('checks', 'submits', 'negative_submits') and n}
            print(f'           discipline mistakes: {mistakes or "none"}')


async def main() -> int:
    parser = argparse.ArgumentParser(description='Score the learning agent on real sites with hand-checked answer keys.')
    names = sorted(p.stem for p in KEYS.glob('*.json'))
    parser.add_argument('--sites', nargs='*', default=names, choices=names)
    parser.add_argument('--runs', type=int, default=2, help='Visits per site')
    parser.add_argument('--repeat', type=int, default=1, help='Times to start each site again from nothing, to see how much results vary')
    parser.add_argument('--actions', type=int, default=40)
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--label', default='')
    args = parser.parse_args()
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    try:
        ensure_llm_ready()
    except LlmNotReady as e:
        print(f'Stopped before any site: {e}', flush=True)
        return 1

    results = {name: await bench_site(name, args) for name in args.sites}
    print_table(results)
    history = DATA_HOME / 'site_bench_results.jsonl'
    with open(history, 'a', encoding='utf-8') as output:
        output.write(json.dumps({'at': datetime.now(timezone.utc).isoformat(), 'label': args.label, 'runs': args.runs, 'repeat': args.repeat, 'results': results}) + '\n')
    print(f'\nSaved to {history}')
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
