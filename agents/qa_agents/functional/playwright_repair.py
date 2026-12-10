"""
Repairing exported Playwright tests (`qa repair-tests`) by letting the learner walk the broken flows again.

A test fails for one of two reasons, and they are kept apart, because rewriting a test to pass is how a real bug gets hidden:

- drift: a locator no longer finds its control (it timed out waiting, or now matches several). The site was rebuilt around the
  same feature. Those flows go to `repairs.json`, the learner replays them first on one visit, finds each moved control again
  by its other saved locators or by asking the model, and saves how it looks now; exporting again writes the new locator.
- a changed result: the steps ran but the page went elsewhere, or the write call answered differently or not at all. That is
  what the test is for, so it is reported as a likely bug and never repaired.

A drifted flow the learner now judges as not working is not exported again, and is reported as a likely bug too.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from qa_agents.functional import playwright_export
from qa_agents.functional.playwright_export import FLOW_TAG
from qa_agents.learning_agent.knowledge import KnowledgePackage
from qa_agents.learning_agent.run import REPAIRS_FILE

DRIFT, CHANGED, NEEDS_LOGIN, NO_RUN = 'drift', 'changed', 'needs_login', 'could_not_run'
ANSI = re.compile(r'\x1b\[[0-9;]*m')


def classify(message: str) -> str:
    text = ANSI.sub('', message)
    if 'Set QA_LOGIN' in text:
        return NEEDS_LOGIN
    # The test's browser never opened: that says nothing about the site
    if re.search(r'while setting up "(page|context|browser)"|browserType\.launch|Executable doesn.t exist|Target page, context or browser has been closed', text):
        return NO_RUN
    # An assertion that ran, or a write call that never came, is a different result from the site, not a control it lost
    if re.search(r'toHaveURL|expect\(received\)|waitForResponse', text):
        return CHANGED
    if re.search(r'waiting for (locator|getBy)|strict mode violation|resolved to \d+ elements', text):
        return DRIFT
    return CHANGED


def failures(report: dict[str, Any]) -> list[dict[str, Any]]:
    """Each test that failed in a Playwright JSON report: its title, flow id (from its tag), kind and first error line."""
    found: list[dict[str, Any]] = []

    def walk(suite: dict[str, Any]) -> None:
        for spec in suite.get('specs', []):
            prefix = FLOW_TAG.lstrip('@')  # the JSON report gives tags without their @
            flow = next((t.lstrip('@').removeprefix(prefix) for t in spec.get('tags', []) if t.lstrip('@').startswith(prefix)), '')
            for test in spec.get('tests', []):
                if test.get('status') != 'unexpected':
                    continue
                last = (test.get('results') or [{}])[-1]
                messages = [e.get('message', '') for e in [last.get('error') or {}, *(last.get('errors') or [])] if e.get('message')]
                # A control that could not be found is the cause of whatever else timed out with it
                kinds = [classify(m) for m in messages]
                kind = next((k for k in (NO_RUN, NEEDS_LOGIN, DRIFT) if k in kinds), CHANGED)
                message = messages[kinds.index(kind)] if kind in kinds else (messages[0] if messages else '')
                found.append({'title': spec.get('title', ''), 'flow': flow, 'kind': kind,
                              'error': ANSI.sub('', message).strip().splitlines()[0][:200] if message.strip() else ''})
        for child in suite.get('suites', []):
            walk(child)

    for suite in report.get('suites', []):
        walk(suite)
    return found


def run_tests(out: Path, grep: str = '') -> list[dict[str, Any]]:
    """Runs the project's Playwright tests (all, or those whose title or tags match `grep`) and gives what failed."""
    npx = shutil.which('npx')
    if npx is None:
        raise RuntimeError('npx was not found: install Node.js to run the Playwright tests')
    with tempfile.TemporaryDirectory() as scratch:
        report_path = Path(scratch) / 'report.json'
        command = [npx, 'playwright', 'test', '--reporter=json', *(['--grep', grep] if grep else [])]
        done = subprocess.run(command, cwd=out, env={**os.environ, 'PLAYWRIGHT_JSON_OUTPUT_NAME': str(report_path)},
                              capture_output=True, text=True, encoding='utf-8', errors='replace')
        if not report_path.is_file():
            raise RuntimeError(f'Playwright did not run: {(done.stderr or done.stdout).strip()[:400]}')
        report = json.loads(report_path.read_text(encoding='utf-8'))
    if report.get('errors') and not report.get('suites'):
        raise RuntimeError(f"Playwright could not load the tests: {ANSI.sub('', report['errors'][0].get('message', ''))[:400]}")
    return failures(report)


async def repair(project_dir: Path, out: Path, base_url: str, package: Callable[[], KnowledgePackage],
                 learn_once: Callable[[], Awaitable[int]], run: Callable[..., list[dict[str, Any]]] = run_tests) -> dict[str, Any]:
    """Runs the tests, has the learner replay the flows whose controls moved, exports again and reruns those. Gives what was
    repaired, what still fails and the likely bugs. `learn_once` is one visit of the learner; it returns 2 when it could not run."""
    before = run(out)
    result: dict[str, Any] = {'failed': before, 'repaired': [], 'still_failing': [], 'likely_bugs': [f for f in before if f['kind'] == CHANGED],
                              'needs_login': [f for f in before if f['kind'] == NEEDS_LOGIN], 'learner_ran': False}
    drift = [f for f in before if f['kind'] == DRIFT and f['flow']]
    # A test written by hand has no flow to replay, and one whose browser never opened has nothing to repair: run it again
    result['still_failing'] = [f for f in before if (f['kind'] == DRIFT and not f['flow']) or f['kind'] == NO_RUN]
    if not drift or result['needs_login']:
        return result
    repairs = Path(project_dir) / REPAIRS_FILE
    repairs.write_text(json.dumps([{'flow': f['flow'], 'test': f['title'], 'error': f['error']} for f in drift], indent=2), encoding='utf-8')
    try:
        code = await learn_once()
    finally:
        repairs.unlink(missing_ok=True)
    result['learner_ran'] = code != 2
    if not result['learner_ran']:
        result['still_failing'] += drift
        return result
    exported = set(playwright_export.write(package(), base_url, out)['flows'])
    gone = [f for f in drift if f['flow'] not in exported]
    for f in gone:
        result['likely_bugs'].append({**f, 'error': 'the learner replayed it and judged it as no longer working'})
    retry = [f for f in drift if f['flow'] in exported]
    if retry:
        again = {f['flow'] for f in run(out, '|'.join(re.escape(FLOW_TAG + f['flow']) for f in retry))}
        result['repaired'] = [f for f in retry if f['flow'] not in again]
        result['still_failing'] += [f for f in retry if f['flow'] in again]
    return result
