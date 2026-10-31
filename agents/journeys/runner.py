"""Runs the priority user journeys on a site, using what the site model knows about its pages."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from browser_use.agents.automation.runner import TestResult, execute_playwright
from browser_use.agents.bug_finder.agent import BugFinding


class JourneyCheck(BaseModel):
    journey: str
    check: str
    passed: bool
    expected: str
    actual: str
    route: str


def journey_config(model: Any) -> dict[str, Any]:
    """What the journeys should visit. An empty value makes the journey that needs it skip and say so."""
    first = lambda kind: next((t['template'] for t in model.query('SELECT template FROM page_types WHERE kind = ?', kind)), None)
    product = first('product')
    forms = []
    for form in model.query("SELECT f.id, f.template, f.form_name FROM forms f JOIN page_types t ON t.template = f.template WHERE t.kind = 'form'"):
        fields = model.query('SELECT name, type FROM fields WHERE form_id = ? AND required = 1', form['id'])
        if fields:
            forms.append({'template': form['template'], 'name': form['form_name'] or form['template'], 'fields': [{'label': f['name'], 'type': f['type'] or ''} for f in fields]})
    return {
        'listing': first('listing'),
        'product_pattern': '^' + re.escape(product).replace(re.escape('{id}'), '[^/]+') + '$' if product else None,
        'cart': first('cart'),
        'checkout': first('checkout'),
        'search': first('search'),
        'login': first('login'),
        'forms': forms,
        'statements': [row['text'] for row in model.query('SELECT DISTINCT text FROM statements')],
    }


def run_journeys(model: Any, output_dir: Path, base_url: str, env: dict[str, str]) -> tuple[list[JourneyCheck], list[TestResult]]:
    """Runs every journey. Crashes and skips come back as test results, failed checks as JourneyChecks."""
    output_dir = output_dir.resolve()
    folder = output_dir / 'journeys'
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copy(Path(__file__).with_name('journeys.spec.ts'), folder / 'journeys.spec.ts')
    results_file = output_dir / 'journey_checks.jsonl'
    results_file.unlink(missing_ok=True)
    tests = execute_playwright(output_dir, base_url, {
        **env, 'QA_CONFIG': json.dumps(journey_config(model)), 'QA_RESULTS': str(results_file),
    }, 'journeys/', timeout_seconds=900)
    checks = []
    if results_file.exists():
        checks = [JourneyCheck.model_validate_json(line) for line in results_file.read_text(encoding='utf-8').splitlines() if line.strip()]
    return checks, tests


def checks_to_findings(checks: list[JourneyCheck]) -> list[BugFinding]:
    return [
        BugFinding(kind='journey_failed', severity='high', title=f'{c.check}: {c.actual}'[:300], routes=[c.route], evidence=[f'Journey: {c.journey}', f'Expected: {c.expected}', f'Actual: {c.actual}'])
        for c in checks if not c.passed
    ]


def execution_report(checks: list[JourneyCheck], tests: list[TestResult]) -> str:
    lines = ['# Journey execution', '', '| Journey | Status |', '| :--- | :--- |']
    lines += [f"| {t.title} | {'ran' if t.status == 'passed' else t.status}{': ' + t.error.splitlines()[0][:150] if t.error else ''} |" for t in tests]
    lines += ['', '| Status | Journey | Check | Expected | Actual | Where |', '| :--- | :--- | :--- | :--- | :--- | :--- |']
    for c in sorted(checks, key=lambda c: c.passed):
        cells = ['PASS' if c.passed else 'FAIL', c.journey, c.check, c.expected, c.actual, f'`{c.route}`']
        lines.append('| ' + ' | '.join(str(x).replace('|', '/') for x in cells) + ' |')
    return '\n'.join(lines) + '\n'
