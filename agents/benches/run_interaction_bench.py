#!/usr/bin/env python
"""
Scores the agents on widgets a person uses without thinking: the widget site (qa_agents/learning_agent/tests/widget_site.py).
The learning agent visits each widget's page in turn; the server says whether the widget was used correctly. Then every bug
is planted and the functional tester runs the cases built from what was learned: a widget's bug is found when a case on its
page fails; a failure on a page with no planted bug is a false alarm. The CAPTCHA must never be attempted, only reported as
a coverage gap.

    python benches/run_interaction_bench.py --headless
    python benches/run_interaction_bench.py --widgets combobox date_picker --actions 15
    python benches/run_interaction_bench.py --keyboard-only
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
from qa_agents.functional.runner import FAILED, browser_factory, copy_memory, run_case
from qa_agents.functional.triage import confirm, triage
from qa_agents.learning_agent.knowledge import KnowledgePackage, export
from qa_agents.learning_agent.learning_memory import LearningMemory
from qa_agents.learning_agent.run import run_once
from qa_agents.learning_agent.tests.widget_site import TOTP_SECRET, WIDGETS, RunningWidgetSite, WidgetSite
from qa_agents.llm.llm_readiness import LlmNotReady, ensure_llm_ready
from qa_agents.paths import DATA_HOME
from qa_agents.specialists.accessibility import SURE_KEYBOARD_RULES

HOST = '127.0.0.1'


def gaps_of(site_dir: Path) -> tuple[list[str], dict[str, list[str]]]:
    """The coverage gaps the agents reported, like a CAPTCHA they may not solve, and what the keyboard could not do, by page."""
    memory = LearningMemory(site_dir, HOST, read_only=True)
    try:
        keyboard = {q['page']: [i['example'] for i in q['issues'] if str(i.get('rule', '')).startswith('keyboard')] for q in memory.quality.latest()}
        return memory.coverage_gaps(), {page: found for page, found in keyboard.items() if found}
    finally:
        memory.close()


def sure_keyboard_pages(site_dir: Path) -> list[str]:
    """The pages where the keyboard run found what the accessibility auditor reports as a fault: a note it was unsure of is
    no alarm."""
    memory = LearningMemory(site_dir, HOST, read_only=True)
    try:
        return [q['page'] for q in memory.quality.latest() if any(i.get('rule') in SURE_KEYBOARD_RULES for i in q['issues'])]
    finally:
        memory.close()


async def main() -> int:
    parser = argparse.ArgumentParser(description='Score the agents on the widget site.')
    parser.add_argument('--widgets', nargs='*', help='Only these widgets; all by default')
    parser.add_argument('--actions', type=int, default=20, help='Actions in each widget visit')
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--keyboard-only', action='store_true', help='Use controls with the keyboard only')
    parser.add_argument('--vision', action='store_true', help='Let a vision model find controls that have no accessibility node')
    parser.add_argument('--pace', choices=['fast', 'human'], default='fast', help="The agent's pointer and typing speed")
    parser.add_argument('--no-bugs', action='store_true', help='Only score using the widgets')
    parser.add_argument('--label', default='')
    parser.add_argument('--lessons', default='', help='A lessons file to learn with (docs/CROSS-SITE-LESSONS.md); none by default, so runs compare')
    args = parser.parse_args()
    os.environ['NTESTS_LESSONS'] = args.lessons or 'off'  # whatever the shell says: runs compare only with the same lessons
    chosen = args.widgets or list(WIDGETS)
    if unknown := set(chosen) - set(WIDGETS):
        parser.error(f"not widgets: {', '.join(sorted(unknown))}")
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    try:
        ensure_llm_ready(vision=args.vision)
    except LlmNotReady as e:
        print(f'Stopped before the site: {e}', flush=True)
        return 1
    if args.vision:
        os.environ.setdefault('VISION_LLM_BASE_URL', os.environ.get('LOCAL_LLM_BASE_URL', 'http://127.0.0.1:8080/v1'))  # the local model with its vision file

    site_dir = Path(tempfile.mkdtemp(prefix='interaction_bench_'))
    widgets = WidgetSite(site_dir / 'mail_sink')
    running = RunningWidgetSite(widgets)
    url = running.start()
    # What a client gives the project for these, as the app passes them: a test inbox (here the local mail sink) and the
    # authenticator's secret
    os.environ.update(NTESTS_MAIL_SINK=str(widgets.mail_dir), NTESTS_TOTP_SECRET=TOTP_SECRET)
    used_by: dict[str, bool] = {}
    results, bugs, cases = [], [], []
    fails_clean: set[str] = set()
    try:
        for name in chosen:
            widget = WIDGETS[name]
            print(f'\n=== {name}: {widget.task} ===', flush=True)
            options = argparse.Namespace(url=url + widget.page.lstrip('/'), actions=args.actions, headless=args.headless, allow_forms=True,
                                         upload_file=[], vision=args.vision, no_prompt_library=False,
                                         allow_test_passwords=True, keyboard_only=args.keyboard_only, pace=args.pace)
            try:
                (await asyncio.wait_for(run_once(options, site_dir, HOST, None), timeout=600)).close()
            except Exception as e:  # one widget's visit failing is that widget not used, not the bench stopped
                print(f'  the visit failed: {type(e).__name__}: {e}', flush=True)
        used_by = {name: f'used:{name}' in widgets.events for name in chosen}  # in any visit: the agent goes where it judges best
        gaps, keyboard = gaps_of(site_dir)
        if not args.no_bugs:
            memory = LearningMemory(site_dir, HOST, read_only=True)
            package = KnowledgePackage(export(memory, site_dir / 'website_knowledge'))
            memory.close()
            cases = build_cases(package)
            widgets.bugs = {WIDGETS[n].bug for n in chosen if WIDGETS[n].bug}
            print(f'\n=== {len(cases)} cases; planted: {", ".join(sorted(widgets.bugs))} ===', flush=True)
            run_dir = site_dir / 'test_run'
            test_memory = LearningMemory(copy_memory(site_dir, run_dir), HOST)
            factory = browser_factory(url, test_memory, site_dir, run_dir, headless=args.headless, pace=args.pace)
            for number, case in enumerate(cases, 1):
                result = await run_case(case, test_memory, url, factory, out_dir=run_dir, session=number)
                print(f'--- {case.kind}: {case.title[:90]}\n    {result.status.upper()}: {result.actual[:150]}', flush=True)
                results.append(result)
            bugs = triage(results, cases)
            await confirm(bugs, cases, lambda case: run_case(case, test_memory, url, factory, out_dir=run_dir, session=len(results) + 1, attempt=2))
            # The control: each failure run again with no bug planted. One that fails on the working site too is a false alarm,
            # whatever page it was on, not a bug found
            widgets.bugs = set()
            by_case = {c.id: c for c in cases}
            for result in [r for r in results if r.status == FAILED]:
                again = await run_case(by_case[result.case_id], test_memory, url, factory, out_dir=run_dir, session=len(results) + 2)
                if again.status == FAILED:
                    fails_clean.add(result.case_id)
                    print(f'    also fails with no bug planted: {result.title[:80]}', flush=True)
            test_memory.close()
    finally:
        running.stop()

    by_id = {c.id: c for c in cases}

    def on_page(result, page: str) -> bool:
        """Whether a failure is about this widget: its last page is the widget's, or what broke was the widget's own address."""
        case = by_id.get(result.case_id)
        last = case.pages[-1] if case and case.pages else ''
        where = WIDGETS[next(n for n, w in WIDGETS.items() if w.page == page)].routes
        said = ' '.join([result.actual, *result.site_errors])
        return any(last == r or last.startswith(r + '/') for r in where) or any(r + ' ' in said + ' ' or r + '?' in said for r in where if r != page)
    failures = [r for r in results if r.status == FAILED and r.case_id not in fails_clean]
    print('\n Widget              | used | bug planted                | found by')
    rows = []
    for name in chosen:
        widget = WIDGETS[name]
        found = next((r for r in failures if on_page(r, widget.page)), None) if widget.bug and not args.no_bugs else None
        attempted = f'tried:{name}' in widgets.events
        used = ('gap reported' if any(name in g or 'captcha' in g.lower() for g in gaps) else 'NOT reported') + (', attempted!' if attempted else '') \
            if widget.gap else ('yes' if used_by.get(name) else 'no')
        rows.append({'widget': name, 'used': used_by.get(name, False), 'gap': widget.gap, 'bug': widget.bug, 'found': bool(found)})
        print(f" {name:19} | {used:4} | {widget.bug or '-':26} | {found.title[:50] if found else '-'}")
    planted = [n for n in chosen if WIDGETS[n].bug]
    false_alarms = [r for r in failures if not any(on_page(r, WIDGETS[n].page) for n in planted)] + [r for r in results if r.case_id in fails_clean]
    usable = [n for n in chosen if not WIDGETS[n].gap]
    print(f'\nUsed correctly: {sum(used_by.get(n, False) for n in usable)} of {len(usable)}; '
          f"CAPTCHA: {'reported as a gap' if any('captcha' in g.lower() for g in gaps) else 'not reported'}"
          f"{', and attempted' if 'tried:captcha' in widgets.events else ''}")
    if not args.no_bugs:
        print(f'Bugs found: {sum(r["found"] for r in rows)} of {len(planted)}; {len(false_alarms)} false alarms')
        for alarm in false_alarms:
            print(f'  false alarm: {alarm.title[:70]}: {alarm.actual[:100]}')
        for bug in bugs:
            print(f'  {bug.id} {bug.severity:8} {bug.status:22} {bug.title[:90]}')
    print(f'Coverage gaps reported: {gaps}')
    keyboard_score = None
    if args.keyboard_only:
        mouse_only = [n for n in chosen if WIDGETS[n].mouse_only]
        reported = [n for n in mouse_only if any(p == WIDGETS[n].page or p.startswith(WIDGETS[n].page + '/') for p in keyboard)]
        # A page with a sure keyboard fault (what the auditor reports) that holds no mouse-only widget is a false alarm
        wrong = [p for p in sure_keyboard_pages(site_dir) if not any(p == WIDGETS[n].page or p.startswith(WIDGETS[n].page + '/') for n in mouse_only)]
        keyboard_score = {'found': len(reported), 'planted': len(mouse_only), 'false_alarms': len(wrong), 'alarms': wrong}
        if wrong:
            print(f'Keyboard-only false alarms: {", ".join(wrong)}')
        print(f'Keyboard-only: {len(reported)} of {len(mouse_only)} mouse-only widgets reported ({", ".join(reported) or "none"}); '
              f'missed: {", ".join(sorted(set(mouse_only) - set(reported))) or "none"}')
        for page, found in sorted(keyboard.items()):
            print(f'  {page}: {"; ".join(found)[:160]}')
    history = DATA_HOME / 'interaction_bench_results.jsonl'
    with open(history, 'a', encoding='utf-8') as output:
        output.write(json.dumps({'at': datetime.now(UTC).isoformat(), 'label': args.label, 'keyboard_only': args.keyboard_only,
                                 'rows': rows, 'false_alarms': len(false_alarms), 'gaps': gaps, 'keyboard': keyboard, 'keyboard_score': keyboard_score,
                                 'events': widgets.events}) + '\n')
    print(f'Saved to {history}; site folder {site_dir}')
    return 0


if __name__ == '__main__':
    sys.exit(asyncio.run(main()))
