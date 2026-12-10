"""
The compatibility tester: the flows that passed in one browser, run again the same way in every browser of the matrix (and on a
phone), step by step through the driver contract. A flow that works in the browser it passed in and not in another is a
compatibility bug of that browser, with the step that failed and what the browser said (its JavaScript errors).

A case is a learned flow that worked: its page, the controls it used in order with what was typed, and what showed it worked
(the address it went to, the write calls that answered, a text that appeared). They come from the knowledge package, as the
Playwright export reads them; a bench gives its own.

A flow that fails in the reference browser too is not a compatibility bug and is said so, never reported.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

from qa_agents.knowledge.memory_graph import component_id, component_name
from qa_agents.specialists.base import Fault

KIND = 'compatibility'
MATRIX = ('chrome', 'msedge', 'firefox', 'webkit')  # the reference first: where the suite passed
NAMES = {'chrome': 'Chrome', 'msedge': 'Edge', 'edge': 'Edge', 'chromium': 'Chromium', 'firefox': 'Firefox', 'webkit': 'Safari (WebKit)'}
CHECKED = ['broken-in-browser']


@dataclass
class Step:
    control: str  # the learned component id, or the control's name
    value: str = ''  # typed or chosen; empty for a press


@dataclass
class Case:
    name: str
    page: str  # the page type, like /order
    url: str  # where it starts
    steps: list[Step]
    went_to: str = ''  # a page type it lands on
    calls: list[tuple[str, str, int]] = field(default_factory=list)  # (method, path, status under 400) that answered
    shows: str = ''  # a text that appears
    priority: str = 'P1'


def cases_from_package(package: Any, base_url: str, p0_flows: set[str] | None = None) -> tuple[list[Case], list[str]]:
    """The flows the learner saw work, as cases, from what the Playwright export reads. Gives the cases and why others are out."""
    from qa_agents.functional.playwright_export import Exporter, _calls

    exporter = Exporter(package)
    tests, _sign_in, skipped = exporter.exportable()
    cases = []
    for flow, observation in tests:
        typed = dict(observation.get('typed') or {})
        controls = list(observation.get('controls') or [s['component'] for s in flow.get('steps', [])])
        extra = [c for c in typed if c not in controls]
        last = controls[-1] if controls else ''
        order = controls[:-1] + extra + [last] if last and (last.split(':')[1:2] in (['button'], ['a']) or exporter.kind(last) == 'submit') else controls + extra
        if any(typed.get(c) == '***' or exporter.kind(c) == 'password' for c in order):
            skipped.append(f"{flow['goal']}: uses a password, which a compatibility run never types")
            continue
        route = exporter.routes.get(flow['page']) or flow['page']
        went = str(observation.get('went_to') or '')
        cases.append(Case(flow['goal'], flow['page'], urljoin(base_url, route), [Step(c, typed.get(c) or '') for c in order],
                          went if went and went != flow['page'] else '', [(m, urlsplit(r).path, s) for m, r, s in _calls(observation)],
                          priority='P0' if flow['id'] in (p0_flows or set()) or flow.get('importance', 0) >= 5 else 'P1'))
    return cases, skipped


def _find(controls: list[dict[str, Any]], key: str) -> dict[str, Any] | None:
    """The control a step means: by its learned id first, then by its name."""
    for control in controls:
        if component_id(control) == key:
            return control
    name = key.split(':', 2)[2].split('@')[0].split(':')[0] if key.startswith('component:') else key
    name = name.lstrip('#').lower()
    for control in controls:
        attrs = control.get('attributes') or {}
        if name and name in (component_name(control).lower(), str(attrs.get('id') or '').lower(), str(attrs.get('name') or '').lower()):
            return control
    return None


async def run_case(driver: Any, case: Case) -> tuple[bool, str]:
    """The case, step by step, as a person repeats a flow. (worked, what failed)."""
    opened = await driver.open_url(case.url)
    if not opened.succeeded:
        return False, f'{case.url} did not open: {opened.error[:100]}'
    for n, step in enumerate(case.steps, 1):
        view = await driver.read_page()
        control = _find(view.controls, step.control)
        if control is None:
            return False, f'step {n}: {step.control.split(":")[-1] or step.control} is not on the page'
        done = await driver.use_control(control, step.value, view.url)
        if not done.succeeded:
            return False, f'step {n}: {component_name(control)}: {done.refused or done.error}'[:200]
    await driver.settle()
    view = await driver.read_page()
    calls = [c for c in view.api_calls if c.get('status') is not None]
    for method, path, _status in case.calls:
        answered = [c for c in calls if c['method'] == method and _route(path).search(urlsplit(c['url']).path)]
        if not answered:
            return False, f'{method} {path} was never sent'
        if all(c['status'] >= 400 for c in answered):
            return False, f"{method} {path} answered {answered[-1]['status']}"
    if case.went_to and not _route(case.went_to).search(urlsplit(view.url).path):
        return False, f'it stayed on {urlsplit(view.url).path}, not {case.went_to}'
    if case.shows and case.shows not in view.text:
        return False, f'"{case.shows}" never showed'
    return True, ''


def _route(route: str) -> re.Pattern[str]:
    return re.compile('^' + '[^/]+'.join(re.escape(p) for p in re.split(r'\{[^}]*\}', route)) + '/?$')


def judge(cases: list[Case], ran: dict[str, dict[str, tuple[bool, str, list[str]]]], reference: str) -> tuple[list[Fault], list[str]]:
    """`ran`: browser -> case name -> (worked, what failed, its errors). A case that worked in the reference and not in another
    browser is that browser's bug; one that failed in the reference is a note, never a fault."""
    faults, notes = [], []
    base = ran.get(reference) or {}
    for case in cases:
        worked, why, _errors = base.get(case.name, (False, 'not run', []))
        if not worked:
            notes.append(f'{case.name}: fails in {NAMES.get(reference, reference)} too ({why}), so it is no compatibility bug')
            continue
        for browser, results in ran.items():
            if browser == reference or case.name not in results:
                continue
            ok, why, errors = results[case.name]
            if not ok:
                said = f'; the browser said: {errors[0][:150]}' if errors else ''
                faults.append(Fault(KIND, 'broken-in-browser', 'high' if case.priority == 'P0' else 'medium', case.page,
                                    f'"{case.name}" does not work in {NAMES.get(browser, browser)}',
                                    f'Works in {NAMES.get(reference, reference)}; in {NAMES.get(browser, browser)} {why}{said}', f'browser:{browser}'))
    return faults, notes


async def run_matrix(start: Any, cases: list[Case], browsers: list[str], say: Any = print) -> dict[str, dict[str, tuple[bool, str, list[str]]]]:
    """Each case in each browser, through `start(browser)`, a coroutine that gives a driver. A case that fails is run once more in
    that browser before it counts, so a slow moment is not taken for a broken browser."""
    ran: dict[str, dict[str, tuple[bool, str, list[str]]]] = {}
    for browser in browsers:
        try:
            driver = await start(browser)
        except Exception as e:
            say(f'  {NAMES.get(browser, browser)}: could not start ({str(e)[:100]})')
            continue
        results = {}
        try:
            for case in cases:
                errors_before = len(driver.signals().get('console') or [])
                worked, why = await run_case(driver, case)
                if not worked:
                    worked, why = await run_case(driver, case)
                errors = [e for e in (driver.signals().get('console') or [])[errors_before:] if 'JavaScript error' in e]
                results[case.name] = (worked, why, errors)
                say(f"  {NAMES.get(browser, browser)}: {case.name}: {'works' if worked else 'fails: ' + why}")
        finally:
            await driver.close()
        ran[browser] = results
    return ran
