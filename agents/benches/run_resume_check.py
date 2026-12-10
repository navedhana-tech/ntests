"""
A test run killed mid-way carries on where it stopped: learn a local site, start `qa test`, kill the process tree once some
cases are saved, then `qa test --resume`. Passes when the second run finishes every case, runs none of the saved ones
again, and the run ends with one results.json. Uses the local model and a real browser, in a workspace of its own.

    python benches/run_resume_check.py [--headless] [--after 2]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

AGENTS = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(AGENTS), str(AGENTS / 'vendor')]

from qa_agents.learning_agent.tests.sector_sites import ChainSite, RunningSite

NAME = 'resume-check'


def qa(*args: str, headless: bool) -> list[str]:
    return [sys.executable, '-u', '-m', 'qa_agents.cli', *args, *(() if headless else ('--watch',))]


def kill_tree(pid: int) -> None:
    if os.name == 'nt':
        subprocess.run(['taskkill', '/F', '/T', '/PID', str(pid)], capture_output=True)
    else:
        os.killpg(pid, 9)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--after', type=int, default=2, help='cases saved before the kill')
    args = parser.parse_args()
    workspace = Path(tempfile.mkdtemp(prefix='resume_check_'))
    env = {**os.environ, 'QA_WORKSPACE': str(workspace), 'PYTHONIOENCODING': 'utf-8', 'PYTHONPATH': os.pathsep.join([str(AGENTS), str(AGENTS / 'vendor')])}
    site = RunningSite(ChainSite())
    url = site.start()
    log = workspace / 'resume_check.log'
    try:
        with log.open('a', encoding='utf-8') as out:
            learned = subprocess.run(qa('learn', NAME, '--url', url, '--visits', '1', '--actions', '25', headless=args.headless),
                                     cwd=AGENTS, env=env, stdout=out, stderr=subprocess.STDOUT, timeout=1800).returncode
        if learned != 0:
            print(f'learn ended with {learned}; see {log}')
            return 1
        with log.open('a', encoding='utf-8') as out:
            out.write('\n=== first test run, killed ===\n')
            out.flush()
            child = subprocess.Popen(qa('test', NAME, '--url', url, '--no-learning', headless=args.headless), cwd=AGENTS, env=env,
                                     stdout=out, stderr=subprocess.STDOUT, start_new_session=os.name != 'nt')
            checkpoint, saved = None, []
            deadline = time.monotonic() + 1800
            while child.poll() is None and time.monotonic() < deadline:
                checkpoint = next((p for p in workspace.rglob('checkpoint.jsonl')), None)
                saved = checkpoint.read_text(encoding='utf-8').splitlines() if checkpoint else []
                if len(saved) >= args.after:
                    break
                time.sleep(2)
            if child.poll() is not None:
                print(f'the test run ended ({child.returncode}) before {args.after} cases were saved; see {log}')
                return 1
            kill_tree(child.pid)
            child.wait(timeout=60)
        assert checkpoint is not None
        saved = [json.loads(line)['case_id'] for line in checkpoint.read_text(encoding='utf-8').splitlines() if line.strip()]
        run_dir = checkpoint.parent
        killed_with_results = (run_dir / 'results.json').exists()
        with log.open('a', encoding='utf-8') as out:
            out.write(f'\n=== resumed, {len(saved)} cases saved before the kill ===\n')
            out.flush()
            resumed = subprocess.run(qa('test', NAME, '--url', url, '--no-learning', '--resume', headless=args.headless),
                                     cwd=AGENTS, env=env, stdout=out, stderr=subprocess.STDOUT, timeout=3600).returncode
        first, _, second = log.read_text(encoding='utf-8').partition('=== resumed')  # tell() counts bytes, not characters
        results = json.loads((run_dir / 'results.json').read_text(encoding='utf-8')) if (run_dir / 'results.json').exists() else {}
        ids = [r.get('case_id') for r in results.get('results', [])]
        total = max((int(n) for n in re.findall(r'^\[\d+/(\d+)\]', first, re.M)), default=0)
        ran_again = len(re.findall(r'^\[\d+/\d+\]', second, re.M))
        checks = {
            'the killed run left no results.json': not killed_with_results,
            'the resumed run exited 0 or with bugs found (1)': resumed in (0, 1),
            'the resumed run used the same run folder': (run_dir / 'results.json').exists(),
            'every case has one result': bool(ids) and len(ids) == len(set(ids)) == total,
            'the saved cases are in the results': set(saved) <= set(ids),
            'only the unsaved cases ran again': ran_again == total - len(saved),
        }
        for what, ok in checks.items():
            print(f"{'ok  ' if ok else 'FAIL'} {what}")
        print(f'{len(saved)} saved before the kill, {len(ids)} results in all; log: {log}')
        from qa_agents.paths import DATA_HOME
        with open(DATA_HOME / 'resume_check_results.jsonl', 'a', encoding='utf-8') as out:
            out.write(json.dumps({'at': datetime.now(UTC).isoformat(), 'saved_before_kill': len(saved), 'results': len(ids), 'cases': total,
                                  'checks': checks, 'passed': all(checks.values()), 'log': str(log)}) + '\n')
        return 0 if all(checks.values()) else 1
    finally:
        site.stop()


if __name__ == '__main__':
    sys.exit(main())
