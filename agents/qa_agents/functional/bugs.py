"""A bug the functional agent found, how a browser error becomes one, and the one-file-per-bug reports."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Literal, TypeVar

from pydantic import BaseModel, Field


class BugFinding(BaseModel):
    """A problem seen while using the site. Evidence is what was observed, not a judgment of intent."""
    kind: str  # 'js_error' | 'failed_request' | 'crash' | 'wrong_outcome' | 'action_failed' | 'test_failed'
    severity: Literal['critical', 'high', 'medium', 'low']
    title: str
    routes: list[str] = Field(default_factory=list)
    occurrences: int = 1
    evidence: list[str] = Field(default_factory=list)
    id: str = ''
    status: str = 'confirmed'  # 'confirmed' | 'intermittent' | 'needs review' | 'not reproduced'
    reproduced: str = ''
    steps: list[str] = Field(default_factory=list)
    expected: str = ''
    actual: str = ''
    screenshot: str = ''
    network: list[str] = Field(default_factory=list)


def _classify_browser_error(text: str) -> tuple[str, str] | None:
    if text.startswith(('Download:', 'Dialog:')):
        return None
    if text.startswith('Page crashed'):
        return 'crash', 'high'
    if text.startswith(('HTTP 401', 'HTTP 403')):
        return None
    if text.startswith('HTTP 5'):
        return 'failed_request', 'high'
    if text.startswith('HTTP '):
        return 'failed_request', 'medium'
    if text.startswith(('Uncaught error', 'Unhandled rejection')):
        return 'js_error', 'high'
    return 'js_error', 'medium'


_ORDER = {'critical': 0, 'high': 1, 'medium': 2, 'low': 3}


_B = TypeVar('_B', bound=BugFinding)
Severity = Literal['critical', 'high', 'medium', 'low']


def write_bug_reports(findings: list[_B], out: Path, url: str, environment: str) -> None:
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


