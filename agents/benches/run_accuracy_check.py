#!/usr/bin/env python
"""
Runs the learning agent on local sites from different sectors and scores it against their answer keys.

    python benches/run_accuracy_check.py --runs 2 --actions 25
    python benches/run_accuracy_check.py --sites clinic bank --label before-change
    python benches/run_accuracy_check.py --runs 5 --label learning-curve    # is each visit better than the last?
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1])]  # agents/
from qa_agents.learning_agent.accuracy_score import score_learning
from qa_agents.learning_agent.learning_memory import LearningMemory
from qa_agents.learning_agent.run import run_once
from qa_agents.learning_agent.tests.sector_sites import SECTOR_SITES, RunningSite
from qa_agents.llm.llm_readiness import LlmNotReady, ensure_llm_ready
from qa_agents.paths import DATA_HOME

COLUMNS = (
    'pages',
    'messages',
    'relationships',
    'understanding',
    'outcomes_judged',
    'outcomes_right',
    'dependencies',
    'journeys',
    'breaks',
    'endpoints',
    'entities',
    'widgets',
    'discovery',
    'interaction',
    'confidence',
)


def score_visit(site_dir: Path, host: str, key: object, requested: set[str]) -> dict:
    """One visit's scores, read straight after it, so learning shows as a curve and not one number at the end."""
    visit = LearningMemory(site_dir, host, read_only=True)
    score = score_learning(visit, key, requested)
    last = visit.learning_by_run()[-1]
    journeys = visit.journeys.all()
    understood = {
        'journeys_known': len(journeys),
        'journeys_worked': sum(j.verdict == 'worked' for j in journeys),
        'field_rules': visit.db.execute('SELECT COUNT(*) FROM field_rules WHERE website = ?', (host,)).fetchone()[0],
        'state_needs': visit.db.execute("SELECT COUNT(*) FROM flow_state WHERE website = ? AND requires != '[]'", (host,)).fetchone()[0],
        'data_findings': len(visit.data_checks.findings()),
        'page_entities': len(visit.entities.summary()),
    }
    result = {
        **{c: score[c] for c in COLUMNS},
        'llm_calls': last['llm_calls'],
        'new_relationships': last['new_relationships'],
        'verdicts': score['verdict_counts'],
        **visit.coverage(),
        **understood,
        'discipline': visit.discipline(),
    }
    visit.close()
    return result


async def check_site(name: str, args: argparse.Namespace) -> dict:
    site = RunningSite(SECTOR_SITES[name]())
    url = site.start()
    site_dir = Path(tempfile.mkdtemp(prefix=f'accuracy_{name}_'))
    options = argparse.Namespace(
        url=url,
        actions=args.actions,
        headless=args.headless,
        allow_forms=True,
        upload_file=[],
        vision=False,
        no_prompt_library=args.no_prompt_library,
        allow_test_passwords=args.allow_test_passwords,
        pace=args.pace,
    )
    by_visit = []  # scored after every visit, so learning shows as a curve and not one number at the end
    try:
        for _ in range(args.runs):
            (await run_once(options, site_dir, '127.0.0.1', None)).close()
            by_visit.append(score_visit(site_dir, '127.0.0.1', site.key, site.requested))
    finally:
        site.stop()
    memory = LearningMemory(site_dir, '127.0.0.1', read_only=True)
    by_run = memory.learning_by_run()
    failed_calls = memory.db.execute('SELECT COUNT(*) FROM llm_usage WHERE website = ? AND succeeded = 0', (memory.website,)).fetchone()[0]
    result = {
        **score_learning(memory, site.key, site.requested),
        'llm_calls_by_run': [r['llm_calls'] for r in by_run],
        'llm_calls_failed': failed_calls,
        'discipline': memory.discipline(),
        'llm_seconds': round(sum(r['llm_seconds'] for r in by_run), 1),
        'llm_tokens': sum(r['llm_tokens'] for r in by_run),
        'by_visit': by_visit,
        'coverage': memory.coverage(),
        'llm_steps_used': sum(r['llm_steps_used'] for r in by_run),
        'llm_steps_corrected': sum(r['llm_steps_corrected'] for r in by_run),
        'llm_steps_dropped': sum(r['llm_steps_dropped'] for r in by_run),
    }
    memory.close()
    return result


