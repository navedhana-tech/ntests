"""Runs the priority user journeys on a site, using what the site model knows about its pages."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel

from browser_use.agents.automation.runner import TestResult, execute_playwright


class JourneyCheck(BaseModel):
    journey: str
    check: str
    passed: bool
    expected: str
    actual: str
    route: str
    steps: list[str] = []
    screenshot: str = ''
    network: list[str] = []


# Controls that can't take typed input, or that submit rather than hold a value
_UNFILLABLE = "('submit', 'button', 'file', 'image', 'reset', 'hidden')"
_CHOICES_ONLY = ('checkbox', 'radio', 'select')


def _needs_login(template: str, guarded: list[str]) -> bool:
    """Only where the site itself was seen asking for a login, or under such a path. A name like 'dashboard' proves nothing."""
    return any(template == g or template.startswith(g.rstrip('/') + '/') for g in guarded)


def _negative_config(model: Any) -> dict[str, Any]:
    types = model.query('SELECT template, kind, requires_login FROM page_types')
    guarded = [t['template'] for t in types if t['requires_login']]
    forms = []
    seen_shapes = set()
    for form in model.query("SELECT f.id, f.template, f.form_name, t.kind FROM forms f JOIN page_types t ON t.template = f.template WHERE t.kind != 'login'"):
        fields = model.query(f"SELECT name, type, required FROM fields WHERE form_id = ? AND type NOT IN {_UNFILLABLE}", form['id'])
        page = model.query('SELECT url FROM pages WHERE template = ? LIMIT 1', form['template'])
        if not page or not any(f['type'] not in _CHOICES_ONLY for f in fields):
            continue  # Filter and sort boxes are for choosing, so there's nothing typed to test
        # A widget repeated on many pages is one form, and is tested once
        shape = tuple(sorted((f['name'], f['type']) for f in fields))
        if shape in seen_shapes:
            continue
        seen_shapes.add(shape)
        forms.append({
            'path': urlsplit(page[0]['url']).path,
            'selector': f"form#{form['form_name']}" if form['form_name'] else None,
            'name': form['form_name'] or f"form {len(forms) + 1} on {form['template']}",
            'kind': form['kind'],
            'fields': [{'label': f['name'], 'type': f['type'] or '', 'required': bool(f['required'])} for f in fields],
        })
    return {
        'negative_forms': forms,
        'protected': [t['template'] for t in types if '{id}' not in t['template'] and _needs_login(t['template'], guarded)],
        'missing_records': [
            *[t['template'].replace('{id}', '99999') for t in types if '{id}' in t['template']],
            *[f"{t['template']}?page=99" for t in types if t['kind'] == 'listing' and '{id}' not in t['template']],
        ],
    }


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
        **_negative_config(model),
    }


def run_journeys(
    model: Any, output_dir: Path, base_url: str, env: dict[str, str], attempt: int = 1, spec: str = 'journeys',
) -> tuple[list[JourneyCheck], list[TestResult]]:
    """Runs a set of journeys. Crashes and skips come back as test results, failed checks as JourneyChecks."""
    output_dir = output_dir.resolve()
    folder = output_dir / spec
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copy(Path(__file__).with_name(f'{spec}.spec.ts'), folder / f'{spec}.spec.ts')
    shutil.copy(Path(__file__).with_name('helpers.ts'), folder / 'helpers.ts')
    results_file = output_dir / f'{spec}_checks_{attempt}.jsonl'
    results_file.unlink(missing_ok=True)
    tests = execute_playwright(output_dir, base_url, {
        **env, 'QA_CONFIG': json.dumps(journey_config(model)), 'QA_RESULTS': str(results_file),
    }, f'{spec}/', timeout_seconds=900)
    checks = []
    if results_file.exists():
        checks = [JourneyCheck.model_validate_json(line) for line in results_file.read_text(encoding='utf-8').splitlines() if line.strip()]
    return checks, tests


def execution_report(checks: list[JourneyCheck], tests: list[TestResult]) -> str:
    lines = ['# Journey execution', '', '| Journey | Status |', '| :--- | :--- |']
    lines += [f"| {t.title} | {'ran' if t.status == 'passed' else t.status}{': ' + t.error.splitlines()[0][:150] if t.error else ''} |" for t in tests]
    lines += ['', '| Status | Journey | Check | Expected | Actual | Where |', '| :--- | :--- | :--- | :--- | :--- | :--- |']
    for c in sorted(checks, key=lambda c: c.passed):
        cells = ['PASS' if c.passed else 'FAIL', c.journey, c.check, c.expected, c.actual, f'`{c.route}`']
        lines.append('| ' + ' | '.join(str(x).replace('|', '/') for x in cells) + ' |')
    return '\n'.join(lines) + '\n'
