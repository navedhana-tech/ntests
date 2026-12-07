"""Real browser: with approvals on, a delete the gate would refuse waits for a person; yes lets it run, silence keeps it refused."""

from __future__ import annotations

import asyncio
import json

from browser_use.browser import BrowserProfile, BrowserSession
from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
from qa_agents.learning_agent.approvals import Approvals
from qa_agents.learning_agent.browser_actions import BrowserActions
from qa_agents.learning_agent.tests.sector_sites import RunningSite, _page, _Site

NOTE = "document.body.dataset.done = (document.body.dataset.done || '') + "


class _RiskySite(_Site):
    key = None

    def get(self, path):
        return _page('Account', '', f'<button onclick="{NOTE}\'deleted \'">Delete account</button><button onclick="{NOTE}\'published \'">Publish post</button>')

    def post(self, path, fields):
        return _page('Nothing', '', ''), None


async def _say(folder, answer):
    """A person in the app: answers the first question that appears."""
    for _ in range(50):
        asked = list((folder / 'approvals').glob('*.json')) if (folder / 'approvals').is_dir() else []
        if asked:
            question = json.loads(asked[0].read_text())
            (folder / 'approvals' / f"{question['id']}.answer").write_text(answer)
            return question
        await asyncio.sleep(0.1)


def test_a_risky_action_waits_for_a_person(tmp_path):
    async def look():
        site = RunningSite(_RiskySite())
        url = site.start()
        session = BrowserSession(browser_profile=BrowserProfile(headless=True, keep_alive=False))
        await session.start()
        try:
            actions = BrowserActions(session, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)))
            await actions.open_url(url)
            page = await actions.read_page()
            named = lambda name: next(c for c in page.controls if c.get('ax_name') == name)
            without = await actions.use_control(named('Delete account'), '', page.url)
            actions.approvals = Approvals(tmp_path, wait_seconds=5, poll_seconds=0.1)
            person = asyncio.create_task(_say(tmp_path, 'yes'))
            allowed = await actions.use_control(named('Delete account'), '', page.url)
            question = await person
            actions.approvals.wait_seconds = 0.3  # nobody answers this one
            unanswered = await actions.use_control(named('Publish post'), '', page.url)
            browser_page = await session.get_current_page()
            return without, allowed, question, unanswered, (await browser_page.evaluate("() => document.body.dataset.done || ''")).split()
        finally:
            await session.kill()
            site.stop()

    without, allowed, question, unanswered, done = asyncio.run(look())
    assert not without.succeeded and without.refused == 'CONSEQUENTIAL_DATA_DESTRUCTION', without
    assert allowed.succeeded and 'Delete account' in question['what']
    assert not unanswered.succeeded and unanswered.refused, 'no answer is a no'
    assert done == ['deleted']
    assert not list((tmp_path / 'approvals').iterdir()), 'questions are cleaned up'
