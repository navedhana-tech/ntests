"""In a real browser: how much of a page with known hidden elements the agent actually sees."""

from __future__ import annotations

import asyncio

import pytest

from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
from qa_agents.learning_agent.learning_agent import LearningAgent
from qa_agents.learning_agent.learning_memory import LearningMemory
from qa_agents.learning_agent.llm_advisor import LlmAdvisor
from qa_agents.learning_agent.task_groups import is_submit_type
from qa_agents.learning_agent.tests.hidden_elements_site import (
    CANNOT_SEE_YET,
    NAMELESS_BUTTON_CLASS,
    NAMELESS_LINK_HREF,
    SEEN_AS_CONTROLS,
    SEEN_AS_TEXT,
    HiddenElementsSite,
)
from qa_agents.learning_agent.tests.sector_sites import BankSite, NewsSite, PortalSite, RunningSite, _page, _Site
from qa_agents.tests.web_drivers import DRIVERS, close_browser, current_page, driver_on, open_browser


@pytest.fixture(scope='module', params=DRIVERS)
def seen(request):
    kind = request.param
    async def look():
        site = HiddenElementsSite()
        url = site.start()
        session = await open_browser(kind)
        try:
            gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True))
            actions = driver_on(session, gate)
            await actions.open_url(url)
            await actions.load_whole_page()
            page = await actions.read_page()
            far = next(c for c in page.controls if (c.get('attributes') or {}).get('id') == 'far-button')
            browser_page = await current_page(actions)
            await browser_page.evaluate('''() => addEventListener('mousedown', (e) => { window.__pressed = [e.clientX, e.clientY,
                (e.target.id || e.target.tagName), scrollY]; }, true)''')
            clicked = await actions.use_control(far, '', page.url)
            marked = await browser_page.evaluate("() => document.body.dataset.far || ''")
            # Where the press landed and where the button was, for a failure seen only on another machine
            far_where = await browser_page.evaluate('''() => { const r = document.getElementById('far-button').getBoundingClientRect();
                return {pressed: window.__pressed || null, button: [r.x, r.y, r.width, r.height], scrollY, innerHeight,
                        engine: navigator.userAgent}; }''')
            nameless_link = next((c for c in page.controls if (c.get('attributes') or {}).get('href') == NAMELESS_LINK_HREF), None)
            nameless_button = next((c for c in page.controls if NAMELESS_BUTTON_CLASS in str((c.get('attributes') or {}).get('class'))), None)
            refusal = actions.action_refusal('click', {'index': 1}, nameless_button, page.url) if nameless_button else None
            return {
                'page': page, 'ids': {(c.get('attributes') or {}).get('id') for c in page.controls}, 'clicked': clicked, 'marked': marked, 'far_where': far_where,
                'nameless_link': nameless_link, 'nameless_button': nameless_button, 'refusal': refusal,
                'link_refusal': actions.action_refusal('click', {'index': 1}, nameless_link, page.url) if nameless_link else None,
            }
        finally:
            await close_browser(session)
            site.stop()

    return asyncio.run(look())


@pytest.mark.parametrize('element_id', sorted(SEEN_AS_CONTROLS))
def test_hard_to_reach_controls_are_seen(seen, element_id):
    assert element_id in seen['ids'], SEEN_AS_CONTROLS[element_id]


@pytest.mark.parametrize('text', sorted(SEEN_AS_TEXT))
def test_plain_text_is_seen_as_an_element(seen, text):
    assert text in {item['text'] for item in seen['page'].texts}


def test_a_control_far_down_the_page_really_can_be_clicked(seen):
    assert seen['clicked'].succeeded and seen['marked'] == 'clicked', (seen['clicked'], seen['far_where'])


def test_nameless_controls_are_kept_but_only_readable_ones_can_be_clicked(seen):
    assert seen['nameless_button'] is not None and seen['nameless_button']['unnamed']
    assert seen['refusal'].refused == 'UNREADABLE_CONTROL'
    assert seen['nameless_link'] is not None
    assert seen['link_refusal'] is None, 'a link says where it goes, so it can be judged'


def test_a_page_with_a_canvas_is_marked_as_hard_to_read(seen):
    assert seen['page'].hard_to_read


