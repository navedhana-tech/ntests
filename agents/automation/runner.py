"""
Runs generated Playwright tests and records the results. Kept apart from the compiler, which
never executes anything. Needs Node; Playwright itself is installed into the output folder.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from browser_use.agents.automation.compiler import PlaywrightTypeScriptCompiler
from browser_use.agents.automation.agent import TestSpecification
from browser_use.knowledge.views import (
    ExecutionAttemptRecord,
    ExecutionLifecycleStatus,
    FailureClassification,
    TestCompilationRecord,
)

PLAYWRIGHT_VERSION = '1.49.1'
_CONFIG = "module.exports = { use: { channel: 'chrome', headless: process.env.QA_HEADED !== '1', actionTimeout: 5000, navigationTimeout: 20000 }, reporter: 'json', timeout: 30000, workers: process.env.QA_HEADED === '1' ? 1 : 2 };\n"
_ANSI = re.compile(r'\x1b\[[0-9;]*m')


class TestResult(BaseModel):
    __test__ = False

    title: str
    file: str
    status: str  # 'passed' | 'failed' | 'timedOut' | 'skipped' | 'not_run'
    error: str | None = None
    duration_ms: float = 0.0


def write_suite(specs: list[TestSpecification], output_dir: str | Path, base_url: str) -> list[tuple[Path, TestSpecification, Any]]:
    """Compiles each specification to its own file. Anything needing human review stays out."""
    output = Path(output_dir)
    tests = output / 'tests'
    if tests.exists():
        shutil.rmtree(tests)
    tests.mkdir(parents=True)
    compiler = PlaywrightTypeScriptCompiler()
    written = []
    for number, spec in enumerate(specs, 1):
        compiled = compiler.compile(spec, base_url=base_url)
        if (
            not compiled.is_successful
            or compiled.skipped_steps_count
            or compiled.requires_human_approval
            or spec.destructive_actions_count
        ):
            continue
        path = tests / f'test_{number:03d}.spec.ts'
        path.write_bytes(compiled.source_code.encode('utf-8'))  # exact bytes: the store checks this file's hash
        written.append((path, spec, compiled))
    return written


def _install_playwright(output: Path) -> None:
    if (output / 'node_modules' / '@playwright' / 'test').exists():
        return
    npm = shutil.which('npm')
    if not npm:
        raise RuntimeError('Node.js and npm are needed to run generated tests.')
    (output / 'package.json').write_text('{"private": true}\n', encoding='utf-8')
    subprocess.run(
        [npm, 'install', '-D', f'@playwright/test@{PLAYWRIGHT_VERSION}', '--no-audit', '--no-fund'],
        cwd=output, check=True, capture_output=True, text=True,
    )


def _read_results(report: dict[str, Any]) -> list[TestResult]:
    results = []

    def walk(suite: dict[str, Any], file: str) -> None:
        file = suite.get('file') or file
        for spec in suite.get('specs') or []:
            for test in spec.get('tests') or []:
                last = (test.get('results') or [{}])[-1]
                error = (last.get('error') or {}).get('message')
                results.append(TestResult(
                    title=spec.get('title', ''),
                    file=file,
                    status=last.get('status', 'not_run'),
                    error=_ANSI.sub('', error) if error else None,
                    duration_ms=last.get('duration', 0.0),
                ))
        for child in suite.get('suites') or []:
            walk(child, file)

    for suite in report.get('suites') or []:
        walk(suite, '')
    return results


def _classify(result: TestResult) -> FailureClassification:
    error = result.error or ''
    if result.status == 'timedOut' or 'Timeout' in error or 'Timed out' in error:
        if 'toHaveURL' in error:
            return FailureClassification.OUTCOME_MISMATCHED
        return FailureClassification.LOCATOR_NOT_FOUND
    return FailureClassification.ACTION_EXECUTION_ERROR


def _kill_tree(process: subprocess.Popen) -> None:
    if os.name == 'nt':
        subprocess.run(['taskkill', '/T', '/F', '/PID', str(process.pid)], capture_output=True)
    else:
        process.kill()
    process.wait(timeout=30)


def execute_playwright(output: Path, base_url: str, env: dict[str, str], tests_path: str, timeout_seconds: int = 600) -> list[TestResult]:
    """Runs the tests under a folder of output, installing Playwright there if needed."""
    _install_playwright(output)
    (output / 'playwright.config.js').write_text(_CONFIG, encoding='utf-8')
    report_file = output / f"report_{tests_path.strip('/') or 'tests'}.json"
    with open(report_file, 'w', encoding='utf-8') as out, open(output / 'playwright_errors.log', 'a', encoding='utf-8') as err:
        process = subprocess.Popen(
            [shutil.which('npx') or 'npx', 'playwright', 'test', tests_path],
            cwd=output, stdout=out, stderr=err, env={**os.environ, **env, 'BASE_URL': base_url},
        )
        try:
            process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            _kill_tree(process)
            raise RuntimeError(f'Playwright was stopped after the {timeout_seconds}s limit') from None
    try:
        report = json.loads(report_file.read_text(encoding='utf-8', errors='replace'))
    except json.JSONDecodeError as e:
        raise RuntimeError('Playwright gave no report') from e
    if report.get('errors') and not report.get('suites'):
        # A group with nothing that applies to this site is an empty result, not a failure
        if 'No tests found' in report['errors'][0].get('message', ''):
            return []
        raise RuntimeError(f"Playwright could not run the tests: {report['errors'][0].get('message', '')[:500]}")
    return _read_results(report)


def run_suite(
    specs: list[TestSpecification],
    output_dir: str | Path,
    base_url: str,
    env: dict[str, str] | None = None,
    store: Any = None,
    timeout_seconds: int = 600,
) -> list[TestResult]:
    """Writes the tests, runs them against base_url and, given a store, records each result."""
    output = Path(output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    written = write_suite(specs, output, base_url)
    if not written:
        return []
    results = execute_playwright(output, base_url, env or {}, 'tests/', timeout_seconds)
    (output / 'results.json').write_text(json.dumps([r.model_dump() for r in results], indent=2), encoding='utf-8')
    if store is not None:
        _record(store, written, results)
    return results


def _record(store: Any, written: list[tuple[Path, TestSpecification, Any]], results: list[TestResult]) -> None:
    by_file = {Path(r.file).name: r for r in results}
    for path, spec, compiled in written:
        result = by_file.get(path.name)
        if result is None:
            continue
        compilation = store.record_test_compilation(TestCompilationRecord(
            specification_id=spec.specification_id,
            website_id=spec.website_id,
            workflow_run_id=spec.workflow_run_id,
            artifact_path=str(path),
            content_hash=compiled.content_hash,
        ))
        attempt = store.record_execution_attempt(ExecutionAttemptRecord(
            compilation_id=compilation.compilation_id,
            specification_id=spec.specification_id,
            website_id=spec.website_id,
        ))
        store.update_execution_attempt_status(attempt.attempt_id, ExecutionLifecycleStatus.IN_PROGRESS)
        passed = result.status == 'passed'
        store.update_execution_attempt_status(
            attempt.attempt_id,
            ExecutionLifecycleStatus.PASSED if passed else ExecutionLifecycleStatus.FAILED,
            failure_classification=FailureClassification.NONE if passed else _classify(result),
            failure_details=None if passed else {'error': (result.error or result.status)[:2000]},
            duration_ms=result.duration_ms,
        )
