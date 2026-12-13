"""Lessons carried from one site to the next: message tones, counted over sites, used where a site's memory has nothing."""

import asyncio
import sqlite3

from qa_agents.learning_agent.learning_agent import LearningAgent
from qa_agents.learning_agent.learning_memory import LearningMemory
from qa_agents.learning_agent.lessons import Lessons, tone_key
from qa_agents.learning_agent.llm_advisor import LlmAdvisor
from qa_agents.learning_agent.tests.test_learning_agent import FakeBrowser

WRONG = 'That code is not right.'


def _site(folder, tones, website='127.0.0.1'):
    memory = LearningMemory(folder, website)
    for message, tone in tones.items():
        memory.remember_answer(tone_key(message), tone)
    memory.close()
    return folder / 'site_memory.db'


def test_a_tone_is_used_once_two_sites_agree_and_not_while_they_disagree(tmp_path):
    lessons = Lessons(tmp_path / 'lessons.db')
    lessons.harvest(_site(tmp_path / 'a', {WRONG: 'error', 'Saved 3 items': 'success'}))
    assert lessons.tone(tone_key(WRONG)) is None, 'one site could be the odd one out'
    lessons.harvest(_site(tmp_path / 'b', {WRONG: 'error'}))  # also 127.0.0.1, but its own folder: another site
    lessons.harvest(_site(tmp_path / 'a', {WRONG: 'error'}))  # the same site again counts once
    assert lessons.tone(tone_key(WRONG)) == 'error' and lessons.tone(tone_key('Saved 12 items')) is None
    lessons.harvest(_site(tmp_path / 'c', {WRONG: 'success'}))
    assert lessons.tone(tone_key(WRONG)) == 'error', 'two sites against one still agree'
    lessons.harvest(_site(tmp_path / 'd', {WRONG: 'success'}))
    assert lessons.tone(tone_key(WRONG)) is None, 'half the sites say otherwise: not a lesson'
    assert lessons.summary() == {'sites': 4, 'tones known': 2, 'tones used': 0}
    text = b''.join(row[0].encode() + row[1].encode() for row in lessons.db.execute('SELECT key, site FROM lessons'))
    assert b'code' not in text.lower() and b'127.0.0.1' not in text, 'no site text and no host is kept (hex hashes may hold 127)'
    assert lessons.rebuild(tmp_path) == 5 and lessons.tone(tone_key(WRONG)) is None
    lessons.close()


def test_the_judge_takes_a_lesson_without_asking_and_keeps_it_out_of_the_sites_memory(tmp_path, monkeypatch):
    lessons = Lessons(tmp_path / 'lessons.db')
    for site in ('a', 'b'):
        lessons.harvest(_site(tmp_path / site, {WRONG: 'error'}))
    lessons.close()
    monkeypatch.setenv('NTESTS_LESSONS', str(tmp_path / 'lessons.db'))
    memory = LearningMemory(tmp_path / 'new', 'shop.test')
    asked = []

    class Advisor(LlmAdvisor):
        available = True

        async def message_tones(self, messages, goal=''):
            asked.extend(messages)
            return ['success' for _ in messages]

    agent = LearningAgent(FakeBrowser([]), memory, Advisor(None, memory), 'http://shop.test/')
    assert asyncio.run(agent._tone_of([WRONG, 'Welcome back'])) == 'error'
    assert asked == ['Welcome back'], 'only what no site has agreed on is asked'
    assert memory.recall_answer(tone_key(WRONG)) is None, "a lesson is not this site's own evidence"
    assert sqlite3.connect(memory.path).execute("SELECT times FROM run_activity WHERE activity = 'tone_from_lesson'").fetchone()[0] == 1
    monkeypatch.setenv('NTESTS_LESSONS', 'off')
    assert LearningAgent(FakeBrowser([]), memory, Advisor(None, memory), 'http://shop.test/').lessons is None
    memory.close()