def test_a_link_shown_only_on_hover_is_known_as_a_page_to_open(seen):
    """It still can't be clicked, as it isn't on show, but where it goes is learned and opened by URL."""
    assert '/hidden' in [link['href'] for link in seen['page'].hidden_links]
    assert NAMELESS_LINK_HREF not in [link['href'] for link in seen['page'].hidden_links], 'links on show are controls, not hidden links'


def test_what_still_cannot_be_seen_is_known(seen):
    """If this fails, something improved: move it to SEEN_AS_CONTROLS."""
    assert not set(CANNOT_SEE_YET) & seen['ids']


@pytest.mark.parametrize('kind', DRIVERS)
def test_the_check_reads_what_fields_really_hold(kind):
    """Real browser, real values. Reading nothing must never look the same as reading a filled field."""

    async def look():
        site = RunningSite(BankSite())
        url = site.start()
        session = await open_browser(kind)
        try:
            gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True))
            actions = driver_on(session, gate)
            await actions.open_url(url + 'transfer')
            page = await actions.read_page()
            submit = next(c for c in page.controls if is_submit_type(c))
            before = await actions.check_before_action(submit)
            amount = next(c for c in page.controls if c.get('ax_name') == 'Amount')
            await actions.use_control(amount, '25', page.url)
            page = await actions.read_page()
            submit = next(c for c in page.controls if is_submit_type(c))
            return before, await actions.check_before_action(submit)
        finally:
            await close_browser(session)
            site.stop()

    before, after = asyncio.run(look())
    assert before['submit_type'] and before['empty_fields'] == ['Amount'] and before['unreadable'] == 0
    assert after['empty_fields'] == [] and after['unreadable'] == 0 and after['page_ready'] and after['control_ready']


@pytest.mark.parametrize('kind', DRIVERS)
def test_the_gate_stops_an_empty_submit_and_waits_for_a_late_button(kind):
    """Real browser: nothing is sent with an empty field, a negative flow may send it, and a late button is waited for."""

    async def look():
        site = RunningSite(PortalSite())
        url = site.start()
        session = await open_browser(kind)
        try:
            gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True))
            actions = driver_on(session, gate)
            await actions.open_url(url + 'lookup')
            page = await actions.read_page()
            find = next(c for c in page.controls if c.get('ax_name') == 'Find record')
            normal = await actions.use_control(find, '', page.url)
            actions.flow_intent = 'negative'
            page = await actions.read_page()
            find = next(c for c in page.controls if c.get('ax_name') == 'Find record')
            negative = await actions.use_control(find, '', page.url)
            actions.flow_intent = 'normal'
            await actions.open_url(url)
            page = await actions.read_page()
            late = await actions.use_control(next(c for c in page.controls if c.get('ax_name') == 'Late action'), '', page.url)
            return normal, negative, late
        finally:
            await close_browser(session)
            site.stop()

    normal, negative, late = asyncio.run(look())
    assert normal.refused == 'REQUIRED_FIELDS_EMPTY' and [f['attributes'].get('name') for f in normal.missing] == ['code'], 'a box with no form tag still counts'
    assert negative.succeeded
    assert late.succeeded, 'it waited for the button to become enabled'


@pytest.mark.parametrize('kind', DRIVERS)
def test_the_status_line_changes_nothing_the_agent_sees_or_does(kind):
    """Real browser: same text and controls with and without it, and a button right under it still clicks."""

    async def look():
        site = HiddenElementsSite()
        url = site.start()
        session = await open_browser(kind)
        try:
            gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True))
            actions = driver_on(session, gate, show_status=True)
            await actions.open_url(url)
            await actions.show_status('')
            plain = await actions.read_page()
            await actions.show_status('STATUS-LINE-TEXT')
            shown = await actions.read_page()
            live = await current_page(actions)
            drawn = await live.evaluate("() => document.getElementById('learning-agent-status').dataset.latest")
            fixed = next(c for c in shown.controls if (c.get('attributes') or {}).get('id') == 'bottom-fixed')
            clicked = await actions.use_control(fixed, '', shown.url)
            marked = await live.evaluate("() => document.body.dataset.fixed || ''")
            shot_hides = await actions.screenshot()
            return plain, shown, drawn, clicked, marked, shot_hides
        finally:
            await close_browser(session)
            site.stop()

    plain, shown, drawn, clicked, marked, shot = asyncio.run(look())
    assert drawn == 'STATUS-LINE-TEXT'
    assert 'STATUS-LINE-TEXT' not in shown.text and shown.text == plain.text
    ids = lambda page: sorted(str((c.get('attributes') or {}).get('id')) for c in page.controls)
    assert ids(shown) == ids(plain) and not any('STATUS-LINE' in str(c.get('text_content')) for c in shown.controls)
    assert clicked.succeeded and marked == 'clicked', 'a click goes through it'
    assert shot


