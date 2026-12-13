"""
Groups failed test cases into bugs, one per cause, as a QA engineer files them: the same server or JavaScript error breaking
ten cases is one bug that names the ten, and the same check failing on two pages is one bug on both. A case can show two
bugs, like a page's script error and a list that didn't change, so its site errors and its own check are grouped apart.
Severity follows fixed rules, never the LLM. Built on the bug finder's BugFinding, so its report writer still applies.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from pydantic import Field

from qa_agents.functional.bugs import BugFinding, Severity
from qa_agents.functional.cases import ACCESS, BEHAVIOUR, COMPONENT, TestCase
from qa_agents.knowledge.memory_graph import page_type_of

ORDER = {'critical': 0, 'high': 1, 'medium': 2, 'low': 3}


FOUND, CONFIRMED, INTERMITTENT, NOT_RERUN = 'found, not re-run yet', 'confirmed', 'intermittent', 'could not be re-run'


class Bug(BugFinding):
    cases: list[str] = Field(default_factory=list)  # the ids of the cases it made fail
    key: str = ''  # the cause, as grouped: the same key on a re-run is the same bug
    shortest: str = ''  # the case that shows it in the fewest steps, re-run to confirm it


def _error_cause(error: str) -> tuple[str, str, Severity]:
    """(key, title, severity) of one site error, with what varies between runs taken out: the port, ids in the route."""
    if error.startswith('HTTP '):
        _, code, target = ([*error.split(' ', 2), ''])[:3]
        route = page_type_of(urlsplit(target).path or '/')
        if code.startswith('5'):
            return f'HTTP {code} {route}', f'Server error {code} from {route}', 'critical'
        return f'HTTP {code} {route}', f'{route} answers {code}', 'high'
    if error.startswith('Leak: '):  # "Leak: a stack trace in the answer to POST /api/x": the server's insides shown to anyone
        what, request = error.removeprefix('Leak: ').split(' in the answer to ', 1) if ' in the answer to ' in error else (error[6:], '')
        return f'leak {what} {request}', f'{request} shows {what} in its answer', 'high'
    message = re.sub(r'^(Uncaught error|Unhandled rejection): (Uncaught )?', '', error)
    return f'js {message}', f'JavaScript error: {message}', 'critical' if error.startswith('Page crashed') else 'high'


def _check_severity(case: TestCase) -> Severity:
    if case.kind == ACCESS:
        return 'critical'
    return 'medium' if case.kind in (COMPONENT, BEHAVIOUR) else 'high'


def _check_failed(result: Any) -> bool:
    """Whether the case's own check failed, apart from the site's errors. Results from before this was recorded say it in words."""
    if result.check_status:
        return result.check_status == 'failed'
    own = result.actual.split(' | ', 1)[-1] if result.actual.startswith('the site broke:') else result.actual
    return not result.actual.startswith('the site broke:') or bool(re.search(r'did not|not shown|accepted|without|not in order|lost|answered 5', own))


def _errors(result: Any) -> list[str]:
    if result.site_errors:
        return result.site_errors
    if result.actual.startswith('the site broke:'):
        return result.actual.split(' | ', 1)[0].removeprefix('the site broke: ').split('; ')
    if result.kind == 'page' and result.actual.startswith('it did not load cleanly:'):
        return result.actual.removeprefix('it did not load cleanly: ').split('; ')
    return []


def _accepted_write(result: Any) -> str:
    """The endpoint that took a write in this case, like POST /api/bookings: the network is kept as "POST /api/bookings 201"."""
    return next((call.rsplit(' ', 1)[0] for call in result.network if call.rsplit(' ', 1)[-1].startswith('2')), '')


def triage(results: list[Any], cases: list[TestCase]) -> list[Bug]:
    """One bug per cause among the failed results, most severe first, each naming every case it broke."""
    by_id = {c.id: c for c in cases}
    bugs: dict[str, Bug] = {}

    def add(key: str, title: str, severity: Severity, kind: str, result: Any, case: TestCase, expected: str, actual: str) -> None:
        bug = bugs.get(key)
        if bug is None:
            bug = bugs[key] = Bug(kind=kind, severity=severity, title=title, occurrences=0, status=FOUND, expected=expected, actual=actual, key=key)
        bug.occurrences += 1
        bug.cases.append(case.id)
        bug.routes = list(dict.fromkeys([*bug.routes, *case.pages]))
        # The shortest way to show it is the one to reproduce: a page that won't load beats a workflow that ends on it
        if not bug.steps or len(result.steps) < len(bug.steps):
            bug.steps, bug.screenshot, bug.network, bug.shortest = result.steps, result.screenshot, result.network, case.id
        if len(bug.evidence) < 6:
            bug.evidence.append(f'{case.title}: {result.actual[:160]}')

    for result in results:
        case = by_id.get(result.case_id)
        if case is None or result.status != 'failed':
            continue
        server_failed = False
        for error in _errors(result):
            key, title, severity = _error_cause(error)
            server_failed |= severity == 'critical'
            if case.kind == 'page' and not key.startswith('js') and not key.split(' ')[1].startswith('5'):
                title = f'Page {case.pages[0] if case.pages else ""} does not load: answers {key.split(" ")[1]}'
            add(key, title, severity, 'site_error', result, case, 'No server or JavaScript errors', error)
        # A check that failed because the server did, like a reset answered 500, is that server error, not a second bug. A script
        # error explains no check: a list that stays the same on page 2 is its own bug, whatever else broke on the page
        if _check_failed(result) and case.kind != 'page' and not server_failed:
            own = result.actual.split(' | ', 1)[-1] if result.actual.startswith('the site broke:') else result.actual
            taken = _accepted_write(result) if 'accepted' in own else ''
            sent = next((c.rsplit(' ', 1)[0] for c in result.network if c.rsplit(' ', 1)[-1].startswith('2') and not c.startswith('GET ')), '')
            if taken:
                # Whatever each check sent, the fault is the endpoint taking what it should refuse: one bug for all of them
                add(f'accepts {taken}', f'{taken} accepts what it should refuse', _check_severity(case), case.kind, result, case, case.expected, own)
            elif 'leaves out what was entered' in own and sent:
                # Each day of a calendar, each city of a list: whichever was chosen, the endpoint answering without it is one bug
                add(f'drops {sent}', f'{sent} answers without what was entered', _check_severity(case), case.kind, result, case, case.expected, own)
            else:
                add(f'check {case.kind} {case.title.lower()}', f'{case.title}: {own[:120]}', _check_severity(case), case.kind, result, case, case.expected, own)
    ordered = sorted(bugs.values(), key=lambda b: (ORDER[b.severity], -b.occurrences))
    for number, bug in enumerate(ordered, 1):
        bug.id = f'BUG-{number:03d}'
    return ordered


async def confirm(bugs: list[Bug], cases: list[TestCase], run_again: Any) -> None:
    """Each bug's shortest case runs again in a clean browser, as a QA engineer reproduces a bug before filing it. Shown again:
    confirmed (2 of 2). Passed this time: intermittent (1 of 2), as flaky as it is real. Blocked or out of time: it could not
    be re-run, which says nothing either way. run_again(case) gives the case's result on its 2nd attempt."""
    by_id = {c.id: c for c in cases}
    for bug in bugs:
        case = by_id.get(bug.shortest)
        if case is None:
            bug.status, bug.reproduced = NOT_RERUN, '1 of 1'
            continue
        again = await run_again(case)
        # Refused on the re-run as a duplicate (409) of what the first run sent: what the site took then is still there, which
        # shows the bug as surely as taking it again would, like an account with no email that now blocks a second one
        duplicate = bug.key.startswith('accepts ') and any(call.rsplit(' ', 1)[-1] == '409' for call in again.network)
        if (again.status == 'failed' and any(b.key == bug.key for b in triage([again], [case]))) or duplicate:
            bug.status, bug.reproduced = CONFIRMED, '2 of 2' + (' (refused as a duplicate of what the first run made)' if duplicate else '')
        elif again.status in ('passed', 'failed'):
            bug.status, bug.reproduced = INTERMITTENT, '1 of 2'
        else:
            bug.status, bug.reproduced = NOT_RERUN, f'1 of 1 (the re-run was {again.status}: {again.actual[:80]})'
        bug.evidence.append(f'Re-run ({again.seconds} s): {again.status}: {again.actual[:140]}')
