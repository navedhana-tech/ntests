#!/usr/bin/env python
"""
Tests a website, or one feature of it, from what the learning agent knows about it, and writes the test cases, the results,
the bugs and a report. When nothing is known about the site, or about the feature asked for, the learning agent learns it
first. Forms are sent only on sites approved for them, or on a local development host.

    python run_functional_tests.py https://practicesoftwaretesting.com/
    python run_functional_tests.py https://practicesoftwaretesting.com/ --feature "sign in"
    python run_functional_tests.py http://127.0.0.1:8000/ --feature booking --out ../reports/booking
    python run_functional_tests.py https://staging.example.com/ --feature leave --profile site.json   (a test login from env vars)

Writes to the output folder (default: test_runs/<time> in the site's folder in the learning agent's workspace):
    test_cases.html   the cases drafted, before anything runs
    report.html       the cases with their results, and the bugs found
    bugs/BUG-*.md     one file per bug
    results.json      every result, for other tools
    knowledge/        the knowledge the run used, as it was when it started
Exit code: 0 without confirmed bugs, 1 with confirmed bugs, 2 when it could not test.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from run_learning_agent import WORKSPACE, run_once
from run_site_bench import APPROVED_FOR_FORMS

from browser_use.agents.functional.bugs import write_bug_reports
from browser_use.agents.functional.cases import build_cases
from browser_use.agents.functional.report import write_report
from browser_use.agents.functional.runner import FAILED, browser_factory, copy_memory, run_case
from browser_use.agents.functional.triage import CONFIRMED, confirm, triage
from browser_use.agents.llm_readiness import LlmNotReady, ensure_llm_ready
from browser_use.exploration.safety import is_local_dev_host
from browser_use.exploration.views import SiteProfile
from browser_use.learning_agent.knowledge import KnowledgePackage, export
from browser_use.learning_agent.learning_memory import LearningMemory


async def learn(url: str, host: str, site_dir: Path, visits: int, actions: int, headless: bool, allow_forms: bool, profile: SiteProfile | None = None) -> None:
    options = argparse.Namespace(url=url, actions=actions, headless=headless, allow_forms=allow_forms, allow_scripts=False, upload_file=[], vision=False,
                                 no_prompt_library=False, allow_test_passwords=True)
    for _ in range(visits):
        (await asyncio.wait_for(run_once(options, site_dir, host, profile), timeout=900)).close()


def snapshot(site_dir: Path, host: str, run_dir: Path) -> KnowledgePackage:
    """The knowledge as it is now, exported into the run's folder: the run reads only this, so learning that happens later
    can't change what its cases were drafted from."""
    memory = LearningMemory(site_dir, host, read_only=True)
    try:
        return KnowledgePackage(export(memory, run_dir / 'knowledge'))
    finally:
        memory.close()


