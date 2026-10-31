"""Finds functional problems in stored exploration evidence and test results."""

from __future__ import annotations

import logging
import re
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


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


class FunctionalBugAgent:
    """Finds functional problems in stored exploration evidence and test results. Read-only."""

    def __init__(self, website_id: str, store: Any) -> None:
        if not website_id or not website_id.strip():
            raise ValueError("website_id is required to enforce website boundary isolation.")
        self.website_id = website_id.strip()
        self.store = store

    def find_bugs(self, test_results: list[Any] | None = None) -> list[BugFinding]:
        dataset = self.store.export_observation_dataset(self.website_id)
        findings: dict[tuple[str, str], BugFinding] = {}

        def add(kind: str, severity: str, title: str, route: str, evidence: str) -> None:
            # Numbers are usually ids, so the same fault on /product/1 and /product/2 is one finding
            finding = findings.setdefault(
                (kind, re.sub(r'\d+', '#', title)),
                BugFinding(kind=kind, severity=severity, title=title, occurrences=0),
            )
            finding.occurrences += 1
            if route not in finding.routes:
                finding.routes.append(route)
            if evidence not in finding.evidence and len(finding.evidence) < 5:
                finding.evidence.append(evidence)

        for snapshot in dataset.snapshots.values():
            route = urlsplit(snapshot.url).path or '/'
            for error in snapshot.browser_errors:
                classified = _classify_browser_error(error)
                if classified:
                    add(classified[0], classified[1], error, route, f"state {snapshot.state_id}")

        route_of = {s.id: s.url_route for s in dataset.page_states}
        for run in dataset.runs:
            for attempt in self.store.get_validation_attempts(run_id=run.id):
                route = route_of.get(attempt.get('source_state_id'), 'unknown')
                if attempt.get('outcome') == 'outcome_contradicted':
                    add('wrong_outcome', 'high', 'Action did not have its expected effect', route, f"transition {attempt.get('transition_id')}")
                elif attempt.get('outcome') == 'execution_failed':
                    add('action_failed', 'medium', 'Action could not be performed on the page', route, f"transition {attempt.get('transition_id')}")

        for result in test_results or []:
            if result.status not in ('passed', 'skipped'):
                add('test_failed', 'high', f"Generated test failed: {result.title}", result.title.split(':')[0], (result.error or result.status)[:500])

        order = {'critical': 0, 'high': 1, 'medium': 2, 'low': 3}
        return sorted(findings.values(), key=lambda f: (order[f.severity], -f.occurrences))
