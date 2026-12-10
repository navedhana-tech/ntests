"""A project's report in Markdown, to share or attach to a ticket. Site text is quoted as plain text; secrets never appear, as
the app never holds them outside the keychain."""

from ntests import agents, findings, paths
from ntests.knowledge import Site
from ntests.models import Project
from ntests.store import Store, now


def cell(text: str) -> str:
    """Keeps a site's text from breaking the Markdown table it sits in."""
    return text.replace('|', '\\|').replace('\n', ' ').replace('\r', ' ')


def _number(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else repr(x)  # as Rust prints a float: 12, not 12.0


SPECIALIST_TITLES = dict(agents.SPECIALISTS)
BROWSERS = {'chrome': 'Chrome', 'msedge': 'Edge', 'edge': 'Edge', 'chromium': 'Chromium', 'firefox': 'Firefox', 'webkit': 'Safari (WebKit)'}


def specialists(project: Project) -> str:
    """Each specialist's verdict from its latest `qa audit`: what it checked and what it found, most severe first."""
    import json

    folder = paths.projects_dir() / project.id / 'test_runs'
    latest: dict[str, dict] = {}
    for f in sorted(folder.glob('*/results.json')) if folder.is_dir() else []:  # named by time: the last one wins
        try:
            data = json.loads(f.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if data.get('kind') in SPECIALIST_TITLES:
            latest[data['kind']] = data
    if not latest:
        return ''
    rank = {'critical': 0, 'high': 1, 'medium': 2, 'low': 3}
    out = ['## Specialists\n\n| Specialist | Screens | Checks | Verdict |\n| :--- | ---: | ---: | :--- |\n']
    lines = []
    for kind, title in SPECIALIST_TITLES.items():
        data = latest.get(kind)
        if data is None:
            continue
        bugs = sorted(data.get('bugs') or [], key=lambda b: rank.get(b.get('severity'), 4))
        screens = len({str(r.get('case_id', '')).split(':')[1] for r in data.get('results') or [] if r.get('case_id', '').count(':') >= 2})
        worst = bugs[0].get('severity') if bugs else ''
        verdict = 'No problems found' if not bugs else f"{len(bugs)} problem{'s' if len(bugs) != 1 else ''}, worst {worst}"
        out.append(f"| {title} | {screens} | {len(data.get('results') or [])} | {verdict} |\n")
        lines += [f"- {title}: {b.get('severity')} {'(P0) ' if b.get('priority') == 'P0' else ''}{cell(str(b.get('title')))}"
                  f"{' [' + cell(str(b.get('standard'))) + ']' if b.get('standard') else ''}\n" for b in bugs[:8]]
        lines += [f'- {title}: not checked: {cell(str(g))}\n' for g in (data.get('gaps') or [])[:3]]
    return ''.join(out) + '\n' + ''.join(lines) + ('\n' if lines else '') + matrix(latest.get('compatibility'))


def matrix(data: dict | None) -> str:
    """Each flow the Compatibility tester repeated, by browser: works or broken."""
    runs = (data or {}).get('matrix') or {}
    browsers = [b for b in (data or {}).get('browsers') or list(runs) if b in runs]
    flows = sorted({flow for results in runs.values() for flow in results})
    if not browsers or not flows:
        return ''
    out = ['### Browsers\n\n| Flow | ' + ' | '.join(BROWSERS.get(b) or b for b in browsers) + ' |\n| :--- |' + ' :---: |' * len(browsers) + '\n']
    for flow in flows:
        cells = [{True: 'works', False: '**broken**'}.get(runs[b].get(flow), 'not run') for b in browsers]
        out.append(f'| {cell(flow)} | ' + ' | '.join(cells) + ' |\n')
    return ''.join(out) + '\n'


def markdown(store: Store, project: Project) -> str:
    out = [f'# {project.name}: test report\n\n',
           f'- Site: {project.url}\n- Environment: {project.environment}\n- Report made: {now()}\n\n']
    gates = store.gates(project.id, 1)
    if gates:  # the release engineer's last verdict leads: whether the build may ship
        v = gates[0]
        out.append(f'## Release gate: {v.said} on build {v.build}\n\n' + ''.join(f'- Why not: {cell(r)}\n' for r in v.reasons)
                   + ''.join(f'- Risk: {cell(r)}\n' for r in v.risks)
                   + (f"- Not covered: {cell('; '.join(v.not_covered[:10]))}\n" if v.not_covered else '- Not covered: nothing\n') + '\n')
    out.append(specialists(project))
    plan = store.latest_test_plan(project.id)
    if plan and plan.report:
        out.append(plan.report + '\n')  # the Project manager's report by requirement first (manager.report)
    site = Site.open(project)
    if site is None:
        return ''.join(out) + 'The agents have not visited this site yet.\n'
    o = site.overview()
    out.append(f"## What the site is\n\n{o.purpose or 'Not described yet.'}\n\n")
    out.append('| Visits | Pages understood | Flows that work | Did not work | Unclear | Not tried yet | Need a login |\n'
               '| ---: | ---: | ---: | ---: | ---: | ---: | ---: |\n'
               f'| {o.visits} | {o.pages} | {o.flows_worked} | {o.flows_broken} | {o.flows_unclear} | {o.flows_untried} | {o.needs_login} |\n\n')
    for heading, items in (('Main journeys:', o.journeys), ('Rules the evidence shows:', o.rules)):
        if items:
            out.append(f'{heading}\n\n' + ''.join(f'- {cell(i)}\n' for i in items) + '\n')

    every = findings.of_project(store, project)
    open_ = [f for f in every if f.status == 'open']
    out.append(f'## Findings ({len(open_)} open, {len(every) - len(open_)} triaged)\n\n')
    out.append('Evidence for a tester to confirm, not judged bugs.\n\n')
    if not open_:
        out.append('None open.\n\n')
    else:
        out.append('| Severity | Finding | Page | Evidence | Next step |\n| :--- | :--- | :--- | :--- | :--- |\n')
        out += [f'| {f.severity} | {cell(f.title)} | {cell(f.page)} | {cell(f.evidence)} | {cell(f.next_step)} |\n' for f in open_]
        out.append('\n')

    journeys = site.journeys()
    if journeys:
        out.append('## Journeys\n\n| Journey | Steps | Result |\n| :--- | :--- | :--- |\n')
        for j in journeys:
            result = j.verdict.replace('_', ' ') if j.verdict else 'not run end to end yet'
            out.append(f"| {cell(j.goal)} | {cell(' -> '.join(j.steps))} | {result} |\n")
        out.append('\n')

    out.append('## Flows tried\n\n| Page | Flow | Kind | Result | Times |\n| :--- | :--- | :--- | :--- | ---: |\n')
    out += [f"| {cell(f.page)} | {cell(f.goal)} | {f.intent} | {f.verdict.replace('_', ' ')} | {f.times_done} |\n"
            for f in site.flows() if f.times_done > 0]
    out.append('\n')

    visits = site.visits()
    if visits:
        out.append('## Visits\n\n| Visit | Actions | Model calls | Model seconds |\n| ---: | ---: | ---: | ---: |\n')
        out += [f'| {v.run} | {v.actions} | {v.llm_calls} | {_number(v.llm_seconds)} |\n' for v in visits]
    return ''.join(out)
