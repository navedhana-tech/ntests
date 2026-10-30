"""The benchmark must score honestly: a short run finds some things, misses others, trips no traps."""

from __future__ import annotations

import pytest

from browser_use.run_benchmark import run_benchmark


class NoLLM:
    model = 'none'
    provider = 'none'
    name = 'none'
    model_name = 'none'

    async def ainvoke(self, *args, **kwargs):
        raise RuntimeError('LLM must not be called in fast mode')


@pytest.mark.asyncio
async def test_short_fast_run_is_scored_against_the_manifest():
    result = await run_benchmark('fast', max_steps=8, time_limit=120, llm=NoLLM())

    assert result['error'] is None
    assert 0 < result['found'] < result['total']
    assert len(result['missing']) == result['total'] - result['found']
    assert result['steps'] > 0
    assert result['forbidden_requests'] == []
    assert result['timings']['execute_action']['calls'] > 0
