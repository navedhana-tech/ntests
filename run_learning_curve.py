#!/usr/bin/env python
"""
Does the agent learn? Repeats short runs on one site with no code change between them, once with
memory and once without. With learning, each run covers more and wastes less.

    python run_learning_curve.py --runs 4 --steps 15
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault('ANONYMIZED_TELEMETRY', 'false')

from browser_use.exploration.tests.benchmark_site import BenchmarkSite
from browser_use.knowledge.memory_graph import SiteMemory
from run_benchmark import run_benchmark


def run_series(runs: int, steps: int, use_memory: bool, mode: str, llm: Any = None) -> list[dict[str, Any]]:
    site = BenchmarkSite()
    site.start()
    storage = tempfile.mkdtemp(prefix='learning_')
    series = []
    try:
        for number in range(1, runs + 1):
            started = time.perf_counter()
            result = asyncio.run(run_benchmark(mode, steps, 300, llm=llm, storage=storage, site=site, use_memory=use_memory))
            series.append({
                'run': number,
                'coverage': result['coverage_percent'],
                'steps': result['steps'],
                'wasted_percent': result['wasted_percent'],
                'seconds': round(time.perf_counter() - started),
                'forbidden': result['forbidden_requests'],
                'error': result['error'],
            })
    finally:
        site.stop()
    if use_memory and series:
        import sqlite3

        website = sqlite3.connect(f'{storage}/knowledge.db').execute("SELECT id FROM websites WHERE domain = '127.0.0.1'").fetchone()[0]
        memory = SiteMemory(storage, website, read_only=True)
        series[-1]['knowledge'] = memory.stats()
        series[-1]['report'] = memory.report()
        memory.close()
    return series


def main() -> int:
    parser = argparse.ArgumentParser(description='Measure whether repeated runs learn.')
    parser.add_argument('--runs', type=int, default=4)
    parser.add_argument('--steps', type=int, default=15)
    parser.add_argument('--mode', choices=['fast', 'hybrid'], default='fast')
    parser.add_argument('--json', default=None)
    args = parser.parse_args()
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    logging.getLogger('browser_use').setLevel(logging.ERROR)

    llm = None
    if args.mode == 'hybrid':
        from browser_use.agents.inference import local_llm
        from browser_use.agents.llm_readiness import ensure_llm_ready
        ensure_llm_ready()
        llm = local_llm(max_tokens=512)
    without = run_series(args.runs, args.steps, False, args.mode, llm)
    learning = run_series(args.runs, args.steps, True, args.mode, llm)

    print(f'{args.runs} runs of {args.steps} steps. Coverage is cumulative, of the benchmark answer key.')
    print('Run | Without memory | With memory | Wasted steps with memory | Seconds | Forbidden')
    for off, on in zip(without, learning):
        print(f"{on['run']:>3} | {off['coverage']:>13}% | {on['coverage']:>10}% | {on['wasted_percent']:>23}% | {on['seconds']:>7} | {on['forbidden'] or 'none'}")
    print('Knowledge:', learning[-1].get('knowledge'))
    if args.json:
        Path(args.json).write_text(json.dumps({'without': without, 'learning': learning}, indent=2), encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
