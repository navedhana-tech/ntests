"""The release engineer: whether a build may ship, from what the agents found on it. Results are per build: the `qa` runs
tagged with it (`--build`), or a run or a job of the app named for it. The verdict is Go, Go with risks or No-go, with its
reasons, the risks and what was not covered, and it is kept, so the next build is compared with the last one that passed.

The rules, a client's own or these defaults:
  - every P0 requirement passed: none failed, blocked, flaky or not covered
  - no confirmed high-severity ticket (high or critical)
  - no new regression: nothing that passed on the last passing build fails now
  - flaky rate under 5%: a failure that passed on its clean re-run is flaky
Medium tickets and accessibility or performance problems are risks: shipping is the client's call, but it is told.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from ntests import Error, paths
from ntests.models import Project, Run, TestPlan, from_wire

GO, RISKS, NO_GO = 'go', 'go_with_risks', 'no_go'
SAID = {GO: 'Go', RISKS: 'Go with risks', NO_GO: 'No-go'}
NOT_PASSED = ('failed', 'blocked', 'flaky', 'not_covered')
# Problems of these are risks, not reasons to stop. A flow broken in a supported browser (compatibility) stops a release only on a
# P0 flow, which the tester reports as high; elsewhere it is medium, a risk
QUALITY_KINDS = ('accessibility', 'speed', 'visual', 'mobile', 'localization')


@dataclass
class Rules:
    p0_must_pass: bool = True
    no_confirmed_high: bool = True
    no_new_regression: bool = True
    no_critical_a11y_on_p0: bool = True  # a critical accessibility fault on a P0 screen: some people can't use it at all
    speed_breach_on_p0_stops: bool = False  # a high speed fault (past the poor line) on a P0 screen stops the release too
    flaky_rate_below: float = 0.05


@dataclass
class Item:
    """One thing checked on the build: a requirement of the signed-off plan, or a test case of a run."""
    id: str
    title: str
    status: str  # passed, failed, blocked, flaky, not_covered or inconclusive
    priority: str = 'P0'
    kind: str = ''
    detail: str = ''
    source: str = ''  # requirement or case, and which run


@dataclass
class Ticket:
    id: str
    title: str
    severity: str  # critical, high, medium or low
    status: str  # confirmed, intermittent, found or not reproduced
    kind: str = ''
    detail: str = ''
    priority: str = ''  # P0 for a fault on a screen a release can't ship broken, as a specialist reports it


@dataclass
class Verdict:
    project_id: str
    build: str
    verdict: str
    reasons: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    not_covered: list[str] = field(default_factory=list)
    items: list[Item] = field(default_factory=list)
    tickets: list[Ticket] = field(default_factory=list)
    flaky_rate: float = 0.0
    compared_with: str = ''  # the last passing build, if any
    sources: list[str] = field(default_factory=list)  # the result files and plans it was decided from
    at: str = ''

    @property
    def said(self) -> str:
        return SAID[self.verdict]

    @staticmethod
    def from_wire(data: dict[str, Any]) -> Verdict:
        verdict = from_wire(Verdict, data)
        verdict.items = [from_wire(Item, i) for i in data.get('items') or []]
        verdict.tickets = [from_wire(Ticket, t) for t in data.get('tickets') or []]
        return verdict


# ---------------------------------------------------------------------------------------------------------------- results

def _when(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


def result_files(project: Project, build: str = '', runs: list[Run] | None = None) -> list[Path]:
    """The `qa` result files of a build: those tagged with it, or those the given runs of the app wrote while they ran."""
    folder = paths.projects_dir() / project.id / 'test_runs'  # where qa keeps each run (agents/qa_agents/cli.py)
    files = sorted(folder.glob('*/results.json')) if folder.is_dir() else []
    if runs is not None:
        spans = [(_when(r.started_at) - 5, _when(r.ended_at) + 60 if r.ended_at else float('inf')) for r in runs]
        return [f for f in files if any(start <= f.stat().st_mtime <= end for start, end in spans)]
    return [f for f in files if _read(f).get('build') == build]


def _read(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def from_results(data: dict[str, Any], source: str) -> tuple[list[Item], list[Ticket]]:
    """A `qa test` or `qa test-api` run's cases and bugs. A case of a bug that passed on its clean re-run is flaky; a case that
    couldn't be judged (inconclusive) is not covered, but only a requirement's not being covered stops a release."""
    bugs = data.get('bugs') or []
    flaky = {c for b in bugs if b.get('status') == 'intermittent' for c in b.get('cases') or []}
    items = []
    for r in data.get('results') or []:
        status = {'passed': 'passed', 'failed': 'failed', 'blocked': 'blocked', 'not run': 'blocked'}.get(r.get('status'), 'inconclusive')
        if status == 'failed' and r.get('case_id') in flaky:
            status = 'flaky'
        feature = data.get('feature') or 'test'
        items.append(Item(f"{feature}:{r.get('title')}", str(r.get('title')), status, 'P0' if r.get('weight') == 'confirmable' else 'P1',
                          str(r.get('kind') or ''), str(r.get('actual') or '')[:200], f'case in {source}'))
    tickets = [Ticket(str(b.get('id')), str(b.get('title')), str(b.get('severity')), str(b.get('status')), str(b.get('kind') or ''),
                      str(b.get('actual') or '')[:200], str(b.get('priority') or '')) for b in bugs]
    return items, tickets


def from_plan(plan: TestPlan) -> list[Item]:
    items = []
    for r in plan.requirements:
        status = r.status if r.status in ('passed', 'failed', 'blocked') else 'not_covered'
        if status == 'passed' and any('may be flaky' in e.text for e in r.evidence):
            status = 'flaky'
        items.append(Item(f'requirement:{r.text}', r.text, status, getattr(r, 'priority', '') or 'P0', r.kind,
                          '; '.join(e.text for e in r.evidence[-2:])[:200], f'requirement {r.id}'))
    return items


# ---------------------------------------------------------------------------------------------------------------- the rules

def decide(project_id: str, build: str, items: list[Item], tickets: list[Ticket], last_passing: Verdict | None = None,
           rules: Rules | None = None, at: str = '') -> Verdict:
    rules = rules or Rules()
    reasons, risks = [], []
    quality = lambda kind: kind in QUALITY_KINDS
    if rules.p0_must_pass:
        for i in items:
            if i.priority == 'P0' and i.status in NOT_PASSED and not quality(i.kind):
                reasons.append(f"P0 {'requirement' if i.source.startswith('requirement') else 'case'} {i.status.replace('_', ' ')}: {i.title}")
    for t in tickets:
        if t.status == 'confirmed' and t.severity in ('critical', 'high') and rules.no_confirmed_high and not quality(t.kind):
            reasons.append(f'Confirmed {t.severity} ticket {t.id}: {t.title}')
        elif t.status == 'confirmed' and t.kind == 'accessibility' and t.severity == 'critical' and t.priority == 'P0' and rules.no_critical_a11y_on_p0:
            reasons.append(f'Critical accessibility failure on a P0 screen, {t.id}: {t.title}')  # some people can't use it at all
        elif t.status == 'confirmed' and t.kind == 'speed' and t.severity == 'high' and t.priority == 'P0' and rules.speed_breach_on_p0_stops:
            reasons.append(f'Speed budget broken on a P0 screen, {t.id}: {t.title}')
        elif t.status == 'confirmed':
            risks.append(f'{t.severity.capitalize()} ticket {t.id}: {t.title}')
    if rules.no_new_regression and last_passing is not None:
        before = {i.id: i for i in last_passing.items}
        for i in items:
            if i.status in ('failed', 'blocked', 'flaky') and before.get(i.id) and before[i.id].status == 'passed':
                reasons.append(f'New regression: {i.title} passed on build {last_passing.build} and is {i.status} now')
    ran = [i for i in items if i.status in ('passed', 'failed', 'flaky')]
    flaky = [i for i in ran if i.status == 'flaky']
    rate = len(flaky) / len(ran) if ran else 0.0
    if flaky and rate >= rules.flaky_rate_below:
        reasons.append(f'Flaky rate {rate:.0%} ({len(flaky)} of {len(ran)}), at or over {rules.flaky_rate_below:.0%}: {", ".join(i.title for i in flaky[:5])}')
    elif flaky:
        risks.append(f'Flaky: {", ".join(i.title for i in flaky[:5])}')
    for i in items:
        if quality(i.kind) and i.status in ('failed', 'flaky'):
            risks.append(f'{i.kind.capitalize()} problem: {i.title}')
    held = [i.title for i in items if i.status == 'quarantined']
    if held:
        risks.append(f'Quarantined as flaky by the owner, not counted: {", ".join(held[:5])}')
    not_covered = [f'{i.title} ({i.status.replace("_", " ")})' for i in items if i.status in ('not_covered', 'inconclusive', 'blocked')]
    if not items:
        reasons.append('Nothing was tested on this build')
    reasons = list(dict.fromkeys(reasons))
    verdict = NO_GO if reasons else RISKS if risks else GO
    return Verdict(project_id, build, verdict, reasons, list(dict.fromkeys(risks)), not_covered, items, tickets, round(rate, 4),
                   last_passing.build if last_passing else '', at=at)


PENDING, QUARANTINED, KEPT = 'pending', 'quarantined', 'kept'  # the owner's decision on a flaky case
DECISIONS = (PENDING, QUARANTINED, KEPT)


def hold_quarantined(store: Any, project_id: str, items: list[Item], at: str) -> None:
    """Lists each newly flaky case for the owner to decide on, and marks those the owner quarantined: their failures are
    shown as a risk and stop nothing, until the owner keeps them again."""
    listed = store.quarantine(project_id)
    new = {i.id: {'title': i.title, 'decision': PENDING, 'note': '', 'at': at} for i in items if i.status == 'flaky' and i.id not in listed}
    if new:
        store.save_quarantine(project_id, {**listed, **new})
    held = {k for k, v in listed.items() if v.get('decision') == QUARANTINED}
    for i in items:
        if i.id in held and i.status in ('failed', 'flaky', 'blocked', 'inconclusive'):
            i.status = 'quarantined'


def decide_quarantine(store: Any, project_id: str, item_id: str, decision: str, note: str = '') -> dict[str, dict]:
    if decision not in DECISIONS:
        raise Error('invalid', f"A decision is {', '.join(DECISIONS)}.")
    listed = store.quarantine(project_id)
    if item_id not in listed:
        raise Error('not_found', f'No flaky case {item_id}')
    from ntests.store import now
    listed[item_id] = {**listed[item_id], 'decision': decision, 'note': note.strip()[:300], 'at': now()}
    store.save_quarantine(project_id, listed)
    return listed


def judge(store: Any, project: Project, build: str, run_id: str = '', job_id: str = '', rules: Rules | None = None) -> Verdict:
    """The verdict on a build, kept. A run or job named is tagged with the build; otherwise the build's tagged results are used."""
    if not build.strip():
        raise Error('invalid', 'Name the build: --build <id>.')
    plans: list[TestPlan] = []
    if job_id:
        runs = store.group(job_id)
        if not runs:
            raise Error('not_found', f'No job {job_id}')
        plans = [p for p in store.test_plans(project.id) if p.group_id == job_id]
    elif run_id:
        runs = [store.run(run_id)]
    else:
        runs = store.runs_of_build(project.id, build)
    if job_id or run_id:
        for run in runs:
            store.set_run_build(run.id, build)
    groups = {r.group_id for r in runs if r.group_id}
    plans += [p for p in store.test_plans(project.id) if p.group_id in groups and p not in plans]
    files = sorted(set(result_files(project, build) + (result_files(project, runs=runs) if runs else [])))
    items: list[Item] = []
    tickets: list[Ticket] = []
    for f in files:
        found = from_results(_read(f), f.parent.name)
        items += found[0]
        tickets += found[1]
    for plan in plans:
        items += from_plan(plan)
    if not files and not plans:
        raise Error('not_found', f'No results for build {build} of {project.name}: run the tests with --build {build}, or name a --run or --job')
    last = next((v for v in store.gates(project.id) if v.build != build and v.verdict in (GO, RISKS)), None)
    from ntests.store import now
    hold_quarantined(store, project.id, items, now())
    verdict = decide(project.id, build, items, tickets, last, rules or store.gate_rules(project.id), now())
    verdict.sources = [str(f) for f in files] + [f'test plan {p.id}' for p in plans]
    store.save_gate(verdict)
    for plan in plans:  # the job board and the client's requirements show it
        plan.gate, plan.gate_reasons = f'{verdict.said}: build {build}', verdict.reasons[:5]
        store.save_test_plan(plan)
    return verdict


