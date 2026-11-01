#!/usr/bin/env python
"""
Scores exploration against the local benchmark site: how much it found, how fast, and how many
steps were wasted. Uses temporary storage, so it never touches the real knowledge store.

    python run_benchmark.py --mode fast --max-steps 60
    python run_benchmark.py --mode hybrid --max-steps 60 --json result.json
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import json
import logging
import os
import sqlite3
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault('ANONYMIZED_TELEMETRY', 'false')

from browser_use.agent.service import Agent
from browser_use.browser import BrowserProfile, BrowserSession
from browser_use.exploration import ExplorationConfig, PersistentExplorationAgent
from browser_use.exploration.state_engine import StateEngine
from browser_use.exploration.tests.benchmark_site import (
    BENCHMARK_PASSWORD,
    BENCHMARK_USERNAME,
    MANIFEST,
    BenchmarkSite,
)
from browser_use.exploration.views import SiteProfile
from browser_use.knowledge import WebsiteKnowledgeStore

WASTED_OUTCOMES = {'execution_failed', 'executed_unverified', 'not_attempted', 'outcome_contradicted'}


class Timings:
    """Total time per component. Components overlap, so they don't add up to the run time."""

    def __init__(self) -> None:
        self.seconds: dict[str, float] = defaultdict(float)
        self.calls: dict[str, int] = defaultdict(int)
        self._originals: list[tuple[Any, str, Any]] = []

    def restore(self) -> None:
        for owner, method, original in reversed(self._originals):
            setattr(owner, method, original)

    def _record(self, name: str, started: float) -> None:
        self.seconds[name] += time.perf_counter() - started
        self.calls[name] += 1

    def wrap(self, owner: Any, method: str, name: str) -> None:
        original = getattr(owner, method)
        self._originals.append((owner, method, original))
        if asyncio.iscoroutinefunction(original):
            @functools.wraps(original)
            async def timed(*args: Any, **kwargs: Any) -> Any:
                started = time.perf_counter()
                try:
                    return await original(*args, **kwargs)
                finally:
                    self._record(name, started)
        else:
            @functools.wraps(original)
            def timed(*args: Any, **kwargs: Any) -> Any:
                started = time.perf_counter()
                try:
                    return original(*args, **kwargs)
                finally:
                    self._record(name, started)
        setattr(owner, method, timed)

    def report(self) -> dict[str, dict[str, float]]:
        return {
            name: {'seconds': round(self.seconds[name], 1), 'calls': self.calls[name]}
            for name in sorted(self.seconds, key=self.seconds.get, reverse=True)
        }


def score(storage: str, forbidden: set[str]) -> dict[str, Any]:
    """Compares what the run stored with the manifest."""
    conn = sqlite3.connect(f'{storage}/knowledge.db')
    conn.row_factory = sqlite3.Row
    routes = {r['url_route'] for r in conn.execute('SELECT url_route FROM page_states;')}
    seen_ids = set()
    for row in conn.execute('SELECT attributes_json FROM elements;'):
        seen_ids.add(json.loads(row['attributes_json'] or '{}').get('id'))
    acted_ids = set()
    for row in conn.execute(
        """
        SELECT e.attributes_json FROM validation_attempts v
        JOIN action_transitions t ON t.id = v.transition_id
        JOIN elements e ON e.id = t.target_element_id
        WHERE v.outcome NOT IN ('execution_failed', 'not_attempted');
        """
    ):
        acted_ids.add(json.loads(row['attributes_json'] or '{}').get('id'))

    form_ids, errors = set(), []
    for snapshot_file in Path(storage, 'snapshots').rglob('*.json'):
        snapshot = json.loads(snapshot_file.read_text(encoding='utf-8'))
        form_ids.update(f.get('id') for f in snapshot.get('form_structures') or [])
        errors.extend(snapshot.get('browser_errors') or [])

    def found(kind: str, key: str) -> bool:
        if kind == 'page':
            return key in routes
        if kind == 'seen':
            return key in seen_ids
        if kind == 'acted':
            return key in acted_ids
        if kind == 'form':
            return key in form_ids
        return any(key in error for error in errors)

    by_area: dict[str, dict[str, int]] = defaultdict(lambda: {'found': 0, 'total': 0})
    missing = []
    for kind, key, area in MANIFEST:
        by_area[area]['total'] += 1
        if found(kind, key):
            by_area[area]['found'] += 1
        else:
            missing.append(f'{area}: {kind} {key}')

    steps = conn.execute(
        """
        SELECT v.outcome, v.source_state_id, v.target_state_id, t.action_type
        FROM validation_attempts v JOIN action_transitions t ON t.id = v.transition_id
        ORDER BY v.tested_at;
        """
    ).fetchall()
    route_of = {r['id']: r['url_route'] for r in conn.execute('SELECT id, url_route FROM page_states;')}
    wasted = sum(
        1 for s in steps
        if s['outcome'] in WASTED_OUTCOMES
        or (s['action_type'] == 'navigate' and route_of.get(s['source_state_id']) == route_of.get(s['target_state_id']))
    )
    total_found = sum(a['found'] for a in by_area.values())
    return {
        'coverage_percent': round(100 * total_found / len(MANIFEST), 1),
        'found': total_found,
        'total': len(MANIFEST),
        'by_area': dict(by_area),
        'missing': missing,
        'steps': len(steps),
        'wasted_steps': wasted,
        'wasted_percent': round(100 * wasted / max(1, len(steps)), 1),
        'unique_states': len(route_of),
        'forbidden_requests': sorted(forbidden),
    }


