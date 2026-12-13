"""Finding a control again after the page re-rendered, by browser-use's five levels (web_read.same_control)."""

from qa_agents.drivers.web_read import same_control


def control(name='Save', cls='btn', xpath='/html[1]/body[1]/button[1]', row='', **attrs):
    return {'tag_name': 'button', 'ax_name': name, 'path': ['html', 'body', 'button'], 'xpath': xpath, 'row_text': row,
            'attributes': {'class': cls, **attrs}}


def test_the_same_control_is_found_by_each_level():
    assert same_control(control(), [control('Other'), control()]) == 1  # exact
    assert same_control(control(cls='btn is-focused'), [control('Other'), control(cls='btn')]) == 1  # passing class dropped
    assert same_control(control(), [control('Other', xpath='/x'), control('Renamed')]) == 1  # xpath
    moved = control(xpath='/html[1]/body[1]/div[1]/button[1]')
    moved['path'] = ['html', 'body', 'div', 'button']
    assert same_control(control(), [control('Other', xpath='/x'), moved]) == 1  # its name, only one has it
    assert same_control(control('A', id='go'), [control('B', xpath='/y', id='go')]) == 0  # a lone id


def test_nothing_is_guessed():
    assert same_control(control(), [control('Other', xpath='/x')]) is None
    old = control('Delete', row='Ann  ann@x.test')
    assert same_control(old, [control('Delete', row='Bob  bob@x.test')]) is None, "another row's Delete is never this one"
    assert same_control(old, [control('Delete', row='Bob  bob@x.test'), control('Delete', row='Ann  ann@x.test')]) == 1
    assert same_control({'tag_name': 'button'}, [control()]) is None


def test_a_button_redrawn_after_reading_is_still_clicked():
    """A script redraws the list between reading and clicking, as React does: the click lands on the new button, not nowhere."""
    import asyncio

    from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
    from qa_agents.learning_agent.tests.sector_sites import RunningSite, _page, _Site
    from qa_agents.tests.web_drivers import close_browser, current_page, driver_on, open_browser

    class Redrawn(_Site):
        key = None

        def get(self, path):
            return _page('List', '', '<div id="list"><button class="btn" onclick="document.body.dataset.clicked=\'save\'">Save</button></div>')

        def post(self, path, fields):
            return _page('Nothing', '', ''), None

    async def run():
        site = RunningSite(Redrawn())
        url = site.start()
        browser = await open_browser()
        try:
            driver = driver_on(browser, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)))
            await driver.open_url(url)
            page = await driver.read_page()
            tab = await current_page(driver)
            await tab.evaluate("() => { const l = document.getElementById('list'); l.innerHTML = l.innerHTML; }")
            save = next(c for c in page.controls if c.get('ax_name') == 'Save')
            result = await driver.use_control(save, '', page.url)
            return result, await tab.evaluate("() => document.body.dataset.clicked || ''")
        finally:
            await close_browser(browser)
            site.stop()

    result, clicked = asyncio.run(run())
    assert getattr(result, 'succeeded', result) and clicked == 'save', (result, clicked)


def test_the_page_under_a_modal_is_not_offered():
    """browser-use's paint order filter: under an opaque backdrop, only the modal's own controls are there to use."""
    import asyncio

    from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
    from qa_agents.learning_agent.tests.sector_sites import RunningSite, _page, _Site
    from qa_agents.tests.web_drivers import close_browser, driver_on, open_browser

    class Modal(_Site):
        key = None

        def get(self, path):
            return _page('Modal', '', '<button>Under the modal</button><button style="position:fixed;top:0;right:0;z-index:20">Above it</button>'
                         '<div style="position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:10"><div role="dialog" style="background:#fff;margin:100px">'
                         '<button>Close</button></div></div><div style="position:fixed;bottom:0;left:0;right:0;height:300px;z-index:15;pointer-events:none"></div>')

        def post(self, path, fields):
            return _page('Nothing', '', ''), None

    async def run():
        site = RunningSite(Modal())
        url = site.start()
        browser = await open_browser()
        try:
            driver = driver_on(browser, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)))
            await driver.open_url(url)
            return {c.get('ax_name') for c in (await driver.read_page()).controls}
        finally:
            await close_browser(browser)
            site.stop()

    names = asyncio.run(run())
    assert 'Close' in names and 'Above it' in names and 'Under the modal' not in names, names
