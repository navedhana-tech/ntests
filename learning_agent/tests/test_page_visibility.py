"""In a real browser: how much of a page with known hidden elements the agent actually sees."""

from __future__ import annotations

import asyncio

import pytest

from browser_use.browser import BrowserProfile, BrowserSession
from browser_use.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
from browser_use.learning_agent.browser_actions import BrowserActions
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
