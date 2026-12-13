

def test_actions_keep_the_pace_asked_for_on_a_site_somebody_else_runs(monkeypatch):
    import asyncio
    import time

    from qa_agents.drivers.base import Driver

    class Paced(Driver):
        platform = 'test'

        async def gate(self, action):
            return None

        async def _act(self, action):
            return time.monotonic()

        def capabilities(self): ...
        def signals(self): return {}
        async def screenshot(self): return None
        async def sign_out(self): ...
        async def close(self): ...
        async def observe(self): ...
        async def open(self, url): ...

    driver = Paced.__new__(Paced)
    monkeypatch.setenv('QA_PACE_SECONDS', '0.3')

    async def twice():
        return [await driver.act(None), await driver.act(None)]

    first, second = asyncio.run(twice())
    assert second - first >= 0.28
    monkeypatch.setenv('QA_PACE_SECONDS', '0')
    first, second = asyncio.run(twice())
    assert second - first < 0.1, 'no pace, no wait'


def test_a_session_with_a_partitioned_cookie_opens_in_playwright(tmp_path):
    import json

    from qa_agents.drivers.web_playwright import playwright_storage
    saved = {'cookies': [{'name': 'a', 'value': '1', 'partitionKey': {'topLevelSite': 'https://x.com', 'hasCrossSiteAncestor': False}},
                         {'name': 'b', 'value': '2', 'partitionKey': {}}, {'name': 'c', 'value': '3'}], 'origins': []}
    (tmp_path / 's.json').write_text(json.dumps(saved), encoding='utf-8')
    cookies = playwright_storage(tmp_path / 's.json')['cookies']
    assert playwright_storage({'origins': [{'origin': 'https://x.com'}]})['origins'] == [{'origin': 'https://x.com', 'localStorage': []}]
    assert cookies[0]['partitionKey'] == 'https://x.com' and 'partitionKey' not in cookies[1] and cookies[2] == saved['cookies'][2]


def test_a_bot_walls_refusal_is_told_from_the_sites():
    from qa_agents.drivers.api import walled
    assert walled(403, {'Server': 'cloudflare', 'cf-mitigated': 'challenge'}, '')
    assert walled(403, {}, '{"type":"https://developers.cloudflare.com/support/troubleshooting/..."}')
    assert walled(429, {}, '<title>Just a moment...</title>')
    assert not walled(403, {'Server': 'nginx'}, '{"error": "forbidden"}'), "the site's own refusal is the site's"
    assert not walled(200, {'Server': 'cloudflare'}, 'ok'), 'an answer is not a wall'


def test_a_control_is_read_where_it_ends_up_on_a_page_that_scrolls_smoothly():
    """Bootstrap pages scroll smoothly; a control read mid-scroll was clicked where it had been, and the value missed it."""
    import asyncio

    from qa_agents.drivers.web_playwright import start_playwright_driver

    async def read():
        driver = await start_playwright_driver('about:blank', None)
        try:
            await driver.page.set_content('<style>:root{scroll-behavior:smooth}</style><div style="height:3000px">x</div><input id=e aria-label=E>')
            await driver.read_page()
            field = next(c for c in driver.controls if c.get('ax_name') == 'E')
            aimed = await driver._aim(field)
            await driver.page.wait_for_timeout(800)
            box = await driver.page.evaluate('() => { const r = document.getElementById("e").getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; }')
            return aimed, box
        finally:
            await driver.close()

    (x, y), (left, top, width, height) = asyncio.run(read())
    assert left <= x <= left + width and top <= y <= top + height, ((x, y), (left, top, width, height))


def test_a_control_passed_by_a_page_still_gliding_away_is_scrolled_back_to():
    """On a Mac the scroll back to the top glides on after the call: the control is on screen as the page passes it, and was
    aimed at once the page stopped, far below the screen."""
    import asyncio

    from qa_agents.drivers.web_playwright import start_playwright_driver

    glide = '''() => { const from = scrollY, t0 = performance.now();
      const step = (t) => { const k = Math.min((t - t0) / 600, 1); scrollTo(0, from * (1 - k)); if (k < 1) requestAnimationFrame(step); };
      requestAnimationFrame(step); }'''

    async def aim():
        driver = await start_playwright_driver('about:blank', None)
        try:
            await driver.page.set_content('<div style="height:3000px">x</div><button id=b>B</button><div style="height:200px"></div>')
            await driver.read_page()
            button = next(c for c in driver.controls if c.get('ax_name') == 'B')
            await driver.page.evaluate('() => scrollTo(0, document.body.scrollHeight)')
            await driver.page.evaluate(glide)
            aimed = await driver._aim(button)
            return aimed, driver.page.viewport_size['height']
        finally:
            await driver.close()

    (_, y), height = asyncio.run(aim())
    assert 0 <= y <= height, 'aimed off the screen'


def test_a_page_that_jumps_back_to_the_top_while_the_pointer_travels_is_still_pressed_on_the_control():
    """On a Mac a scroll queued earlier lands late: the page went back to the top between aiming and pressing, and the press
    hit the empty page where the button had been."""
    import asyncio

    from qa_agents.drivers.web_playwright import start_playwright_driver
    from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate

    async def press():
        driver = await start_playwright_driver('about:blank', ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'])))
        try:
            await driver.page.set_content(
                '<div style="height:3000px">x</div><button onclick="document.body.dataset.hit=1">Far</button>'
                '<script>let jumped=0; addEventListener("mousemove", () => { if (!jumped && scrollY > 0) { jumped=1; scrollTo(0, 0); } });</script>')
            await driver.read_page()
            button = next(c for c in driver.controls if c.get('ax_name') == 'Far')
            await driver.use_control(button, '', driver.page.url)
            return await driver.page.evaluate('() => document.body.dataset.hit || ""')
        finally:
            await driver.close()

    assert asyncio.run(press()) == '1', 'pressed where the button was before the page jumped'
