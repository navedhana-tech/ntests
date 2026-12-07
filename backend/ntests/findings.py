"""Findings: what a tester should look at, drawn from the evidence the agent kept. Each has a stable id, so how a person
triaged it (open, not a bug, fixed) holds across runs. These are evidence, not judged bugs: the screens say so."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from ntests import paths
from ntests.events import Event, events_of
from ntests.knowledge import PageQuality, Site
from ntests.models import LEARNER, Project, Run
from ntests.store import Store


@dataclass
class Finding:
    id: str
    # regression, broken_flow, accepted_bad_input, page_error, data_check, broken_journey, changed_behaviour, accessibility,
    # slow_page, looks_different, or reported: printed by an agent as a finding
    kind: str
    severity: str  # high, medium or low
    title: str
    page: str
    evidence: str
    next_step: str  # what a tester should do to confirm it
    agent: str = LEARNER  # the agent that found it: the site learner for what it learned, or the agent that reported it
    last_seen_visit: int = 0
    flow: str = ''  # the learned flow it is about, or empty: what the agent revises when a person triages it
    status: str = 'open'  # open, not_a_bug or fixed
    note: str = ''


def stable_id(*parts: str) -> str:
    """FNV-1a over the parts: the same id the Rust app gave, so triage made there holds here."""
    hash = 0xcbf29ce484222325
    for byte in '\x1f'.join(parts).encode('utf-8'):
        hash = ((hash ^ byte) * 0x100000001b3) & 0xFFFFFFFFFFFFFFFF
    return f'f{hash:016x}'


def page_errors(result: str) -> str | None:
    return next((part.removeprefix('page errors: ') for part in result.split(' | ') if part.startswith('page errors: ')), None)


def of_site(site: Site) -> list[Finding]:
    found = of_quality(site.page_quality())

    def add(kind, severity, title, page, evidence, next_step, visit, key, flow):
        found.append(Finding(stable_id(kind, key), kind, severity, title, page, evidence, next_step, last_seen_visit=visit, flow=flow))

    # A flow that worked before and fails now is the most useful thing to tell a developer after a change
    broke = {c.flow_id: c for c in site.changes() if c.kind == 'broke'}
    for flow in site.flows():
        change = broke.get(flow.id)
        if change and flow.verdict == 'did_not_work':
            if flow.intent == 'negative':
                title = f'Stopped refusing bad input: {flow.goal}'
                next_step = 'Enter the same wrong value by hand. It was refused before; find the change that let it through.'
            else:
                title = f'Worked before, broken now: {flow.goal}'
                next_step = 'Do the same steps by hand, then look at what changed since the visit where it worked.'
            add('regression', 'high', title, flow.page,
                f'Worked on visit {change.before_visit}, failed on visit {change.after_visit}. Last result: {flow.last_result}',
                next_step, flow.last_run, flow.id, flow.id)
            continue
        if flow.verdict == 'did_not_work' and flow.intent == 'normal':
            add('broken_flow', 'high' if flow.importance >= 4 else 'medium', f'Did not work: {flow.goal}', flow.page, flow.last_result,
                'Do the same steps by hand. If it works for a person, the agent misread the page; if not, it is a bug.',
                flow.last_run, flow.id, flow.id)
        if flow.verdict == 'did_not_work' and flow.intent == 'negative':
            add('accepted_bad_input', 'medium', f'Accepted what it should refuse: {flow.goal}', flow.page, flow.last_result,
                'Enter the same wrong value by hand. The site should refuse it with a message.', flow.last_run, flow.id, flow.id)
        errors = page_errors(flow.last_result)
        if errors is not None:
            add('page_error', 'medium', f'Errors in the page after: {flow.goal}', flow.page, errors,
                'Open the browser console on this page and repeat the flow.', flow.last_run, f'{flow.id}{errors}', flow.id)
    for check in site.data_checks():
        if not check.passed:
            add('data_check', 'high', f'Wrong data after: {check.flow}', '', f'{check.kind} check: {check.detail}',
                'Repeat the flow and compare what the page shows with what was done.', check.run, f'{check.flow}{check.kind}', '')
    for journey in site.journeys():
        if journey.verdict == 'did_not_work':
            add('broken_journey', 'high', f'Journey broke: {journey.goal}', '',
                f"Steps: {' -> '.join(journey.steps)}. Stopped at: {journey.failed_at}",
                'Walk the journey by hand, step by step, from a fresh browser.', journey.last_run, '>'.join(journey.steps), '')
    for surprise in site.surprises()[:30]:
        add('changed_behaviour', 'low', f'Behaved differently than before: {surprise.component}', '',
            f'Expected {surprise.expected}, saw {surprise.actual}', 'Check whether the site changed on purpose.', surprise.run,
            f'{surprise.component}{surprise.expected}{surprise.actual}', '')
    # The same evidence seen in several places is one finding
    seen: set[str] = set()
    return [f for f in found if not (f.id in seen or seen.add(f.id))]


LOOKS_CHANGED = 0.25  # a page that looks this much different (share of its picture) from the visit before is worth a look


def of_quality(pages: list[PageQuality]) -> list[Finding]:
    """What each kind of page is like to use: one finding per accessibility rule it fails, one if it is slow, one if it looks different."""
    def finding(kind, severity, title, page, evidence, next_step, key):
        return Finding(stable_id(kind, page.page, key), kind, severity, title, page.page, evidence, next_step, last_seen_visit=page.run)

    found = []
    for page in pages:
        for issue in page.issues:
            found.append(finding('accessibility', issue.severity or 'low', f"{issue.rule.replace('_', ' ')} on {page.page}", page,
                                 f'{issue.count} on the page, for example: {issue.example}',
                                 "Check it with a screen reader or the browser's accessibility panel, then fix the markup.", issue.rule))
        if page.slow:
            found.append(finding('slow_page', 'medium', f'Slow page: {page.page}', page, ', '.join(page.slow),
                                 "Open it with the browser's performance panel and see what holds the first paint or moves the layout.", ''))
        if page.looks_changed is not None and page.looks_changed > LOOKS_CHANGED:
            found.append(finding('looks_different', 'low', f'Looks different than last visit: {page.page}', page,
                                 f"{page.looks_changed * 100:.0f}% of the page's picture changed",
                                 "Compare it with the last visit's picture; a change not made on purpose is a bug.", ''))
    return found


def of_events(agent: str, events: list[Event]) -> list[Finding]:
    """What an agent printed as `finding` events, as findings."""
    found: dict[str, Finding] = {}
    for e in events:
        if e.kind != 'finding' or not e.text.strip():
            continue
        page = e.page or ''
        id = stable_id('reported', agent, e.text, page)
        found.setdefault(id, Finding(
            id, 'reported', e.severity if e.severity in ('high', 'medium', 'low') else 'medium', e.text, page, e.evidence or '',
            e.next_step if e.next_step is not None else 'Check it by hand on the page named.', agent=agent, last_seen_visit=e.number or 0))
    return list(found.values())


def of_project(store: Store, project: Project) -> list[Finding]:
    """A project's findings with their triage, most severe first: from what the agents learned about the site, and what each
    agent reported in its latest completed run."""
    site = Site.open(project)
    findings = of_site(site) if site else []
    # ponytail: reads each agent's latest whole log on each call; keep reported findings in app.db if logs get large
    latest: dict[str, Run] = {}
    for run in store.runs(project.id, 200):
        if run.status == 'completed':
            latest.setdefault(run.agent_id, run)
    for run in latest.values():
        known = {f.id for f in findings}
        findings += [f for f in of_events(run.agent_id, events_of(run)) if f.id not in known]
    triage = store.triage(project.id)
    for finding in findings:
        if finding.id not in triage:
            continue
        status, note, visit = triage[finding.id]
        if status == 'fixed' and finding.last_seen_visit > visit:
            # Seen failing on a visit after the one it was marked fixed on: the fix didn't hold
            finding.note = f'Came back on visit {finding.last_seen_visit} after being marked fixed on visit {visit}. {note}'.strip()
            continue
        finding.status, finding.note = status, note
    rank = {'high': 0, 'medium': 1}
    findings.sort(key=lambda f: (f.status != 'open', rank.get(f.severity, 2), -f.last_seen_visit))
    return findings


def triage(store: Store, project: Project, finding_id: str, status: str, note: str) -> None:
    """Triages a finding, from the screens or `ntests triage`, and tells the agents: what a person says about a flow's finding
    is written to the project folder's `corrections.json`, which the site learner reads before each visit."""
    visit = next((f.last_seen_visit for f in of_project(store, project) if f.id == finding_id), 0)
    store.set_triage(project.id, finding_id, status, note, visit)
    write_corrections(paths.project_dir(project.id), of_project(store, project))


def write_corrections(dir: Path, findings: list[Finding]) -> None:
    """Every triaged finding about a flow, for the agent. Only those still triaged are written, so one put back to open is taken back."""
    corrections = [{'finding': f.id, 'flow': f.flow, 'kind': f.kind, 'status': f.status, 'note': f.note, 'visit': f.last_seen_visit}
                   for f in findings if f.status != 'open' and f.flow]
    dir.mkdir(parents=True, exist_ok=True)
    (dir / 'corrections.json').write_text(json.dumps(corrections, indent=2, sort_keys=True, ensure_ascii=False), encoding='utf-8')
