"""The specialists' judging, which holds on any platform: no browser here."""

import asyncio
import json
import sqlite3

from qa_agents.specialists import accessibility
from qa_agents.specialists.base import Fault, Screen, confirmed, results
from qa_agents.specialists.runner import audit, known_screens
from qa_agents.specialists.visual import misspelled


def test_axe_shaped_violations_become_faults_with_their_wcag_criterion_and_severity():
    violations = [
        {'id': 'label', 'impact': 'critical', 'nodes': [{'target': ['#email']}]},
        {'id': 'color-contrast', 'nodes': [{'target': ['p.note']}, {'target': ['span.hint']}]},
        {'id': 'aria-hidden-body', 'impact': 'critical', 'tags': ['cat.aria', 'wcag2a', 'wcag412'], 'help': 'aria-hidden on the body', 'nodes': [{}]},
        {'id': 'region', 'impact': 'moderate', 'tags': ['best-practice'], 'nodes': [{}]},  # no WCAG criterion: left out
    ]
    faults = {f.rule: f for f in accessibility.judge('/signup', violations)}
    assert set(faults) == {'label', 'color-contrast', 'aria-hidden-body'}
    assert faults['label'].severity == 'critical' and faults['label'].standard == 'WCAG 2.2 A 4.1.2' and '#email' in faults['label'].evidence
    assert faults['color-contrast'].severity == 'high' and faults['color-contrast'].standard == 'WCAG 2.2 AA 1.4.3' and faults['color-contrast'].count == 2
    assert faults['aria-hidden-body'].standard == 'WCAG 2.2 A 4.1.2'


def test_only_what_the_keyboard_surely_could_not_do_is_a_fault():
    unsure = [{'rule': 'keyboard-no-response', 'example': 'Send: has the focus but does nothing on Enter or Space'}]
    assert accessibility.judge('/form', [], unsure) == []
    sure = [{'rule': 'keyboard-drag-only', 'example': 'Book the room can only be moved by dragging'}]
    [fault] = accessibility.judge('/reorder', [], sure)
    assert fault.rule == 'keyboard' and fault.severity == 'critical' and fault.standard == 'WCAG 2.2 A 2.1.1'


def test_a_focus_that_looks_the_same_breaks_focus_visible():
    walked = [{'where': '#a', 'name': 'Home', 'visible': True}, {'where': '#b', 'name': 'Buy', 'visible': False}]
    [fault] = accessibility.judge_focus('/', walked)
    assert fault.rule == 'focus-visible' and 'Buy' in fault.evidence and fault.standard == 'WCAG 2.2 AA 2.4.7'
    assert accessibility.judge_focus('/', walked[:1]) == []


def test_a_fault_counts_only_when_a_second_look_finds_it_again():
    a, b = Fault('accessibility', 'label', 'critical', '/x', 'no label'), Fault('accessibility', 'image-alt', 'critical', '/x', 'no alt')
    assert confirmed([a, b], [b]) == [b]


def test_results_have_the_shape_the_gate_reads_with_a_p0_screen_as_p0_cases():
    screens = [Screen('http://x/pay', '/pay', 'P0', ['label', 'image-alt']), Screen('http://x/about', '/about', 'P1', ['label'])]
    fault = Fault('accessibility', 'label', 'critical', '/pay', 'A form field has no label', 'WCAG 2.2 A 4.1.2: #card', 'WCAG 2.2 A 4.1.2')
    saved = results('accessibility', 'shop', 'http://x/', screens, [fault])
    by_id = {c['case_id']: c for c in saved['results']}
    assert by_id['accessibility:/pay:label']['status'] == 'failed' and by_id['accessibility:/pay:label']['weight'] == 'confirmable'
    assert by_id['accessibility:/pay:image-alt']['status'] == 'passed' and by_id['accessibility:/about:label']['weight'] == 'review'
    [bug] = saved['bugs']
    assert bug['status'] == 'confirmed' and bug['severity'] == 'critical' and bug['priority'] == 'P0' and bug['kind'] == 'accessibility'