@pytest.mark.parametrize('kind', DRIVERS)
def test_a_made_up_password_really_signs_in_and_stays_out_of_what_is_saved(tmp_path, kind):
    """Real browser, local site, whole agent: the form gets the password, and it appears nowhere the agent saved."""

    class NoLlm:
        async def ainvoke(self, messages, output_format=None):
            raise ConnectionError('structure alone is enough here')

    async def go():
        site = RunningSite(NewsSite())
        url = site.start()
        session = await open_browser(kind)
        memory = LearningMemory(tmp_path, '127.0.0.1')
        try:
            gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True, allow_credentials=True, defer_ambiguous_submissions=False))
            actions = driver_on(session, gate, allow_forms=True)
            agent = LearningAgent(actions, memory, LlmAdvisor(NoLlm(), memory, has_login=True), url + 'sign-in', test_password='Made-Up-Secret-1a')
            await agent.run(30)
            memory.db.execute('PRAGMA wal_checkpoint(FULL)')
            flows = [(f.status, f.intent, f.goal[:50], f.last_result[:60]) for f in memory.flows() if 'Sign in now' in f.goal]
            return site.posted, site.requested, flows
        finally:
            memory.close()
            await close_browser(session)
            site.stop()

    posted, requested, flows = asyncio.run(go())
    assert any(fields.get('password') == 'Made-Up-Secret-1a' for fields in posted), (posted, flows)
    assert '/account' in requested
    # The site memory keeps the account with its password (protecting it is planned for the 2nd release); nothing else holds it
    for path in (p for p in tmp_path.rglob('*') if p.is_file()):
        assert (b'Made-Up-Secret-1a' in path.read_bytes()) == path.name.startswith('site_memory.db'), path.name


class _ValiditySite(_Site):
    """One form with a required email, checked only by the browser itself."""
    key = None

    def get(self, path):
        form = '<form method="post" action="/joined"><label for="e">Email</label><input id="e" name="email" type="email" required><button type="submit">Join</button></form>'
        return _page('Join', '', form) if path == '/' else None

    def post(self, path, fields):
        return _page('Joined', '', '<p>Welcome</p>'), None


@pytest.mark.parametrize('kind', DRIVERS)
def test_what_the_browser_refuses_in_a_field_is_read_only_after_a_submit(kind):
    """Real browser: HTML's own validation says a field was refused, in any language, and an untouched form says nothing."""

    async def look():
        site = RunningSite(_ValiditySite())
        url = site.start()
        session = await open_browser(kind)
        try:
            gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True, defer_ambiguous_submissions=False))
            actions = driver_on(session, gate, allow_forms=True)
            await actions.open_url(url)
            page = await actions.read_page()
            join = next(c for c in page.controls if is_submit_type(c))
            untouched = await actions.field_problems(join)
            actions.flow_intent = 'negative'
            await actions.use_control(join, '', page.url)
            page = await actions.read_page()
            return untouched, await actions.field_problems(next(c for c in page.controls if is_submit_type(c)))
        finally:
            await close_browser(session)
            site.stop()

    untouched, refused = asyncio.run(look())
    assert untouched == []
    assert len(refused) == 1 and refused[0]


class _ScriptedSite(_Site):
    """Buttons that say nothing about where they go, and reach /checkout by script: one loads it, one only changes the URL."""
    key = None

    def get(self, path):
        body = ('<button onclick="location.href=\'/checkout\'">Go on</button>'
                '<button onclick="history.pushState({}, \'\', \'/checkout\')">Next step</button>')
        return _page('Cart', '', body) if path == '/' else _page('Checkout', '', '<p>Pay here</p>')

    def post(self, path, fields):
        return _page('Nothing', '', ''), None


