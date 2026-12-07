"""Real browser: the site's own OK/Cancel boxes are answered by the safety gate, not always with OK, and double and right
clicks reach the page as a person's would."""

from __future__ import annotations

import asyncio

import pytest

from browser_use.browser import BrowserProfile, BrowserSession
from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
from qa_agents.learning_agent.browser_actions import BrowserActions
from qa_agents.learning_agent.tests.sector_sites import RunningSite, _page, _Site

NOTE = "document.body.dataset.done = (document.body.dataset.done || '') + "


class _AskingSite(_Site):
    key = None

    def get(self, path):
        body = (
            f'<button id="remove" onclick="if (confirm(\'Delete this record permanently?\')) {NOTE}\'deleted \'; else {NOTE}\'kept \'">Remove</button>'
            f'<button id="save" onclick="if (confirm(\'Save your changes?\')) {NOTE}\'saved \'">Save draft</button>'
            f'<button id="greet" onclick="alert(\'Saved!\'); {NOTE}\'alerted \'">Greet</button>'
            f'<button id="rename" onclick="const n = prompt(\'New name?\'); {NOTE}(n === null ? \'prompt-cancelled \' : \'renamed \')">Rename</button>'
            f'<p id="cell" tabindex="0" role="button" ondblclick="{NOTE}\'edited \'">Double click to edit</p>'
            f'<p id="row" tabindex="0" role="button" oncontextmenu="event.preventDefault(); {NOTE}\'menu \'">Right click for options</p>'
        )
        return _page('Asking', '', body)

    def post(self, path, fields):
        return _page('Nothing', '', ''), None


@pytest.fixture(scope='module')
def done():
    async def look():
        site = RunningSite(_AskingSite())
        url = site.start()
        session = BrowserSession(browser_profile=BrowserProfile(headless=True, keep_alive=False))
        await session.start()
        try:
            actions = BrowserActions(session, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)))
            await actions.open_url(url)
            page = await actions.read_page()
            named = lambda name: next(c for c in page.controls if name in (c.get('ax_name') or '') or name in (c.get('text_content') or ''))
            results = {}
            for name in ('Remove', 'Save draft', 'Greet', 'Rename'):
                results[name] = await actions.use_control(named(name), '', page.url)
                await asyncio.sleep(0.5)
            results['double'] = await actions.perform('double_click', named('Double click to edit'), '', page.url)
            results['right'] = await actions.perform('right_click', named('Right click for options'), '', page.url)
            await asyncio.sleep(0.3)
            browser_page = await session.get_current_page()
            return results, (await browser_page.evaluate("() => document.body.dataset.done || ''")).split(), actions.dialogs
        finally:
            await session.kill()
            site.stop()

    return asyncio.run(look())


def test_ok_on_a_delete_is_refused_and_a_harmless_confirm_is_accepted(done):
    _, marks, dialogs = done
    assert 'kept' in marks and 'deleted' not in marks, 'Cancel on "Delete this record permanently?"'
    assert 'saved' in marks, 'OK on "Save your changes?"'
    assert any('Delete this record' in d and d.endswith('Cancel') for d in dialogs), dialogs


def test_alerts_are_closed_and_prompts_cancelled(done):
    _, marks, _ = done
    assert 'alerted' in marks and 'prompt-cancelled' in marks


def test_double_and_right_clicks_reach_the_page(done):
    results, marks, _ = done
    assert results['double'].succeeded and 'edited' in marks
    assert results['right'].succeeded and 'menu' in marks


class _TableSite(_Site):
    key = None

    def get(self, path):
        rows = ''.join(f'<tr><td>{name}</td><td><button onclick="{NOTE}\'{name.lower()} \'">Edit</button></td></tr>' for name in ('Ann', 'Bob', 'Cid'))
        return _page('People', '', f'<table><tr><th>Name</th><th></th></tr>{rows}</table>')

    def post(self, path, fields):
        return _page('Nothing', '', ''), None


def test_the_edit_in_one_rows_is_used_when_a_step_names_the_row():
    """Edit on every row is one component, as it does the same everywhere; a step naming a record gets that record's Edit."""
    from qa_agents.knowledge.memory_graph import component_id
    from qa_agents.learning_agent.control_locators import find_control

    async def look():
        site = RunningSite(_TableSite())
        url = site.start()
        session = BrowserSession(browser_profile=BrowserProfile(headless=True, keep_alive=False))
        await session.start()
        try:
            actions = BrowserActions(session, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)))
            await actions.open_url(url)
            page = await actions.read_page()
            edits = [c for c in page.controls if c.get('ax_name') == 'Edit' and c.get('tag_name') == 'button']
            chosen, _ = find_control(component_id(edits[0]), [], page.controls, row='Bob')
            await actions.use_control(chosen, '', page.url)
            browser_page = await session.get_current_page()
            return edits, chosen, await browser_page.evaluate("() => document.body.dataset.done || ''")
        finally:
            await session.kill()
            site.stop()

    edits, chosen, marks = asyncio.run(look())
    assert len(edits) == 3 and len({component_id(e) for e in edits}) == 1
    assert 'Bob' in chosen['row_text']
    assert marks.split() == ['bob']
