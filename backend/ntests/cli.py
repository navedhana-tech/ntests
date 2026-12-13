"""ntests from the command line (`python -m ntests`, or `ntests.cmd`). The same backend and data folder as the desktop app, so a
project made in one shows in the other, and runs started here appear in the app's history."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import queue
import signal
import sys
import time
from pathlib import Path

from ntests import Error, __version__, api, findings, gate, health, housekeeping, paths, plans, report, runner, secrets
from ntests.agents import LEARNER
from ntests.events import Event
from ntests.knowledge import Site
from ntests.models import Plan, ProjectInput, RunOptions, wire
from ntests.runner import Ended, Line, PlanEnded
from ntests.store import Store


class Failed(Exception):
    """Ends the command with `error: <message>` and exit code 1."""


def color(code: str, text: str) -> str:
    return f'\x1b[{code}m{text}\x1b[0m' if sys.stdout.isatty() else text


def show(event: Event) -> None:
    verdict = {'worked': color('32', 'worked'), 'did_not_work': color('31', 'did not work'), 'unclear': color('33', 'unclear')}.get(event.verdict or '', '')
    kind, text = event.kind, event.text
    if kind == 'visit':
        print(f"\n{color('1', f'== {text} ==')}")
    elif kind == 'flow_started':
        print(f"  {'check' if event.replay else 'try  '} [{event.importance or 0}] {text}")
    elif kind == 'flow_result':
        print(f'        {text} {verdict}')
    elif kind == 'understood':
        print(f"        {color('36', 'understood:')} {text}{f' | rule: {event.rule}' if event.rule else ''}")
    elif kind == 'refused':
        print(f"        {color('33', 'refused:')} {text}")
    elif kind in ('page_understood', 'page_opened'):
        print(f"  {color('2', 'read' if kind == 'page_understood' else 'open')} {text}")
    elif kind in ('journey', 'experiment'):
        print(f"  {color('35', kind)} {text}")
    elif kind == 'overview':
        print(f"  {color('1', 'site:')} {text}")
    elif kind == 'finding':
        severity = event.severity or 'medium'
        print(f"  {color('31', f'found ({severity}):')} {text}{f' on {event.page}' if event.page else ''}")
    elif kind in ('fatal', 'error'):
        print(f"  {color('31', 'error:')} {text}")
    elif kind not in ('summary', 'output', 'page_visited'):  # a page per line would drown the rest
        print(f'  {text}')


def _stop_on_ctrl_c(stop, message: str) -> None:
    def stopped(*_):
        store = Store.open_default()
        try:
            stop(store)
        finally:
            store.close()
        print(f'\n{message}', file=sys.stderr)
        os._exit(130)

    signal.signal(signal.SIGINT, stopped)


def follow(updates: queue.Queue, store: Store, project, as_json: bool, no_fail: bool, plan: bool) -> int:
    """Prints a run's or a whole plan's updates as they come, and gives the exit code for CI: 0 all worked, 1 a run failed,
    2 flows did not work or an agent reported a high finding, 3 a flow that worked before broke."""
    broken = regressions = 0
    failed = finished = False
    while True:
        try:
            update = updates.get(timeout=0.5)  # a timeout, so Ctrl+C is heard while waiting
        except queue.Empty:
            continue
        if isinstance(update, Line) and update.event:
            event = update.event
            # A high finding an agent reported stops CI like a flow that did not work
            if (event.kind == 'finding' and event.severity == 'high') or (event.kind == 'flow_result' and event.verdict == 'did_not_work'):
                broken += 1
            if as_json:
                print(json.dumps({'type': 'Event', 'event': event.wire()}, ensure_ascii=False), flush=True)
            else:
                show(event)
        elif isinstance(update, Ended):
            run = update.run
            broke = [f for f in findings.of_project(store, project) if f.kind == 'regression' and f.status == 'open' and f.agent == run.agent_id]
            if as_json:
                print(json.dumps({'type': 'Ended', 'run': wire(run), 'brokenThisRun': broken, 'regressions': wire(broke)}, ensure_ascii=False), flush=True)
            else:
                print(f'\n{run.agent_id} {run.status}: {run.summary}')
                for r in broke:
                    print(f"  {color('31', 'regression:')} {r.title}")
            regressions += len(broke)
            failed = failed or run.status != 'completed'
            if not plan:
                finished = True
                break
        elif isinstance(update, PlanEnded):
            if as_json:
                print(json.dumps({'type': 'PlanEnded', 'ok': update.ok, 'summary': update.summary}, ensure_ascii=False), flush=True)
            else:
                print(f"\nplan {'finished' if update.ok else 'stopped early'}:\n{update.summary}")
            failed = failed or not update.ok
            finished = True
            break
    if failed or not finished:
        return 1
    if no_fail or (regressions == 0 and broken == 0):
        return 0
    return 3 if regressions else 2


def _value(text: str):
    """A number or true/false as such, anything else as text."""
    try:
        return json.loads(text)
    except ValueError:
        return text


def cmd_run(store: Store, a) -> int:
    project = store.find_project(a.project)
    bad = next((p for p in a.set if '=' not in p), None)
    if bad is not None:
        raise Failed(f'--set takes NAME=VALUE, not {bad}')
    settings = store.settings()
    options = RunOptions(visits=settings.default_visits if a.visits is None else a.visits,
                         actions=settings.default_actions if a.actions is None else a.actions,
                         headless=a.headless or settings.default_headless, allow_forms=a.forms, vision=a.vision, agent=a.agent or '',
                         values={k: _value(v) for k, v in (p.split('=', 1) for p in a.set)}, build=a.build or '')
    updates: queue.Queue = queue.Queue()
    started = runner.start(store, paths.app_db(), project, options, updates.put)
    if a.json:
        print(json.dumps({'type': 'Started', 'run': wire(started)}, ensure_ascii=False), flush=True)
    elif started.agent_id == LEARNER:
        print(f'Run {started.id} of {project.name} ({options.visits} visits, up to {options.actions} actions each). Log: {started.log_path}')
    else:
        print(f'Run {started.id} of {project.name} by {started.agent_id}. Log: {started.log_path}')
    _stop_on_ctrl_c(lambda s: runner.stop(s, started.id), 'Stopped. What the agents learned so far is kept.')
    return follow(updates, store, project, a.json, a.no_fail, False)


def cmd_resume(store: Store, a) -> int:
    """Carries on a run that stopped early: from its last unfinished case, or with the visits it had left."""
    old = store.run(a.run)
    project = store.project(old.project_id)
    updates: queue.Queue = queue.Queue()
    started = runner.resume(store, paths.app_db(), old.id, updates.put)
    if a.json:
        print(json.dumps({'type': 'Started', 'run': wire(started)}, ensure_ascii=False), flush=True)
    else:
        print(f'Run {started.id} carries on {old.id} of {project.name}. Log: {started.log_path}')
    _stop_on_ctrl_c(lambda s: runner.stop(s, started.id), 'Stopped. What the agents did so far is kept.')
    return follow(updates, store, project, a.json, a.no_fail, False)


def cmd_plan(store: Store, a) -> int:
    project = store.find_project(a.project)
    named = lambda name: next((p for p in store.plans(project.id) if p.name.lower() == name.lower() or p.id == name), None)
    if a.action == 'list':
        for plan in store.plans(project.id):
            steps = ' -> '.join(s.agent or 'learning' for s in plan.steps)
            print(f"{plan.name:<20} {plan.schedule or 'by hand':<16} {steps}  last: {plan.last_started_at or 'never'}")
        return 0
    if a.action == 'add':
        settings = store.settings()
        values = {'suite': a.suite} if a.suite else {}
        steps = [RunOptions(agent=agent, visits=settings.default_visits, actions=settings.default_actions, headless=True, values=dict(values),
                            build=a.build or '') for agent in a.step]
        plan = plans.save(store, Plan(project_id=project.id, name=a.name, steps=steps, schedule=a.schedule, stop_on_failure=not a.keep_going,
                                      gate=a.gate))
        print(f'Added plan {plan.name} ({plan.id})')
        return 0
    plan = named(a.plan)
    if plan is None:
        raise Failed(f'No plan named {a.plan} in {project.name}')
    if a.action == 'remove':
        store.delete_plan(plan.id)
        return 0
    updates: queue.Queue = queue.Queue()
    first = plans.start(store, paths.app_db(), plan, updates.put)
    if a.json:
        print(json.dumps({'type': 'Started', 'plan': wire(plan), 'run': wire(first)}, ensure_ascii=False), flush=True)
    else:
        print(f'Plan {plan.name} on {project.name}: {len(plan.steps)} steps')

    def stop_plan(s: Store) -> None:
        for run in s.running():
            if run.plan_id == plan.id:
                runner.stop(s, run.id)

    _stop_on_ctrl_c(stop_plan, 'Stopped the plan. What the agents learned so far is kept.')
    return follow(updates, store, project, a.json, a.no_fail, True)


def cmd_doctor(store: Store, a) -> int:
    found = health.check(store.settings())
    for check in found.checks:
        fix = f'\n            {check.fix}' if check.fix else ''
        print(f"{color('32', 'ok ') if check.ok else color('31', 'no ')} {check.name:<7} {check.detail}{fix}")
    print(f'Data folder: {found.data_dir}')
    return 0 if found.ready else 1


def cmd_agents(store: Store, a) -> int:
    if a.action in ('on', 'off'):
        listed = api.set_agent_enabled(id=a.id, enabled=a.action == 'on')
    else:
        listed = api.list_agents()
    for agent in listed:
        state = color('31', 'error') if not agent.command else color('2', 'off  ') if not agent.enabled else \
            color('32', 'ready') if agent.ready else color('31', 'no   ')
        print(f'{state} {agent.id:<14} {agent.name:<22} {agent.folder}')
        for c in agent.checks:
            if not c.ok:
                print(f"        {color('31', 'no')} {c.name}: {c.detail} {c.fix}")
    print(f'Add an agent: a folder with an agent.json in {paths.agents_dir()}')
    return 0


def cmd_settings(store: Store, a) -> int:
    settings = store.settings()
    if a.action == 'set':
        if a.key == 'python':
            settings.python = a.value
        elif a.key == 'agent-dir':
            settings.agent_dir = a.value
        elif a.key == 'llm-url':
            settings.llm_url = a.value
        elif a.key in ('visits', 'actions'):
            field = 'default_visits' if a.key == 'visits' else 'default_actions'
            if a.value.isdigit():
                setattr(settings, field, int(a.value))
        elif a.key == 'headless':
            settings.default_headless = a.value == 'true'
        else:
            raise Failed(f'Unknown setting {a.key}')
        store.save_settings(settings)
    print(json.dumps(wire(settings), indent=2, ensure_ascii=False))
    return 0


def cmd_project(store: Store, a) -> int:
    if a.action == 'list':
        for p in store.projects():
            site = Site.open(p)
            o = site.overview() if site else None
            what = f'{o.pages} pages, {o.flows_worked} flows work, {o.flows_broken} did not' if o else 'not visited yet'
            print(f'{p.name:<20} {p.url:<40} {p.environment:<10} {what}')
    elif a.action == 'add':
        p = store.create_project(ProjectInput(name=a.name, url=a.url, environment=a.env, allow_forms=a.forms))
        print(f'Added {p.name} ({p.id})')
    elif a.action == 'remove':
        store.delete_project(store.find_project(a.project).id)
    elif a.action == 'login':
        project = store.find_project(a.project)
        print(f'Value for fields matching "{a.keyword}" (kept in the OS keychain): ', end='', file=sys.stderr, flush=True)
        secrets.save(project.id, a.keyword, sys.stdin.readline().rstrip('\r\n'))
        logins = project.logins + ([] if any(k.lower() == a.keyword.lower() for k in project.logins) else [a.keyword.lower()])
        store.set_logins(project.id, logins)
    elif a.action == 'logout':
        project = store.find_project(a.project)
        with contextlib.suppress(Error):
            secrets.delete(project.id, a.keyword)
        store.set_logins(project.id, [k for k in project.logins if k.lower() != a.keyword.lower()])
    return 0


def cmd_runs(store: Store, a) -> int:
    for r in store.runs(store.find_project(a.project).id, 50):
        print(f'{r.started_at}  {r.agent_id:<15} {r.status:<11} {r.summary}')
    return 0


def cmd_show(store: Store, a) -> int:
    project = store.find_project(a.project)
    site = Site.open(project)
    if site is None:
        print(f'The agents have not visited {project.url} yet. Start with: ntests run "{project.name}"')
        return 0
    o = site.overview()
    print(f"{o.purpose or 'Not described yet.'}\n")
    print(f'Visits {o.visits}  pages {o.pages}  flows work {o.flows_worked}  did not work {o.flows_broken}  unclear {o.flows_unclear}  '
          f'not tried {o.flows_untried}  need login {o.needs_login}')
    for j in site.journeys():
        print(f"journey: {' -> '.join(j.steps)} [{j.verdict.replace('_', ' ') if j.verdict else 'not run yet'}]")
    for rule in o.rules:
        print(f'rule: {rule}')
    return 0


def cmd_findings(store: Store, a) -> int:
    found = [f for f in findings.of_project(store, store.find_project(a.project)) if a.all or f.status == 'open']
    if a.json:
        print(json.dumps(wire(found), indent=2, ensure_ascii=False))
        return 0
    for f in found:
        print(f'{f.id} {f.severity:<6} {f.status:<9} {f.agent:<15} {f.title}\n         {f.evidence}')
    print(f'{len(found)} findings')
    return 0


NO_GO_EXIT = 3


def cmd_quarantine(store: Store, a) -> int:
    """The flaky cases the gate found, and the owner's decision on each: quarantined cases count as a risk, not a No-go."""
    project = store.find_project(a.project)
    listed = gate.decide_quarantine(store, project.id, a.item, a.decision, a.note or '') if a.item else store.quarantine(project.id)
    if a.json:
        print(json.dumps(listed, ensure_ascii=False))
        return 0
    for item_id, entry in listed.items():
        print(f"{entry.get('decision', ''):<12} {entry.get('title', '')[:70]:<70} {item_id}")
    if not listed:
        print('No flaky cases yet.')
    return 0


