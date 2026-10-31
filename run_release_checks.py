#!/usr/bin/env python3
"""
The checks CI runs, in order. Stops at the first failure.

    python run_release_checks.py
"""

from __future__ import annotations

import subprocess
import sys
import time

CHECKS = [
    ('Undefined names and syntax', ['ruff', 'check', '--select', 'F821,E9', 'exploration/', 'knowledge/', 'agents/']),
    ('Unit and live browser tests', [sys.executable, '-m', 'pytest', '-q', 'knowledge/tests', 'exploration/tests', '--ignore=exploration/tests/test_agents_pipeline.py', '--ignore=exploration/tests/test_qa_command.py']),
    ('All agents end to end', [sys.executable, '-m', 'pytest', '-q', 'exploration/tests/test_agents_pipeline.py', 'exploration/tests/test_qa_command.py']),
]


def main() -> int:
    for name, command in CHECKS:
        print(f'\n=== {name} ===', flush=True)
        started = time.time()
        code = subprocess.run(command, check=False).returncode
        print(f'{"PASS" if code == 0 else "FAIL"} in {time.time() - started:.0f}s', flush=True)
        if code != 0:
            return code
    print('\nAll checks passed.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