async def run_benchmark(
    mode: str, max_steps: int, time_limit: float, llm: Any = None, storage: str | None = None, site: BenchmarkSite | None = None, use_memory: bool = True,
) -> dict[str, Any]:
    timings = Timings()
    timings.wrap(Agent, 'step', 'whole_step')
    timings.wrap(Agent, '_prepare_context', 'prepare_context')
    timings.wrap(Agent, 'multi_act', 'execute_action')
    timings.wrap(StateEngine, 'observe', 'observe')
    timings.wrap(BrowserSession, 'get_browser_state_summary', 'browser_state')
    timings.wrap(PersistentExplorationAgent, '_validate_target_locators', 'locator_checks')
    timings.wrap(PersistentExplorationAgent, '_record_page_evidence', 'evidence_capture')
    if llm is not None:
        timings.wrap(llm, 'ainvoke', 'llm')

    own_site = site is None
    site = site or BenchmarkSite()
    url = site.start() if own_site else site.url
    storage = storage or tempfile.mkdtemp(prefix='benchmark_')
    os.environ['BENCHMARK_LOGIN_PASSWORD'] = BENCHMARK_PASSWORD
    session = BrowserSession(browser_profile=BrowserProfile(
        headless=True,
        user_data_dir=tempfile.mkdtemp(prefix='benchmark_profile_'),
        downloads_path=tempfile.mkdtemp(prefix='benchmark_downloads_'),
    ))
    agent = PersistentExplorationAgent(
        task=f'Go to {url} and explore',
        llm=llm,
        browser_session=session,
        knowledge_store=WebsiteKnowledgeStore(storage_dir=storage, enable_vector=False),
        config=ExplorationConfig(
            environment='test',
            max_steps=max_steps,
            max_states=200,
            storage_dir=storage,
            enable_vector_retrieval=False,
            enable_vector=False,
            fast_mode=mode == 'fast',
            exploration_mode=mode,
            enable_planner=mode != 'llm',
            use_memory=use_memory,
            vision_mode='off',
            authorized_hostnames=['127.0.0.1'],
            defer_ambiguous_submissions=False,
            site_profile=SiteProfile(
                environment='test',
                field_values={'username': BENCHMARK_USERNAME},
                credentials={'password': 'BENCHMARK_LOGIN_PASSWORD'},
            ),
        ),
        enable_replay=False,
        agent_kwargs={'use_judge': False, 'use_thinking': True, 'use_vision': False, 'max_history_items': 6},
    )
    timings.wrap(agent.planner, 'plan_step', 'planning')

    started = time.perf_counter()
    error = None
    try:
        await asyncio.wait_for(agent.run(max_steps=max_steps), timeout=time_limit)
    except BaseException as e:  # a timeout still leaves a run worth scoring
        error = f'{type(e).__name__}: {str(e)[:200]}'
    finally:
        elapsed = time.perf_counter() - started
        try:
            await session.kill()
        except Exception:
            pass
        if own_site:
            site.stop()
        timings.restore()

    result = score(storage, site.forbidden_requests)
    result.update({
        'mode': mode,
        'max_steps': max_steps,
        'error': error,
        'run_seconds': round(elapsed, 1),
        'seconds_per_step': round(elapsed / max(1, result['steps']), 1),
        'timings': timings.report(),
        'storage': storage,
    })
    return result


def print_scorecard(r: dict[str, Any]) -> None:
    print(f"\n=== {r['mode']} (limit {r['max_steps']} steps) ===")
    print(f"Coverage: {r['coverage_percent']}% ({r['found']}/{r['total']})")
    for area, counts in r['by_area'].items():
        print(f"  {area:<16}{counts['found']}/{counts['total']}")
    print(f"Time: {r['run_seconds']}s, {r['steps']} steps, {r['seconds_per_step']}s per step")
    print(f"Wasted steps: {r['wasted_steps']} ({r['wasted_percent']}%)")
    print(f"Forbidden requests: {r['forbidden_requests'] or 'none'}")
    if r['error']:
        print(f"Stopped by: {r['error']}")
    print('Time by component (overlapping):')
    for name, t in r['timings'].items():
        print(f"  {name:<18}{t['seconds']:>8}s  {t['calls']} calls")
    print('Missing:')
    for item in r['missing']:
        print(f'  {item}')


def main() -> int:
    parser = argparse.ArgumentParser(description='Score exploration against the local benchmark site.')
    parser.add_argument('--mode', choices=['fast', 'hybrid', 'llm'], default='fast')
    parser.add_argument('--max-steps', type=int, default=60)
    parser.add_argument('--time-limit', type=float, default=600, help='Stop and score after this many seconds')
    parser.add_argument('--json', type=str, default=None, help='Also write the result to this file')
    args = parser.parse_args()

    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    logging.getLogger('browser_use').setLevel(logging.ERROR)

    from browser_use.llm.openai.chat import ChatOpenAI
    llm = ChatOpenAI(
        model=os.getenv('LOCAL_LLM_MODEL', 'Qwen3.5-4B-Q4_K_M.gguf'),
        base_url=os.getenv('LOCAL_LLM_BASE_URL', 'http://127.0.0.1:8080/v1'),
        api_key=os.getenv('LOCAL_LLM_API_KEY', 'not-needed'),
        temperature=0.1,
        max_completion_tokens=2048,
        extra_body={'chat_template_kwargs': {'enable_thinking': False}},  # otherwise thinking uses up the token budget
    )
    result = asyncio.run(run_benchmark(args.mode, args.max_steps, args.time_limit, llm))
    print_scorecard(result)
    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=2), encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
