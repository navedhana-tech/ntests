"""A confirm page reached from a sign-up keeps the address it was sent to: the one learned names an account already confirmed."""

import asyncio
import os

from qa_agents.functional.runner import browser_factory
from qa_agents.learning_agent.learning_memory import LearningMemory, flow_id_of
from qa_agents.learning_agent.tests.widget_site import TOTP_SECRET, RunningWidgetSite, WidgetSite

SIGN_UP = [{'component': 'component:input:email:@create account', 'name': 'Email', 'value': 'learner@example.com', 'action': ''},
           {'component': 'component:input:password:@create account', 'name': 'Password', 'value': '', 'action': ''},
           {'component': 'component:button:create account:', 'name': 'Create account', 'value': '', 'action': ''}]
CONFIRM = [{'component': 'component:input:confirmation code:@confirm', 'name': 'Confirmation code', 'value': '123456', 'action': ''},
           {'component': 'component:button:confirm:', 'name': 'Confirm', 'value': '', 'action': ''}]


def test_a_confirm_flow_after_a_sign_up_confirms_the_account_just_made(tmp_path, monkeypatch):
    site = WidgetSite(tmp_path / 'mail_sink')
    running = RunningWidgetSite(site)
    url = running.start()
    monkeypatch.setitem(os.environ, 'NTESTS_MAIL_SINK', str(site.mail_dir))
    monkeypatch.setitem(os.environ, 'NTESTS_TOTP_SECRET', TOTP_SECRET)
    memory = LearningMemory(tmp_path, '127.0.0.1')
    learned_at = url + 'signup/confirm?email=someone-earlier%40example.com'
    memory.add_flow(url + 'signup', 'Create an account', 5, SIGN_UP, 'llm')
    memory.add_flow(learned_at, 'Confirm the email with the code', 5, CONFIRM, 'llm')

    async def run() -> None:
        agent, browser, close = await browser_factory(url, memory, tmp_path, tmp_path / 'run', headless=True)()
        try:
            await browser.open_url(url + 'signup')
            await agent.run_flows([flow_id_of(url + 'signup', SIGN_UP), flow_id_of(learned_at, CONFIRM)])
        finally:
            await close()

    try:
        asyncio.run(run())
        assert 'used:email_code_signup' in site.events
    finally:
        running.stop()
        memory.close()