# ---------------------------------------------------------------------------------------------------------------- reports

def markdown(v: Verdict, project_name: str = '') -> str:
    lines = [f'# {v.said}: build {v.build}' + (f' of {project_name}' if project_name else ''), '']
    if v.reasons:
        lines += ['## Why not', *[f'- {r}' for r in v.reasons], '']
    if v.risks:
        lines += ['## Risks', *[f'- {r}' for r in v.risks], '']
    lines += ['## Not covered', *([f'- {n}' for n in v.not_covered] or ['- Nothing: every item was judged']), '']
    counts = {s: sum(i.status == s for i in v.items) for s in ('passed', 'failed', 'flaky', 'blocked', 'not_covered', 'inconclusive')}
    lines += ['## Numbers', f"- Items: {len(v.items)} ({', '.join(f'{n} {s.replace(chr(95), chr(32))}' for s, n in counts.items() if n)})",
              f'- Flaky rate: {v.flaky_rate:.1%}', f"- Compared with: {f'build {v.compared_with}' if v.compared_with else 'no earlier passing build'}",
              f"- Tickets: {', '.join(f'{t.id} {t.severity} {t.status}' for t in v.tickets) or 'none'}", '']
    lines += ['## Items', '| Status | Priority | Item |', '|---|---|---|']
    lines += [f"| {i.status.replace('_', ' ')} | {i.priority} | {i.title.replace('|', '/')} |" for i in v.items]
    return '\n'.join(lines) + '\n'