@pytest.mark.parametrize('kind', DRIVERS)
def test_a_page_reached_by_script_meets_the_same_rules_as_a_link(kind):
    """Real browser: the gate judged each button by what it says about itself, and both say nothing. Where they go decides."""

    async def look():
        site = RunningSite(_ScriptedSite())
        url = site.start()
        session = await open_browser(kind)
        try:
            gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True))
            actions = driver_on(session, gate)
            await actions.guard_page_loads()
            await actions.open_url(url)
            page = await actions.read_page()
            await actions.use_control(next(c for c in page.controls if c.get('ax_name') == 'Go on'), '', page.url)
            await asyncio.sleep(1)
            after_load = await actions.place_refusal(url)
            await actions.open_url(url)
            page = await actions.read_page()
            await actions.use_control(next(c for c in page.controls if c.get('ax_name') == 'Next step'), '', page.url)
            return after_load, await actions.place_refusal(url), set(site.requested)
        finally:
            await close_browser(session)
            site.stop()

    after_load, after_url_change, requested = asyncio.run(look())
    assert '/checkout' not in requested, 'the page load was stopped before it reached the site'
    assert after_load == 'CONSEQUENTIAL_PAYMENT_OR_ORDER', 'the blocked page is left too, so the agent goes back'
    assert after_url_change == 'CONSEQUENTIAL_PAYMENT_OR_ORDER'


@pytest.mark.parametrize('kind', DRIVERS)
def test_what_the_server_is_sent_and_answers_is_recorded(kind):
    """Real browser: without the capture switched on, API calls were never seen, and verdicts couldn't use the server's answer."""

    async def look():
        site = RunningSite(_ValiditySite())
        url = site.start()
        session = await open_browser(kind)
        try:
            gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True))
            actions = driver_on(session, gate)
            await actions.capture_calls_and_errors()
            await actions.open_url(url)
            browser_page = await current_page(actions)
            await browser_page.evaluate("() => fetch('/joined', {method: 'POST', body: new URLSearchParams({email: 'a@b.c'})}).then(() => 'sent')")
            await asyncio.sleep(0.5)
            fetched = (await actions.read_page()).api_calls
            # A classic form post loads a new page: only the browser's own network events see it
            await browser_page.evaluate("() => { document.querySelector('#e').value = 'a@b.c'; document.forms[0].submit(); return 'sent'; }")
            await asyncio.sleep(1)
            await browser_page.evaluate("() => { setTimeout(() => alert('Saved for later'), 0); return 'shown'; }")
            await asyncio.sleep(1)
            after = await actions.read_page()
            return fetched, after.api_calls, after.text
        finally:
            await close_browser(session)
            site.stop()

    fetched, calls, text = asyncio.run(look())
    assert [(c['method'], c['status'], c['fields']) for c in fetched] == [('POST', 200, ['email'])], 'field names only, never values'
    assert [(c['method'], c['status'], c['fields']) for c in calls] == [('POST', 200, ['email'])] * 2, 'the form post, which loaded a page'
    assert 'a@b.c' not in str(calls)
    assert 'Saved for later' in text, 'what an alert said is read as part of the reply'


@pytest.mark.parametrize('kind', DRIVERS)
def test_storing_something_for_the_site_changes_the_session_fingerprint(kind):
    """Real browser: filling a basket kept in localStorage counts as changing the session."""

    async def look():
        site = RunningSite(_ValiditySite())
        url = site.start()
        session = await open_browser(kind)
        try:
            actions = driver_on(session, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)))
            await actions.open_url(url)
            before, again = await actions.session_state(), await actions.session_state()
            await (await current_page(actions)).evaluate("() => { localStorage.basket = '1'; return 'stored'; }")
            return before, again, await actions.session_state()
        finally:
            await close_browser(session)
            site.stop()

    before, again, after = asyncio.run(look())
    assert before and before == again, 'looking changes nothing'
    assert after != before


class _FieldErrorSite(_Site):
    """Each field in its own box, and the error printed under the phone field only, with no ARIA, as many sites do it."""
    key = None

    def get(self, path):
        form = ('<form><div class="group"><label for="n">Name</label><input id="n" name="name"></div>'
                '<div class="group"><label for="p">Phone</label><input id="p" name="phone"><div class="alert">Only numbers are allowed</div></div>'
                '<button type="submit">Register</button></form>')
        return _page('Register', '', form) if path == '/' else None

    def post(self, path, fields):
        return _page('Nothing', '', ''), None