def cmd_gate(store: Store, a) -> int:
    """The release gate on a build: Go and Go with risks exit 0 (risks too with --fail-on risks), No-go exits 3."""
    project = store.find_project(a.project)
    verdict = gate.judge(store, project, a.build, run_id=a.run or '', job_id=a.job or '')
    text = gate.markdown(verdict, project.name)
    if a.junit:
        Path(a.junit).write_text(gate.junit(verdict), encoding='utf-8')
    if a.report:
        Path(a.report).write_text(text, encoding='utf-8')
    if a.json:
        print(json.dumps(wire(verdict), ensure_ascii=False))
    else:
        print(color('32' if verdict.verdict == gate.GO else '33' if verdict.verdict == gate.RISKS else '31', f'{verdict.said}: build {verdict.build}'))
        for line in [*(f'  why: {r}' for r in verdict.reasons), *(f'  risk: {r}' for r in verdict.risks),
                     *(f'  not covered: {n}' for n in verdict.not_covered)]:
            print(line)
    stops = verdict.verdict == gate.NO_GO or (a.fail_on == 'risks' and verdict.verdict == gate.RISKS)
    return NO_GO_EXIT if stops else 0


def _write_or_print(text: str, output: str | None) -> int:
    if output:
        Path(output).write_text(text, encoding='utf-8')
        print(f'Wrote {output}')
    else:
        sys.stdout.write(text)
    return 0


