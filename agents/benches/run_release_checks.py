#!/usr/bin/env python3
"""
The checks CI runs, in order. Stops at the first failure.

    python benches/run_release_checks.py
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

AGENTS_DIR = Path(__file__).resolve().parents[1]

KEPT_TESTS = ['qa_agents']  # run from agents/, where pyproject.toml sets the import path

CHECKS = [
    ('Undefined names and syntax', ['ruff', 'check', '--select', 'F821,E9', 'qa_agents/', 'benches/']),
    ('Unit and live browser tests', [sys.executable, '-m', 'pytest', '-q', *KEPT_TESTS]),
]


QUICK_TARGETS = KEPT_TESTS


def main() -> int:
    # --quick skips what opens a browser, for checking everyday changes in seconds
    quick = '--quick' in sys.argv
    checks = [(CHECKS[0][0], CHECKS[0][1]), ('Fast tests', [sys.executable, '-m', 'pytest', '-q', '-m', 'not slow', *QUICK_TARGETS])] if quick else CHECKS
    for name, command in checks:
        print(f'\n=== {name} ===', flush=True)
        started = time.time()
        code = subprocess.run(command, cwd=AGENTS_DIR, check=False).returncode
        print(f'{"PASS" if code == 0 else "FAIL"} in {time.time() - started:.0f}s', flush=True)
        if code != 0:
            return code
    print('\nAll checks passed.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
