"""Real browser: forward, reload and closing a tab, as a person uses them while testing. A page that answered a form is not
reloaded, as reloading sends the form again."""

from __future__ import annotations

import asyncio

from qa_agents.drivers.base import Action
from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
from qa_agents.learning_agent.tests.sector_sites import RunningSite, _page, _Site
from qa_agents.tests.web_drivers import close_browser, driver_on, open_browser


class _Pages(_Site):
    key = None

    def get(self, path):
        if path == '/second':
            return _page('Second', '', '<p>The second page</p>')
        return _page('First', '', '<a href="/second">Second</a> <a href="/second" target="_blank">Second in a new tab</a>'
                     '<form method="post" action="/sent"><button>Send</button></form><p id="n"></p>'
                     '<script>document.getElementById("n").textContent = "loads " + (sessionStorage.n = (+sessionStorage.n || 0) + 1)</script>')

    def post(self, path, fields):
        return _page('Sent', '', '<p>Thanks</p>'), None


def test_forward_reload_and_close_tab():
    async def run():
        site = RunningSite(_Pages())
        url = site.start()
        browser = await open_browser()
        try:
            driver = driver_on(browser, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)),
                               allow_forms=True)
            await driver.open_url(url)
            act = lambda kind, target=None: driver.act(Action(kind, target, '', driver.page.url))
            page = await driver.read_page()
            named = lambda name: next(c for c in page.controls if c.get('ax_name') == name)
            await act('click', named('Second'))
            await act('back')
            await act('forward')
            seen = {'forward': driver.page.url.endswith('/second')}
            await act('back')
            loads = lambda: driver.page.evaluate('() => +sessionStorage.n')
            before = await loads()
            reloaded = await act('reload')
            seen['reload'] = reloaded.succeeded and await loads() == before + 1
            page = await driver.read_page()
            await act('click', named('Second in a new tab'))
            await act('switch_target')
            first_tab_kept = await act('close_tab')
            seen['closed'] = first_tab_kept.succeeded and len(driver.tabs) == 1 and not driver.page.url.endswith('/second')
            seen['first stays'] = not (await act('close_tab')).succeeded
            page = await driver.read_page()
            await act('click', named('Send'))
            seen['no resend'] = (await act('reload')).refused == 'RELOAD_SENDS_THE_FORM_AGAIN'
            return seen
        finally:
            await close_browser(browser)
            site.stop()

    seen = asyncio.run(run())
    assert all(seen.values()), seen


class _Framed(_Site):
    key = None

    def get(self, path):
        if path == '/form':
            return _page('Form', '', '<label>Your name <input name="name"></label>')
        return _page('Outer', '', '<iframe src="/form" title="Form" width="400" height="200"></iframe>')

    def post(self, path, fields):
        return _page('Nothing', '', ''), None


def test_typing_into_a_field_inside_an_iframe():
    """The field has the focus in its own frame: the page's own focus is on the iframe holding it, so asking the page said no."""
    async def run():
        site = RunningSite(_Framed())
        url = site.start()
        browser = await open_browser()
        try:
            driver = driver_on(browser, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)))
            await driver.open_url(url)
            page = await driver.read_page()
            name = next(c for c in page.controls if c.get('ax_name') == 'Your name')
            result = await driver.act(Action('type', name, 'Jane', driver.page.url))
            typed = await driver.page.frames[1].evaluate('() => document.querySelector("input").value')
            return result, typed
        finally:
            await close_browser(browser)
            site.stop()

    result, typed = asyncio.run(run())
    assert result.succeeded and typed == 'Jane', (result, typed)