def cmd_serve(store: Store, a) -> int:
    from ntests.server import Backend
    store.close()
    backend = Backend(a.port, a.token or os.environ.get('NTESTS_TOKEN') or None, a.allow_origin)
    print(f"ntests is serving on {backend.url}/api, for {', '.join(a.allow_origin) or 'tools without a browser'}")
    print(f'Token: {backend.token}  (send it as X-Ntests: <token>)')
    for origin in a.allow_origin:
        print(f'Open {origin}/?ntests_token={backend.token}&ntests_url={backend.url}')
    sys.stdout.flush()
    backend.start()
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        return 0


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog='ntests', description='AI agents that learn and test your website')
    top.add_argument('--version', action='version', version=f'ntests {__version__}')
    sub = top.add_subparsers(dest='command', required=True)
    sub.add_parser('doctor', help='Check that Python, the agents and the model are ready')

    agents = sub.add_parser('agents', help='List the agents, or turn one on or off')
    agents_sub = agents.add_subparsers(dest='action')
    for action in ('on', 'off'):
        agents_sub.add_parser(action).add_argument('id')

    settings = sub.add_parser('settings', help='Show or change settings')
    settings_set = settings.add_subparsers(dest='action').add_parser('set', help='Set one: python, agent-dir, llm-url, visits, actions, headless')
    settings_set.add_argument('key')
    settings_set.add_argument('value')

    project = sub.add_parser('project', help='Manage projects: the sites under test')
    project_sub = project.add_subparsers(dest='action', required=True)
    project_sub.add_parser('list')
    add = project_sub.add_parser('add')
    add.add_argument('--name', required=True)
    add.add_argument('--url', required=True)
    add.add_argument('--env', default='staging', help='local, staging or production')
    add.add_argument('--forms', action='store_true', help='Allow submitting forms. Only for a site you may test')
    project_sub.add_parser('remove').add_argument('project')
    for action, text in (('login', 'Keep a test login value for fields matching the keyword, in the OS keychain. The value is read from stdin'),
                         ('logout', 'Forget a test login')):
        p = project_sub.add_parser(action, help=text)
        p.add_argument('project')
        p.add_argument('keyword')

    run = sub.add_parser('run', help="Let the agents learn and test a project's site, and stream what they do")
    run.add_argument('project')
    run.add_argument('--visits', type=int)
    run.add_argument('--actions', type=int)
    run.add_argument('--headless', action='store_true')
    run.add_argument('--forms', action='store_true', help='Submit forms. The project must allow it')
    run.add_argument('--vision', action='store_true', help='Send screenshots to the model for pages with little text')
    run.add_argument('--no-fail', action='store_true', help='Exit 0 even when flows did not work')
    run.add_argument('--json', action='store_true', help='One JSON object per line, for CI tools: each event, then the result')
    run.add_argument('--agent', help='The agent to run, by id; the site learner when not given. See: ntests agents')
    run.add_argument('--set', action='append', default=[], metavar='NAME=VALUE', help='An option of the agent, like --set level=AAA')
    run.add_argument('--build', help='The build under test: the run and its results are tagged with it, for ntests gate')

    resumed = sub.add_parser('resume', help='Carry on a run that stopped early, was cut short or failed, from where it got to')
    resumed.add_argument('run', help='The run id, as ntests runs lists it')
    resumed.add_argument('--no-fail', action='store_true', help='Exit 0 even when flows did not work')
    resumed.add_argument('--json', action='store_true', help='One JSON object per line, for CI tools')

    plan = sub.add_parser('plan', help='Saved test plans: agents run one after another, by hand, from CI or on a schedule')
    plan_sub = plan.add_subparsers(dest='action', required=True)
    plan_sub.add_parser('list').add_argument('project')
    plan_add = plan_sub.add_parser('add', help='Add a plan; each --step is an agent id, run in the order given with its default options')
    plan_add.add_argument('project')
    plan_add.add_argument('--name', required=True)
    plan_add.add_argument('--step', action='append', required=True)
    plan_add.add_argument('--schedule', default='', help='hourly, "daily HH:MM" or "weekdays HH:MM"; runs while the app or ntests serve is open')
    plan_add.add_argument('--keep-going', action='store_true', help='Run the next steps even when one fails')
    plan_add.add_argument('--suite', choices=('smoke', 'full'), help="The testers' suite: smoke, the main journeys only, or full (default)")
    plan_add.add_argument('--gate', action='store_true', help='When it ends, the release gate judges its runs; kept in the build history')
    plan_add.add_argument('--build', help='The build its runs are tagged with; a dated one when not given and --gate is')
    plan_run = plan_sub.add_parser('run', help='Run a plan now and stream every step. Exit codes as for run')
    plan_run.add_argument('project')
    plan_run.add_argument('plan')
    plan_run.add_argument('--no-fail', action='store_true')
    plan_run.add_argument('--json', action='store_true')
    plan_remove = plan_sub.add_parser('remove')
    plan_remove.add_argument('project')
    plan_remove.add_argument('plan')

    held = sub.add_parser('quarantine', help='Flaky cases, and your decision on each: quarantined (a risk only), kept or pending')
    held.add_argument('project')
    held.add_argument('item', nargs='?', help='The case, by the id this lists')
    held.add_argument('decision', nargs='?', choices=('pending', 'quarantined', 'kept'))
    held.add_argument('--note', help='Why, for the build history')
    held.add_argument('--json', action='store_true')

    gated = sub.add_parser('gate', help='The release gate: Go, Go with risks or No-go on a build, from its test results. Exit 0, or 3 for No-go')
    gated.add_argument('project', help='The client: a project name or id')
    gated.add_argument('--build', required=True, help='The build, as its tests were tagged (qa test --build, or a run of the app)')
    which = gated.add_mutually_exclusive_group()
    which.add_argument('--run', help='A run of the app to judge the build by, tagged with it')
    which.add_argument('--job', help='A job (runs started together) to judge the build by, its signed-off plan included')
    gated.add_argument('--junit', metavar='FILE', help='Write JUnit XML: one testcase per case or requirement, and one for the verdict')
    gated.add_argument('--report', metavar='FILE', help='Write a Markdown report that leads with the verdict and its reasons')
    gated.add_argument('--fail-on', choices=('no-go', 'risks'), default='no-go', help='Exit 3 on No-go only (default), or on risks too')
    gated.add_argument('--json', action='store_true')

    sub.add_parser('runs', help="List a project's runs").add_argument('project')
    sub.add_parser('show', help="What the agents understood about a project's site").add_argument('project')
    found = sub.add_parser('findings', help='Findings to confirm, most severe first')
    found.add_argument('project')
    found.add_argument('--all', action='store_true', help='Include ones marked not a bug or fixed')
    found.add_argument('--json', action='store_true')
    triage = sub.add_parser('triage', help='Mark a finding: open, not_a_bug or fixed')
    for name in ('project', 'finding', 'status'):
        triage.add_argument(name)
    triage.add_argument('note', nargs='?', default='')
    rep = sub.add_parser('report', help='Write a Markdown report')
    rep.add_argument('project')
    rep.add_argument('-o', '--output')
    serve = sub.add_parser('serve', help="Offer the app's commands over HTTP on 127.0.0.1, for the screens in a browser and for other tools")
    serve.add_argument('--port', type=int, default=7450)
    serve.add_argument('--allow-origin', action='append', default=[], help='A browser origin allowed to call it, like http://localhost:1420')
    serve.add_argument('--token', help='The token callers must send; a random one each start if not given (or NTESTS_TOKEN)')
    export = sub.add_parser('export', help='Save all projects to a file a teammate can import. Logins are not included')
    export.add_argument('-o', '--output')
    sub.add_parser('import', help='Add the projects in a file made by export').add_argument('file')
    sub.add_parser('diagnostics', help='Versions, settings, readiness and recent runs, for a bug report. No login values')
    clean = sub.add_parser('clean', help='Delete run logs older than some days; the runs stay in the history')
    clean.add_argument('--days', type=int, default=30)
    return top


