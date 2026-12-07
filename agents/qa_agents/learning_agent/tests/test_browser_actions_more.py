"""Real browser: what a person does beyond clicking and typing. A menu that opens when pointed at, a list sorted by dragging
(by script, or HTML5 drag and drop), a link that opens a new tab, a file download, and controls inside iframes of the same
site and of another origin."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from browser_use.browser import BrowserProfile, BrowserSession
from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
from qa_agents.learning_agent.browser_actions import BrowserActions
from qa_agents.learning_agent.flow_verdict import DOWNLOADS_FILE, WORKED, judge_flow, what_happened
from qa_agents.learning_agent.tests.sector_sites import RunningSite, _page, _Site
from qa_agents.learning_agent.understanding.widgets import widget_flows

MARK = "document.body.dataset.clicked = (document.body.dataset.clicked || '') + this.id + ' '"
SORT_BY_POINTER = """
let held = null;
document.querySelectorAll('#by-pointer li').forEach(li => li.addEventListener('mousedown', () => held = li));
document.addEventListener('mouseup', e => {
    const over = document.elementFromPoint(e.clientX, e.clientY)?.closest('#by-pointer li');
    if (held && over && over !== held) over.after(held);
    held = null;
});
const list = document.getElementById('by-drop');
list.addEventListener('dragover', e => e.preventDefault());
list.addEventListener('drop', e => {
    e.preventDefault();
    const moved = document.getElementById(e.dataTransfer.getData('text/plain'));
    const over = e.target.closest('li');
    if (moved && over && over !== moved) over.after(moved);
});
document.querySelectorAll('#by-drop li').forEach(li => li.addEventListener('dragstart', e => e.dataTransfer.setData('text/plain', li.id)));
"""


class _OtherOrigin(_Site):
    key = None

    def get(self, path):
        return _page('Partner', '', '<a id="partner-link" href="/clicked">Partner offer</a>') if path == '/' else _page('Clicked', '', '<p>thanks</p>')

    def post(self, path, fields):
        return _page('Nothing', '', ''), None


class _MoreSite(_Site):
    key = None
    other = ''

    def get(self, path):
        if path == '/frame':
            return _page('Frame', '', f'<button id="in-frame" onclick="window.top.{MARK.replace("this.id", "this.id")}">In the frame</button>'.replace(
                "window.top.document.body.dataset.clicked = (document.body.dataset.clicked", "window.top.document.body.dataset.clicked = (window.top.document.body.dataset.clicked"))
        if path == '/report.csv':
            return 'name,total\nA,1\n'
        if path == '/help':
            return _page('Help', '', '<p>How to use it</p>')
        body = (
            '<style>.sub{display:none}.menu:hover .sub{display:block}</style>'
            f'<div class="menu"><button id="admin">Admin</button><div class="sub"><button id="users" onclick="{MARK}">Users</button></div></div>'
            '<ul id="by-pointer" aria-label="Priorities">'
            '<li id="p1" class="sortable-item" tabindex="0" role="button">First task</li><li id="p2" class="sortable-item" tabindex="0" role="button">Second task</li></ul>'
            '<ul id="by-drop" aria-label="Columns">'
            '<li id="d1" draggable="true" tabindex="0" role="button">Name column</li><li id="d2" draggable="true" tabindex="0" role="button">Date column</li></ul>'
            '<a id="new-tab" href="/help" target="_blank">Open help</a>'
            '<a id="export" href="/report.csv" download="report.csv">Export CSV</a>'
            '<iframe src="/frame" title="same site" style="width:300px;height:120px"></iframe>'
            f'<iframe src="{self.other}" title="partner" style="width:300px;height:120px"></iframe>'
            f'<script>{SORT_BY_POINTER}</script>'
        )
        return _page('More', '', body)

    def post(self, path, fields):
        return _page('Nothing', '', ''), None


def _control(page, name):
    return next((c for c in page.controls if name in (c.get('ax_name') or '') or name == (c.get('text_content') or '')), None)


@pytest.fixture(scope='module')
def done(tmp_path_factory):
    async def look():
        downloads = tmp_path_factory.mktemp('downloads')
        other = RunningSite(_OtherOrigin())
        site = _MoreSite()
        site.other = other.start()
        running = RunningSite(site)
        url = running.start()
        session = BrowserSession(browser_profile=BrowserProfile(headless=True, keep_alive=False, downloads_path=downloads))
        await session.start()
        seen: dict = {}
        try:
            actions = BrowserActions(session, ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True)))
            await actions.open_url(url)
            await asyncio.sleep(1)
            page = await actions.read_page()
            browser_page = await session.get_current_page()
            order = lambda list_id: browser_page.evaluate(f"() => [...document.querySelectorAll('#{list_id} li')].map(li => li.id).join(' ')")
            seen['widgets'] = page.widgets
            seen['planned'] = widget_flows(page.widgets, page.controls, lambda *a: a)

            seen['users_before_hover'] = _control(page, 'Users')
            seen['hover'] = await actions.perform('hover', _control(page, 'Admin'), '', page.url)
            shown = await actions.read_page()
            users = _control(shown, 'Users')
            seen['users_after_hover'] = users
            seen['users_click'] = await actions.use_control(users, '', shown.url) if users else None

            page = await actions.read_page()
            for name, first, second, list_id in (('pointer', 'First task', 'Second task', 'by-pointer'), ('html5', 'Name column', 'Date column', 'by-drop')):
                source, target = _control(page, first), _control(page, second)
                seen[f'{name}_found'] = bool(source and target)
                if source and target:
                    seen[f'{name}_before'] = await order(list_id)
                    seen[f'{name}_drag'] = await actions.perform('drag', source, str(target['index']), page.url)
                    seen[f'{name}_after'] = await order(list_id)
                page = await actions.read_page()

            before = page
            seen['export'] = await actions.use_control(_control(page, 'Export CSV'), '', page.url)
            for _ in range(20):
                if session.downloaded_files:
                    break
                await asyncio.sleep(0.25)
            after = await actions.read_page()
            seen['downloads'] = after.downloads
            seen['download_effects'] = what_happened(before, after, [])

            seen['in_frame_control'] = _control(after, 'In the frame')
            if seen['in_frame_control']:
                seen['in_frame_click'] = await actions.use_control(seen['in_frame_control'], '', after.url)
            seen['partner_control'] = _control(after, 'Partner offer')
            if seen['partner_control']:
                seen['partner_click'] = await actions.use_control(seen['partner_control'], '', after.url)
                await asyncio.sleep(1)
            seen['partner_requested'] = set(other.requested)
            browser_page = await session.get_current_page()
            seen['marked'] = await browser_page.evaluate("() => document.body.dataset.clicked || ''")

            page = await actions.read_page()
            seen['new_tab_click'] = await actions.use_control(_control(page, 'Open help'), '', page.url)
            await asyncio.sleep(1)
            seen['url_after_new_tab'] = await actions.current_url()
            return seen
        finally:
            await session.kill()
            running.stop()
            other.stop()

    return asyncio.run(look())


def test_a_menu_that_opens_when_pointed_at_is_used(done):
    assert done['users_before_hover'] is None, 'hidden until pointed at'
    assert done['hover'].succeeded, done['hover']
    assert done['users_after_hover'] is not None
    assert done['users_click'].succeeded and 'users' in done['marked'].split()


@pytest.mark.parametrize('kind', ['pointer', 'html5'])
def test_a_list_sorted_by_dragging_is_reordered(done, kind):
    assert done[f'{kind}_found'], f'the {kind} list items were not read as controls'
    assert done[f'{kind}_drag'].succeeded, done[f'{kind}_drag']
    assert done[f'{kind}_before'] != done[f'{kind}_after'], (done[f'{kind}_before'], done[f'{kind}_after'])


def test_dragging_is_planned_for_a_sortable_list(done):
    assert {w['kind'] for w in done['widgets']} >= {'sortable'}
    drags = [flow for flow in done['planned'] if flow[2] and flow[2][0].get('action') == 'drag']
    assert len(drags) == 2, done['planned']


def test_a_download_is_an_effect_and_the_file_is_kept(done):
    assert done['export'].succeeded
    assert any(Path(f).name == 'report.csv' and Path(f).is_file() for f in done['downloads']), done['downloads']
    assert DOWNLOADS_FILE in done['download_effects']
    assert judge_flow('changes_content', done['download_effects']) == WORKED, 'an Export button that downloads worked'


def test_controls_in_iframes_are_read_and_used(done):
    assert done['in_frame_control'] is not None, 'a same-site iframe'
    assert done['in_frame_click'].succeeded and 'in-frame' in done['marked'].split()
    assert done['partner_control'] is not None, 'an iframe of another origin'
    assert done['partner_click'].succeeded and '/clicked' in done['partner_requested']


def test_a_link_that_opens_a_new_tab_is_followed(done):
    assert done['new_tab_click'].succeeded
    assert done['url_after_new_tab'].endswith('/help'), done['url_after_new_tab']
