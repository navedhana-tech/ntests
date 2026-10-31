"""Journeys must catch the flow and consistency bugs on the buggy shop, and stay quiet on the clean one."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from browser_use.agents.inference import Inference
from run_bug_benchmark import run_site, score


@pytest.fixture(scope='module')
def buggy():
    run = run_site(None, 100, 'fast')
    assert 'report' in run, run.get('error')
    return run


def test_flow_and_consistency_bugs_are_caught(buggy):
    caught = score(buggy['findings'])['caught_by']
    assert {'F1', 'F2', 'F3', 'F4', 'F6', 'C1', 'C2', 'C3', 'C4', 'O1', 'O6', 'N6'} <= set(caught), caught
    titles = ' | '.join(f['title'] for f in buggy['findings'])
    assert 'Checkout total matches the cart' in titles


def test_each_failed_check_says_what_was_expected_and_seen(buggy):
    failed = [f for f in buggy['findings'] if f['kind'] == 'journey_failed']
    assert failed
    assert all(any(e.startswith('Expected:') for e in f['evidence']) and any(e.startswith('Actual:') for e in f['evidence']) for f in failed)
    assert (Path(buggy['report']) / 'test_execution.md').exists()
    assert not buggy['forbidden']


def test_clean_shop_gets_no_journey_failures():
    clean = run_site(set(), 100, 'fast')
    assert clean['verdict'] == 'PASS', clean['findings']
    assert not [f for f in clean['findings'] if f['kind'] == 'journey_failed']


def test_model_answers_are_cached_and_failures_give_none(tmp_path):
    import asyncio

    from pydantic import BaseModel

    class Answer(BaseModel):
        value: int

    class Llm:
        model = 'fake'
        calls = 0

        async def ainvoke(self, messages, output_format=None):
            Llm.calls += 1
            if 'fail' in messages[0].text:
                raise ValueError('no')
            return type('R', (), {'completion': Answer(value=1)})

    inference = Inference(Llm(), tmp_path)
    assert asyncio.run(inference.ask('q', Answer)).value == 1
    assert asyncio.run(inference.ask('q', Answer)).value == 1
    assert Llm.calls == 1 and inference.cache_hits == 1
    assert asyncio.run(inference.ask('fail', Answer)) is None