def main(argv: list[str] | None = None) -> int:
    a = parser().parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding='utf-8', errors='replace')  # type: ignore[union-attr]  # site text can be in any language
    store = Store.open_default()
    try:
        runner.recover(store)
        command = a.command
        if command == 'triage':
            findings.triage(store, store.find_project(a.project), a.finding, a.status, a.note)
            return 0
        if command == 'report':
            return _write_or_print(report.markdown(store, store.find_project(a.project)), a.output)
        if command == 'export':
            return _write_or_print(housekeeping.export_projects(store) + ('' if a.output else '\n'), a.output)
        if command == 'import':
            print(f"Added {housekeeping.import_projects(store, Path(a.file).read_text(encoding='utf-8'))} projects")
            return 0
        if command == 'diagnostics':
            sys.stdout.write(housekeeping.diagnostics(store))
            return 0
        if command == 'clean':
            print(f'Deleted {housekeeping.delete_old_logs(store, a.days)} run logs older than {a.days} days')
            return 0
        return {'doctor': cmd_doctor, 'agents': cmd_agents, 'settings': cmd_settings, 'project': cmd_project, 'run': cmd_run, 'resume': cmd_resume,
                'plan': cmd_plan, 'runs': cmd_runs, 'show': cmd_show, 'findings': cmd_findings, 'serve': cmd_serve, 'gate': cmd_gate, 'quarantine': cmd_quarantine}[command](store, a)
    except (Error, Failed, OSError) as e:
        print(f'error: {e}', file=sys.stderr)
        return 1
    finally:
        with contextlib.suppress(Exception):
            store.close()
