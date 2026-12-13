#!/usr/bin/env python
"""
Scores the API tester on API-only bugs. The learning agent learns a local site (chain, or admin) as it works; then the API bugs
are planted and the API tester runs every case it drafted from the learned API catalog, signed in the way the learner learned.
A planted bug is found when a failed case shows it; a failure no planted bug explains is a false alarm.

    python benches/run_api_bench.py --site chain
    python benches/run_api_bench.py --site admin --bugs edit_not_persisted --label after-change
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
from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
from qa_agents.functional.api_tests import Sessions, browser_sign_in, draft, endpoints_from, run_all
from qa_agents.functional.runner import FAILED, browser_factory, copy_memory
from qa_agents.functional.triage import CONFIRMED
from qa_agents.learning_agent.knowledge import KnowledgePackage, export
from qa_agents.learning_agent.learning_memory import LearningMemory
from qa_agents.learning_agent.run import run_once
from qa_agents.learning_agent.tests.sector_sites import AdminSite, ChainSite, RunningSite
from qa_agents.llm.llm_readiness import LlmNotReady, ensure_llm_ready
from qa_agents.paths import DATA_HOME

HOST = '127.0.0.1'
_errors = lambda r, *words: any(all(w in e for w in words) for e in r.site_errors)
# Which failed result shows each planted bug
CHAIN_CAUGHT_BY = {
    'booking_wrong_type_500': lambda r: _errors(r, 'HTTP 500', '/api/bookings'),
    'register_error_trace': lambda r: _errors(r, 'stack trace', '/api/register'),
    'bookings_read_without_sign_in': lambda r: r.kind == 'access' and 'GET /api/bookings' in r.title,
    'bookings_drop_workshop': lambda r: 'GET /api/bookings' in r.title and 'workshop' in r.actual,
}
ADMIN_CAUGHT_BY = {
    'staff_wrong_type_500': lambda r: _errors(r, 'HTTP 500', '/api/staff'),
    'edit_not_persisted': lambda r: 'PATCH' in r.title and 'does not show' in r.actual,
    'staff_list_drops_role': lambda r: 'GET /api/staff' in r.title and 'role' in r.actual,
    'refusal_shows_sql': lambda r: _errors(r, 'SQL text', '/api/staff'),
}
SITES = {'chain': (ChainSite, CHAIN_CAUGHT_BY), 'admin': (AdminSite, ADMIN_CAUGHT_BY)}


async def main() -> int:
    parser = argparse.ArgumentParser(description='Score the API tester on API bugs planted after the site was learned.')
    parser.add_argument('--runs', type=int, default=2, help='Learning visits before testing')
    parser.add_argument('--actions', type=int, default=40)
    parser.add_argument('--site', default='chain', choices=list(SITES))
    parser.add_argument('--bugs', nargs='*', help="Which of the site's API bugs to plant; all by default")
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--pace', choices=['fast', 'human'], default='fast', help="The agent's pointer and typing speed")
    parser.add_argument('--label', default='')
    args = parser.parse_args()
    site_class, CAUGHT_BY = SITES[args.site]
    args.bugs = args.bugs or list(site_class.API_BUGS)
    if unknown := set(args.bugs) - set(site_class.API_BUGS):
        parser.error(f"not API bugs of the {args.site} site: {', '.join(sorted(unknown))}")
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    try:
        ensure_llm_ready()
    except LlmNotReady as e:
        print(f'Stopped before the site: {e}', flush=True)
        return 1

    planted = site_class()
    site = RunningSite(planted)
    url = site.start()
    site_dir = Path(tempfile.mkdtemp(prefix='api_bench_'))
    options = argparse.Namespace(url=url, actions=args.actions, headless=args.headless, allow_forms=True, upload_file=[],
                                 vision=False, no_prompt_library=False, allow_test_passwords=True, pace=args.pace)
    try:
        for _ in range(args.runs):
            (await asyncio.wait_for(run_once(options, site_dir, HOST, None), timeout=900)).close()
        memory = LearningMemory(site_dir, HOST, read_only=True)
        package = KnowledgePackage(export(memory, site_dir / 'website_knowledge'))
        memory.close()
        catalog = package.read('application_data/api_catalog.json')
        operations = package.read('behaviour/operations.json')
        print('\nLearned endpoints:', flush=True)
        for e in catalog:
            print(f"  {e['method']:6} {e['route']:24} statuses {sorted(e.get('statuses') or {})} sessions {e.get('sessions') or {}} {e.get('sent_as') or ''}", flush=True)
        endpoints = endpoints_from(catalog)
        cases = draft(endpoints, operations)
        planted.bugs = set(args.bugs)
        print(f'\n=== {len(cases)} cases; planted: {", ".join(sorted(planted.bugs))} ===', flush=True)
        run_dir = site_dir / 'test_run'
        test_memory = LearningMemory(copy_memory(site_dir, run_dir), HOST)
        factory = browser_factory(url, test_memory, site_dir, run_dir, headless=args.headless, pace=args.pace)
        gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=[HOST], allow_custom_ports=True, defer_ambiguous_submissions=False,
                                                        allow_credentials=True))
        sessions = Sessions(url, endpoints, gate, browser_sign_in(package, factory), allow_writes=True)

        def show(case, result) -> None:
            print(f'--- {case.title[:90]}\n    {result.status.upper()}: {result.actual[:160]}', flush=True)
        results, bugs = await run_all(cases, sessions, on_result=show)
        test_memory.close()
    finally:
        site.stop()

    failures = [r for r in results if r.status == FAILED]
    print('\n Planted bug                    | found by')
    found = 0
    for bug in args.bugs:
        catches = [r for r in failures if CAUGHT_BY[bug](r)]
        found += bool(catches)
        print(f" {bug:30} | {catches[0].title[:70] if catches else '-'}")
    false_alarms = [r for r in failures if not any(CAUGHT_BY[bug](r) for bug in args.bugs)]
    counts = {s: sum(r.status == s for r in results) for s in ('passed', 'failed', 'blocked', 'not run', 'inconclusive')}
    print(f'\nFound {found} of {len(args.bugs)} planted API bugs; {len(false_alarms)} false alarms; results {counts}')
    print(f'{len(failures)} failed cases, grouped into {len(bugs)} bugs, {sum(b.status == CONFIRMED for b in bugs)} confirmed on a re-run:')
    for bug in bugs:
        print(f'  {bug.id} {bug.severity:8} x{bug.occurrences:<2} {bug.status:22} {bug.title[:90]}')
    for alarm in false_alarms:
        print(f'  false alarm: {alarm.title[:70]}: {alarm.actual[:120]}')
    for r in results:
        if r.status in ('blocked', 'inconclusive'):
            print(f'  {r.status}: {r.title[:70]}: {r.actual[:120]}')
    history = DATA_HOME / 'api_bench_results.jsonl'
    with open(history, 'a', encoding='utf-8') as output:
        output.write(json.dumps({'at': datetime.now(UTC).isoformat(), 'label': args.label, 'site': args.site, 'runs': args.runs, 'bugs': args.bugs,
                                 'found': found, 'false_alarms': len(false_alarms), 'counts': counts, 'results': [r.model_dump() for r in results]}) + '\n')
    print(f'Saved to {history}')
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
