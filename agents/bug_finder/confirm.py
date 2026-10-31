"""
Separates bugs from noise. A suspected problem counts only if it happens again in a clean session,
and every bug that survives gets a report someone could act on.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from browser_use.agents.automation.runner import execute_playwright
from browser_use.agents.bug_finder.agent import BugFinding

_SEVERITY_BY_CHECK = (
    ('critical', r'Logout ends|Valid login|Cart total|Checkout total|puts it in the cart|Success is shown|needs a login'),
    ('medium', r'Cart count|Stated product count|images load|fails cleanly|is required|email format|causes no server error'),
)
_ORDER = {'critical': 0, 'high': 1, 'medium': 2, 'low': 3}


def _severity(check: str) -> str:
    for severity, pattern in _SEVERITY_BY_CHECK:
        if re.search(pattern, check):
            return severity
    return 'high'


def confirm_journey_checks(first: list[Any], second: list[Any]) -> list[BugFinding]:
    """Compares a failed check with the same check on a second, clean run."""
    again = {(c.journey, c.check): c for c in second}
    findings = []
    for check in first:
        if check.passed:
            continue
        repeat = again.get((check.journey, check.check))
        if repeat is None:
            status, rate = 'needs review', '1 of 1 (the check did not run again)'
        elif repeat.passed:
            status, rate = 'intermittent', '1 of 2'
        else:
            status, rate = 'confirmed', '2 of 2'
        findings.append(BugFinding(
            kind='journey_failed', severity=_severity(check.check), title=check.actual[:300], routes=[check.route],
            evidence=[f'Journey: {check.journey}', f'Expected: {check.expected}', f'Actual: {check.actual}'],
            status=status, reproduced=rate, steps=check.steps, expected=check.expected, actual=check.actual,
            screenshot=check.screenshot, network=check.network,
        ))
    return findings


def _comparable(error: str, origin: str) -> str:
    return re.sub(r'\d{4,}', '#', error.replace(origin.rstrip('/'), ''))


def revisit_findings(findings: list[BugFinding], output_dir: Path, base_url: str, env: dict[str, str]) -> tuple[list[BugFinding], list[BugFinding]]:
    """
    Opens each page again in a clean session to see whether its errors return. Returns (kept, dismissed).
    Problems a plain visit can't test are kept for a person to review, so they aren't silently lost.
    """
    testable = [f for f in findings if f.kind in ('js_error', 'failed_request')]
    for finding in findings:
        if finding.kind not in ('js_error', 'failed_request'):
            finding.status = 'needs review'
    if not testable:
        return findings, []

    output_dir = output_dir.resolve()
    folder = output_dir / 'revisit'
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copy(Path(__file__).with_name('revisit.spec.ts'), folder / 'revisit.spec.ts')
    results = output_dir / 'revisit.json'
    results.unlink(missing_ok=True)
    routes = sorted({route for f in testable for route in f.routes[:5] if route.startswith('/')})
    try:
        execute_playwright(output_dir, base_url, {**env, 'QA_ROUTES': json.dumps(routes), 'QA_RESULTS': str(results)}, 'revisit/', timeout_seconds=300)
        seen = {_comparable(error, base_url) for error in json.loads(results.read_text(encoding='utf-8'))}
    except Exception as e:
        for finding in testable:
            finding.status = 'needs review'
            finding.reproduced = f'Could not re-test: {str(e)[:120]}'
        return findings, []

    kept = [f for f in findings if f not in testable]
    dismissed = []
    for finding in testable:
        finding.steps = [f'Open {finding.routes[0]} in a new session', 'Watch the browser console and network']
        finding.expected = 'No errors or failed requests'
        finding.actual = finding.title
        if _comparable(finding.title, base_url) in seen:
            finding.status, finding.reproduced = 'confirmed', 'Returned on a clean visit'
            kept.append(finding)
        else:
            # Often needs an action to trigger, which a visit doesn't repeat. Listed in the observations.
            finding.status, finding.reproduced = 'not reproduced', 'Did not return on a clean visit'
            dismissed.append(finding)
    return kept, dismissed


def write_bug_reports(findings: list[BugFinding], out: Path, url: str, environment: str) -> None:
    """One file per bug, most severe first."""
    folder = out / 'bugs'
    folder.mkdir(parents=True, exist_ok=True)
    findings.sort(key=lambda f: (_ORDER.get(f.severity, 9), f.status != 'confirmed'))
    for number, finding in enumerate(findings, 1):
        finding.id = f'BUG-{number:03d}'
        picture = ''
        if finding.screenshot and Path(finding.screenshot).exists():
            target = folder / f'{finding.id}.png'
            shutil.copy(finding.screenshot, target)
            picture = f'![Screenshot]({target.name})'
        steps = [f'{i}. {step}' for i, step in enumerate(finding.steps, 1)] or ['Not recorded. See the evidence.']
        lines = [
            f'# {finding.id}: {finding.title}', '',
            '| Field | Value |', '| :--- | :--- |',
            f'| Severity | {finding.severity} |', f'| Status | {finding.status} |', f'| Reproduced | {finding.reproduced} |',
            f'| Type | {finding.kind} |', f"| Where | {', '.join(finding.routes)} |", f'| Site | {url} |', f'| Environment | {environment} |', '',
            '## Steps to reproduce', *steps, '',
            '## Expected', finding.expected or 'Not stated.', '', '## Actual', finding.actual or finding.title, '',
        ]
        if finding.network:
            lines += ['## Console and network', *[f'- {entry}' for entry in finding.network], '']
        if finding.evidence:
            lines += ['## Evidence', *[f'- {entry}' for entry in finding.evidence], '']
        if picture:
            lines += ['## Screenshot', picture, '']
        (folder / f'{finding.id}.md').write_text('\n'.join(lines), encoding='utf-8')


def requirement_gaps(requirements: list[Any], findings: list[BugFinding]) -> str:
    """Possible requirement mismatches. Matching is by shared words, so each needs a person to check it."""
    words = lambda text: {w.rstrip('s') for w in re.findall(r'[a-z]{4,}', text.lower())}
    lines = ['# Requirement gaps', '', 'Bugs that share wording with a requirement. Matching is approximate, so check each one.', '']
    any_gap = False
    for requirement in requirements:
        related = [f for f in findings if len(words(requirement.text) & words(f'{f.title} {f.expected} {f.actual}')) >= 2]
        if related:
            any_gap = True
            lines += [f'## {requirement.id}: {requirement.text}', *[f'- {f.id} [{f.severity}]: {f.title}' for f in related], '']
    if not any_gap:
        lines.append('No bug matched a requirement.')
    return '\n'.join(lines) + '\n'


def observations(leads: list[dict[str, str]], dismissed: list[BugFinding]) -> str:
    lines = ['# Observations', '', 'Worth a look, but not reported as bugs.', '', '## Leads from analysis not tested yet']
    lines += [f"- {lead['kind']} `{lead['target']}`: {lead['detail']}" for lead in leads] or ['None.']
    lines += ['', '## Seen once, and did not return on a clean visit', 'These can need an action to trigger, so they may still be real.']
    lines += [f"- {f.title} ({', '.join(f.routes)})" for f in dismissed] or ['None.']
    return '\n'.join(lines) + '\n'
