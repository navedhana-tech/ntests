"""In a real browser: how much of a page with known hidden elements the agent actually sees."""

from __future__ import annotations

import asyncio

import pytest

from browser_use.browser import BrowserProfile, BrowserSession
from browser_use.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
from browser_use.learning_agent.browser_actions import BrowserActions
from browser_use.learning_agent.learning_agent import LearningAgent
from browser_use.learning_agent.learning_memory import LearningMemory
from browser_use.learning_agent.llm_advisor import LlmAdvisor
from browser_use.learning_agent.task_groups import is_submit_type
from browser_use.learning_agent.tests.sector_sites import BankSite, NewsSite, PortalSite, RunningSite
from browser_use.learning_agent.tests.hidden_elements_site import (
    CANNOT_SEE_YET,
    NAMELESS_BUTTON_CLASS,
    NAMELESS_LINK_HREF,
    SEEN_AS_CONTROLS,
    SEEN_AS_TEXT,
    HiddenElementsSite,
)


@pytest.fixture(scope='module')
def seen():
    async def look():
        site = HiddenElementsSite()
        url = site.start()
        session = BrowserSession(browser_profile=BrowserProfile(headless=True, keep_alive=False))
        await session.start()
        try:
            gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True))
            actions = BrowserActions(session, gate)
            await actions.open_url(url)
            await actions.load_whole_page()
            page = await actions.read_page()
            far = next(c for c in page.controls if (c.get('attributes') or {}).get('id') == 'far-button')
            clicked = await actions.use_control(far, '', page.url)
            browser_page = await session.get_current_page()
            marked = await browser_page.evaluate("() => document.body.dataset.far || ''")
            nameless_link = next((c for c in page.controls if (c.get('attributes') or {}).get('href') == NAMELESS_LINK_HREF), None)
            nameless_button = next((c for c in page.controls if NAMELESS_BUTTON_CLASS in str((c.get('attributes') or {}).get('class'))), None)
            refusal = actions.action_refusal('click', {'index': 1}, nameless_button, page.url) if nameless_button else None
            return {
                'page': page, 'ids': {(c.get('attributes') or {}).get('id') for c in page.controls}, 'clicked': clicked, 'marked': marked,
                'nameless_link': nameless_link, 'nameless_button': nameless_button, 'refusal': refusal,
                'link_refusal': actions.action_refusal('click', {'index': 1}, nameless_link, page.url) if nameless_link else None,
            }
        finally:
            await session.kill()
            site.stop()

    return asyncio.run(look())


@pytest.mark.parametrize('element_id', sorted(SEEN_AS_CONTROLS))
def test_hard_to_reach_controls_are_seen(seen, element_id):
    assert element_id in seen['ids'], SEEN_AS_CONTROLS[element_id]


@pytest.mark.parametrize('text', sorted(SEEN_AS_TEXT))
def test_plain_text_is_seen_as_an_element(seen, text):
    assert text in {item['text'] for item in seen['page'].texts}


def test_a_control_far_down_the_page_really_can_be_clicked(seen):
    assert seen['clicked'].succeeded and seen['marked'] == 'clicked'


def test_nameless_controls_are_kept_but_only_readable_ones_can_be_clicked(seen):
    assert seen['nameless_button'] is not None and seen['nameless_button']['unnamed']
    assert seen['refusal'].refused == 'UNREADABLE_CONTROL'
    assert seen['nameless_link'] is not None
    assert seen['link_refusal'] is None, 'a link says where it goes, so it can be judged'


def test_a_page_with_a_canvas_is_marked_as_hard_to_read(seen):
    assert seen['page'].hard_to_read


def test_what_still_cannot_be_seen_is_known(seen):
    """If this fails, something improved: move it to SEEN_AS_CONTROLS."""
    assert not set(CANNOT_SEE_YET) & seen['ids']


def test_the_check_reads_what_fields_really_hold():
    """Real browser, real values. Reading nothing must never look the same as reading a filled field."""

    async def look():
        site = RunningSite(BankSite())
        url = site.start()
        session = BrowserSession(browser_profile=BrowserProfile(headless=True, keep_alive=False))
        await session.start()
        try:
            gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True))
            actions = BrowserActions(session, gate)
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
            await session.kill()
            site.stop()

    before, after = asyncio.run(look())
    assert before['submit_type'] and before['empty_fields'] == ['Amount'] and before['unreadable'] == 0
    assert after['empty_fields'] == [] and after['unreadable'] == 0 and after['page_ready'] and after['control_ready']


