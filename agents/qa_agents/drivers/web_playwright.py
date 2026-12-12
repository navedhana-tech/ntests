"""
A web driver over Playwright: the installed Chrome or Edge by default, so pages render as they do for a person, and Firefox
and WebKit, which the browser-use driver can't reach (docs/PLAYWRIGHT-MIGRATION.md). Same contract, same rules: every action passes the safety gate first; the
agent's own pointer moves along the same path (cursor.py) and presses through the page's input system (Playwright's mouse,
keyboard and touchscreen, which send the browser's own input events), never the computer's mouse or keyboard; a control
something else lies over is not pressed through; every page load is judged as a link before it happens.

One exception, said plainly: a native <select> opens a list the browser draws outside the page, which no page input reaches
in Firefox or WebKit, so a choice in one is made with Playwright's select_option, which sends the same input and change
events a person's choice does.

Web only. A device profile (viewport, pixel ratio, touch, mobile user agent) and a locale and time zone make it a phone, a
tablet, or a visitor from elsewhere.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from qa_agents.drivers.base import CONTROL_COVERED, CONTROL_NOT_READY, VALUE_DID_NOT_LAND, Action, ActionResult, Capabilities, Control, Driver, Screen, landed
from qa_agents.drivers.cursor import CURSOR_JS, Cursor
from qa_agents.exploration.safety import SafetyDecisionStatus

BROWSERS = {  # name: (Playwright engine, installed channel). 'chromium' is the bundled build in its new headless mode, not the headless shell
    'chromium': ('chromium', 'chromium'), 'chrome': ('chromium', 'chrome'), 'msedge': ('chromium', 'msedge'), 'edge': ('chromium', 'msedge'),
    'firefox': ('firefox', None), 'webkit': ('webkit', None),
}
ENGINE_OF = {name: engine for name, (engine, _channel) in BROWSERS.items()}
REAL_FIRST = ('chrome', 'msedge', 'chromium')  # with no browser named: the person's own Chrome, else Edge, else the bundled one
CALL_TYPES = ('xhr', 'fetch')
ACTIONS = {name: {'params': ['value'] if name in ('type', 'key', 'select', 'open', 'wait_for', 'upload', 'scroll', 'swipe') else [],
                  'needs_control': name in ('click', 'tap', 'type', 'clear', 'select', 'check', 'hover', 'long_press', 'upload')}
           for name in ('click', 'tap', 'type', 'clear', 'key', 'select', 'check', 'scroll', 'hover', 'long_press', 'swipe', 'back', 'upload',
                        'open', 'wait_for')}
FEATURES = ('network', 'console', 'dialogs', 'timings', 'downloads', 'uploads', 'agent_cursor', 'touch', 'locale')

# Every control a person could use, in reading order, with what the knowledge layer reads of each (the shape browser-use gives).
# The elements stay in the page in a list by index, so an action finds the one read, never a look-alike.
CONTROLS_JS = r"""() => {
    const pick = 'a[href],button,input:not([type=hidden]),select,textarea,summary,[role=button],[role=link],[role=checkbox],[role=radio],'
        + '[role=tab],[role=menuitem],[role=switch],[role=option],[role=combobox],[role=textbox],[role=searchbox],[contenteditable=""],'
        + '[contenteditable=true],[onclick],[tabindex]:not([tabindex="-1"])';
    const shown = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity || '1') > 0; };
    const keep = ['type', 'id', 'name', 'href', 'placeholder', 'aria-label', 'data-test', 'data-testid', 'role', 'title', 'alt', 'value',
                  'required', 'disabled', 'checked', 'readonly', 'aria-expanded', 'aria-haspopup', 'min', 'max', 'pattern', 'maxlength', 'accept'];
    const labelOf = e => {
        if (e.labels && e.labels.length) return [...e.labels].map(l => l.innerText).join(' ');
        const by = e.getAttribute('aria-labelledby');
        if (by) return by.split(/\s+/).map(i => (document.getElementById(i) || {}).innerText || '').join(' ');
        return '';
    };
    const list = [], out = [];
    for (const e of document.querySelectorAll(pick)) {
        if (!shown(e) || e.closest('[aria-hidden=true]') || e.id === '__ntests_agent_cursor') continue;
        const tag = e.tagName.toLowerCase(), attrs = {};
        for (const k of keep) if (e.hasAttribute(k)) attrs[k] = k === 'href' ? e.href : e.getAttribute(k);
        if (tag === 'input' && !attrs.type) attrs.type = 'text';
        const r = e.getBoundingClientRect();
        const text = (e.innerText || e.value || '').trim().replace(/\s+/g, ' ').slice(0, 200);
        const label = labelOf(e).trim().replace(/\s+/g, ' ');
        const name = (e.getAttribute('aria-label') || label || (tag === 'input' || tag === 'textarea' ? '' : text) || e.getAttribute('title')
                      || e.getAttribute('alt') || (e.querySelector('img[alt]') || {}).alt || e.getAttribute('placeholder') || '').trim().slice(0, 200);
        const record = {index: String(list.length), tag_name: tag, role: e.getAttribute('role') || '', ax_name: name, label, text_content: text,
                        attributes: attrs, value: 'value' in e && tag !== 'button' ? String(e.value) : '', bounds: [r.x, r.y, r.width, r.height],
                        states: {checked: !!e.checked, enabled: !e.disabled, required: !!e.required, focused: document.activeElement === e}};
        if (e.form) record.form_id = e.form.id || ('form' + [...document.forms].indexOf(e.form));
        if (tag === 'select') record.options = [...e.options].map(o => o.text.trim()).slice(0, 50);
        list.push(e);
        out.push(record);
    }
    window.__ntqControls = list;
    const texts = [...document.querySelectorAll('h1,h2,h3,h4,p,li,td,th,label,[role=alert],[role=status]')].filter(shown).slice(0, 300)
        .map(e => ({tag: e.tagName.toLowerCase(), text: (e.innerText || '').trim().slice(0, 300)})).filter(t => t.text);
    return JSON.stringify({controls: out, texts, text: document.body ? document.body.innerText.slice(0, 20000) : '', title: document.title,
                           dialog: !!document.querySelector('dialog[open],[role=dialog]:not([aria-hidden=true]),[aria-modal=true]')});
}"""
# Where control `i` is now, scrolled into view, and whether a press at its centre would reach it or something lying over it
WHERE_JS = r"""(i) => {
    const e = (window.__ntqControls || [])[i];
    if (!e || !e.isConnected) return null;
    e.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});  // instant: a page's smooth scrolling would move it after it is read
    const r = e.getBoundingClientRect();
    const x = r.x + r.width / 2, y = r.y + r.height / 2;
    const top = document.elementFromPoint(x, y);
    const reaches = !!top && (top === e || e.contains(top) || top.contains(e) || (top.closest && top.closest('label') && top.closest('label').control === e));
    return {x: r.x, y: r.y, w: r.width, h: r.height, reaches, over: top && !reaches ? (top.innerText || top.tagName).trim().slice(0, 60) : '',
            disabled: !!e.disabled, value: 'value' in e ? String(e.value) : '', checked: !!e.checked, tag: e.tagName.toLowerCase()};
}"""
FINGERPRINT_JS = '() => { const t = document.body ? document.body.innerText : ""; let h = 0; for (let i = 0; i < t.length; i++) h = (h * 31 + t.charCodeAt(i)) | 0; return t.length + ":" + h; }'


class PlaywrightWebDriver(Driver):
    platform = 'web'

    def __init__(self, browser_name: str, context: Any, page: Any, gate: Any, *, allow_forms: bool = False, upload_files: list[str] | None = None,
                 cursor: Cursor | None = None, show_cursor: bool = False, touch: bool = False):
        self.browser_name, self.engine = browser_name, ENGINE_OF.get(browser_name, browser_name)
        self.context, self.page, self.safety_gate = context, page, gate
        self.allow_forms, self.upload_files = allow_forms, list(upload_files or [])
        self.cursor, self.show_cursor, self.touch = cursor or Cursor('fast'), show_cursor, touch
        self.calls: list[dict[str, Any]] = []
        self.errors_seen: list[str] = []
        self.dialogs: list[str] = []
        self.downloads: list[str] = []
        self.gaps_seen: list[tuple[str, str]] = []
        self.seconds: dict[str, float] = {}
        self.document_headers: dict[str, str] = {}
        self.document_status: int | None = None
        self._responses: dict[int, Any] = {}
        self._pending: set[Any] = set()
        self._playwright: Any = None
        self._browser: Any = None
        self.keep_session: Path | None = None  # the session file written back on close, so a login carries over to the next run
        self.trace_path: Path | None = None  # where the run's trace is saved on close, for Playwright's trace viewer
        self.attached = False  # driving a browser the person already had open (cdp_url)
        self._watch(page)

    # ------------------------------------------------------------------------------------------------ what the page reports

    def _watch(self, page: Any) -> None:
        page.on('request', self._on_request)
        page.on('response', self._on_response)
        page.on('pageerror', lambda e: self._error(f'JavaScript error: {e}'))
        page.on('requestfailed', lambda r: self._error(f'Request failed: {r.method} {r.url} ({r.failure})') if r.resource_type in CALL_TYPES else None)
        page.on('dialog', self._on_dialog)
        page.on('download', lambda d: self.downloads.append(d.suggested_filename))

    def _error(self, text: str) -> None:
        self.errors_seen = [*self.errors_seen[-49:], text[:300]]

    def _on_request(self, request: Any) -> None:
        method = request.method.upper()
        if request.resource_type not in CALL_TYPES and not (request.resource_type == 'document' and method != 'GET'):
            return
        body = request.post_data
        call = {'method': method, 'url': request.url, 'fields': _field_names(body), 'status': None, 'id': str(id(request)), 'at': time.time(),
                'body': body, 'sent_as': request.headers.get('content-type', '')}
        self.calls = [*self.calls[-99:], call]

    def _on_response(self, response: Any) -> None:
        request = response.request
        if request.resource_type == 'document' and request.frame == self.page.main_frame:
            self.document_headers, self.document_status = dict(response.headers), response.status
        call = next((c for c in reversed(self.calls) if c['id'] == str(id(request))), None)
        if call is not None:
            call['status'], call['type'] = response.status, response.headers.get('content-type', '')
            self._responses[int(call['id'])] = response
            self._responses = dict(list(self._responses.items())[-100:])

    def _on_dialog(self, dialog: Any) -> None:
        accept = self.answer_dialog(dialog.type, dialog.message)
        task = asyncio.ensure_future(dialog.accept() if accept else dialog.dismiss())
        self._pending.add(task)  # held until done: the loop only keeps a weak reference
        task.add_done_callback(self._pending.discard)

    async def guard_page_loads(self) -> None:
        """Every page load is judged as a link before it happens, whatever started it: a click, a script, a redirect, a new tab."""

        async def judge(route: Any) -> None:
            request = route.request
            if request.is_navigation_request() and request.frame == request.frame.page.main_frame:
                decision = self._judge_as_link(request.url, self.page.url or request.url)
                if decision.decision != SafetyDecisionStatus.ALLOWED:
                    self._error(f'Page load stopped: {request.url} ({decision.reason_code})')
                    await route.abort('blockedbyclient')
                    return
            await route.continue_()

        if self.attached:  # the person's browser: only the agent's own tab and the tabs it opens are guarded and followed
            await self.page.route('**/*', judge)
            self.page.on('popup', self._new_tab)
        else:
            await self.context.route('**/*', judge)
            self.context.on('page', self._new_tab)

    def _new_tab(self, page: Any) -> None:
        """A new tab opens as the one the agent works in, as a person's eyes follow it; the gate already judged its address."""
        self.page = page
        self._watch(page)
        if self.attached:
            page.on('popup', self._new_tab)

    # ------------------------------------------------------------------------------------------------ the contract

    def capabilities(self) -> Capabilities:
        return Capabilities(dict(ACTIONS), FEATURES)

    def signals(self) -> dict[str, Any]:
        return {'network': list(self.calls), 'console': list(self.errors_seen), 'dialogs': list(self.dialogs), 'timings': dict(self.seconds)}

    async def open(self, target: str) -> ActionResult:
        refusal = await self.gate(Action('open', None, target, self.page.url or target))
        if refusal is not None:
            return refusal
        return await self._open(target)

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
        try:
            read = json.loads(await self.page.evaluate(CONTROLS_JS))
        except Exception:
            await asyncio.sleep(0.5)  # the page was between documents
            read = json.loads(await self.page.evaluate(CONTROLS_JS))
        controls = [Control.from_dict(record) for record in read['controls']]
        for control, record in zip(controls, read['controls'], strict=False):
            control.bounds = tuple(record['bounds'])
        since = self._load_started()
        details = {'texts': read['texts'], 'dialog_open': read['dialog'], 'errors': list(self.errors_seen), 'downloads': list(self.downloads),
                   'api_calls': [{k: v for k, v in c.items() if k not in ('body', 'id')} for c in self.calls if c['at'] >= since]}
        return Screen(self.page.url, read['title'], read['text'], controls, details=details)

    def _load_started(self) -> float:
        return self.seconds.get('page_since', 0.0)

    async def _act(self, action: Action) -> ActionResult:
        kind = action.kind
        if action.as_the_control_takes and action.target is not None:
            kind = {'input': 'type', 'select_dropdown': 'select'}.get(_kind_of(action.target), 'click')
        try:
            if kind in ('click', 'tap', 'check', 'long_press'):
                return await self._press(action.target, long=kind == 'long_press')
            if kind == 'type':
                return await self._type(action.target, action.value)
            if kind == 'clear':
                return await self._type(action.target, '')
            if kind == 'select':
                return await self._select(action.target, action.value)
            if kind == 'hover':
                where = await self._where(action.target)
                if where is None:
                    return ActionResult(False, error=CONTROL_NOT_READY)
                await self._move(where['x'] + where['w'] / 2, where['y'] + where['h'] / 2)
                return ActionResult(True)
            if kind == 'key':
                await self.page.keyboard.press(action.value or 'Enter')
                await self.settle()
                return ActionResult(True)
            if kind in ('scroll', 'swipe'):
                await self.page.mouse.wheel(0, float(action.value or 600))
                await asyncio.sleep(0.2)
                return ActionResult(True)
            if kind == 'back':
                await self.page.go_back(wait_until='load')
                return ActionResult(True)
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

    async def _where(self, control: dict[str, Any] | None) -> dict[str, Any] | None:
        if not control or control.get('index') in (None, ''):
            return None
        return await self.page.evaluate(WHERE_JS, int(control['index']))

    async def _move(self, x: float, y: float) -> None:
        for px, py in self.cursor.path(x, y):
            await self.page.mouse.move(px, py)
            if self.show_cursor:
                await self.page.evaluate(f'([x, y]) => ({CURSOR_JS})(x, y, false)', [px, py])
            if pause := self.cursor.step_pause():
                await asyncio.sleep(pause)
        self.cursor.arrived(x, y)

    async def _press(self, control: dict[str, Any] | None, long: bool = False) -> ActionResult:
        where = await self._where(control)
        if where is None:
            return ActionResult(False, error=CONTROL_NOT_READY)
        if where['disabled']:
            return ActionResult(False, error=f'{CONTROL_NOT_READY}: it is disabled')
        if not where['reaches']:
            return ActionResult(False, error=f"{CONTROL_COVERED}: {where['over'] or 'something'} lies over it")
        fx, fy = self.cursor.aim()
        x, y = where['x'] + fx * where['w'], where['y'] + fy * where['h']
        self.seconds['page_since'] = time.time()
        if self.touch:
            self.cursor.arrived(x, y)
            await self.page.touchscreen.tap(x, y)
        else:
            await self._move(x, y)
            if pause := self.cursor.settle_pause():
                await asyncio.sleep(pause)
            await self.page.mouse.down()
            await asyncio.sleep(0.6 if long else 0.02)
            await self.page.mouse.up()
        await self.settle()
        return ActionResult(True)

    async def _type(self, control: dict[str, Any] | None, value: str) -> ActionResult:
        pressed = await self._press(control)
        if not pressed.succeeded:
            return pressed
        await self.page.keyboard.press('Meta+A' if self.engine == 'webkit' and _on_mac() else 'Control+A')
        await self.page.keyboard.press('Backspace')
        if value:
            await self.page.keyboard.type(value, delay=self.cursor.key_pause() * 1000)
        where = await self._where(control)
        if where is not None and where['tag'] in ('input', 'textarea') and not landed(value, where['value']):
            return ActionResult(False, error=VALUE_DID_NOT_LAND)
        return ActionResult(True)

    async def _select(self, control: dict[str, Any] | None, value: str) -> ActionResult:
        where = await self._where(control)
        if where is None:
            return ActionResult(False, error=CONTROL_NOT_READY)
        await self._move(where['x'] + where['w'] / 2, where['y'] + where['h'] / 2)
        handle = await self.page.evaluate_handle('(i) => window.__ntqControls[i]', int((control or {})['index']))
        element = handle.as_element()
        try:
            await element.select_option(label=value)
        except Exception:
            await element.select_option(value=value)
        await self.settle()
        return ActionResult(True)

    async def _upload(self, control: dict[str, Any] | None, value: str) -> ActionResult:
        files = [f for f in self.upload_files if not value or f.endswith(value)] or self.upload_files
        if not files:
            return ActionResult(False, error='no file in the agent\'s own folder to choose')
        async with self.page.expect_file_chooser(timeout=5000) as chooser:
            pressed = await self._press(control)
        if not pressed.succeeded:
            return pressed
        await (await chooser.value).set_files(files[:1])
        return ActionResult(True)

    async def screenshot(self) -> str | None:
        try:
            return base64.b64encode(await self.page.screenshot()).decode()
        except Exception:
            return None

    async def small_screenshot(self, width: int = 640) -> bytes | None:
        try:
            return await self.page.screenshot(type='jpeg', quality=55)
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
        ours = (self.page.close,) if self.attached else (self.context.close, getattr(self._browser, 'close', None))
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

    async def left_the_site(self, start_url: str) -> bool:
        return urlsplit(self.page.url).hostname != urlsplit(start_url).hostname

    async def control_state(self, control: dict[str, Any]) -> dict[str, Any] | None:
        where = await self._where(control)
        return None if where is None else {'value': where['value'], 'checked': where['checked'], 'disabled': where['disabled']}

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
            shot = await self.page.screenshot()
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
                                  upload_files: list[str] | None = None, downloads_path: Any = None, pace: str | None = None) -> PlaywrightWebDriver:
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
        if trace_path is not None and not cdp_url:  # a trace of the person's browser would record their other tabs too
            await context.tracing.start(screenshots=True, snapshots=True)
        page = await context.new_page()
        driver = PlaywrightWebDriver(browser, context, page, gate, allow_forms=allow_forms, upload_files=upload_files,
                                     cursor=Cursor(pace or ('fast' if headless else 'human')), show_cursor=not headless, touch=bool(device.get('touch')))
        driver._playwright, driver._browser = playwright, None if cdp_url else launched
        driver.attached, driver.keep_session = bool(cdp_url), Path(keep_session) if keep_session is not None else None
        driver.trace_path = Path(trace_path) if trace_path is not None and not cdp_url else None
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
