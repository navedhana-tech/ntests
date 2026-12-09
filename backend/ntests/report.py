"""A project's report in Markdown, to share or attach to a ticket. Site text is quoted as plain text; secrets never appear, as
the app never holds them outside the keychain."""

from ntests import findings
from ntests.knowledge import Site
from ntests.models import Project
from ntests.store import Store, now


def cell(text: str) -> str:
    """Keeps a site's text from breaking the Markdown table it sits in."""
    return text.replace('|', '\\|').replace('\n', ' ').replace('\r', ' ')


def _number(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else repr(x)  # as Rust prints a float: 12, not 12.0


def markdown(store: Store, project: Project) -> str:
    out = [f'# {project.name}: test report\n\n',
           f'- Site: {project.url}\n- Environment: {project.environment}\n- Report made: {now()}\n\n']
    gates = store.gates(project.id, 1)
    if gates:  # the release engineer's last verdict leads: whether the build may ship
        v = gates[0]
        out.append(f'## Release gate: {v.said} on build {v.build}\n\n' + ''.join(f'- Why not: {cell(r)}\n' for r in v.reasons)
                   + ''.join(f'- Risk: {cell(r)}\n' for r in v.risks)
                   + (f"- Not covered: {cell('; '.join(v.not_covered[:10]))}\n" if v.not_covered else '- Not covered: nothing\n') + '\n')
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
