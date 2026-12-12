"""Real browser, both web drivers: a choice made with the arrow keys and read back, a link that opens a new tab followed and
closed again before the next page, and a canvas clicked where a vision model says (docs/PLAYWRIGHT-MIGRATION.md, phase 3)."""

from __future__ import annotations

import asyncio
import http.server
import threading

import pytest

from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
from qa_agents.tests.web_drivers import DRIVERS, close_browser, driver_on, open_browser

HOME = """<!doctype html><title>Home</title><main>
<label>Colour <select id=colour><option>Red</option><option>Green</option><option>Blue</option></select></label>
<label>Name <input id=name></label>
<a href="/other" target="_blank">Open other</a>
<canvas id=game aria-label="Game" width=200 height=100 style="cursor:pointer"></canvas><p id=said>nothing yet</p>
<script>document.getElementById('game').addEventListener('click', e => {
  const r = e.target.getBoundingClientRect();
  document.getElementById('said').textContent = e.clientX - r.left > r.width / 2 ? 'pressed right half' : 'pressed left half';
});</script></main>"""
OTHER = '<!doctype html><title>Other</title><main><p>The other page</p></main>'


class _Site:
    def __init__(self) -> None:
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body = (OTHER if self.path.startswith('/other') else HOME).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_: object) -> None:
                pass

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}/'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class _RightHalf:
    """A vision model that always sees what the flow wants in the canvas's right half."""

    def point(self, picture: bytes, wanted: str) -> tuple[float, float]:
        assert picture, 'it is shown the canvas'
        return 0.75, 0.5


@pytest.mark.parametrize('kind', DRIVERS)
def test_choices_tabs_and_a_canvas_are_used_as_a_person_would(kind):
    async def use():
        site = _Site()
        browser = await open_browser(kind)
        seen: dict = {}
        try:
            driver = driver_on(browser, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)))
            await driver.open_url(site.url)
            page = await driver.read_page()
            named = lambda name: next(c for c in page.controls if c.get('ax_name') == name)
            seen['chose'] = await driver.use_control(named('Colour'), 'Blue', page.url)
            seen['chosen'] = (await driver.control_state(named('Colour')))['chosen']
            seen['typed'] = await driver.use_control(named('Name'), 'Ada', page.url)
            seen['name'] = (await driver.control_state(named('Name')))['value']
            driver.vision = _RightHalf()
            seen['canvas'] = await driver.use_control(named('Game'), '', page.url)
            seen['said'] = (await driver.read_page()).text
            seen['opened'] = await driver.use_control(named('Open other'), '', page.url)
            await asyncio.sleep(0.5)
            seen['in_new_tab'] = await driver.current_url()
            await driver.open_url(site.url)
            seen['back_home'] = await driver.current_url()
            return seen
        finally:
            await close_browser(browser)
            site.stop()

    seen = asyncio.run(use())
    assert seen['chose'].succeeded and seen['chosen'] == 'Blue', seen['chose']
    assert seen['typed'].succeeded and seen['name'] == 'Ada', seen['typed']
    assert seen['canvas'].succeeded and 'pressed right half' in seen['said'], seen['canvas']
    assert seen['opened'].succeeded and seen['in_new_tab'].endswith('/other'), seen['in_new_tab']
    assert not seen['back_home'].endswith('/other'), 'the next page opens in the first tab, the new one closed'