def test_known_screens_are_the_opened_pages_and_the_important_flows_pages_are_p0(tmp_path):
    db = sqlite3.connect(tmp_path / 'm.db')
    db.execute('CREATE TABLE nodes (website TEXT, id TEXT, type TEXT, props TEXT)')
    db.execute('CREATE TABLE learned_flows (website TEXT, page TEXT, importance INTEGER, intent TEXT)')
    for path, opened in (('/', True), ('/pay', True), ('/later', False)):
        db.execute("INSERT INTO nodes VALUES ('x', ?, 'page', ?)", (f'page:{path}', json.dumps({'url': f'http://x{path}', 'opened': opened})))
    db.execute("INSERT INTO learned_flows VALUES ('x', '/pay', 5, 'normal')")
    db.commit()
    db.close()
    screens = {s.page: s.priority for s in known_screens(tmp_path / 'm.db', 'x')}
    assert screens == {'/': 'P1', '/pay': 'P0'}
    assert {s.page: s.priority for s in known_screens(tmp_path / 'm.db', 'x', ['/'])} == {'/': 'P0', '/pay': 'P1'}


def test_an_audit_reports_what_both_looks_found_and_a_screen_it_cannot_read_as_a_gap():
    class Opened:
        succeeded, error = True, ''

    class Driver:
        looks = 0

        async def open_url(self, url):
            return Opened()

        async def settle(self):
            pass

    driver = Driver()

    async def look(d, screen):
        d.looks += 1
        if screen.page == '/app':
            return [], 'none'
        flicker = [Fault('accessibility', 'color-contrast', 'high', '/', 'contrast')] if d.looks == 1 else []
        return [Fault('accessibility', 'label', 'critical', '/', 'no label'), *flicker], 'own checks'
    faults, gaps = asyncio.run(audit(driver, [Screen('http://x/', '/'), Screen('http://x/app', '/app')], look, ['label'], say=lambda _: None))
    assert [f.rule for f in faults] == ['label'], 'the contrast read mid-animation was not seen again'
    assert gaps and gaps[0].startswith('/app')


def test_vitals_over_their_good_line_are_medium_and_past_the_poor_line_high():
    from qa_agents.specialists import performance

    faults = {f.rule: f for f in performance.judge('/p', {'lcp': 4600, 'cls': 0.15, 'inp': 120, 'ttfb': None, 'requests': 40})}
    assert set(faults) == {'lcp', 'cls'} and faults['lcp'].severity == 'high' and faults['cls'].severity == 'medium'
    assert '4600ms, budget 2500ms' in faults['lcp'].evidence
    assert performance.judge('/p', {'lcp': 2000}, performance.budgets({'lcp': 1500}))[0].severity == 'medium', "the client's own budget"


def test_a_light_load_measures_percentiles_and_errors_and_judges_them():
    from qa_agents.specialists import performance
    from qa_agents.tests.specialist_site import SpecialistSite

    assert performance.percentile([10, 20, 30, 40, 1000], 0.95) == 1000 and performance.percentile([], 0.5) == 0
    site = SpecialistSite()
    site.start()
    try:
        stats = asyncio.run(performance.load([site.url, site.url + 'report?month=13'], users=3, seconds=1))
    finally:
        site.stop()
    assert stats['users'] == 3 and stats['requests'] > 3 and stats['error_rate'] == 0, 'a 400 is an answer, not a server error'
    assert performance.judge_load(stats) == []
    [slow] = performance.judge_load({**stats, 'p95_ms': 2400})
    assert slow.rule == 'load-p95' and slow.severity == 'high'


def _picture(colour=(255, 255, 255), box=None, fill=(0, 0, 0), clock=''):
    import io

    from PIL import Image, ImageDraw

    image = Image.new('RGB', (200, 100), colour)
    draw = ImageDraw.Draw(image)
    if box:
        draw.rectangle(box, fill=fill)
    if clock:
        draw.text((150, 85), clock, fill=(0, 0, 0))
    out = io.BytesIO()
    image.save(out, 'PNG')
    return out.getvalue()