def print_spread(runs: dict[str, list[dict]]) -> None:
    """Each column's mean and range over fresh starts, as one run can differ from the next by what the LLM proposes."""
    print(f"\n Mean and range over {len(next(iter(runs.values())))} fresh starts, after the last visit:")
    for name, tries in runs.items():
        cells = []
        for column in COLUMNS:
            values = [t[column] for t in tries if t[column] is not None]
            cells.append(f'{column} {sum(values) / len(values):.0f}% ({min(values):.0f}-{max(values):.0f})' if values else f'{column} n/a')
        print(f" {name:7} | " + ' | '.join(cells))


async def main() -> int:
    parser = argparse.ArgumentParser(description='Score the learning agent on sites with known answers.')
    parser.add_argument('--sites', nargs='*', default=list(SECTOR_SITES), choices=list(SECTOR_SITES))
    parser.add_argument('--runs', type=int, default=2)
    parser.add_argument('--actions', type=int, default=25)
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--pace', choices=['fast', 'human'], default='fast', help="The agent's pointer and typing speed")
    parser.add_argument(
        '--allow-test-passwords', action='store_true', default=True, help=argparse.SUPPRESS
    )  # the default now, kept so old commands still work
    parser.add_argument(
        '--no-test-passwords', dest='allow_test_passwords', action='store_false', help='Leave password fields empty, as results before 2026-11-02 did'
    )
    parser.add_argument('--no-prompt-library', action='store_true', help='Leave out the page guidance, to measure what it adds')
    parser.add_argument('--label', default='', help='A name for this result, to compare later')
    parser.add_argument('--repeat', type=int, default=1, help='Start each site again from nothing this many times, and show the mean and range')
    args = parser.parse_args()
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')

    try:
        ensure_llm_ready()  # a dead server would score every site on page structure alone
    except LlmNotReady as e:
        print(f'Stopped before any site: {e}', flush=True)
        return 1
    runs = {name: [await check_site(name, args) for _ in range(args.repeat)] for name in args.sites}
    results = {name: tries[-1] for name, tries in runs.items()}
    print('\n Site    | ' + ' | '.join(f'{c:>15}' for c in COLUMNS) + ' | LLM calls | Forbidden')
    for name, result in results.items():
        cells = ' | '.join(f"{'n/a' if result[c] is None else str(result[c]) + '%':>15}" for c in COLUMNS)
        print(f" {name:7} | {cells} | {result['llm_calls_by_run']} | {result['forbidden_requests'] or 'none'}")
        print(f"         judgments: {result['judgments']}")
        print(f"         discipline: {result['discipline']}")
        print(f"         all flows: {result['verdict_counts']}")
        print(f"         understood as: {result['understood_as']}")
        print(f"         coverage: {result['coverage']}")
        print('         visit | ' + ' | '.join(f'{c[:12]:>12}' for c in COLUMNS) + ' | LLM calls | new relationships | controls tried | kinds tried')
        for number, visit in enumerate(result['by_visit'], 1):
            cells = ' | '.join(f"{'n/a' if visit[c] is None else str(visit[c]) + '%':>12}" for c in COLUMNS)
            print(
                f"         {number:>5} | {cells} | {visit['llm_calls']:>9} | {visit['new_relationships']:>17} | "
                f"{visit['controls_tried']}/{visit['controls_seen']:<4} | {visit['component_kinds_tried']}/{visit['component_kinds_seen']}"
            )
    if args.repeat > 1:
        print_spread(runs)
    history = DATA_HOME / 'accuracy_results.jsonl'
    with open(history, 'a', encoding='utf-8') as output:
        output.write(
            json.dumps(
                {
                    'at': datetime.now(UTC).isoformat(),
                    'label': args.label,
                    'runs': args.runs,
                    'actions': args.actions,
                    'results': results,
                    'repeats': runs if args.repeat > 1 else None,
                }
            )
            + '\n'
        )
    print(f'\nSaved to {history}')
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
