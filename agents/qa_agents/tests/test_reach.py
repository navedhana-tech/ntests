"""Phase 5: the Playwright driver, the compatibility, mobile web and localization judges."""

from __future__ import annotations

import asyncio

import pytest

from qa_agents.drivers.base import ActionResult, PageView
from qa_agents.specialists import compatibility, localization, mobile
from qa_agents.specialists.base import Fault

PHONE = {'viewport': {'width': 390, 'height': 844, 'meta': 'width=device-width, initial-scale=1', 'scroll_width': 390}, 'too_wide': [],
         'small_targets': [], 'tiny_text': {'chars': 10, 'of': 1000, 'sample': ''}, 'fixed': [{'where': 'header', 'share': 0.1}]}


def test_the_mobile_judge_finds_what_a_phone_user_meets_and_nothing_on_a_page_that_fits():
    assert mobile.judge('/', PHONE, 'phone') == []
    bad = {**PHONE, 'viewport': {**PHONE['viewport'], 'scroll_width': 720}, 'too_wide': [{'where': 'main>table', 'width': 720, 'right': 732}],
           'small_targets': [{'where': 'li>button', 'name': 'Remove drill', 'width': 14, 'height': 14}],
           'tiny_text': {'chars': 400, 'of': 1000, 'sample': 'p: fine print'}, 'fixed': [{'where': 'header', 'share': 0.2}, {'where': 'footer', 'share': 0.2}]}
    rules = {f.rule: f for f in mobile.judge('/basket', bad, 'phone')}
    assert set(rules) == {'horizontal-overflow', 'target-size', 'text-too-small', 'fixed-covers'}
    assert 'main>table (720px)' in rules['horizontal-overflow'].evidence and rules['target-size'].standard == 'WCAG 2.2 AA 2.5.8'
    assert {f.rule for f in mobile.judge('/', {**PHONE, 'viewport': {**PHONE['viewport'], 'meta': None}}, 'phone')} == {'viewport-meta'}
    assert 'zoomed' in mobile.judge('/', {**PHONE, 'viewport': {**PHONE['viewport'], 'meta': 'width=device-width, user-scalable=no'}}, 'phone')[0].title
    assert mobile.judge('/', {}, 'phone') == [], 'nothing read is no finding: the runner records a gap'


def _facts(blocks, *, dir='ltr', rows=(), text='', date=(('day', '22'), ('literal', '.'), ('month', '11'), ('literal', '.'), ('year', '2033')),
           group='.', decimal=','):
    return {'blocks': [{'where': w, 'text': t} for w, t in blocks], 'cut': [], 'dir': dir, 'lang': '', 'rows': list(rows), 'aligned': [],
            'text': text, 'locale': {'date': [list(p) for p in date], 'group': group, 'decimal': decimal}}


EN = [('nav>a', 'Home'), ('main>h1', 'Delivery'), ('main>p', 'Delivery takes two to three working days.'), ('main>p', 'Pay by card or invoice.')]


def test_localization_finds_a_string_left_in_english_only_where_the_page_is_translated():
    de = [('nav>a', 'Startseite'), ('main>h1', 'Lieferung'), ('main>p', 'Delivery takes two to three working days.'), ('main>p', 'Zahlung per Karte oder Rechnung.')]
    found = localization.judge('/delivery', _facts(EN), _facts(de), 'de-DE')
    assert [f.rule for f in found] == ['untranslated'] and 'Delivery takes' in found[0].evidence
    assert localization.judge('/delivery', _facts(EN), _facts(EN), 'de-DE') == [], 'a page not translated at all is no missed string'
    ok = [('nav>a', 'Startseite'), ('main>h1', 'Lieferung'), ('main>p', 'Die Lieferung dauert zwei bis drei Werktage.'), ('main>p', 'Zahlung per Karte.')]
    assert localization.judge('/delivery', _facts(EN), _facts(ok), 'de-DE') == []


def test_localization_reads_dates_and_numbers_by_the_locales_own_formats():
    de = lambda text: localization.judge('/order', _facts([]), _facts([], text=text), 'de-DE')
    assert de('Bestelldatum: 22.11.2033, Preis 1.234,50 €') == []
    assert [f.rule for f in de('Bestelldatum: 11/22/2033')] == ['date-format']
    assert [f.rule for f in de('Preis 1,234.50 €')] == ['number-format']
    ja = localization.judge('/order', _facts([]), _facts([], text='注文日: 2033/11/22 ￥1,235', date=(('year', '2033'), ('literal', '/'), ('month', '11'),
                                                                                                    ('literal', '/'), ('day', '22')), group=',', decimal='.'), 'ja-JP')
    assert ja == []
    arabic_digits = (('day', '٢٢'), ('literal', '/'), ('month', '١١'), ('literal', '/'), ('year', '٢٠٣٣'))
    assert localization.judge('/', _facts([]), _facts([], dir='rtl', text='22/11/2033 1,234.50', date=arabic_digits, group='٬', decimal='٫'), 'ar-SA') == [], \
        'a locale with its own digits is not judged on Western ones'