def test_a_picture_differs_only_by_a_clear_change_outside_the_masks():
    from qa_agents.specialists import visual

    clock = [[140, 80, 200, 100]]
    assert visual.difference(_picture(clock='10:01'), _picture(clock='10:02'), clock) == (0.0, None), 'the time is masked'
    share, box = visual.difference(_picture(box=[20, 20, 60, 40]), _picture(box=[20, 20, 60, 40], fill=(200, 0, 0)), clock)
    assert share > visual.THRESHOLD and box[0] <= 20 and box[2] >= 60, 'the button changed colour'
    assert visual.difference(_picture(), _picture((254, 255, 255)), [])[0] == 0.0, 'not a clear change'


def test_the_first_picture_is_the_baseline_and_a_changed_one_waits_for_a_persons_call(tmp_path):
    from qa_agents.specialists import visual

    class Driver:
        png = _picture()

        async def screen_picture(self, width, height):
            return self.png, []
    driver, baselines = Driver(), visual.Baselines(tmp_path)
    one = {'desktop': (200, 100)}
    assert asyncio.run(visual.look(driver, '/pricing', baselines, one)) == ([], 'picture') and baselines.picture('desktop/pricing')
    driver.png = _picture(box=[20, 20, 60, 40])
    faults, _ = asyncio.run(visual.look(driver, '/pricing', baselines, one, keep=False))
    assert faults and not baselines.candidates(), 'a confirming look keeps nothing'
    faults, _ = asyncio.run(visual.look(driver, '/pricing', baselines, one, build='b2'))
    assert [c['key'] for c in baselines.candidates()] == ['desktop/pricing'] and baselines.candidates()[0]['build'] == 'b2'
    assert baselines.decide('desktop/pricing', approve=True, by='ana') and not baselines.candidates()
    assert asyncio.run(visual.look(driver, '/pricing', baselines, one))[0] == [], 'the approved change is the baseline now'
    driver.png = _picture(box=[100, 20, 140, 40])
    asyncio.run(visual.look(driver, '/pricing', baselines, one))
    assert baselines.decide('desktop/pricing', approve=False) and asyncio.run(visual.look(driver, '/pricing', baselines, one))[0], 'rejected: still a fault'


def test_the_passive_security_review_reads_headers_cookies_keys_and_stack_traces():
    from qa_agents.specialists import security

    clean = {'headers': {'Content-Security-Policy': "default-src 'self'", 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer',
                         'X-Frame-Options': 'DENY'}, 'cookies': [{'name': 'sid', 'httpOnly': True, 'sameSite': 'Lax'}, {'name': 'theme', 'httpOnly': False}],
             'html': '<p>order 4f9a2c</p>', 'text': 'Hello', 'scripts': [{'url': '/app.js', 'text': 'const id = "AKIA";'}],
             'link_answers': [{'url': '/r?m=13', 'status': 400, 'text': 'No such month'}]}
    assert security.judge('/', clean) == [], 'a theme cookie is no session, and AKIA alone is no key'
    bad = {**clean, 'headers': {'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer'}, 'cookies': [{'name': 'session', 'httpOnly': False, 'sameSite': ''}],
           'scripts': [{'url': '/app.js', 'text': "k='AKIAQ3EGZ7XKJ2LMN4PB'"}], 'link_answers': [{'url': '/r?m=13', 'status': 500, 'text': 'Traceback (most recent call last):'}]}
    rules = {f.rule: f for f in security.judge('/', bad)}
    assert set(rules) == {'header/content-security-policy', 'header/frame-protection', 'cookie/httponly', 'cookie/samesite', 'secret-in-page', 'verbose-error'}
    assert rules['secret-in-page'].severity == 'high' and 'AKIAQ3EG...' in rules['secret-in-page'].evidence, 'never the whole key in a report'
    https = security.judge('/', {**clean, 'https': True, 'cookies': [{'name': 'sid', 'httpOnly': True, 'secure': False, 'sameSite': 'Lax'}]})
    assert {f.rule for f in https} == {'header/strict-transport-security', 'cookie/secure'}


