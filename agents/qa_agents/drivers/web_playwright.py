"""
A web driver over Playwright: the installed Chrome or Edge by default, so pages render as they do for a person, and Firefox
and WebKit, which the browser-use driver can't reach (docs/PLAYWRIGHT-MIGRATION.md). Same contract, same rules: every action passes the safety gate first; the
agent's own pointer moves along the same path (cursor.py) and presses through the page's input system (Playwright's mouse,
keyboard and touchscreen, which send the browser's own input events), never the computer's mouse or keyboard; a control
something else lies over is not pressed through; every page load is judged as a link before it happens.

One exception, said plainly: a native <select> opens a list the browser draws outside the page, which no page input reaches
in Firefox, WebKit or on a Mac, so a choice in one is made with Playwright's select_option, which sends the same input and change
events a person's choice does.

Web only. A device profile (viewport, pixel ratio, touch, mobile user agent) and a locale and time zone make it a phone, a
tablet, or a visitor from elsewhere.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import itertools
import json
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from qa_agents.drivers.base import (
    AUTOMATION_FAILED,
    CAPTCHA,
    CAPTCHA_GAP,
    CONTROL_COVERED,
    CONTROL_NOT_READY,
    GATE_NAMES,
    REQUIRED_FIELDS_EMPTY,
    Action,
    ActionResult,
    Capabilities,
    Control,
    Driver,
    Screen,
)
from qa_agents.drivers.cursor import CURSOR_JS, HIDE_OVERLAY_JS, HIGHLIGHT_JS, LONG_TEXT, Cursor, color_of
from qa_agents.drivers.web_checks import (
    _AIM_JS,
    _FILES_JS,
    _HAS_FOCUS_JS,
    _LABEL_JS,
    _LIVE_STATE_JS,
    ACTION_WORDS,
    DRAG_STEPS,
    LONG_PRESS_SECONDS,
    MAX_SCROLL_ROUNDS,
    MAX_SCROLL_TO_END_ROUNDS,
    PAGE_TEXT_JS,
    WebChecks,
    _typed,
    segment_keys,
)
from qa_agents.drivers.web_read import _SURVEY_JS, CONTROLS_JS, LISTENERS_JS, REFIND_JS, TOO_LITTLE_TEXT, finish_controls, same_control
from qa_agents.exploration.live_page import collect_page_evidence
from qa_agents.exploration.safety import SafetyDecisionStatus
from qa_agents.knowledge.memory_graph import component_name
from qa_agents.learning_agent.task_groups import is_submit_type
from qa_agents.llm.vision import NO_VISION_GAP

BROWSERS = {  # name: (Playwright engine, installed channel). 'chromium' is the bundled build in its new headless mode, not the headless shell
    'chromium': ('chromium', 'chromium'), 'chrome': ('chromium', 'chrome'), 'msedge': ('chromium', 'msedge'), 'edge': ('chromium', 'msedge'),
    'firefox': ('firefox', None), 'webkit': ('webkit', None),
}
ENGINE_OF = {name: engine for name, (engine, _channel) in BROWSERS.items()}
REAL_FIRST = ('chrome', 'msedge', 'chromium')  # with no browser named: the person's own Chrome, else Edge, else the bundled one
CALL_TYPES = ('xhr', 'fetch')
FEATURES = ('network', 'console', 'dialogs', 'timings', 'tabs', 'downloads', 'uploads', 'iframes', 'shadow_dom', 'infinite_scroll', 'read_back',
            'keyboard_only', 'vision', 'agent_cursor', 'touch', 'locale')

# Where an iframe of another site sits, and its element's number in the page; None for one the page's own script can read
FRAME_BOX_JS = r"""e => {
    let doc = null;
    try { doc = e.contentDocument; } catch (_) { doc = null; }
    if (doc) return null;
    const r = e.getBoundingClientRect();
    return {x: r.x, y: r.y, id: window.__ntqIds ? window.__ntqIds.get(e) || 0 : 0};
}"""
OTHER_FRAME_IDS = 10_000_000
BROWSER_USE_NAMES = {'input': 'type', 'select_dropdown': 'select', 'send_keys': 'key', 'navigate': 'open', 'go_back': 'back', 'wait': 'wait_for',
                     'upload_file': 'upload'}
ACTIONS = {name: {'params': ['to'] if name == 'drag' else ['value'] if name in ('type', 'key', 'select', 'open', 'wait_for', 'upload', 'scroll', 'swipe', 'switch_target') else [],
                  'needs_control': name in ('click', 'tap', 'type', 'clear', 'select', 'check', 'hover', 'long_press', 'upload', 'drag', 'double_click', 'right_click')}
           for name in ('click', 'tap', 'type', 'clear', 'key', 'select', 'check', 'scroll', 'hover', 'long_press', 'swipe', 'back', 'upload',
                        'open', 'wait_for', 'drag', 'double_click', 'right_click', 'scroll_to_end', 'switch_target', 'forward', 'reload', 'close_tab')}
ACTIONS |= {alias: ACTIONS[name] for alias, name in BROWSER_USE_NAMES.items()}  # the planner and the agents name actions as browser-use did
SENDS = {'click', 'tap', 'check', 'type', 'clear', 'select', 'upload'}  # what may send a form: waits for its fields
POINTS = {'hover', 'long_press', 'drag', 'double_click', 'right_click'}  # pointing and holding send nothing, but still need the control ready and uncovered
FINGERPRINT_JS = '() => { const t = document.body ? document.body.innerText : ""; let h = 0; for (let i = 0; i < t.length; i++) h = (h * 31 + t.charCodeAt(i)) | 0; return t.length + ":" + h; }'


class PlaywrightWebDriver(WebChecks, Driver):
    platform = 'web'

    def __init__(self, browser_name: str, context: Any, page: Any, gate: Any, *, allow_forms: bool = False, upload_files: list[str] | None = None,
                 cursor: Cursor | None = None, show_cursor: bool = False, touch: bool = False):
        self.browser_name, self.engine = browser_name, ENGINE_OF.get(browser_name, browser_name)
        self.context, self.page, self.safety_gate = context, page, gate
        self.allow_forms, self.upload_files = allow_forms, list(upload_files or [])
        self.cursor, self.show_cursor, self.touch = cursor or Cursor('fast'), show_cursor, touch
        self.calls: list[dict[str, Any]] = []
        self._call_ids = itertools.count(1)
        self.errors_seen: list[str] = []
        self.dialogs: list[str] = []
        self._said: list[str] = []  # what alerts and confirms said since the page was last read: part of the site's reply
        self.downloads: list[str] = []
        self.gaps_seen: list[tuple[str, str]] = []
        self.seconds: dict[str, float] = {}
        self.document_headers: dict[str, str] = {}
        self.document_status: int | None = None
        self.document_method = 'GET'  # how the page on screen was fetched: the answer to a POST is not reloaded
        self._responses: dict[int, Any] = {}
        self._pending: set[Any] = set()
        self._playwright: Any = None
        self._browser: Any = None
        self.keep_session: Path | None = None  # the session file written back on close, so a login carries over to the next run
        self.trace_path: Path | None = None  # where the run's trace is saved on close, for Playwright's trace viewer
        self.attached = False  # driving a browser the person already had open (cdp_url)
        self.left_empty: set[str] = set()  # optional fields the agent chose not to fill in this flow, so they don't stop the submit
        self.on_check: Any = lambda check: None
        self.captcha = ''
        self._in_frame: dict[str, tuple[Any, int]] = {}
        self.vision: Any = None  # a vision model, for a control only a picture shows (qa_agents/llm/vision.py)
        self.wanted = ''  # what the flow running now means to do, said to the vision model
        self.keyboard_only = False  # every control reached with Tab and used with keys, as a person who can't use a mouse
        self.keyboard_findings: list[dict[str, Any]] = []  # what the keyboard could not reach or use, for the page's quality
        self.downloads_path: Path | None = None  # where downloaded files are kept; a folder of its own when not given
        self.files_dir: Path | None = None  # the agent's own folder, where it makes sample files to upload (web_start.py)
        self.tabs = [page]  # the tabs and windows this visit has: the first, and those its actions opened
        self._stopped_load = ''  # the page load the gate stopped last: the tab stays where it was, but the agent was sent there
        self._watch(page)

    # ------------------------------------------------------------------------------------------------ what the page reports

    def _watch(self, page: Any) -> None:
        page.on('request', self._on_request)
        page.on('response', self._on_response)
        page.on('pageerror', lambda e: self._error(f'JavaScript error: {e}'))
        page.on('requestfailed', lambda r: self._error(f'Request failed: {r.method} {r.url} ({r.failure})') if r.resource_type in CALL_TYPES else None)
        page.on('dialog', self._on_dialog)
        page.on('download', self._on_download)
        page.on('popup', self._new_tab)  # a link to a new tab, or window.open: followed, as a person's eyes follow it

    def _on_download(self, download: Any) -> None:
        task = asyncio.ensure_future(self._keep(download))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def _keep(self, download: Any) -> None:
        """The file saved where downloads go, so a check can open what the site handed over."""
        if self.downloads_path is None:
            self.downloads_path = Path(tempfile.mkdtemp(prefix='ntests-downloads-'))
        folder = Path(self.downloads_path)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / Path(download.suggested_filename).name
        await download.save_as(path)
        self.downloads.append(str(path))

    def _error(self, text: str) -> None:
        self.errors_seen = [*self.errors_seen[-49:], text[:300]]

    def _on_request(self, request: Any) -> None:
        method = request.method.upper()
        if request.resource_type not in CALL_TYPES and not (request.resource_type == 'document' and method != 'GET'):
            return
        body = request.post_data
        request.ntests_id = str(next(self._call_ids))  # its own number: id() is reused once a request is freed, and the catalog skips ids it saw
        call = {'method': method, 'url': request.url, 'fields': _field_names(body), 'status': None, 'id': request.ntests_id, 'at': time.time(),
                'body': body, 'sent_as': request.headers.get('content-type', '')}
        self.calls = [*self.calls[-99:], call]

    def _on_response(self, response: Any) -> None:
        request = response.request
        if request.resource_type == 'document' and request.frame == self.page.main_frame:
            self.document_headers, self.document_status, self.document_method = dict(response.headers), response.status, request.method
        number = getattr(request, 'ntests_id', None)
        call = next((c for c in reversed(self.calls) if c['id'] == number), None)
        if call is not None:
            call['status'], call['type'] = response.status, response.headers.get('content-type', '')
            self._responses[int(call['id'])] = response
            self._responses = dict(list(self._responses.items())[-100:])

    def _on_dialog(self, dialog: Any) -> None:
        self._said.append(dialog.message)
        accept = self.answer_dialog(dialog.type, dialog.message)
        task = asyncio.ensure_future(dialog.accept() if accept else dialog.dismiss())
        self._pending.add(task)  # held until done: the loop only keeps a weak reference
        task.add_done_callback(self._pending.discard)

    async def guard_page_loads(self) -> None:
        """Every page load is judged as a link before it happens, whatever started it: a click, a script, a redirect, a new tab."""
        if self.attached:  # the person's browser: only the agent's own tab and the tabs it opens are guarded
            await self.page.route('**/*', self._judge_route)
        else:
            await self.context.route('**/*', self._judge_route)

    async def _judge_route(self, route: Any) -> None:
        request = route.request
        try:
            main = request.is_navigation_request() and request.frame == request.frame.page.main_frame
        except Exception:  # a new tab's first load comes before its frame exists: it is that tab's main frame
            main = request.is_navigation_request()
        if main:
            decision = self._judge_as_link(request.url, request.url)  # as browser-use's _EveryPageLoadAsALink judges it
            if decision.decision != SafetyDecisionStatus.ALLOWED:
                self._error(f'Page load stopped: {request.url} ({decision.reason_code})')
                self._stopped_load = request.url
                await route.abort('blockedbyclient')
                return
        await route.continue_()

    def _new_tab(self, page: Any) -> None:
        """A new tab opens as the one the agent works in, as a person's eyes follow it; the gate already judged its address."""
        self.tabs.append(page)
        self.page = page
        self._watch(page)
        if self.attached:
            task = asyncio.ensure_future(page.route('**/*', self._judge_route))
            self._pending.add(task)
            task.add_done_callback(self._pending.discard)

    # ------------------------------------------------------------------------------------------------ the contract

    def capabilities(self) -> Capabilities:
        return Capabilities(dict(ACTIONS), FEATURES)

    def signals(self) -> dict[str, Any]:
        return {'network': list(self.calls), 'console': list(self.errors_seen), 'dialogs': list(self.dialogs), 'timings': dict(self.seconds)}

    async def open(self, target: str) -> ActionResult:
        refusal = await self.gate(Action('open', None, target, target))  # judged where it goes, as the browser-use driver does
        if refusal is not None:
            return refusal
        await self.back_to_first_tab()
        return await self._open(target)

    async def switch_target(self, target_id: str | None) -> ActionResult:
        """Moves to another tab or window of this visit, by its place in `tabs` (0 the first); None: the one opened last."""
        open_tabs = [t for t in self.tabs if not t.is_closed()]
        try:
            self.page = open_tabs[int(target_id)] if target_id is not None else open_tabs[-1]
        except (ValueError, IndexError):
            return ActionResult(False, error=f'no tab {target_id}')
        with contextlib.suppress(Exception):
            await self.page.bring_to_front()
        return ActionResult(True, content=f'now in {self.page.url}')

    async def close_tab(self) -> ActionResult:
        """Closes the tab it is in, as a person closes one a link opened, and goes on in the one before. The first tab stays."""
        if self.page is self.tabs[0]:
            return ActionResult(False, error='the first tab of the visit stays open')
        closing = self.page
        await closing.close()
        self.tabs = [t for t in self.tabs if t is not closing and not t.is_closed()]
        self.page = self.tabs[-1]
        with contextlib.suppress(Exception):
            await self.page.bring_to_front()
        return ActionResult(True, content=f'now in {self.page.url}')

    async def back_to_first_tab(self) -> None:
        """Closes the tabs and windows the visit opened and goes back to the one it started in, so each flow starts there."""
        first, *opened = self.tabs
        for tab in opened:
            with contextlib.suppress(Exception):
                await tab.close()
        self.tabs, self.page = [first], first

    async def _open(self, target: str) -> ActionResult:
        started = self.seconds['page_since'] = time.time()
        try:
            await self.page.goto(target, wait_until='load', timeout=30000)
        except Exception as e:
            return ActionResult(False, error=f'{target} did not open: {e}'[:300])
        self.seconds['last_load'] = round(time.time() - started, 2)
        await self.settle()
        return ActionResult(True)

    async def observe(self) -> Screen:
        """The page read by the same rules as the browser-use driver (web_read.py), so either driver's controls key alike."""
        for attempt in range(2):
            try:
                records = json.loads(await self.page.evaluate(CONTROLS_JS))
                records += await self._other_sites_frames(len(records))
                evidence = await collect_page_evidence(self.page)
                survey = await self.page.evaluate(_SURVEY_JS)
                survey = survey if isinstance(survey, dict) else json.loads(survey)
                break
            except Exception:
                if attempt:
                    raise
                await asyncio.sleep(0.5)  # the page was between documents
        records = finish_controls(records)
        self.controls = records
        controls = [Control.from_dict(record) for record in records]
        for control, record in zip(controls, records, strict=False):
            control.bounds = tuple(record['bounds'])
        said, self._said = self._said, []
        text = '\n'.join([evidence.get('text') or '', *said]).strip()
        self.captcha = str(survey.get('captcha') or '')
        details = {'texts': survey.get('texts') or [], 'hard_to_read': bool(survey.get('canvases')) or len(text) < TOO_LITTLE_TEXT,
                   'dialog_open': bool(survey.get('dialog')), 'hidden_links': survey.get('hidden_links') or [],
                   'errors': [*self.errors_seen, *(evidence.get('errors') or [])][-50:], 'items': survey.get('items') or [],
                   'structure': survey.get('structure') or [], 'entities': survey.get('entities') or {}, 'widgets': survey.get('widgets') or [],
                   'downloads': list(self.downloads), 'captcha': self.captcha,
                   # Every call kept, with its id and body as browser-use gave them: the API catalog needs both, and a judge
                   # compares calls before and after an action, including one sent just before the page it led to loaded
                   'api_calls': [dict(c) for c in self.calls]}
        return Screen(self.page.url, evidence.get('title') or await self.page.title(), text, controls, details=details)

    async def _other_sites_frames(self, start: int) -> list[dict[str, Any]]:
        """The controls inside iframes of another site, which a script in the page can't read but Playwright can, frame by frame:
        placed where the frame sits, and remembered by frame so an action finds them (`self._in_frame`)."""
        found: list[dict[str, Any]] = []
        self._in_frame: dict[str, tuple[Any, int]] = {}
        for n, frame in enumerate(self.page.main_frame.child_frames, 1):
            try:
                box = await (await frame.frame_element()).evaluate(FRAME_BOX_JS)
                if box is None:  # the page's own script already read it
                    continue
                inner = json.loads(await frame.evaluate(CONTROLS_JS))
            except Exception:
                continue
            shift = n * OTHER_FRAME_IDS  # each document numbers its elements from 1: kept apart
            for local, record in enumerate(inner):
                x, y, w, h = record['bounds']
                record['bounds'] = [x + box['x'], y + box['y'], w, h]
                record['backend_id'] += shift
                record['ancestors'] = [a + shift for a in record['ancestors']] + [a for a in (box['id'],) if a]
                if record.get('form_id') is not None:
                    record['form_id'] += shift
                record['index'] = str(start + len(found))
                self._in_frame[record['index']] = (frame, local)
                found.append(record)
        return found

    async def _act(self, action: Action) -> ActionResult:
        kind = BROWSER_USE_NAMES.get(action.kind, action.kind)  # the shared checks speak browser-use's names, like perform('input')
        if kind in ('type', 'clear') and action.value.startswith('{'):
            action = replace(action, value=_typed(action.value))
        if action.as_the_control_takes and action.target is not None:
            kind = {'input': 'type', 'select_dropdown': 'select'}.get(_kind_of(action.target), 'click')
        control = action.target
        if control is not None and kind in SENDS | POINTS:
            gate_name = GATE_NAMES.get(kind, kind)
            if self.captcha and kind in SENDS and (is_submit_type(control) or 'captcha' in json.dumps(control).lower()):
                return ActionResult(False, refused=CAPTCHA, error=f'{CAPTCHA_GAP} ({self.captcha})')  # never sent, never solved
            not_ready = await self._ready_or_cleared(control, action.where, sending=kind in SENDS)
            if not_ready is not None:
                return not_ready
            words = f"{ACTION_WORDS.get(gate_name, 'Using')} {component_name(control)[:60]}"
            await self.show_status(words)
            await self._highlight(control, words)
            if self.keyboard_only and kind != 'select' and kind != 'upload':
                by_keys = {'tap': 'click', 'check': 'click', 'type': 'input', 'clear': 'input'}.get(kind, kind)
                return await self._by_keyboard(by_keys, control, action.value, action.where)
        try:
            if kind == 'switch_target':
                return await self.switch_target(action.value or None)
            if kind == 'click' and str((action.target or {}).get('tag_name')).lower() == 'canvas':
                return await self._click_by_sight(action.target or {}, action.where)
            if kind in ('click', 'tap', 'check', 'long_press'):
                return await self._press(action.target, long=kind == 'long_press')
            if kind in ('double_click', 'right_click'):
                aimed = await self._aim(action.target)
                if isinstance(aimed, ActionResult):
                    return aimed
                aimed = await self._arrive(action.target, *aimed)
                if kind == 'double_click':
                    await self.page.mouse.dblclick(*aimed)  # two clicks, the second counted as such
                else:
                    await self.page.mouse.click(*aimed, button='right')
                await self.settle()
                return ActionResult(True)
            if kind == 'drag':
                return await self._drag(action.target, action.value, action.where)
            if kind == 'scroll_to_end':
                loaded = await self.load_whole_page(rounds=MAX_SCROLL_TO_END_ROUNDS)
                return ActionResult(True, content=f'scrolled to the end: the page grew {loaded} time(s)')
            if kind in ('type', 'select') and action.target is not None:
                done = await (self._type(action.target, action.value) if kind == 'type' else self._select(action.target, action.value))
                if done.succeeded and action.value:  # as a person glances at what they typed, and tries again another way
                    return await self._read_back(action.target, 'input' if kind == 'type' else 'select_dropdown', action.value, done, action.where)
                return done
            if kind == 'clear':
                return await self._type(action.target, '')
            if kind == 'hover':
                aimed = await self._aim(action.target)
                if isinstance(aimed, ActionResult):
                    return aimed
                await self._arrive(action.target, *aimed)
                await asyncio.sleep(self.cursor.settle_pause() + 0.15)  # a menu that opens on pointing waits to see the pointer rest
                return ActionResult(True)
            if kind == 'key':
                if 'enter' in (action.value or 'Enter').lower() and self.flow_intent == 'normal' and await self._focused_field_is_empty():
                    return ActionResult(False, refused=REQUIRED_FIELDS_EMPTY, deferred=True)  # Enter submits, so it passes the same rule as a button
                await self.page.keyboard.press(action.value or 'Enter')
                await self.settle()
                return ActionResult(True)
            if kind in ('scroll', 'swipe'):
                value = (action.value or '').strip().lower()
                await self.page.mouse.wheel(0, -600 if value == 'up' else float(value) if value.lstrip('-').replace('.', '', 1).isdigit() else 600)
                await asyncio.sleep(0.2)
                return ActionResult(True)
            if kind == 'back':
                await self.page.go_back(wait_until='load')
                return ActionResult(True)
            if kind == 'forward':
                await self.page.go_forward(wait_until='load')
                return ActionResult(True)
            if kind == 'reload':
                self.seconds['page_since'] = time.time()
                await self.page.reload(wait_until='load')
                await self.settle()
                return ActionResult(True)
            if kind == 'close_tab':
                return await self.close_tab()
            if kind == 'open':
                return await self._open(action.value)
            if kind == 'wait_for':
                await asyncio.sleep(min(float(action.value or 1), 10))
                return ActionResult(True)
            if kind == 'upload':
                return await self._upload(action.target, action.value)
        except Exception as e:
            return ActionResult(False, error=f'{kind}: {e}'[:300])
        return ActionResult(False, error=f'{self.browser_name} cannot {kind}')

    # The three primitives web_checks.py builds on
    async def _element(self, control: dict[str, Any] | None) -> Any:
        index = str((control or {}).get('index', ''))
        if not index.isdigit():
            return None
        frame, local = self._in_frame.get(index, (self.page, int(index)))
        element = (await frame.evaluate_handle('(i) => { const e = (window.__ntqControls || [])[i]; return e && e.isConnected ? e : null; }', local)).as_element()
        return element if element is not None else await self._refind(frame, control or {})

    async def _refind(self, frame: Any, control: dict[str, Any]) -> Any:
        """A control the page re-rendered since it was read, like a list redrawn by a script, found again in the page as it is now
        (web_read.same_control). None when it is really gone."""
        try:
            fresh = json.loads(await frame.evaluate(REFIND_JS))
        except Exception:
            return None
        found = same_control(control, fresh)
        if found is None:
            return None
        return (await frame.evaluate_handle('(i) => (window.__ntqFresh || [])[i] || null', found)).as_element()

    async def _live_state(self, control: dict[str, Any] | None, script: str = _LIVE_STATE_JS, *args: Any) -> Any:
        try:
            element = await self._element(control)
            return None if element is None else await element.evaluate(f'(e, a) => ({script}).apply(e, a)', list(args))
        except Exception:
            return None

    async def _page_eval(self, script: str, *args: Any) -> Any:
        if len(args) > 1:  # Playwright passes one argument: several go as a list, spread back
            return await self.page.evaluate(f'(a) => ({script})(...a)', list(args))
        return await self.page.evaluate(script, *args)

    async def _key(self, name: str, modifiers: int = 0) -> None:
        await self.page.keyboard.press(('Shift+' if modifiers & 8 else '') + name)

    async def _press_at(self, control: dict[str, Any], x: float, y: float) -> bool:
        await self._arrive(control, x, y)
        await self.page.mouse.down()
        await self.page.mouse.up()
        return True

    async def _aim(self, control: dict[str, Any] | None, through_covers: bool = False) -> ActionResult | tuple[float, float]:
        """Where the pointer presses the control, as web.py's _aim: scrolled to with the wheel, then a point of its own box, or of
        its label for a control with no box of its own. Something lying over it is named and never pressed through."""
        element = await self._element(control)
        if element is None:
            return ActionResult(False, refused=CONTROL_NOT_READY, deferred=True, error='it is no longer on the page')
        box = await self._wheel_into_view(element)
        fx, fy = self.cursor.aim()
        aim = await self._live_state(control, _AIM_JS, fx, fy)
        if isinstance(aim, dict) and not aim.get('ok') and through_covers:  # where a drag ends, the dragged item itself lies over it
            aim = {'ok': True, 'fx': 0.5, 'fy': 0.5}
        if isinstance(aim, dict) and not aim.get('ok'):
            if aim.get('covered_by'):
                return ActionResult(False, refused=CONTROL_COVERED, deferred=True, error=f"covered by {aim['covered_by']}"[:200])
            return ActionResult(False, refused=CONTROL_NOT_READY, deferred=True, error=f'{component_name(control or {})[:60]} has no place on screen')
        if isinstance(aim, dict):
            fx, fy = aim.get('fx', fx), aim.get('fy', fy)
            if aim.get('via') == 'label':
                label = (await element.evaluate_handle(f'(e) => ({_LABEL_JS}).apply(e)')).as_element()
                box = await label.bounding_box() if label is not None else box
        if box is None:
            return ActionResult(False, refused=CONTROL_NOT_READY, deferred=True, error=f'{component_name(control or {})[:60]} has no place on screen')
        return box['x'] + fx * box['width'], box['y'] + fy * box['height']

    async def _drag(self, control: dict[str, Any] | None, to: str, url: str) -> ActionResult:
        """Press, move in steps, release, as a hand does: a list sorted by script follows the mouse, and Playwright hands an
        HTML5 drag (draggable=true) to Chrome's own drag and drop. `to` is the index of the control it is dropped on."""
        target = next((c for c in self.controls if str(c.get('index')) == str(to)), None)
        if target is None:
            return ActionResult(False, error='where to drag it is not on the page')
        not_ready = await self._ready_or_cleared(target, url, sending=False)
        if not_ready is not None:
            return not_ready
        start = await self._aim(control)
        if isinstance(start, ActionResult):
            return start
        await self._move(*start)
        await asyncio.sleep(0.15)  # moving the mouse can move the page, like a menu closing: pressed where the item is once settled
        settled = await self._aim(control)
        x, y = settled if isinstance(settled, tuple) else start
        await self._move(x, y)
        await self.page.mouse.down()
        end = await self._aim(target, through_covers=True)
        if isinstance(end, ActionResult):
            await self.page.mouse.up()
            return end
        for i in range(1, DRAG_STEPS + 1):  # small steps whatever the pace: sortable lists follow movement, not jumps
            px, py = x + (end[0] - x) * i / DRAG_STEPS, y + (end[1] - y) * i / DRAG_STEPS
            await self.page.mouse.move(px, py)
            self.cursor.arrived(px, py)
            await asyncio.sleep(0.03)
        await self.page.mouse.up()
        await self.settle()
        return ActionResult(True, content=f'dropped on {component_name(target)}')

    async def load_whole_page(self, rounds: int = MAX_SCROLL_ROUNDS) -> int:
        """Scrolls to the bottom and back, so content that loads on scrolling exists before the page is read: until the page stops
        growing, or rounds have passed, as an endless feed never stops. A request the scroll started is waited for. Gives how
        many times the page grew."""
        height, grew = None, 0
        for _ in range(rounds):
            # A page still loading may have no body yet: its height reads as 0, and the next round reads it again
            new_height = await self.page.evaluate('() => document.body ? document.body.scrollHeight : 0')
            await self._wheel_to('end')
            if new_height == height:
                break
            grew += height is not None
            height = new_height
            asked = time.time()
            await asyncio.sleep(0.4)
            for _ in range(8):  # what the scroll asked the server for, answered
                if not any(c['status'] is None and c['at'] >= asked - 0.1 for c in self.calls):
                    break
                await asyncio.sleep(0.25)
        await self._wheel_to('top')
        return grew

    async def _wheel_to(self, where: str) -> None:
        """The wheel turned to the end of the page or back to its top, where the pointer is; a page the wheel doesn't move, like
        one that scrolls an inner panel, is moved by the browser instead."""
        view = self.page.viewport_size or {'width': 1280, 'height': 720}
        before = await self.page.evaluate('() => window.scrollY')
        await self.page.mouse.move(self.cursor.x or view['width'] / 2, self.cursor.y or view['height'] / 2)
        await self.page.mouse.wheel(0, 10**6 if where == 'end' else -(10**6))
        await asyncio.sleep(0.15)
        if await self.page.evaluate('() => window.scrollY') == before:
            await self.page.evaluate('(end) => window.scrollTo({top: end ? document.body.scrollHeight : 0, behavior: "instant"})', where == 'end')

    async def _wheel_into_view(self, element: Any) -> dict[str, float] | None:
        """The wheel turned where the pointer is until the element's middle is on screen, as a person scrolls to it; straight
        to it if the wheel moves something else, like a side panel."""
        view = self.page.viewport_size or {'width': 1280, 'height': 720}
        for _ in range(8):
            box = await element.bounding_box()
            if box is None:
                return None
            middle = box['y'] + box['height'] / 2
            if 0 <= middle <= view['height']:
                # On screen while the page glides past it (an earlier scroll still running, on a Mac) isn't on screen yet
                box = await self._still_box(element, box)
                if box is None or 0 <= box['y'] + box['height'] / 2 <= view['height']:
                    return box
                continue
            x = min(max(self.cursor.x if self.cursor.x is not None else view['width'] / 2, 1), view['width'] - 1)
            y = min(max(self.cursor.y if self.cursor.y is not None else view['height'] / 2, 1), view['height'] - 1)
            await self.page.mouse.move(x, y)
            await self.page.mouse.wheel(0, middle - view['height'] / 2)
            await asyncio.sleep(0.15 if self.cursor.human else 0.06)
        await element.scroll_into_view_if_needed()
        return await self._still_box(element, await element.bounding_box())

    async def _still_box(self, element: Any, box: dict[str, float] | None) -> dict[str, float] | None:
        """Where the element is once the page stops moving: a wheel scroll glides on (Chrome on a Mac animates it), and a point
        taken mid-glide presses where the element was."""
        for _ in range(20):
            await asyncio.sleep(0.03)
            again = await element.bounding_box()
            if again == box:
                return box
            box = again
        return box

    async def _draw_cursor(self, x: float, y: float, pressed: bool) -> None:
        with contextlib.suppress(Exception):  # a page in the middle of loading has nowhere to draw it
            await self.page.evaluate(f'([x, y, p, n, c]) => ({CURSOR_JS})(x, y, p, n, c)', [x, y, pressed, self.agent, color_of(self.agent)])

    async def _highlight(self, control: dict[str, Any], words: str) -> None:
        """A box in the agent's colour around the control it is about to use, named with what it will do, for a person watching."""
        if not self.show_cursor:
            return
        with contextlib.suppress(Exception):
            element = await self._element(control)
            box = await element.bounding_box() if element is not None else None
            if box:
                await self.page.evaluate(HIGHLIGHT_JS, [box['x'], box['y'], box['width'], box['height'], f'{self.agent}: {words}'[:80], color_of(self.agent)])

    async def _move(self, x: float, y: float) -> None:
        for px, py in self.cursor.path(x, y):
            await self.page.mouse.move(px, py)
            if self.show_cursor:
                await self._draw_cursor(px, py, False)
            if pause := self.cursor.step_pause():
                await asyncio.sleep(pause)
        self.cursor.arrived(x, y)

    async def _arrive(self, control: dict[str, Any] | None, x: float, y: float) -> tuple[float, float]:
        """The pointer moved to (x, y) on the control, and on to where the control is now if the page moved on the way (a scroll
        queued earlier landing late, as on a Mac): scrolled back to, the point following it. Gives where the pointer is."""
        element = await self._element(control) if control is not None else None
        before = await element.bounding_box() if element is not None else None
        await self._move(x, y)
        for _ in range(3):
            now = await self._wheel_into_view(element) if element is not None and before is not None else None
            if now is None or before is None or (abs(now['x'] - before['x']) < 2 and abs(now['y'] - before['y']) < 2):
                break
            x, y, before = x + now['x'] - before['x'], y + now['y'] - before['y'], now
            await self._move(x, y)
        return x, y

    async def _press(self, control: dict[str, Any] | None, long: bool = False) -> ActionResult:
        aimed = await self._aim(control)
        if isinstance(aimed, ActionResult):
            return aimed
        x, y = aimed
        self.seconds['page_since'] = time.time()
        if self.touch:
            self.cursor.arrived(x, y)
            await self.page.touchscreen.tap(x, y)
        else:
            x, y = await self._arrive(control, x, y)
            if pause := self.cursor.settle_pause():
                await asyncio.sleep(pause)
            await self.page.mouse.down()
            if self.show_cursor:
                await self._draw_cursor(x, y, True)
            await asyncio.sleep(LONG_PRESS_SECONDS if long else 0.02)
            await self.page.mouse.up()
        await self.settle()
        return ActionResult(True)

    async def _type(self, control: dict[str, Any] | None, value: str) -> ActionResult:
        """Typed as a person types: a click into the field, what was there selected and deleted, then the keys one by one; a long
        text is pasted. Read back after (_read_back), which tries the other way if it didn't land."""
        way = 'insert' if len(value) > LONG_TEXT else 'keys'
        focused = await self._type_into(control or {}, value, way)
        self._typed_way = way if focused else 'none'
        if not focused:
            aimed = await self._aim(control)
            if isinstance(aimed, ActionResult):
                return aimed
            return ActionResult(False, refused=AUTOMATION_FAILED, deferred=True, error=f'{component_name(control or {})[:60]} did not take the focus')
        return ActionResult(True, content=f'typed into {component_name(control or {})[:60]}')

    async def _click_by_sight(self, control: dict[str, Any], url: str) -> ActionResult:
        """A canvas has no parts a screen reader or the agents can read: the vision model is shown it and says where what the flow
        wants is, the click goes there, and the page must change, or the click did not land on anything. With no vision model,
        its middle is clicked, as before, and the canvas is a coverage gap."""
        element = await self._element(control)
        box = await self._wheel_into_view(element) if element is not None else None
        if box is None:
            return ActionResult(False, error=f'{component_name(control)} has no place on screen')
        if self.vision is None:
            self.gaps_seen.append((url, NO_VISION_GAP))
            await self._press_at(control, box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
            return ActionResult(True, content='clicked the middle of the canvas: no vision model to find its parts')
        target = self.wanted or component_name(control)
        try:
            picture = await self._shot(clip=box)
            point = await asyncio.to_thread(self.vision.point, picture, target)
        except Exception as e:
            return ActionResult(False, refused=AUTOMATION_FAILED, deferred=True, error=f'the vision model did not answer: {e}'[:200])
        if point is None:
            return ActionResult(False, refused=AUTOMATION_FAILED, deferred=True, error=f'the vision model saw nothing that would {target[:80]}')
        before = await self._fingerprint()
        await self._press_at(control, box['x'] + point[0] * box['width'], box['y'] + point[1] * box['height'])
        await self.settle(1.5)
        if await self._fingerprint() == before:
            return ActionResult(False, refused=AUTOMATION_FAILED, deferred=True,
                                error=f'clicked where the vision model pointed ({point[0]:.2f}, {point[1]:.2f}), and nothing changed')
        return ActionResult(True, content=f'clicked where the vision model saw it ({point[0]:.2f}, {point[1]:.2f} of the canvas)')

    async def _select(self, control: dict[str, Any], value: str) -> ActionResult:
        """In Chrome and Edge, the shared way (web_checks.py): pressed, then the arrow keys. Firefox, WebKit and any browser on a
        Mac draw a native list outside the page, which no page input reaches, so there Playwright's select_option sends the same
        input and change events."""
        if self.engine == 'chromium' and not _on_mac():  # Chrome on a Mac opens a native menu on the arrow keys too
            return await WebChecks._select(self, control, value)
        aimed = await self._aim(control)
        if isinstance(aimed, ActionResult):
            return aimed
        await self._move(*aimed)
        element = await self._element(control)
        wanted = _typed(value)
        try:
            await element.select_option(label=wanted)
        except Exception:
            await element.select_option(value=wanted)
        await self.settle()
        return ActionResult(True, content=f"chose '{wanted[:40]}' in {component_name(control)[:60]}")

    async def _point(self, control: dict[str, Any]) -> tuple[float, float] | ActionResult | None:
        return await self._aim(control)

    async def _type_into(self, control: dict[str, Any], text: str, way: str) -> bool:
        """Into the control, by a click or with Tab in keyboard-only mode; what was there selected and deleted; then the text
        inserted at once, as a paste does, or key by key. A date or time is typed part by part in the order the browser shows
        them. Gives whether the control had the focus, so the keys went to it and nowhere else."""
        kind = str((control.get('attributes') or {}).get('type') or '').lower()
        if self.keyboard_only:
            focused = await self._focus_by_keys(control)
        else:
            aimed = await self._aim(control)
            if isinstance(aimed, ActionResult):
                return False
            await self._press_at(control, *aimed)
            focused = await self._live_state(control, _HAS_FOCUS_JS) is True
        if not focused:
            return False
        if kind in ('date', 'time', 'datetime-local') and way == 'keys':
            text = segment_keys(kind, text, str(await self._page_eval('() => navigator.language') or 'en-US'))
        await self.page.keyboard.press('Meta+A' if self.engine == 'webkit' and _on_mac() else 'Control+A')
        await self.page.keyboard.press('Backspace')
        if way == 'insert':
            await self.page.keyboard.insert_text(text)
        elif text:
            await self.page.keyboard.type(text, delay=self.cursor.key_pause() * 1000)
        await asyncio.sleep(0.1)
        return True

    async def _fingerprint(self) -> str:
        """What an answer from the page changes: its address and text, the calls it made, its tabs, the files it handed over."""
        try:
            text = str(await self.page.evaluate(PAGE_TEXT_JS))
        except Exception:
            text = ''
        return f'{text}|{len(self.calls)}|{len(self.context.pages)}|{len(self.downloads)}'

    async def _upload(self, control: dict[str, Any] | None, value: str) -> ActionResult:
        files = [f for f in self.upload_files if not value or f.endswith(value)] or self.upload_files
        if not files:
            return ActionResult(False, error='no file in the agent\'s own folder to choose')
        async with self.page.expect_file_chooser(timeout=5000) as chooser:
            pressed = await self._press(control)
        if not pressed.succeeded:
            return pressed
        await (await chooser.value).set_files(files[:1])
        return await self._file_landed(control, files[0])

    async def _file_landed(self, control: dict[str, Any] | None, path: str) -> ActionResult:
        """Reads the file field back, as a person sees the file's name by it: no file in it is the tool missing, so the file is
        put straight into the field, as a file chooser does, and read again."""
        if await self._live_state(control, _FILES_JS) != 0:
            return ActionResult(True)
        with contextlib.suppress(Exception):
            await (await self._element(control)).set_input_files(path)
        if await self._live_state(control, _FILES_JS) not in (0, None):
            return ActionResult(True, content=f'{path}: put into the field directly')
        return ActionResult(False, refused=AUTOMATION_FAILED, deferred=True, error=f'the file did not land in {component_name(control or {})[:60]}')

    async def _shot(self, **options: Any) -> bytes:
        """The page as the site draws it: the agent's pointer, highlight and transcript hidden for the moment it is taken, so the
        LLM and the visual checks never see them."""
        if not (self.show_cursor or self.show_status_line):
            return await self.page.screenshot(**options)
        with contextlib.suppress(Exception):
            await self.page.evaluate(HIDE_OVERLAY_JS, True)
        try:
            return await self.page.screenshot(**options)
        finally:
            with contextlib.suppress(Exception):
                await self.page.evaluate(HIDE_OVERLAY_JS, False)

    async def screenshot(self) -> str | None:
        try:
            return base64.b64encode(await self._shot()).decode()
        except Exception:
            return None

    async def small_screenshot(self, width: int = 640) -> bytes | None:
        try:
            return await self._shot(type='jpeg', quality=55)
        except Exception:
            return None

    async def sign_out(self) -> None:
        # In the person's own browser only the site's cookies go: they stay signed in everywhere else
        await (self.context.clear_cookies(domain=urlsplit(self.page.url).hostname or '') if self.attached else self.context.clear_cookies())
        with contextlib.suppress(Exception):
            await self.page.evaluate('() => { localStorage.clear(); sessionStorage.clear(); }')

    async def storage_state(self) -> dict[str, Any] | None:
        """What the browser keeps for the site. In the person's own browser, only what belongs to the site under test, never
        their other sites' cookies."""
        try:
            state = await self.context.storage_state()
        except Exception:
            return None
        if not self.attached:
            return state
        host = urlsplit(self.page.url).hostname or ''
        mine = lambda domain: bool(host) and (host == domain.lstrip('.') or host.endswith('.' + domain.lstrip('.')))
        return {'cookies': [c for c in state.get('cookies') or [] if mine(c.get('domain') or '')],
                'origins': [o for o in state.get('origins') or [] if urlsplit(o.get('origin') or '').hostname == host]}

    async def session_state(self) -> str:
        state = await self.storage_state()
        if state is None:
            return ''
        cookies = sorted((c.get('name'), c.get('value')) for c in state.get('cookies') or [])
        return hashlib.sha1(json.dumps([cookies, state.get('origins') or []], sort_keys=True, default=str).encode()).hexdigest()

    async def close(self) -> None:
        if self.keep_session is not None and not self.attached:  # the person's own browser keeps its own session
            state = await self.storage_state()
            if state is not None:
                Path(self.keep_session).write_text(json.dumps(state), encoding='utf-8')
        if self.trace_path is not None:
            with contextlib.suppress(Exception):
                await self.context.tracing.stop(path=str(self.trace_path))
        # A browser the person had open is theirs: only the agent's own page is closed, never their browser
        ours = tuple(t.close for t in self.tabs) if self.attached else (self.context.close, getattr(self._browser, 'close', None))
        for closing in (*ours, getattr(self._playwright, 'stop', None)):
            if closing is not None:
                with contextlib.suppress(Exception):
                    await closing()

    # ------------------------------------------------------------------------------------------------ what the agents call

    async def current_url(self) -> str:
        return self.page.url

    async def settle(self, longest: float = 3.0) -> None:
        last, steady, waited = None, 0, 0.0
        while waited < longest:
            try:
                now = await self.page.evaluate(FINGERPRINT_JS)
            except Exception:
                await asyncio.sleep(0.3)
                waited += 0.3
                continue
            pending = any(c['status'] is None and time.time() - c['at'] < longest for c in self.calls)
            steady = steady + 1 if now == last and not pending else 0
            if steady >= 2:
                return
            last, waited = now, waited + 0.3
            await asyncio.sleep(0.3)

    async def place_refusal(self, start_url: str) -> str:
        """Why the browser must not stay where it is now, or ''. A stopped page load counts as where the action took it, as
        it does in Chrome's own error page; a single-page app's URL change is judged as a link to it."""
        stopped, self._stopped_load = self._stopped_load, ''
        if not stopped and await self.left_the_site(start_url):  # a stopped load leaves Chrome's error page, on no site
            return 'LEAVES_THE_SITE'
        url = stopped or self.page.url
        decision = self._judge_as_link(url, url)
        return '' if decision.decision == SafetyDecisionStatus.ALLOWED else decision.reason_code

    async def left_the_site(self, start_url: str) -> bool:
        return urlsplit(self.page.url).hostname != urlsplit(start_url).hostname

    async def response_body(self, call: dict[str, Any]) -> Any:
        response = self._responses.get(int(call['id'])) if str(call.get('id') or '').isdigit() else None
        if response is None or 'json' not in str(call.get('type')):
            return None
        try:
            return await response.json()
        except Exception:
            return None

    async def page_quality(self) -> dict[str, Any]:
        from qa_agents.learning_agent.understanding.page_quality import QUALITY_JS

        try:
            return json.loads(await self.page.evaluate(QUALITY_JS))
        except Exception:
            return {}

    # ------------------------------------------------------------------------------------------------ what the specialists read

    async def accessibility_violations(self) -> tuple[str, list[dict[str, Any]]]:
        from qa_agents.drivers.web_audit import AXE_RUN_JS, OWN_RULES_JS, SHOWN_PAGE_JS, axe_source, with_stricter

        if not await self.page.evaluate(SHOWN_PAGE_JS):
            return 'none', []  # an XML or JSON answer, or an empty one, shown by the browser: no page for a person to use
        if source := axe_source():
            try:
                if await self.page.evaluate('() => typeof window.axe') != 'object':
                    await self.page.add_script_tag(content=source)
                return 'axe-core', with_stricter(json.loads(await self.page.evaluate(AXE_RUN_JS)), json.loads(await self.page.evaluate(OWN_RULES_JS)))
            except Exception as e:
                self.gaps_seen.append((self.page.url, f'axe-core did not run, so the own checks were used: {e}'[:200]))
        return 'own checks', json.loads(await self.page.evaluate(OWN_RULES_JS))

    async def web_vitals(self) -> dict[str, Any]:
        """What this engine can measure: Firefox and WebKit report no layout shifts, so cls is absent there, never zero."""
        from qa_agents.drivers.web_audit import VITALS_JS

        try:
            await self.page.wait_for_load_state('load', timeout=15000)
            await asyncio.sleep(0.3)
            await self.page.keyboard.press('Tab')
            vitals = json.loads(await self.page.evaluate(VITALS_JS))
        except Exception:
            return {}
        if self.engine != 'chromium':
            vitals.pop('cls', None)
        return vitals

    async def broken_images(self) -> list[dict[str, str]] | None:
        from qa_agents.drivers.web_audit import BROKEN_IMAGES_JS

        try:
            return json.loads(await self.page.evaluate(BROKEN_IMAGES_JS))
        except Exception:
            return None

    async def screen_picture(self, width: int, height: int) -> tuple[bytes, list[list[int]]] | None:
        from qa_agents.drivers.web_audit import MASKS_JS

        before = self.page.viewport_size
        await self.page.set_viewport_size({'width': width, 'height': height})
        try:
            await self.page.evaluate('() => { window.scrollTo({top: 0, left: 0, behavior: "instant"}); return document.fonts ? document.fonts.ready.then(() => 1) : 1; }')
            await asyncio.sleep(0.4)
            masks = json.loads(await self.page.evaluate(MASKS_JS))
            shot = await self._shot()
        finally:
            if before:
                await self.page.set_viewport_size(before)
        return shot, masks

    async def security_surface(self) -> dict[str, Any]:
        from qa_agents.drivers.web_audit import LINK_TEXT_JS, SECURITY_JS

        try:
            surface = json.loads(await self.page.evaluate(SECURITY_JS))
        except Exception:
            return {}
        surface['headers'] = surface.get('headers') or dict(self.document_headers)
        cookies = await self.context.cookies(surface.get('url') or self.page.url)
        surface['cookies'] = [{'name': c.get('name'), 'httpOnly': bool(c.get('httpOnly')), 'secure': bool(c.get('secure')),
                               'sameSite': '' if c.get('sameSite') in (None, 'None') and not c.get('secure') else c.get('sameSite') or ''} for c in cookies]
        answers = []
        for link in surface.pop('links', []):
            if self._judge_as_link(link, surface.get('url') or self.page.url).decision == SafetyDecisionStatus.ALLOWED:
                try:
                    answers.append(json.loads(await self.page.evaluate(LINK_TEXT_JS, link)))
                except Exception:
                    continue
        surface['link_answers'] = answers
        return surface

    async def layout_facts(self) -> dict[str, Any]:
        """What the mobile and localization checks read of the open page: see web_layout.py."""
        from qa_agents.drivers.web_layout import LAYOUT_JS

        try:
            return json.loads(await self.page.evaluate(LAYOUT_JS))
        except Exception:
            return {}


def _on_mac() -> bool:
    import sys

    return sys.platform == 'darwin'


def _kind_of(control: dict[str, Any]) -> str:
    from qa_agents.learning_agent.browser_actions_kinds import action_kind

    return action_kind(control)


def _field_names(body: str | None) -> list[str]:
    if not body:
        return []
    try:
        data = json.loads(body)
        return sorted(data) if isinstance(data, dict) else []
    except ValueError:
        return sorted({k for k, _v in parse_qsl(body, keep_blank_values=True)})


def playwright_storage(storage_state: Any) -> dict[str, Any]:
    """A session saved by the other web driver, as Playwright reads it. Chrome writes a partitioned cookie's partitionKey as
    an object ({topLevelSite, hasCrossSiteAncestor}); Playwright wants the site as a string, and refuses the whole session
    otherwise."""
    state = storage_state if isinstance(storage_state, dict) else json.loads(Path(storage_state).read_text(encoding='utf-8'))
    cookies = []
    for cookie in state.get('cookies') or []:
        key = cookie.get('partitionKey')
        if isinstance(key, dict):
            cookie = {**cookie, 'partitionKey': key.get('topLevelSite')} if key.get('topLevelSite') else {k: v for k, v in cookie.items() if k != 'partitionKey'}
        cookies.append(cookie)
    # An origin saved with no localStorage list, as the other driver may write it, is refused by Playwright the same way
    origins = [{**o, 'localStorage': o.get('localStorage') or []} for o in state.get('origins') or [] if o.get('origin')]
    return {**state, 'cookies': cookies, 'origins': origins}


async def start_playwright_driver(url: str, gate: Any, *, browser: str | None = None, headless: bool = True, device: dict[str, Any] | None = None,
                                  locale: str | None = None, timezone: str | None = None, storage_state: Any = None, keep_session: Any = None,
                                  cdp_url: str | None = None, trace_path: Any = None, allow_forms: bool = False,
                                  upload_files: list[str] | None = None, downloads_path: Any = None, pace: str | None = None,
                                  agent: str = 'agent') -> PlaywrightWebDriver:
    """A browser of its own on the site: `browser` one of BROWSERS, or with none named the installed Chrome, else Edge, else the
    bundled Chromium. As `device` (width, height, dpr, touch, mobile, user_agent), in `locale` and `timezone` when given.

    `keep_session` is a session file: loaded when there, written back on close, so a login carries over to the next run.
    `cdp_url` drives a Chrome the person already has open (started with --remote-debugging-port) in a new tab of its own,
    which renders exactly as they see it; close() then closes only that tab. `trace_path` saves a Playwright trace on close.
    Its close() ends the browser."""
    from playwright.async_api import async_playwright

    if browser is not None and browser not in BROWSERS:
        raise ValueError(f'browser is one of {", ".join(BROWSERS)}')
    if keep_session is not None and storage_state is None and Path(keep_session).is_file():
        storage_state = keep_session
    playwright = await async_playwright().start()
    try:
        device = device or {}
        if cdp_url:
            launched = await playwright.chromium.connect_over_cdp(cdp_url)
            browser, context = browser or 'chrome', launched.contexts[0] if launched.contexts else await launched.new_context()
        else:
            launched, browser = await _launch(playwright, browser, headless)
            context = await launched.new_context(**_context_options(ENGINE_OF[browser], device, locale, timezone, storage_state))
        # Which elements get click listeners, noted as the page adds them (web_read.py); in the person's own browser only in the agent's tab
        if not cdp_url:
            await context.add_init_script(LISTENERS_JS)
        if trace_path is not None and not cdp_url:  # a trace of the person's browser would record their other tabs too
            await context.tracing.start(screenshots=True, snapshots=True)
        page = await context.new_page()
        if cdp_url:
            await page.add_init_script(LISTENERS_JS)
        driver = PlaywrightWebDriver(browser, context, page, gate, allow_forms=allow_forms, upload_files=upload_files,
                                     cursor=Cursor(pace or ('fast' if headless else 'human')), show_cursor=not headless, touch=bool(device.get('touch')))
        driver._playwright, driver._browser = playwright, None if cdp_url else launched
        driver.attached, driver.keep_session = bool(cdp_url), Path(keep_session) if keep_session is not None else None
        driver.trace_path = Path(trace_path) if trace_path is not None and not cdp_url else None
        driver.downloads_path = Path(downloads_path) if downloads_path is not None else None
        # A watched run says what it is doing, in the colour of the agent doing it; a headless one has no one to tell
        driver.agent, driver.show_status_line = agent, not headless
        await driver.guard_page_loads()
        return driver
    except BaseException:
        await playwright.stop()
        raise


async def _launch(playwright: Any, browser: str | None, headless: bool) -> tuple[Any, str]:
    """The browser asked for, or the first of REAL_FIRST that is installed, with the name it goes by."""
    errors = []
    for name in (browser,) if browser else REAL_FIRST:
        engine, channel = BROWSERS[name]
        try:
            return await getattr(playwright, engine).launch(headless=headless, **({'channel': channel} if channel else {})), name
        except Exception as e:
            errors.append(f'{name}: {str(e).splitlines()[0]}')
    raise RuntimeError('No browser started: ' + '; '.join(errors) + '. Install Chrome, or run: python -m playwright install chromium')


def _context_options(engine: str, device: dict[str, Any], locale: str | None, timezone: str | None, storage_state: Any) -> dict[str, Any]:
    options: dict[str, Any] = {'viewport': {'width': device.get('width', 1280), 'height': device.get('height', 800)},
                               'device_scale_factor': device.get('dpr', 1), 'has_touch': bool(device.get('touch')), 'accept_downloads': True}
    if device.get('mobile') and engine != 'firefox':  # Firefox has no mobile mode; its touch and size still apply
        options['is_mobile'] = True
    if device.get('user_agent'):
        options['user_agent'] = device['user_agent']
    if locale:
        options['locale'] = locale
    if timezone:
        options['timezone_id'] = timezone
    if storage_state:
        options['storage_state'] = playwright_storage(storage_state)
    return options
