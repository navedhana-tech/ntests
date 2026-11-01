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


QUICK_TARGETS = [
    'knowledge/tests/test_memory_graph.py', 'exploration/tests/test_test_plan.py', 'exploration/tests/test_learning.py',
    'knowledge/tests/test_action_graph.py', 'exploration/tests/test_phase4_safety.py', 'exploration/tests/test_phase3_planner.py',
]


def main() -> int:
    # --quick skips what opens a browser, for checking everyday changes in seconds
    quick = '--quick' in sys.argv
    checks = [(CHECKS[0][0], CHECKS[0][1]), ('Fast tests', [sys.executable, '-m', 'pytest', '-q', '-m', 'not slow', *QUICK_TARGETS])] if quick else CHECKS
    for name, command in checks:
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