def test_a_header_every_page_lacks_is_one_fault_on_the_first_screen():
    from qa_agents.specialists import security

    faults = [Fault('security', 'header/content-security-policy', 'medium', p, 'No CSP') for p in ('/', '/about')] + [Fault('security', 'verbose-error', 'medium', '/r', 'trace')]
    assert [(f.page, f.rule) for f in security.site_wide(faults)] == [('/', 'header/content-security-policy'), ('/r', 'verbose-error')]


def test_probes_find_an_idor_and_reflected_input_only_where_planted_and_only_on_the_own_host():
    from qa_agents.specialists import security
    from qa_agents.tests.specialist_site import USERS, SpecialistSite

    accounts = [{'sign_in': '/api/login', 'body': {'email': e, 'password': p}} for e, (p, _i) in USERS.items()]
    for planted in (set(), {'idor', 'reflected_marker'}):
        site = SpecialistSite(planted)
        site.start()
        try:
            fields = [(site.url + 'search', 'q'), ('http://elsewhere.test/search', 'q')]
            faults, gaps = asyncio.run(security.probe(site.url, fields, ['/api/staff/{id}'], accounts))
        finally:
            site.stop()
        assert {f.rule for f in faults} == ({'idor', 'reflected-input'} if planted else set()) and not gaps
    assert security.with_param('http://x/s?a=1', 'q', '<i>') == 'http://x/s?a=1&q=%3Ci%3E'
    _faults, gaps = asyncio.run(security.probe('http://127.0.0.1:9/', [], ['/api/staff/{id}'], accounts[:1]))
    assert gaps and 'two test accounts' in gaps[0]


def test_axe_is_joined_by_the_stricter_label_reading_on_what_it_did_not_report():
    from qa_agents.drivers.web_audit import with_stricter
    axe = [{'id': 'label', 'nodes': [{'target': ['#name']}]}, {'id': 'color-contrast', 'nodes': [{'target': ['p']}]}]
    own = [{'id': 'label', 'nodes': [{'target': ['#name']}, {'target': ['#email']}]}, {'id': 'color-contrast', 'nodes': [{'target': ['h1']}]}]
    joined = with_stricter(axe, own)
    assert joined[:2] == axe and joined[2] == {'id': 'label', 'nodes': [{'target': ['#email']}]}, 'only labels, only what axe missed'
    assert with_stricter(axe, []) == axe


def test_a_focus_ring_that_fades_in_is_seen():
    """Bootstrap-like fields fade their focus ring in and out: read mid-fade, focused and plain looked alike."""
    import asyncio
    import json

    from playwright.async_api import async_playwright

    from qa_agents.drivers.web_audit import FOCUS_LOOK_JS, UNFOCUSED_LOOK_JS

    page_html = ('<style>input{transition:box-shadow .5s,border-color .5s;border:1px solid #ccc}'
                 'input:focus{box-shadow:0 0 0 4px #88f;border-color:#00f;outline:none}.on{background:#ffd}</style><input id="a"><iframe id="f"></iframe>'
                 '<input id="b" onfocus="setTimeout(()=>this.classList.add(\'on\'))" onblur="setTimeout(()=>this.classList.remove(\'on\'))" style="outline:none">')

    async def look():
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page()
            await page.set_content(page_html)
            await page.keyboard.press('Tab')
            focused = json.loads(await page.evaluate(FOCUS_LOOK_JS))
            plain = await page.evaluate(UNFOCUSED_LOOK_JS)
            await page.focus('#f')
            framed = json.loads(await page.evaluate(FOCUS_LOOK_JS))
            await page.focus('#b')
            await page.wait_for_timeout(100)
            scripted = (json.loads(await page.evaluate(FOCUS_LOOK_JS))['look'], await page.evaluate(UNFOCUSED_LOOK_JS))
            await browser.close()
            return focused, plain, framed, scripted

    focused, plain, framed, scripted = asyncio.run(look())
    assert scripted[0] != scripted[1], 'a focus class a script removes a moment after blur'
    assert focused['look'] != plain, 'the ring is read where the fade ends'
    assert framed['inside'] and not focused['inside']


