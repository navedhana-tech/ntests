#!/usr/bin/env python
"""
A stand-in for the agents' run_learning_agent.py, for developing and testing ntests without a browser or a model.
It takes the same arguments and prints a recorded real run, line by line, with pauses like the real thing.

    Settings > Agents folder: <this folder>
    NTESTS_FAKE_DELAY=0.05 makes it fast; NTESTS_FAKE_FAIL=1 makes it stop the way a missing model does.
"""

import argparse
import os
import sys
import time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('url')
parser.add_argument('--runs', type=int, default=3)
parser.add_argument('--actions', type=int, default=40)
parser.add_argument('--workspace')
for flag in ('--allow-forms', '--headless', '--vision', '--allow-scripts', '--no-test-passwords'):
    parser.add_argument(flag, action='store_true')
parser.add_argument('--profile')
args = parser.parse_args()

delay = float(os.environ.get('NTESTS_FAKE_DELAY', '0.4'))
if os.environ.get('NTESTS_FAKE_FAIL'):
    print(f'\nStopped before opening the browser: The local model at {os.environ.get("LOCAL_LLM_BASE_URL")} does not answer.', flush=True)
    sys.exit(1)

lines = (Path(__file__).parent / 'recorded_run.txt').read_text(encoding='utf-8').splitlines()
visits_seen = 0
for line in lines:
    if line.startswith('=== Run '):
        visits_seen += 1
        if visits_seen > args.runs:
            break
        line = f'=== Run {visits_seen}: {args.url} (up to {args.actions} actions) ==='
    print(line, flush=True)
    time.sleep(delay * (3 if line.strip().startswith(('LLM on', 'Understood')) else 1))
print(f'\nEverything learned: {args.workspace}/site_memory.db and site_knowledge.md', flush=True)