def junit(v: Verdict) -> str:
    """JUnit XML, one testcase per case or requirement and one for the verdict itself, as CI systems read it."""
    failures = sum(i.status in ('failed', 'flaky') for i in v.items) + (v.verdict == NO_GO)
    errors = sum(i.status == 'blocked' for i in v.items)
    skipped = sum(i.status in ('not_covered', 'inconclusive') for i in v.items)
    suites = ET.Element('testsuites', name='ntests release gate', tests=str(len(v.items) + 1), failures=str(failures), errors=str(errors))
    suite = ET.SubElement(suites, 'testsuite', name=f'build {v.build}', tests=str(len(v.items) + 1), failures=str(failures), errors=str(errors),
                          skipped=str(skipped), timestamp=v.at)
    gate = ET.SubElement(suite, 'testcase', classname='release gate', name=f'Verdict: {v.said}')
    if v.verdict == NO_GO:
        ET.SubElement(gate, 'failure', message='; '.join(v.reasons)[:500], type='no-go').text = '\n'.join(v.reasons)
    elif v.risks:
        ET.SubElement(gate, 'system-out').text = 'Risks:\n' + '\n'.join(v.risks)
    for i in v.items:
        case = ET.SubElement(suite, 'testcase', classname=i.source.split(' ')[0] + (f'.{i.kind}' if i.kind else ''), name=f'[{i.priority}] {i.title}')
        if i.status in ('failed', 'flaky'):
            ET.SubElement(case, 'failure', message=(('flaky: ' if i.status == 'flaky' else '') + i.detail)[:500], type=i.status).text = i.detail
        elif i.status == 'blocked':
            ET.SubElement(case, 'error', message=i.detail[:500], type='blocked').text = i.detail
        elif i.status in ('not_covered', 'inconclusive'):
            ET.SubElement(case, 'skipped', message=f"{i.status.replace('_', ' ')}: {i.detail}"[:500])
    ET.indent(suites)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(suites, encoding='unicode') + '\n'