def test_only_a_page_for_a_person_is_audited():
    import asyncio

    from playwright.async_api import async_playwright

    from qa_agents.drivers.web_audit import SHOWN_PAGE_JS

    async def shown(html):
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page()
            await page.set_content(html)
            answer = await page.evaluate(SHOWN_PAGE_JS)
            await browser.close()
            return answer

    assert asyncio.run(shown('<h1>Hi</h1><p>Text</p>'))
    assert asyncio.run(shown('<custom-card>x</custom-card>')), 'a custom element is a page'
    assert not asyncio.run(shown('')), 'nothing shown'
    assert not asyncio.run(shown('<wsdl:definitions><wsdl:types>t</wsdl:types></wsdl:definitions>')), 'XML read as HTML'
    assert not asyncio.run(shown('<application><resources><resource path="/x"/></resources></application>'))


def test_every_page_script_is_one_the_main_web_driver_takes():
    """browser-use's evaluate refuses anything but a plain arrow, so an async one made the focus walk find nothing, silently."""
    from qa_agents.drivers import web_audit
    scripts = {k: v for k, v in vars(web_audit).items() if k.endswith('_JS') and isinstance(v, str)}
    assert scripts and all(v.startswith('(') and '=>' in v for v in scripts.values()), [k for k, v in scripts.items() if not v.startswith('(')]


def test_a_picture_that_did_not_load_is_a_fault_from_the_first_visit(tmp_path):
    """A broken image is broken with no baseline to compare with; one not yet loaded, hidden, or an SVG with no size, is not."""
    import asyncio

    from playwright.async_api import async_playwright

    from qa_agents.drivers.web_audit import BROKEN_IMAGES_JS
    from qa_agents.specialists import visual

    good = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII='
    html = (f'<img src="{good}" alt="ok"><img src="/missing/hero.png" alt="Hero"><img src="/missing/hero.png">'
            '<img src="/missing/hidden.png" style="display:none"><img src="/missing/later.png" loading="lazy" style="margin-top:5000px">'
            '<img src="data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22/%3E">')

    async def broken():
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page()
            # routed: no network. The page itself, and a 404 for every picture it asks for
            await page.route('http://example.test/**', lambda route: route.fulfill(status=200, content_type='text/html', body=html)
                             if route.request.url.endswith('/') else route.fulfill(status=404, body='gone'))
            await page.goto('http://example.test/')
            await page.wait_for_timeout(300)
            found = await page.evaluate(BROKEN_IMAGES_JS)
            await browser.close()
            return json.loads(found)

    found = asyncio.run(broken())
    assert [b['src'].rsplit('/', 1)[-1] for b in found] == ['hero.png'], found

    class Driver:
        async def broken_images(self):
            return found

        async def screen_picture(self, width, height):
            return None
    faults, read = asyncio.run(visual.look(Driver(), '/', visual.Baselines(tmp_path), {'desktop': (200, 100)}))
    assert read != 'none' and [f.rule for f in faults] == ['broken-image'] and 'hero.png' in faults[0].evidence


def test_a_label_with_a_letter_left_out_or_two_swapped_is_misspelled_and_real_words_are_not():
    assert misspelled(['Serch', 'Regsiter now', 'Billing adress']) == [('Serch', 'search'), ('Regsiter', 'register'), ('adress', 'address')]
    assert misspelled(['Search', 'Favorite', 'Sort', 'Add to cart', 'Orders', 'Order', 'Create account', 'Detail', 'Rental', 'Sign in', 'Products']) == []