async def main() -> int:
    parser = argparse.ArgumentParser(description='Test a website, or one of its features, from what the learning agent knows about it.')
    parser.add_argument('url')
    parser.add_argument('--feature', default='', help='Test only this feature, in your words: "booking", "sign in", "search"')
    parser.add_argument('--out', help='Where to write the cases, results and report')
    parser.add_argument('--learn-visits', type=int, default=2, help='Visits the learning agent makes when the site or the feature is not known yet')
    parser.add_argument('--no-learning', action='store_true', help='Only test what is known now, even if that is nothing')
    parser.add_argument('--actions', type=int, default=40, help='Most actions in each learning visit')
    parser.add_argument('--no-confirm', action='store_true', help="Don't re-run each bug's shortest case to confirm it")
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--profile', help='Site profile JSON, as for run_learning_agent.py: test values, and env var names of a test login')
    parser.add_argument('--workspace', default=str(WORKSPACE.parent / 'learning_agent_workspace'))
    args = parser.parse_args()
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')

    host = urlsplit(args.url).hostname
    if not host:
        parser.error('url must be absolute, like https://www.example.com/')
    # Forms and test accounts only where the user allowed them, or on the user's own app on a local development host
    allow_forms = host in APPROVED_FOR_FORMS or is_local_dev_host(args.url)
    profile = SiteProfile.from_file(args.profile) if args.profile else None
    site_dir = (Path(args.workspace) / re.sub(r'[^\w.-]', '_', host)).resolve()
    run_dir = Path(args.out).resolve() if args.out else site_dir / 'test_runs' / datetime.now().strftime('%Y%m%d-%H%M%S')
    try:
        ensure_llm_ready()
    except LlmNotReady as e:
        print(f'Stopped before testing: {e}', flush=True)
        return 2
    print(f'Testing {args.url}' + (f' (feature: {args.feature})' if args.feature else '') + f"; forms {'allowed' if allow_forms else 'not allowed'}", flush=True)

    known = (site_dir / 'site_memory.db').exists()
    if not known and not args.no_learning:
        print(f'\nNothing is known about {host} yet: the learning agent learns it first ({args.learn_visits} visits)', flush=True)
        await learn(args.url, host, site_dir, args.learn_visits, args.actions, args.headless, allow_forms, profile)
    if not (site_dir / 'site_memory.db').exists():
        print(f'Nothing is known about {host}, so there is nothing to test. Run without --no-learning to learn it first.', flush=True)
        return 2
    package = snapshot(site_dir, host, run_dir)
    cases = build_cases(package, args.feature or None)
    if not cases and args.feature and not args.no_learning:
        # The feature isn't in what was learned: learn more, then look again. ponytail: more visits, not visits aimed at the
        # feature; aiming the learning agent at one feature is the upgrade when this misses too often
        print(f'\nNothing known matches "{args.feature}": the learning agent learns more first ({args.learn_visits} visits)', flush=True)
        await learn(args.url, host, site_dir, args.learn_visits, args.actions, args.headless, allow_forms, profile)
        package = snapshot(site_dir, host, run_dir)
        cases = build_cases(package, args.feature)
    if not cases:
        print(f"\nNo test cases: nothing known {'matches ' + repr(args.feature) if args.feature else 'about the site can be tested yet'}.", flush=True)
        return 2

    print(f"\nTest cases drafted: {write_report(cases, package, run_dir / 'test_cases.html', args.url, feature=args.feature)}", flush=True)
    memory = LearningMemory(copy_memory(site_dir, run_dir), host)
    factory = browser_factory(args.url, memory, site_dir, run_dir, headless=args.headless, allow_forms=allow_forms, profile=profile)
    results = []
    try:
        for number, case in enumerate(cases, 1):
            print(f'\n[{number}/{len(cases)}] {case.kind}: {case.title[:90]}', flush=True)
            result = await run_case(case, memory, args.url, factory, out_dir=run_dir, session=number)
            print(f'    {result.status.upper()}: {result.actual[:150]}', flush=True)
            results.append(result)
        bugs = triage(results, cases)
        if bugs and not args.no_confirm:
            print(f'\nRe-running the shortest case of each of {len(bugs)} bugs in a clean browser', flush=True)
            await confirm(bugs, cases, lambda case: run_case(case, memory, args.url, factory, out_dir=run_dir, session=len(results) + 1, attempt=2))
    finally:
        memory.close()

    write_bug_reports(bugs, run_dir, args.url, 'local development' if is_local_dev_host(args.url) else args.url)  # numbers them, most severe first
    report = write_report(cases, package, run_dir / 'report.html', args.url, results, feature=args.feature, bugs=bugs)
    (run_dir / 'results.json').write_text(json.dumps({'url': args.url, 'feature': args.feature, 'results': [r.model_dump() for r in results],
                                                      'bugs': [b.model_dump() for b in bugs]}, indent=1), encoding='utf-8')
    counts = {s: sum(r.status == s for r in results) for s in ('passed', 'failed', 'blocked', 'not run', 'inconclusive')}
    confirmed = [b for b in bugs if b.status == CONFIRMED]
    print(f"\n{len(cases)} test cases: {', '.join(f'{n} {s}' for s, n in counts.items() if n)}")
    print(f'{sum(r.status == FAILED for r in results)} failed cases come down to {len(bugs)} bugs, {len(confirmed)} confirmed:')
    for bug in bugs:
        print(f'  {bug.id} {bug.severity:8} {bug.status:22} {bug.title[:90]}')
    print(f'\nReport: {report}\nBugs: {run_dir / "bugs"}')
    return 1 if confirmed else 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
