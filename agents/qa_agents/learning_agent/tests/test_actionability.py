"""Real browser: a click is only tried on what a person could click. Something laid over a control takes the click, and
browser-use reported it as done, so "does nothing" was learned about a control the agent never reached."""

from __future__ import annotations

import asyncio

import pytest

from browser_use.browser import BrowserProfile, BrowserSession
from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
from qa_agents.learning_agent.browser_actions import CONTROL_COVERED, BrowserActions
from qa_agents.learning_agent.tests.sector_sites import RunningSite, _page, _Site

MARK = "onclick=\"document.body.dataset.clicked = (document.body.dataset.clicked || '') + this.id + ' '\""


class _CoveredSite(_Site):
    key = None

    def get(self, path):
        body = (
            f'<button id="under-banner" {MARK}>Under the banner</button>'
            f'<button id="under-notice" style="position:fixed;bottom:30px;right:20px" {MARK}>Under the notice</button>'
            f'<div style="height:2500px"></div><button id="far-down" {MARK}>Far down</button>'
            f'<p><input type="checkbox" id="agree" {MARK}><label for="agree" style="position:relative;margin-left:-24px;padding:8px 8px 8px 28px">I agree</label></p>'
            '<shadow-box></shadow-box>'
            f'<div id="spinner-holder" style="position:relative"><button id="under-spinner" {MARK}>Under the spinner</button></div>'
            '<script>customElements.define("shadow-box", class extends HTMLElement { connectedCallback() {'
            ' const root = this.attachShadow({mode: "open"});'
            ' root.innerHTML = `<button id="in-shadow">In the shadow</button>`;'
            ' root.querySelector("button").onclick = () => document.body.dataset.clicked = (document.body.dataset.clicked || "") + "in-shadow "; } });'
            '</script>'
        )
        return _page('Covered', '', body.replace('<h1>', '<h2>'))

    def post(self, path, fields):
        return _page('Nothing', '', ''), None


@pytest.fixture(scope='module')
def clicked():
    async def look():
        site = RunningSite(_CoveredSite())
        url = site.start()
        session = BrowserSession(browser_profile=BrowserProfile(headless=True, keep_alive=False))
        await session.start()
        try:
            actions = BrowserActions(session, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)))
            await actions.open_url(url)
            page = await actions.read_page()
            # What appears after the page was read, as a cookie banner or a spinner does: browser-use leaves out what is already
            # covered when it reads a page, so the click is where a cover that came later is caught
            browser_page = await session.get_current_page()
            await browser_page.evaluate("""() => {
                document.body.insertAdjacentHTML('beforeend', '<div id="cookie-banner" style="position:fixed;inset:0 0 auto 0;height:200px;background:#eee;z-index:10"><p>We use cookies to improve your visit</p></div>');
                document.getElementById('spinner-holder').insertAdjacentHTML('beforeend', '<div id="spinner" style="position:absolute;inset:0;background:#fff"></div>');
                setTimeout(() => document.getElementById('spinner').remove(), 1000);
                document.body.insertAdjacentHTML('beforeend', '<div id="notice" style="position:fixed;inset:auto 0 0 0;height:120px;background:#ffd;z-index:10"><p>We updated our terms</p><button onclick="this.parentElement.remove()">Got it</button></div>');
                return 'ok';
            }""")
            results = {}
            for name in ('Under the banner', 'Under the notice', 'Far down', 'I agree', 'In the shadow', 'Under the spinner'):
                control = next((c for c in page.controls if name in (c.get('ax_name') or '') or name in (c.get('text_content') or '')), None)
                results[name] = await actions.use_control(control, '', page.url) if control else None
            return results, await browser_page.evaluate("() => document.body.dataset.clicked || ''"), actions.dialogs
        finally:
            await session.kill()
            site.stop()

    return asyncio.run(look())


def test_a_control_under_a_banner_is_refused_and_says_what_covers_it(clicked):
    results, marked, _ = clicked
    covered = results['Under the banner']
    assert covered is not None and not covered.succeeded
    assert covered.refused == CONTROL_COVERED
    assert 'cookie-banner' in covered.error and 'We use cookies' in covered.error
    assert 'under-banner' not in marked


@pytest.mark.parametrize('name, element_id', [('Far down', 'far-down'), ('I agree', 'agree'), ('In the shadow', 'in-shadow'), ('Under the spinner', 'under-spinner')])
def test_what_a_person_could_click_is_clicked(clicked, name, element_id):
    """Below the fold (scrolled to), under its own label, inside a shadow root, or under a spinner that goes away."""
    results, marked, _ = clicked
    assert results[name] is not None, f'{name} was not read as a control'
    assert results[name].succeeded, results[name]
    assert element_id in marked.split()


def test_a_notice_with_a_way_out_is_closed_first_as_a_person_would(clicked):
    """The banner above has no button, so it stays a refusal; this notice has "Got it", which the gate allows."""
    results, marked, said = clicked
    assert results['Under the notice'].succeeded, results['Under the notice']
    assert 'under-notice' in marked.split()
    assert any('pressed Got it' in line for line in said), said