def test_the_gate_stops_an_empty_submit_and_waits_for_a_late_button():
    """Real browser: nothing is sent with an empty field, a negative flow may send it, and a late button is waited for."""

    async def look():
        site = RunningSite(PortalSite())
        url = site.start()
        session = BrowserSession(browser_profile=BrowserProfile(headless=True, keep_alive=False))
        await session.start()
        try:
            gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True))
            actions = BrowserActions(session, gate)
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
            await session.kill()
            site.stop()

    normal, negative, late = asyncio.run(look())
    assert normal.refused == 'REQUIRED_FIELDS_EMPTY' and [f['attributes'].get('name') for f in normal.missing] == ['code'], 'a box with no form tag still counts'
    assert negative.succeeded
    assert late.succeeded, 'it waited for the button to become enabled'


def test_the_status_line_changes_nothing_the_agent_sees_or_does():
    """Real browser: same text and controls with and without it, and a button right under it still clicks."""

    async def look():
        site = HiddenElementsSite()
        url = site.start()
        session = BrowserSession(browser_profile=BrowserProfile(headless=True, keep_alive=False))
        await session.start()
        try:
            gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True))
            actions = BrowserActions(session, gate, show_status=True)
            await actions.open_url(url)
            await actions.show_status('')
            plain = await actions.read_page()
            await actions.show_status('STATUS-LINE-TEXT')
            shown = await actions.read_page()
            live = await session.get_current_page()
            drawn = await live.evaluate("() => document.getElementById('learning-agent-status').textContent")
            fixed = next(c for c in shown.controls if (c.get('attributes') or {}).get('id') == 'bottom-fixed')
            clicked = await actions.use_control(fixed, '', shown.url)
            marked = await live.evaluate("() => document.body.dataset.fixed || ''")
            shot_hides = await actions.screenshot()
            return plain, shown, drawn, clicked, marked, shot_hides
        finally:
            await session.kill()
            site.stop()

    plain, shown, drawn, clicked, marked, shot = asyncio.run(look())
    assert drawn == 'STATUS-LINE-TEXT'
    assert 'STATUS-LINE-TEXT' not in shown.text and shown.text == plain.text
    ids = lambda page: sorted(str((c.get('attributes') or {}).get('id')) for c in page.controls)
    assert ids(shown) == ids(plain) and not any('STATUS-LINE' in str(c.get('text_content')) for c in shown.controls)
    assert clicked.succeeded and marked == 'clicked', 'a click goes through it'
    assert shot


def test_a_made_up_password_really_signs_in_and_stays_out_of_what_is_saved(tmp_path):
    """Real browser, local site, whole agent: the form gets the password, and it appears nowhere the agent saved."""

    class NoLlm:
        async def ainvoke(self, messages, output_format=None):
            raise ConnectionError('structure alone is enough here')

    async def go():
        site = RunningSite(NewsSite())
        url = site.start()
        session = BrowserSession(browser_profile=BrowserProfile(headless=True, keep_alive=False))
        await session.start()
        memory = LearningMemory(tmp_path, '127.0.0.1')
        try:
            gate = ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True, allow_credentials=True, defer_ambiguous_submissions=False))
            actions = BrowserActions(session, gate, allow_forms=True)
            agent = LearningAgent(actions, memory, LlmAdvisor(NoLlm(), memory, has_login=True), url + 'sign-in', test_password='Made-Up-Secret-1a')
            await agent.run(30)
            memory.db.execute('PRAGMA wal_checkpoint(FULL)')
            flows = [(f.status, f.intent, f.goal[:50], f.last_result[:60]) for f in memory.flows() if 'Sign in now' in f.goal]
            return site.posted, site.requested, flows
        finally:
            memory.close()
            await session.kill()
            site.stop()

    posted, requested, flows = asyncio.run(go())
    assert any(fields.get('password') == 'Made-Up-Secret-1a' for fields in posted), (posted, flows)
    assert '/account' in requested
    for path in tmp_path.iterdir():
        assert b'Made-Up-Secret-1a' not in path.read_bytes(), path.name
