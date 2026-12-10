"""
What every specialist shares: a fault, how a fault is confirmed, and the results file the release gate and the app read.

A fault is reported only if a second look at the same screen finds it again: a page that was still loading, or a value read
in the middle of an animation, is not a fault. The results file has the shape `qa test` writes: one case per check per screen,
passed or failed, and a bug per confirmed fault, so the gate and the app read a specialist's run as they read a test run.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

SEVERITIES = ('critical', 'high', 'medium', 'low')
CONFIRMED, NOT_REPRODUCED = 'confirmed', 'not reproduced'


@dataclass
class Fault:
    specialist: str  # accessibility, speed, visual or security: the gate's kind
    rule: str  # a stable id, like wcag-1.4.3/color-contrast or header/content-security-policy
    severity: str  # critical, high, medium or low
    page: str  # the screen, by its page type
    title: str
    evidence: str = ''
    standard: str = ''  # what it breaks, like "WCAG 2.2 AA 1.4.3"
    count: int = 1

    @property
    def key(self) -> tuple[str, str, str]:
        return self.specialist, self.rule, self.page


@dataclass
class Screen:
    """A screen a specialist looks at, and how much it matters: P0 for a screen a release can't ship broken."""
    url: str
    page: str
    priority: str = 'P1'
    checks: list[str] = field(default_factory=list)  # the rules looked at, so what passed is known too


def confirmed(first: list[Fault], second: list[Fault]) -> list[Fault]:
    """The faults both looks found, with the second look's evidence."""
    again = {f.key: f for f in second}
    return [again[key] for key in dict.fromkeys(f.key for f in first) if key in again]


def results(kind: str, project: str, url: str, screens: list[Screen], faults: list[Fault], build: str = '', extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """The run as `qa test` saves it: a case per rule per screen, a bug per fault. A fault on a P0 screen is a P0 case."""
    by_key = {f.key: f for f in faults}
    cases, bugs = [], []
    for screen in screens:
        for rule in dict.fromkeys([*screen.checks, *(f.rule for f in faults if f.page == screen.page and f.specialist == kind)]):
            fault = by_key.get((kind, rule, screen.page))
            cases.append({'case_id': f'{kind}:{screen.page}:{rule}', 'title': f'{screen.page}: {fault.title if fault else rule}', 'kind': kind,
                          'status': 'failed' if fault else 'passed', 'weight': 'confirmable' if screen.priority == 'P0' else 'review',
                          'actual': fault.evidence if fault else 'not found'})
    for n, f in enumerate(faults, 1):
        priority = next((s.priority for s in screens if s.page == f.page), 'P1')
        bugs.append({'id': f'{kind[:3].upper()}-{n}', 'title': f'{f.title} on {f.page}', 'severity': f.severity, 'status': CONFIRMED, 'kind': kind,
                     'priority': priority, 'actual': f.evidence, 'rule': f.rule, 'standard': f.standard, 'routes': [f.page],
                     'cases': [f'{kind}:{f.page}:{f.rule}']})
    return {'project': project, 'url': url, 'feature': kind.capitalize(), 'kind': kind, 'build': build,
            'results': cases, 'bugs': bugs, 'faults': [asdict(f) for f in faults], **(extra or {})}