def test_localization_checks_a_right_to_left_page_is_mirrored_and_reports_a_shared_menu_once():
    rtl = localization.judge('/', _facts([]), _facts([], dir='ltr'), 'ar-SA')
    assert [f.rule for f in rtl] == ['rtl-direction']
    rows = [{'where': 'header>nav', 'runs': 'ltr', 'direction': 'ltr'}]
    found = [f for page in ('/', '/products') for f in localization.judge(page, _facts([]), _facts([], dir='rtl', rows=rows), 'ar-SA')]
    assert [(f.page, f.rule) for f in localization.site_wide(found)] == [('/', 'rtl-not-mirrored')]
    assert localization.judge('/', _facts([]), _facts([], dir='rtl', rows=[{**rows[0], 'runs': 'rtl'}]), 'ar-SA') == []


class _Fake:
    """A driver whose Place button works unless `broken`, as one browser's might not."""
    def __init__(self, broken=False):
        self.broken, self.sent, self.errors = broken, [], []

    async def open_url(self, url):
        return ActionResult(True)

    async def settle(self):
        pass

    async def read_page(self):
        controls = [{'index': '0', 'tag_name': 'input', 'attributes': {'id': 'name', 'type': 'text'}, 'ax_name': 'Your name'},
                    {'index': '1', 'tag_name': 'button', 'attributes': {'id': 'place'}, 'ax_name': 'Save details'}]
        return PageView('http://shop.test/order', 'Order', 'Order', controls, api_calls=list(self.sent))

    async def use_control(self, control, value, url):
        if control['index'] == '1':
            if self.broken:
                self.errors.append('JavaScript error: navigator.userAgentData is undefined')
            else:
                self.sent.append({'method': 'POST', 'url': 'http://shop.test/api/details', 'status': 200})
        return ActionResult(True)

    def signals(self):
        return {'console': list(self.errors)}

    async def close(self):
        pass


def test_a_flow_that_works_in_one_browser_and_not_another_is_that_browsers_bug():
    case = compatibility.Case('Save details', '/order', 'http://shop.test/order', [compatibility.Step('name', 'Ada'), compatibility.Step('Save details')],
                              calls=[('POST', '/api/details', 200)], priority='P0')
    starts = {'chrome': lambda: _Fake(), 'firefox': lambda: _Fake(broken=True)}

    async def start(browser):
        return starts[browser]()

    ran = asyncio.run(compatibility.run_matrix(start, [case], ['chrome', 'firefox'], say=lambda t: None))
    assert ran['chrome']['Save details'][0] and not ran['firefox']['Save details'][0]
    faults, notes = compatibility.judge([case], ran, 'chrome')
    assert [(f.rule, f.severity, f.standard) for f in faults] == [('broken-in-browser', 'high', 'browser:firefox')] and not notes
    assert 'userAgentData' in faults[0].evidence and 'Firefox' in faults[0].title
    starts['chrome'] = lambda: _Fake(broken=True)
    faults, notes = compatibility.judge([case], asyncio.run(compatibility.run_matrix(start, [case], ['chrome', 'firefox'], say=lambda t: None)), 'chrome')
    assert faults == [] and 'fails in Chrome too' in notes[0], 'broken everywhere is not a compatibility bug'


def test_the_playwright_driver_uses_a_page_through_the_contract_in_firefox():
    from qa_agents.drivers.web_playwright import start_playwright_driver
    from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
    from qa_agents.tests.reach_site import ReachSite

    site = ReachSite()
    url = site.start()

    async def run():
        gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True, allow_credentials=True,
                                                        defer_ambiguous_submissions=False))
        try:
            driver = await start_playwright_driver(url, gate, browser='firefox', locale='de-DE', device=mobile.DEVICES['phone'])
        except Exception as e:
            pytest.skip(f'Firefox for Playwright is not here: {e}')
        try:
            assert (await driver.open(url + 'order')).succeeded
            page = await driver.read_page()
            assert [c['ax_name'] for c in page.controls][-2:] == ['Ihr Name', 'Angaben speichern'], 'the German page, by Accept-Language'
            assert (await driver.use_control(page.controls[-2], 'Ada', page.url)).succeeded
            assert (await driver.use_control(page.controls[-1], '', page.url)).succeeded
            await driver.settle()
            assert 'Angaben gespeichert' in (await driver.read_page()).text and site.orders == [{'name': 'Ada'}]
            refused = await driver.open('https://elsewhere.test/')
            assert not refused.succeeded and refused.refused, 'the safety gate stands before every page load'
            facts = await driver.layout_facts()
            assert facts['viewport']['width'] == 390 and facts['locale']['decimal'] == ','
            assert mobile.judge('/order', facts, 'phone') == []
        finally:
            await driver.close()

    try:
        asyncio.run(run())
    finally:
        site.stop()


def test_one_fault_per_page_names_every_device_it_showed_on():
    phone = Fault('mobile', 'target-size', 'medium', '/basket', 'Targets too small to tap on a phone', 'x 14x14px')
    tablet = Fault('mobile', 'target-size', 'medium', '/basket', 'Targets too small to tap on a tablet', 'x 14x14px')
    merged = mobile.by_page([phone, tablet])
    assert len(merged) == 1 and merged[0].title == 'Targets too small to tap on a phone and a tablet' and phone.title.endswith('phone')
