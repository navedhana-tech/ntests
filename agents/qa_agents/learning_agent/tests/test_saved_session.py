"""Real browser: a login carries over to the next run through the project's browser_session.json, and --fresh-browser starts without it."""

from __future__ import annotations

import asyncio
import json

from qa_agents.learning_agent.run import session_file
from qa_agents.learning_agent.tests.sector_sites import RunningSite, _page, _Site


class _CookieSite(_Site):
    key = None

    def get(self, path):
        return _page('Account', '', '<p id="who">signed out</p><script>if (document.cookie.includes("sid=")) document.getElementById("who").textContent = "signed in";</script>')

    def post(self, path, fields):
        return _page('Nothing', '', ''), None


async def _visit(url, state, sign_in=False):
    """The Playwright driver keeps the same file: loaded at start, written back on close."""
    from qa_agents.drivers.web_playwright import start_playwright_driver
    from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate

    gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True))
    driver = await start_playwright_driver(url, gate, keep_session=state)
    try:
        await driver.page.goto(url)
        if sign_in:
            await driver.page.evaluate("() => { document.cookie = 'sid=abc123; max-age=3600; path=/'; return 'ok'; }")
            return 'signed in'
        return await driver.page.evaluate("() => document.getElementById('who').textContent")
    finally:
        await driver.close()


def test_a_login_carries_over_to_the_next_browser_and_a_fresh_one_starts_without(tmp_path):
    site = RunningSite(_CookieSite())
    url = site.start()
    try:
        state = session_file(tmp_path)
        asyncio.run(_visit(url, state, sign_in=True))
        saved = json.loads(state.read_text(encoding='utf-8'))
        assert any(c.get('name') == 'sid' for c in saved.get('cookies', [])), 'the cookie was saved in the project folder'
        assert asyncio.run(_visit(url, state)) == 'signed in'
        assert asyncio.run(_visit(url, None)) == 'signed out', '--fresh-browser passes no state'
    finally:
        site.stop()