class _OneFieldSite(_Site):
    """A one-field form whose reply is printed inside the form, under its button: the form's answer, not the field's."""
    key = None

    def get(self, path):
        form = ('<form><label>Email <input id="e" name="email" type="email"></label><button type="submit">Reset password</button>'
                '<p role="status">A new password was sent to your email</p></form>')
        return _page('Forgot your password?', '', form) if path == '/' else None

    def post(self, path, fields):
        return _page('Nothing', '', ''), None


@pytest.mark.parametrize('kind', DRIVERS)
def test_a_reply_under_a_one_field_forms_button_is_not_that_fields_error(kind):
    around = {field.get('ax_name'): text for field, text in asyncio.run(_around(_OneFieldSite(), kind))}
    assert 'A new password was sent' not in around.get('Email', '')


async def _around(site_maker, kind):
    site = RunningSite(site_maker)
    url = site.start()
    session = await open_browser(kind)
    try:
        actions = driver_on(session, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)))
        await actions.open_url(url)
        page = await actions.read_page()
        return await actions.text_around_fields(next(c for c in page.controls if is_submit_type(c)))
    finally:
        await close_browser(session)
        site.stop()


@pytest.mark.parametrize('kind', DRIVERS)
def test_an_error_is_tied_to_the_field_whose_box_holds_it(kind):
    async def look():
        site = RunningSite(_FieldErrorSite())
        url = site.start()
        session = await open_browser(kind)
        try:
            actions = driver_on(session, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)))
            await actions.open_url(url)
            page = await actions.read_page()
            return await actions.text_around_fields(next(c for c in page.controls if is_submit_type(c)))
        finally:
            await close_browser(session)
            site.stop()

    around = {field.get('ax_name'): text for field, text in asyncio.run(look())}
    assert 'Only numbers are allowed' in around['Phone']
    assert 'Only numbers are allowed' not in around['Name']


@pytest.mark.parametrize('kind', DRIVERS)
def test_a_normal_submit_waits_for_every_empty_field_unless_left_empty_on_purpose(kind):
    async def look():
        site = RunningSite(_FieldErrorSite())
        url = site.start()
        session = await open_browser(kind)
        try:
            actions = driver_on(session, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)))
            await actions.open_url(url)
            page = await actions.read_page()
            await actions.use_control(next(c for c in page.controls if c.get('ax_name') == 'Name'), 'Alex', page.url)
            page = await actions.read_page()
            register = next(c for c in page.controls if is_submit_type(c))
            held = await actions._precondition_refusal(register)
            actions.left_empty = {'Phone'}
            return held, await actions._precondition_refusal(register)
        finally:
            await close_browser(session)
            site.stop()

    held, allowed = asyncio.run(look())
    assert held.refused == 'REQUIRED_FIELDS_EMPTY' and [f.get('ax_name') for f in held.missing] == ['Phone'] and held.required == []
    assert allowed is None


class _ListSite(_Site):
    key = None

    def get(self, path):
        nav = '<a href="/a">One</a> <a href="/b">Two</a> <a href="/c">Three</a> <a href="/d">Four</a>'
        # Each card can be selected with a checkbox and has its own button, as rows in an admin table do
        cards = ''.join(f'<div class="card"><input type="checkbox"><h3>Tool {n}</h3><p>Price {n * 10}</p><button>Edit</button></div>' for n in (3, 1, 2))
        # A brand filter with more options than there are cards: its options are not the page's items
        brands = ''.join(f'<div class="opt"><label><input type="checkbox"> Brand {n}</label></div>' for n in range(6))
        # A price slider built from more empty look-alike spans than there are cards, with a few labelled
        slider = ''.join(f'<span class="s">{label}</span>' for label in ['', '', '0', '', '', '200', '', '', '', ''])
        return _page('Tools', nav, f'<div class="filters">{brands}<div class="slider">{slider}</div></div><div class="grid">{cards}</div>') if path == '/' else None

    def post(self, path, fields):
        return _page('Nothing', '', ''), None


