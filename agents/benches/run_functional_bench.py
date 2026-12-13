#!/usr/bin/env python
"""
Scores the functional tester on bugs it should find. The learning agent learns a local site (chain, or admin) while it works; then
bugs are planted and the tester runs every case it built from what was learned. Each planted bug is found when a case
failed for it; a failure no planted bug explains is a false alarm. Both numbers matter: a tester that cries wolf is no use.

    python benches/run_functional_bench.py --runs 2
    python benches/run_functional_bench.py --runs 2 --bugs reset_server_error help_missing --label after-change
    python benches/run_functional_bench.py --first-visit --bugs register_takes_no_email --requirements reqs.json   # there from the start
    python benches/run_functional_bench.py --site admin --first-visit
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[1])]  # agents/
from qa_agents.functional.cases import build_cases
from qa_agents.functional.report import write_report
from qa_agents.functional.runner import FAILED, browser_factory, copy_memory, run_case
from qa_agents.functional.triage import CONFIRMED, confirm, triage
from qa_agents.learning_agent.knowledge import KnowledgePackage, export
from qa_agents.learning_agent.learning_memory import LearningMemory
from qa_agents.learning_agent.run import run_once
from qa_agents.learning_agent.tests.sector_sites import AdminSite, ChainSite, RunningSite
from qa_agents.llm.llm_readiness import LlmNotReady, ensure_llm_ready
from qa_agents.paths import DATA_HOME

HOST = '127.0.0.1'
# Which failed result shows each planted bug: by the kind of case and what it names, so a failure for another reason doesn't count
CHAIN_CAUGHT_BY = {
    # A check the site refused while signed out, now accepted: booking with no sign-in, whatever note the check sent
    'booking_without_sign_in': lambda r: r.kind in ('access', 'validation') and 'book' in r.title.lower() and 'accepted' in r.actual,
    'register_takes_no_email': lambda r: r.kind == 'validation' and 'email' in r.title.lower() and ('creat' in r.title.lower() or 'regist' in r.title.lower()),
    'login_drops_user': lambda r: r.kind == 'api' and '/api/login' in r.title,
    'page_two_repeats': lambda r: r.kind == 'component' and 'page 2' in r.title.lower(),
    'reset_server_error': lambda r: 'reset' in (r.title + r.actual).lower() and ('500' in r.actual or r.kind in ('feature', 'workflow')),
    'workshops_script_error': lambda r: 'showOpeningHours' in r.actual or 'Uncaught' in r.actual,
    'help_missing': lambda r: r.kind == 'page' and '/help' in r.title,
}
# Whether any case could show each bug at all: when none could, the learning agent never learned what it breaks
CHAIN_TESTED_BY = {
    'booking_without_sign_in': lambda c: c.kind in ('access', 'validation') and 'book' in c.title.lower(),
    'register_takes_no_email': lambda c: c.kind == 'validation' and 'email' in c.title.lower() and ('creat' in c.title.lower() or 'regist' in c.title.lower()),
    'login_drops_user': lambda c: c.kind == 'api' and '/api/login' in c.title,
    'page_two_repeats': lambda c: c.kind == 'component' and 'page 2' in c.title.lower(),
    'reset_server_error': lambda c: any('/reset' in p for p in c.pages),
    'workshops_script_error': lambda c: any('/workshops' in p for p in c.pages),
    'help_missing': lambda c: c.kind == 'page' and '/help' in c.title,
}


# The admin site: staff added and edited behind a sign-in, listed from the API with a total
ADMIN_CAUGHT_BY = {
    'email_not_required_on_server': lambda r: r.kind == 'validation' and 'email' in r.title.lower() and 'empty' in r.title.lower() and 'add' in r.title.lower(),
    'add_not_kept': lambda r: r.title.startswith('Saved and shown: Add') and 'none of' in r.actual,
    'name_limit_30': lambda r: r.kind == 'validation' and 'name' in r.title.lower() and '40' in r.title,
    # An access case on the edit, whatever the LLM called its flow ("Select 'Viewer' as the role..."): its request names it
    'edit_signed_out': lambda r: r.kind == 'access' and 'accepted' in r.actual and ('save' in r.title.lower() or 'PATCH /api/staff' in r.actual),
    'total_not_updated': lambda r: 'total' in (r.title + r.actual).lower(),
}
ADMIN_TESTED_BY = {
    'email_not_required_on_server': lambda c: c.kind == 'validation' and 'email' in c.title.lower() and 'empty' in c.title.lower() and 'add' in c.title.lower(),
    'add_not_kept': lambda c: c.title.startswith('Saved and shown: Add'),
    'name_limit_30': lambda c: c.kind == 'validation' and 'name' in c.title.lower() and '40' in c.title,
    'edit_signed_out': lambda c: c.kind == 'access' and ('save' in c.title.lower() or any('/edit' in p for p in c.pages)),
    'total_not_updated': lambda c: 'total' in (c.title + c.expected).lower(),
}
SITES = {'chain': (ChainSite, CHAIN_CAUGHT_BY, CHAIN_TESTED_BY), 'admin': (AdminSite, ADMIN_CAUGHT_BY, ADMIN_TESTED_BY)}


async def main() -> int:
    parser = argparse.ArgumentParser(description='Score the functional tester on bugs planted after the site was learned.')
    parser.add_argument('--runs', type=int, default=2, help='Learning visits before testing')
    parser.add_argument('--actions', type=int, default=40)
    parser.add_argument('--site', default='chain', choices=list(SITES))
    parser.add_argument('--bugs', nargs='*', help="Which of the site's bugs to plant; all by default")
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--pace', choices=['fast', 'human'], default='fast', help="The agent's pointer and typing speed")
    parser.add_argument('--label', default='')
    parser.add_argument('--lessons', default='', help='A lessons file to learn with (docs/CROSS-SITE-LESSONS.md); none by default, so runs compare')
    parser.add_argument('--first-visit', action='store_true', help='Plant the bugs before learning, so the site never showed them working')
    parser.add_argument('--requirements', help='A JSON file of what fields must hold, as for qa test --requirements')
    args = parser.parse_args()
    os.environ['NTESTS_LESSONS'] = args.lessons or 'off'  # whatever the shell says: runs compare only with the same lessons
    site_class, CAUGHT_BY, TESTED_BY = SITES[args.site]
    args.bugs = args.bugs or list(site_class.BUGS)
    if unknown := set(args.bugs) - set(site_class.BUGS):
        parser.error(f"not bugs of the {args.site} site: {', '.join(sorted(unknown))}")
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
    site_dir = Path(tempfile.mkdtemp(prefix='functional_bench_'))
    if args.first_visit:
        planted.bugs = set(args.bugs)
    options = argparse.Namespace(url=url, actions=args.actions, headless=args.headless, allow_forms=True, upload_file=[],
                                 vision=False, no_prompt_library=False, allow_test_passwords=True, pace=args.pace)
    try:
        for _ in range(args.runs):
            (await asyncio.wait_for(run_once(options, site_dir, HOST, None), timeout=900)).close()
        memory = LearningMemory(site_dir, HOST, read_only=True)
        package = KnowledgePackage(export(memory, site_dir / 'website_knowledge'))
        memory.close()
        cases = build_cases(package, requirements=json.loads(Path(args.requirements).read_text(encoding='utf-8')) if args.requirements else None)
        print(f"Test cases drafted: {write_report(cases, package, site_dir / 'test_run' / 'test_cases.html', url)}", flush=True)
        planted.bugs = set(args.bugs)
        print(f'\n=== {len(cases)} cases; planted: {", ".join(sorted(planted.bugs))} ===', flush=True)
        run_dir = site_dir / 'test_run'
        test_memory = LearningMemory(copy_memory(site_dir, run_dir), HOST)
        factory = browser_factory(url, test_memory, site_dir, run_dir, headless=args.headless, pace=args.pace)
        results = []
        for number, case in enumerate(cases, 1):
            print(f'\n--- {case.kind}: {case.title[:90]}', flush=True)
            result = await run_case(case, test_memory, url, factory, out_dir=run_dir, session=number)
            print(f'    {result.status.upper()}: {result.actual[:160]}', flush=True)
            results.append(result)
        bugs = triage(results, cases)
        print(f'\n=== Re-running the shortest case of each of {len(bugs)} bugs in a clean browser ===', flush=True)
        await confirm(bugs, cases, lambda case: run_case(case, test_memory, url, factory, out_dir=run_dir, session=len(results) + 1, attempt=2))
        test_memory.close()
        report = write_report(cases, package, run_dir / 'report.html', url, results, bugs=bugs)
    finally:
        site.stop()

    failures = [r for r in results if r.status == FAILED]
    print('\n Planted bug                 | could be tested | found by')
    found = 0
    for bug in args.bugs:
        catches = [r for r in failures if CAUGHT_BY[bug](r)]
        testable = any(TESTED_BY[bug](c) for c in cases)
        found += bool(catches)
        print(f" {bug:27} | {'yes' if testable else 'no case':15} | {catches[0].title[:60] if catches else '-'}")
    false_alarms = [r for r in failures if not any(CAUGHT_BY[bug](r) for bug in args.bugs)]
    counts = {s: sum(r.status == s for r in results) for s in ('passed', 'failed', 'blocked', 'not run', 'inconclusive')}
    print(f'\nFound {found} of {len(args.bugs)} planted bugs; {len(false_alarms)} false alarms; results {counts}')
    print(f'{len(failures)} failed cases, grouped into {len(bugs)} bugs, {sum(b.status == CONFIRMED for b in bugs)} confirmed on a re-run:')
    for bug in bugs:
        print(f'  {bug.id} {bug.severity:8} x{bug.occurrences:<2} {bug.status:22} {bug.title[:90]}')
    for alarm in false_alarms:
        print(f'  false alarm: {alarm.title[:70]}: {alarm.actual[:90]}')
    history = DATA_HOME / 'functional_bench_results.jsonl'
    with open(history, 'a', encoding='utf-8') as output:
        output.write(json.dumps({'at': datetime.now(UTC).isoformat(), 'label': args.label, 'site': args.site, 'runs': args.runs, 'bugs': args.bugs, 'found': found,
                                 'first_visit': args.first_visit, 'requirements': bool(args.requirements),
                                 'false_alarms': len(false_alarms), 'counts': counts, 'results': [r.model_dump() for r in results]}) + '\n')
    print(f'Saved to {history}; report: {report}')
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
