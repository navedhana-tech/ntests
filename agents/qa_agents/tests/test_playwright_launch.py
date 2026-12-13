"""Real browser: the Playwright driver opens the person's own Chrome or Edge when no browser is named, saves a trace of the run,
and drives a browser the person already has open without ever closing it."""

from __future__ import annotations

import asyncio
import socket
import zipfile

from qa_agents.drivers.web_playwright import REAL_FIRST, start_playwright_driver
from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
from qa_agents.learning_agent.tests.sector_sites import RunningSite, _page, _Site


class _Plain(_Site):
    key = None

    def get(self, path):
        return _page('Plain', '', '<p id="hello">Hello</p>')

    def post(self, path, fields):
        return _page('Nothing', '', ''), None


def _gate():
    return ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True))


def test_a_real_browser_by_default_and_a_trace_of_the_run(tmp_path):
    site = RunningSite(_Plain())
    url = site.start()

    async def run():
        driver = await start_playwright_driver(url, _gate(), trace_path=tmp_path / 'trace.zip')
        try:
            await driver.open(url)
            return driver.browser_name, (await driver.observe()).text
        finally:
            await driver.close()

    try:
        name, text = asyncio.run(run())
    finally:
        site.stop()
    assert name in REAL_FIRST
    assert 'Hello' in text
    assert zipfile.is_zipfile(tmp_path / 'trace.zip'), 'the trace opens in Playwright\'s trace viewer'


def test_a_browser_the_person_has_open_is_used_and_left_open():
    """Only the agent's own tab and the site under test are touched: the person's other tab loads a site the gate doesn't
    allow, and their cookie for it is neither saved with the project nor cleared by a sign-out."""
    from playwright.async_api import async_playwright

    site, theirs_site = RunningSite(_Plain()), RunningSite(_Plain())
    url, their_url = site.start(), theirs_site.start().replace('127.0.0.1', 'localhost')
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]

    async def run():
        async with async_playwright() as p:
            theirs = await p.chromium.launch(channel='chromium', args=[f'--remote-debugging-port={port}'])
            their_page = await (await theirs.new_context()).new_page()
            driver = await start_playwright_driver(url, _gate(), cdp_url=f'http://127.0.0.1:{port}')
            await driver.open(url)
            text = (await driver.observe()).text
            await their_page.goto(their_url)  # not a site the gate allows: it is the person's tab, not the agent's
            await their_page.evaluate("() => { document.cookie = 'theirs=1; max-age=3600; path=/'; return 'ok'; }")
            saved = await driver.storage_state()
            await driver.sign_out()
            kept = [c['name'] for c in await their_page.context.cookies()]
            await driver.close()
            still = theirs.is_connected() and not their_page.is_closed() and 'Hello' in await their_page.content()
            await theirs.close()
            return text, saved, kept, still

    try:
        text, saved, kept, still = asyncio.run(run())
    finally:
        site.stop()
        theirs_site.stop()
    assert 'Hello' in text
    assert still, "the person's browser and their own tab stay open, on the page they chose"
    assert not any(c['name'] == 'theirs' for c in saved['cookies']), "another site's cookie is never saved with the project"
    assert 'theirs' in kept, 'a sign-out on the site under test leaves their other sites signed in'
