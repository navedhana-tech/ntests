"""Real browser: accessibility, speed and a changed look are read from a page, once per kind of page per visit."""

from __future__ import annotations

import asyncio
import io

from browser_use.browser import BrowserProfile, BrowserSession
from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
from qa_agents.learning_agent.browser_actions import BrowserActions
from qa_agents.learning_agent.learning_memory import LearningMemory
from qa_agents.learning_agent.tests.sector_sites import RunningSite, _page, _Site
from qa_agents.learning_agent.understanding.page_quality import picture_difference, slow_parts


class _PoorSite(_Site):
    key = None
    look = 'white'

    def get(self, path):
        body = (
            f'<div style="background:{self.look};padding:40px">'
            '<img src="/logo.png"><input name="q"><button></button>'
            '<p style="color:#bbb;background:#fff">Faint text</p><p id="x">a</p><p id="x">b</p>'
            '<label>Email <input name="email"></label><button>Fine</button></div>'
        )
        return _page('Poor', '', body)

    def post(self, path, fields):
        return _page('Nothing', '', ''), None


def test_a_pages_accessibility_speed_and_looks_are_checked(tmp_path):
    site = _PoorSite()

    async def look():
        running = RunningSite(site)
        url = running.start()
        session = BrowserSession(browser_profile=BrowserProfile(headless=True, keep_alive=False))
        await session.start()
        try:
            actions = BrowserActions(session, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)))
            memory = LearningMemory(tmp_path, 'poor')
            await actions.open_url(url)
            first = await memory.quality.check(actions, url)
            again = await memory.quality.check(actions, url)
            memory.run += 1
            site.look = 'black'
            await actions.open_url(url)
            changed = await memory.quality.check(actions, url)
            return first, again, changed, memory.quality.latest()
        finally:
            await session.kill()
            running.stop()

    first, again, changed, latest = asyncio.run(look())
    rules = {i['rule']: i for i in first['issues']}
    assert {'image_without_alt', 'field_without_label', 'control_without_name', 'low_contrast_text', 'duplicate_id'} <= set(rules), rules
    assert rules['field_without_label']['count'] == 1, 'the labelled email field is fine'
    assert 'Faint text' in rules['low_contrast_text']['example']
    assert 'ttfb_ms' in first['speed'] and first['looks_changed'] is None
    assert again is None, 'once per kind of page per visit'
    assert changed['looks_changed'] > 0.1, 'the content area went from white to black'
    assert latest and latest[0]['looks_changed'] == changed['looks_changed']


def test_pictures_compare_and_slow_lines():
    from PIL import Image

    def png(colour):
        out = io.BytesIO()
        Image.new('RGB', (400, 300), colour).save(out, 'PNG')
        return out.getvalue()

    assert picture_difference(png('white'), png('white')) == 0
    assert picture_difference(png('white'), png('black')) == 1
    assert slow_parts({'lcp_ms': 5000, 'cls': 0.1, 'ttfb_ms': 100}) == ['lcp_ms 5000']