@pytest.mark.parametrize('kind', DRIVERS)
def test_the_repeated_items_of_a_page_are_read_in_order_and_navigation_is_not(kind):
    async def look():
        site = RunningSite(_ListSite())
        url = site.start()
        session = await open_browser(kind)
        try:
            actions = driver_on(session, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)))
            await actions.open_url(url)
            return (await actions.read_page()).items
        finally:
            await close_browser(session)
            site.stop()

    assert asyncio.run(look()) == ['Tool 3 Price 30 Edit', 'Tool 1 Price 10 Edit', 'Tool 2 Price 20 Edit']


@pytest.mark.parametrize('kind', DRIVERS)
def test_a_page_structure_is_read_without_its_navigation(kind):
    async def look():
        site = RunningSite(_ListSite())
        url = site.start()
        session = await open_browser(kind)
        try:
            actions = driver_on(session, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)))
            await actions.open_url(url)
            return (await actions.read_page()).structure
        finally:
            await close_browser(session)
            site.stop()

    structure = asyncio.run(look())
    assert 'body>div>div>h3' in structure and not any('>nav' in path or path.endswith('>a') for path in structure)


class _DeclaringSite(_Site):
    key = None

    def get(self, path):
        data = '<script type="application/ld+json">{"@context": "https://schema.org", "@graph": [{"@type": "Product"}, {"@type": "Offer"}]}</script>'
        table = '<table><tr><th>Account</th><th>Balance</th></tr><tr><td>1</td><td>5</td></tr></table>'
        return _page('Item', '', data + '<div itemscope itemtype="https://schema.org/Review">Good</div>' + table) if path == '/' else None

    def post(self, path, fields):
        return _page('Nothing', '', ''), None


@pytest.mark.parametrize('kind', DRIVERS)
def test_what_a_page_declares_is_read_from_schema_org_and_its_tables(kind):
    async def look():
        site = RunningSite(_DeclaringSite())
        url = site.start()
        session = await open_browser(kind)
        try:
            actions = driver_on(session, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)))
            await actions.open_url(url)
            return (await actions.read_page()).entities
        finally:
            await close_browser(session)
            site.stop()

    found = asyncio.run(look())
    assert set(found['types']) == {'Product', 'Offer', 'Review'} and found['tables'] == [['Account', 'Balance']]


@pytest.mark.parametrize('kind', DRIVERS)
def test_components_bigger_than_one_control_are_found_and_get_their_experiments(kind):
    """Real browser: tabs, a table, pagination and filters from structure and ARIA alone, and a flow planned for each."""
    from qa_agents.learning_agent.llm_advisor import ProposedFlow
    from qa_agents.learning_agent.tests.sector_sites import ChainSite
    from qa_agents.learning_agent.understanding.widgets import widget_flows

    async def look():
        site = RunningSite(ChainSite())
        url = site.start()
        session = await open_browser(kind)
        try:
            actions = driver_on(session, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)))
            await actions.open_url(url + 'workshops')
            return await actions.read_page()
        finally:
            await close_browser(session)
            site.stop()

    page = asyncio.run(look())
    by_kind = {w['kind']: w for w in page.widgets}
    assert {'tabs', 'table', 'pagination', 'filters'} <= set(by_kind), page.widgets
    assert by_kind['tabs']['members'] == ['Woodworking', 'Pottery'] and by_kind['tabs']['current'] == 'Woodworking'
    assert by_kind['table']['members'] == ['When', 'Class', 'Level', 'Seats left'] and by_kind['table']['rows'] == 3
    assert by_kind['pagination']['current'] == '1' and by_kind['filters']['members'] == ['Evenings', 'Beginners']
    flows = widget_flows(page.widgets, page.controls, lambda g, i, s, e: ProposedFlow(g, i, s, e))
    goals = [f.goal for f in flows]
    paging = next(f for f in flows if f.goal == 'Go to page 2 of the list')
    assert paging.steps[0]['component'].startswith('component:a:'), 'the page link, not the "2" in the Seats left column'
    assert 'Open the Pottery tab of Crafts' in goals and 'Go to page 2 of the list' in goals and 'Filter by Evenings' in goals
    assert 'Choose Seats left in Sort by' in goals, goals
