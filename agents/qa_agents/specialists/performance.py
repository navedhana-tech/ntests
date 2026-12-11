"""
The performance analyst: each screen's Core Web Vitals and weight against the client's budgets, and, only on a test
environment the client owns, a light load of concurrent users.

Budgets default to Google's "good" lines: largest contentful paint 2.5 s, cumulative layout shift 0.1, interaction to next
paint 200 ms, time to first byte 0.8 s. A value past the "poor" line (4 s, 0.25, 500 ms, 1.8 s) is a high fault, one between
the two a medium one. A project sets its own (`budgets` in its settings, by the same names). Breaches are risks for the gate;
one on a P0 screen stops the release only if the project says so.

The load is a few users at once (10 to 50) for a short while, on the pages and reads the learner knows, never writes, through
plain HTTP rather than browsers: the percentiles of the answer time and the share of errors, against their budgets (p95 1 s,
errors 1%).
"""

from __future__ import annotations

import asyncio
import statistics
import time
from typing import Any

from qa_agents.specialists.base import Fault

KIND = 'speed'
# name: (good, poor, unit, what it is)
VITALS = {
    'lcp': (2500, 4000, 'ms', 'Largest contentful paint'),
    'cls': (0.1, 0.25, '', 'Cumulative layout shift'),
    'inp': (200, 500, 'ms', 'Interaction to next paint'),
    'ttfb': (800, 1800, 'ms', 'Time to first byte'),
    'weight_kb': (2500, 5000, 'KB', 'Page weight'),
}
CHECKED = list(VITALS)
LOAD_BUDGET = {'p95_ms': 1000, 'error_rate': 0.01}
MOST_USERS, MOST_SECONDS = 50, 60


def budgets(given: dict[str, Any] | None = None) -> dict[str, tuple[float, float]]:
    """(good, poor) per vital: the project's good line where it set one, the poor line moved with it."""
    out = {}
    for name, (good, poor, *_rest) in VITALS.items():
        line = (given or {}).get(name)
        out[name] = (float(line), max(float(line), poor)) if isinstance(line, (int, float)) else (good, poor)
    return out


def judge(page: str, vitals: dict[str, Any], lines: dict[str, tuple[float, float]] | None = None) -> list[Fault]:
    """Faults for the vitals over budget. A vital the platform couldn't measure is not judged."""
    lines = lines or budgets()
    faults = []
    for name, value in vitals.items():
        if name not in lines or not isinstance(value, (int, float)):
            continue
        good, poor = lines[name]
        if value <= good:
            continue
        unit, what = VITALS[name][2], VITALS[name][3]
        shown = f'{value:g}{unit}'
        faults.append(Fault(KIND, name, 'high' if value > poor else 'medium', page, f'{what} over budget',
                            f'{what} {shown}, budget {good:g}{unit}' + (f' (past the poor line, {poor:g}{unit})' if value > poor else ''),
                            f'Core Web Vitals: {what}'))
    return faults


async def look(driver, page: str, lines: dict[str, tuple[float, float]] | None = None) -> tuple[list[Fault], str]:
    vitals = await driver.web_vitals()
    if not vitals:
        return [], 'none'
    return judge(page, vitals, lines), 'web vitals'


# ---------------------------------------------------------------------------------------------------------------- the load

def percentile(values: list[float], share: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, round(share * len(ordered)) - 1))]


def judge_load(stats: dict[str, Any], budget: dict[str, float] | None = None) -> list[Fault]:
    budget = {**LOAD_BUDGET, **(budget or {})}
    faults = []
    if stats.get('p95_ms', 0) > budget['p95_ms']:
        faults.append(Fault(KIND, 'load-p95', 'high', 'load', 'Slow under load',
                            f"p95 {stats['p95_ms']:.0f} ms with {stats['users']} users (p50 {stats['p50_ms']:.0f} ms), budget {budget['p95_ms']:.0f} ms", 'Load'))
    if stats.get('error_rate', 0) > budget['error_rate']:
        faults.append(Fault(KIND, 'load-errors', 'high', 'load', 'Errors under load',
                            f"{stats['error_rate']:.1%} of {stats['requests']} answers were errors with {stats['users']} users, budget {budget['error_rate']:.0%}", 'Load'))
    return faults


async def load(urls: list[str], users: int, seconds: float, headers: dict[str, str] | None = None) -> dict[str, Any]:
    """`users` at once, each reading the addresses in turn for `seconds`. Reads only: GET, never a write."""
    import httpx

    users, seconds = max(1, min(users, MOST_USERS)), max(1.0, min(seconds, MOST_SECONDS))
    times, errors, end = [], 0, time.monotonic() + seconds

    async def user(n: int, client: httpx.AsyncClient) -> None:
        nonlocal errors
        i = n
        while time.monotonic() < end:
            started = time.monotonic()
            try:
                answer = await client.get(urls[i % len(urls)])
                if answer.status_code >= 500:
                    errors += 1
            except httpx.HTTPError:
                errors += 1
            times.append((time.monotonic() - started) * 1000)
            i += 1
    async with httpx.AsyncClient(headers=headers, timeout=10, follow_redirects=False, limits=httpx.Limits(max_connections=users)) as client:
        await asyncio.gather(*(user(n, client) for n in range(users)))
    return {'users': users, 'seconds': seconds, 'requests': len(times), 'p50_ms': statistics.median(times) if times else 0.0,
            'p95_ms': percentile(times, 0.95), 'error_rate': errors / len(times) if times else 0.0}
