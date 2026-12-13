"""What both web drivers check on the page before and after acting, and the page scripts they check it with: is the control
ready and reachable, is something covering it (and can that be closed, as a person closes a cookie banner), are the fields
its form sends filled in, what the browser or the page says is wrong with them. Each driver gives three primitives:
`_live_state` (a script run on the control's element), `_page_eval` (a script run in the page) and `_press_at` (the
agent's pointer pressing a point of the page)."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
from typing import Any

from qa_agents.drivers.base import AUTOMATION_FAILED, CONTROL_COVERED, CONTROL_NOT_READY, NOT_BY_KEYBOARD, REQUIRED_FIELDS_EMPTY, VALUE_DID_NOT_LAND, ActionResult, landed
from qa_agents.drivers.cursor import TRANSCRIPT_JS, color_of
from qa_agents.exploration.safety import SafetyDecisionStatus
from qa_agents.knowledge.memory_graph import component_id, component_name
from qa_agents.learning_agent.browser_actions_kinds import action_kind
from qa_agents.learning_agent.task_groups import fields_for, is_submit_type

READY_LOOKS = 6
READY_WAIT_SECONDS = 0.5
LONG_PRESS_SECONDS = 0.8  # held longer than a click, as a touch screen's press-and-hold
DRAG_STEPS = 8  # mouse moves between press and release: sortable lists react to movement, not to a jump
MAX_SCROLL_ROUNDS = 8  # an endless feed would otherwise never finish
MAX_SCROLL_TO_END_ROUNDS = 40  # when asked to reach the end of one
# The page's address and text, with a same-site frame's text too, as a form in a frame answers there: what a key's answer changes
PAGE_TEXT_JS = ('() => { const t = [document.body, ...[...document.querySelectorAll("iframe")]'
                '.map(f => { try { return f.contentDocument && f.contentDocument.body; } catch (e) { return null; } })]'
                '.filter(Boolean).map(b => b.innerText).join(" "); return location.href + "|" + t.length + ":" + t.slice(0, 400); }')
MAX_TABS = 80  # Tab presses to reach a control before it counts as out of the keyboard's reach
_FORM_WAITS_JS = 'function() { return !!this.form && !this.form.checkValidity(); }'  # a send button whose form isn't filled in yet
_VISIBLE_CONTROLS_JS = ('() => [...document.querySelectorAll("button,a[href],input,select,textarea,[role=option],[role=gridcell],[role=menuitem]")]'
                        '.filter(e => { const b = e.getBoundingClientRect(); return b.width > 0 && b.height > 0; }).length')
_TICKED_JS = 'function() { return String(this.checked) + this.getAttribute("aria-checked"); }'
_LIVE_STATE_JS = """function() {
    const box = this.getBoundingClientRect(), style = getComputedStyle(this);
    return {
        value: this.isContentEditable ? this.innerText : (this.value ?? ''),
        chosen: this.selectedOptions ? [...this.selectedOptions].map(o => o.text.trim()).join(', ') : '',
        files: this.files ? this.files.length : null,
        read_only: !!this.readOnly,
        visible: box.width > 0 && box.height > 0 && style.visibility !== 'hidden' && style.display !== 'none',
        // A pager's "Previous" on the first page is often switched off by its holder's class or aria, not the disabled property
        enabled: !this.disabled && !this.closest('[aria-disabled=true],.disabled'),
        required: !!this.required || this.getAttribute('aria-required') === 'true',
        page_loaded: document.readyState === 'complete',
        problem: problem(this),
    };
    // HTML's own validity, and aria-invalid, say a field was refused in any language. :user-invalid only holds after a submit
    // attempt or an edit, so a form that cleared itself after succeeding doesn't count as refused
    function problem(field) {
        let invalid = field.getAttribute('aria-invalid') === 'true';
        try { invalid = invalid || field.matches(':user-invalid'); } catch (e) {}
        if (!invalid) return '';
        const ids = [field.getAttribute('aria-errormessage'), field.getAttribute('aria-describedby')].join(' ').split(/\\s+/).filter(Boolean);
        const said = ids.map(id => (field.ownerDocument.getElementById(id)?.innerText || '').trim()).filter(Boolean).join(' ');
        return (field.validationMessage || said || `${(field.labels?.[0]?.innerText || field.name || 'A field').trim()} was marked invalid`).slice(0, 200);
    }
}"""
# Outside <body> and letting clicks through, so it isn't read as the site's text and can't get in the way of a click
# The text in a field's own box: the largest container holding this one field and no other, which is where a site puts that
# field's label and its error, plus what aria-describedby and aria-errormessage point to. Structure only, so any language
_AROUND_FIELD_JS = """function() {
    const document = this.ownerDocument;  // its own frame's
    const fields = 'input:not([type=hidden]),select,textarea';
    let box = this;
    // A box holding the form's button is the whole form: in a one-field form, like "Forgot password", climbing to it made the
    // form's own reply ("A new password was sent") read as that field refused
    const buttons = 'button,input[type=submit],input[type=button],input[type=image],[role=button]';
    while (box.parentElement && box.parentElement !== document.body && box.parentElement.querySelectorAll(fields).length === 1
           && !box.parentElement.querySelector(buttons)) box = box.parentElement;
    const ids = [this.getAttribute('aria-errormessage'), this.getAttribute('aria-describedby')].join(' ').split(/\\s+/).filter(Boolean);
    const linked = ids.map(id => (document.getElementById(id)?.innerText || '').trim()).filter(Boolean);
    return [box.innerText || '', ...linked].join('\\n');
}"""
# What a person's click would land on: the control brought into view, then whatever is at its centre. A cookie banner, a
# spinner or a dialog over it takes the click instead, and browser-use reported that as a click that worked, so the agent
# learned "does nothing" about a control it never reached. Its own label, as for a styled checkbox, or an ancestor (the point
# fell on padding) counts as the control. Shadow roots are looked into, as elementFromPoint stops at their host
# Items of a composite widget, moved among with the arrow keys (ARIA Authoring Practices), not with Tab
ARROW_KEY_ROLES = ('option', 'menuitem', 'menuitemradio', 'menuitemcheckbox', 'treeitem', 'gridcell', 'tab')

_HIT_TEST_JS = """function() {
    const document = this.ownerDocument, innerWidth = document.defaultView.innerWidth, innerHeight = document.defaultView.innerHeight;  // its own frame's
    const inside = (box) => box.bottom > 0 && box.top < innerHeight && box.right > 0 && box.left < innerWidth;
    if (!inside(this.getBoundingClientRect())) this.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
    const box = this.getBoundingClientRect();
    if (box.width === 0 || box.height === 0) return {in_view: false, covered_by: ''};
    const x = Math.min(Math.max(box.left + box.width / 2, 0), innerWidth - 1);
    const y = Math.min(Math.max(box.top + box.height / 2, 0), innerHeight - 1);
    let hit = document.elementFromPoint(x, y);
    while (hit && hit.shadowRoot) {
        const deeper = hit.shadowRoot.elementFromPoint(x, y);
        if (!deeper || deeper === hit) break;
        hit = deeper;
    }
    const within = (node, holder) => { for (let n = node; n; n = n.parentNode || n.host) if (n === holder) return true; return false; };
    const own = !hit || within(hit, this) || within(this, hit) || [...(this.labels || [])].some(label => within(hit, label));
    if (own) return {in_view: inside(box), covered_by: ''};
    // Named by the outermost thing laid over the page that holds it: "the cookie banner", not one span in it
    let cover = hit;
    for (let n = hit; n && n !== document.body; n = n.parentElement) {
        const position = getComputedStyle(n).position;
        if (position === 'fixed' || position === 'sticky' || n.getAttribute('role') === 'dialog' || n.tagName === 'DIALOG') cover = n;
    }
    const name = cover.tagName.toLowerCase() + (cover.id ? '#' + cover.id : '') + (typeof cover.className === 'string' && cover.className.trim() ? '.' + cover.className.trim().split(/\\s+/)[0] : '');
    const text = (cover.innerText || cover.getAttribute('aria-label') || '').trim().replace(/\\s+/g, ' ').slice(0, 60);
    return {in_view: inside(box), covered_by: text ? `${name} "${text}"` : name};
}"""
# The way out of what covers a control, as a person closes a cookie banner or a notice first: a button inside the cover that
# accepts, closes or dismisses it. Named by a close label, the × sign, or the usual words; nothing else in it is pressed
_COVER_WAY_OUT_JS = r"""function() {
    const document = this.ownerDocument, innerWidth = document.defaultView.innerWidth, innerHeight = document.defaultView.innerHeight;  // its own frame's
    const box = this.getBoundingClientRect();
    const x = Math.min(Math.max(box.left + box.width / 2, 0), innerWidth - 1), y = Math.min(Math.max(box.top + box.height / 2, 0), innerHeight - 1);
    let cover = document.elementFromPoint(x, y);
    if (!cover || cover === this || this.contains(cover)) return null;
    for (let n = cover; n && n !== document.body; n = n.parentElement) {
        const position = getComputedStyle(n).position;
        if (position === 'fixed' || position === 'sticky' || n.getAttribute('role') === 'dialog' || n.tagName === 'DIALOG') cover = n;
    }
    const words = /^(accept( all)?( cookies)?|agree|i agree|allow( all)?|ok(ay)?|got it|close|dismiss|continue|no thanks|reject( all)?|×|✕|x)$/i;
    const name = b => (b.getAttribute('aria-label') || b.innerText || b.value || b.title || '').trim().replace(/\s+/g, ' ');
    const ways = [...cover.querySelectorAll('button,[role=button],input[type=button],a:not([href]),a[href="#"]')]
        .filter(b => b.getClientRects().length && (words.test(name(b)) || /close|dismiss/i.test(b.getAttribute('aria-label') || '')));
    if (!ways.length) return null;
    const way = ways[0], r = way.getBoundingClientRect();
    return {label: name(way).slice(0, 60), x: r.left + r.width / 2, y: r.top + r.height / 2};
}"""
# Whether the focus is on this element, also inside a shadow root or where the element only holds the focused one
_HAS_FOCUS_JS = """function() {
    let active = this.ownerDocument.activeElement;  // its own frame's: the page's own is the iframe holding it
    while (active && active.shadowRoot && active.shadowRoot.activeElement) active = active.shadowRoot.activeElement;
    return !!active && (active === this || this.contains(active));
}"""
_FILES_JS = 'function() { return this.files ? this.files.length : -1; }'
# Where in the control a person's pointer would press: the share of its box asked for if that point is the control's own,
# else another point in it. A control with no box of its own, like a styled checkbox, is pressed through its label. A
# point another element lies on, like a see-through layer, is never pressed: the cover is named instead
_AIM_JS = """function(fx, fy) {
    const document = this.ownerDocument, innerWidth = document.defaultView.innerWidth, innerHeight = document.defaultView.innerHeight;  // its own frame's
    let el = this, box = this.getBoundingClientRect(), via = '';
    if ((box.width === 0 || box.height === 0) && this.labels) {
        const label = [...this.labels].find(l => l.getClientRects().length);
        if (label) { el = label; box = label.getBoundingClientRect(); via = 'label'; }
    }
    if (box.width === 0 || box.height === 0) return {ok: false, covered_by: ''};
    const within = (node, holder) => { for (let n = node; n; n = n.parentNode || n.host) if (n === holder) return true; return false; };
    const hitAt = (x, y) => {
        let hit = document.elementFromPoint(x, y);
        while (hit && hit.shadowRoot) { const deeper = hit.shadowRoot.elementFromPoint(x, y); if (!deeper || deeper === hit) break; hit = deeper; }
        return hit;
    };
    const own = hit => !!hit && (within(hit, el) || within(hit, this) || within(el, hit) || [...(this.labels || [])].some(l => within(hit, l)));
    let first = null;
    for (const [a, b] of [[fx, fy], [0.5, 0.5], [0.3, 0.5], [0.7, 0.5], [0.5, 0.3], [0.5, 0.7]]) {
        const x = box.left + a * box.width, y = box.top + b * box.height;
        if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) continue;
        const hit = hitAt(x, y);
        if (own(hit)) return {ok: true, fx: a, fy: b, via};
        first = first || hit;
    }
    if (!first) return {ok: false, covered_by: '', out_of_view: true};
    let cover = first;
    for (let n = first; n && n !== document.body; n = n.parentElement) {
        const position = getComputedStyle(n).position;
        if (position === 'fixed' || position === 'sticky' || n.getAttribute('role') === 'dialog' || n.tagName === 'DIALOG') cover = n;
    }
    const name = cover.tagName.toLowerCase() + (cover.id ? '#' + cover.id : '') + (typeof cover.className === 'string' && cover.className.trim() ? '.' + cover.className.trim().split(/\\s+/)[0] : '');
    const text = (cover.innerText || cover.getAttribute('aria-label') || '').trim().replace(/\\s+/g, ' ').slice(0, 60);
    return {ok: false, covered_by: text ? `${name} "${text}"` : name, via};
}"""
_LABEL_JS = 'function() { return [...(this.labels || [])].find(l => l.getClientRects().length) || null; }'
# The option a choice names, by its text or value, and which is chosen now: a choice is made with the keys, as a person does
_OPTION_JS = """function(wanted) {
    const norm = t => String(t || '').toLowerCase().replace(/[^\\p{L}\\p{N}]+/gu, '');
    const w = norm(wanted), options = [...this.options];
    let i = options.findIndex(o => norm(o.text) === w || norm(o.value) === w);
    if (i < 0) i = options.findIndex(o => w && (norm(o.text).startsWith(w) || norm(o.text).includes(w)));
    return {wanted: i, now: this.selectedIndex, disabled: i >= 0 && options[i].disabled};
}"""


def _cropped(png: bytes, left: float, top: float, width: float, height: float) -> bytes:
    """The part of a screenshot where an element is, so a vision model looks at it alone. The whole picture without Pillow."""
    try:
        from PIL import Image

        image = Image.open(io.BytesIO(png))
        out = io.BytesIO()
        image.crop((int(left), int(top), int(left + width), int(top + height))).save(out, 'PNG')
        return out.getvalue()
    except Exception:
        return png


def segment_keys(kind: str, value: str, language: str = 'en-US') -> str:
    """The keys for an ISO date or time in a date or time field, part by part in the order the browser shows them."""
    us = language.lower() in ('en-us', 'en')
    if kind == 'datetime-local':
        date, _, time_part = value.partition('T')
    else:
        date, time_part = (value, '') if kind == 'date' else ('', value)
    typed = ''
    if date:
        parts = date.split('-')
        if len(parts) != 3:
            return value
        year, month, day = parts
        typed += (month + day if us else day + month) + year
    if time_part:
        hour, _, minute = time_part[:5].partition(':')
        if not (hour.isdigit() and minute.isdigit()):
            return value
        typed += f"{(int(hour) % 12) or 12:02d}{minute}{'P' if int(hour) >= 12 else 'A'}" if us else hour + minute
    return typed


def _typed(value: str) -> str:
    """The text a value puts in a field: itself, or the text of a JSON object of parameters."""
    if value.startswith('{'):
        try:
            parsed = json.loads(value)
            return str(parsed.get('text', '')) if isinstance(parsed, dict) else value
        except ValueError:
            pass
    return value


TRANSCRIPT_LINES = 5  # the agent's last lines on the page: enough to follow, little enough to keep the site in view
ACTION_WORDS = {
    'long_press': 'Pressing and holding',
    'scroll_to_end': 'Scrolling to the end of',
    'click': 'Clicking',
    'input': 'Typing into',
    'select_dropdown': 'Choosing in',
    'hover': 'Pointing at',
    'drag': 'Dragging',
    'double_click': 'Double-clicking',
    'right_click': 'Right-clicking',
}


class WebChecks:
    """The checks, built on each driver's three primitives."""

    status = ''
    show_status_line = False
    agent = 'agent'  # which agent drives this browser: its name and colour on the page (cursor.AGENT_COLORS)
    transcript: list[tuple[str, str, str]] = []  # noqa: RUF012 - replaced, never changed in place. The last lines said: agent, colour, words
    flow_intent = 'normal'
    controls: list[dict[str, Any]] = []  # noqa: RUF012 - replaced, never changed in place
    safety_gate: Any = None
    dialogs: list[str] = []  # noqa: RUF012 - replaced, never changed in place
    # What the driver these checks are mixed into has (drivers/base.py, web_playwright.py)
    left_empty: set[str]
    on_check: Any
    perform: Any
    _judge_as_link: Any

    async def _live_state(self, control: dict[str, Any] | None, script: str = _LIVE_STATE_JS, *args: Any) -> Any:
        """What the element really holds right now, from a `function() { this... }` script. None if it can't be read."""
        raise NotImplementedError

    async def _page_eval(self, script: str, *args: Any) -> Any:
        raise NotImplementedError

    async def _press_at(self, control: dict[str, Any], x: float, y: float) -> bool:
        """The pointer goes to (x, y) in the control's own document and presses there. False if it can't."""
        raise NotImplementedError

    async def control_state(self, control: dict[str, Any]) -> dict[str, Any] | None:
        return await self._live_state(control)

    async def show_status(self, message: str) -> None:
        """One short line in the browser saying what's happening. Names of fields only, never what's typed. It can never stop a run."""
        self.status = message[:150]
        if self.status and (not self.transcript or self.transcript[-1][2] != self.status):
            self.transcript = [*self.transcript[-(TRANSCRIPT_LINES - 1):], (self.agent, color_of(self.agent), self.status)]
        await self._draw_status(self.status)

    async def _draw_status(self, message: str) -> None:
        """The transcript drawn again, as a new page has lost it; hidden while `message` is empty, as for a screenshot."""
        if not self.show_status_line:
            return
        with contextlib.suppress(Exception):  # a page in the middle of loading has none for a moment
            await self._page_eval(TRANSCRIPT_JS, [list(line) for line in self.transcript], not message)

    async def _precondition_refusal(self, control: dict[str, Any], sending: bool = True) -> ActionResult | None:
        """The one place every use of a control passes, whoever planned it: the LLM, the agent's rules, or a replay. Pointing at a
        submit button or dragging it sends nothing, so only an action that may send (sending) waits for the form's fields."""
        check = await self.check_before_action(control)
        # Empty fields come first: many forms keep their submit button disabled until the fields are filled
        # A normal flow means to succeed, as a person filling the form in would, so every empty field is filled, not only those the
        # site marks required: many sites check some fields, like a password, only in their own script
        if (
            sending
            and check['submit_type']
            and self.flow_intent == 'normal'
            and (check['empty_fields'] or set(check['blank_fields']) - self.left_empty)
        ):
            wanted = set(check['empty_fields']) | (set(check['blank_fields']) - self.left_empty)
            missing = [f for f in fields_for(control, self.controls) if component_name(f) in wanted]
            return ActionResult(False, refused=REQUIRED_FIELDS_EMPTY, deferred=True, missing=missing, required=list(check['empty_fields']))
        for _ in range(READY_LOOKS):
            if check['page_ready'] and check['control_ready']:
                break
            await self.show_status(f"Waiting for {check['control'][:60]} to be ready")
            await asyncio.sleep(READY_WAIT_SECONDS)
            check = await self.check_before_action(control)
        else:
            if check.get('covered_by'):
                return ActionResult(False, refused=CONTROL_COVERED, deferred=True, error=f"covered by {check['covered_by']}"[:200])
            return ActionResult(False, refused=CONTROL_NOT_READY, deferred=True)
        self.on_check(check)  # written only for what actually goes ahead, so the score reports what the agent did
        return None

    async def field_problems(self, button: dict[str, Any]) -> list[str]:
        """What the browser or the page says is wrong with the fields this button sends. Errors, known without asking anyone."""
        problems = []
        for field in fields_for(button, self.controls):
            state = await self._live_state(field)
            if state and state['visible'] and state.get('problem') and state['problem'] not in problems:
                problems.append(state['problem'])
        return problems

    async def text_around_fields(self, button: dict[str, Any]) -> list[tuple[dict[str, Any], str]]:
        """Each field this button sends, with the text in its own box, so a reply like "Only numbers are allowed" can be tied to it."""
        around = []
        for field in fields_for(button, self.controls):
            text = await self._live_state(field, _AROUND_FIELD_JS)
            if isinstance(text, str) and text.strip():
                around.append((field, text))
        return around

    async def _focused_field_is_empty(self) -> bool:
        try:
            answer = await self._page_eval("() => { let e = document.activeElement; while (e && e.contentDocument && e.contentDocument.activeElement) "
                                           "e = e.contentDocument.activeElement; return String(!!e && 'value' in e && !String(e.value).trim()); }")
        except Exception:
            return False
        return str(answer).lower() == 'true'

    async def clear_fields(self, button: dict[str, Any], keep: set[str], url: str) -> int:
        """Empties the text fields this button sends, except those in keep, with browser-use's own clearing. A form opened to edit
        a record comes filled in, so a check that leaves fields out has to empty them, or it sends what was there. Gives how many."""
        cleared = 0
        for field in fields_for(button, self.controls):
            if str(component_id(field)) in keep or action_kind(field) != 'input':
                continue
            state = await self._live_state(field)
            if state and state['visible'] and str(state['value']).strip():
                cleared += (await self.perform('input', field, json.dumps({'text': '', 'clear': True}), url)).succeeded
        return cleared

    async def check_before_action(self, control: dict[str, Any]) -> dict[str, Any]:
        """The real state of the page before this control is used: ready or not, and what its fields hold."""
        state = await self._live_state(control)
        check: dict[str, Any] = {
            'control': component_name(control),
            'submit_type': is_submit_type(control),
            'empty_fields': [],
            'fields': 0,
            'unreadable': int(state is None),
            'page_ready': state is None or state['page_loaded'],
            'control_ready': state is None or (state['visible'] and state['enabled']),
            'blank_fields': [],
            'covered_by': '',
        }
        if check['control_ready'] and state is not None and action_kind(control) in ('click', 'select_dropdown'):
            hit = await self._live_state(control, _HIT_TEST_JS)
            if isinstance(hit, dict) and hit.get('covered_by'):
                check['covered_by'] = str(hit['covered_by'])
                check['control_ready'] = False  # waited for like a spinner, refused if it stays
        if check['submit_type']:
            fields = fields_for(control, self.controls)
            states = [(field, await self._live_state(field)) for field in fields]
            shown = [(field, s) for field, s in states if s is None or s['visible']]
            check['fields'] = len(shown)
            check['unreadable'] += sum(s is None for _, s in shown)  # never counted as fine: a meter that can't read must say so
            empty = [(field, s) for field, s in shown if s is not None and not str(s['value']).strip()]
            required = [field for field, s in empty if s['required']]
            # With no field marked required, a form with every field empty still has nothing to send, like a search box
            check['empty_fields'] = [component_name(f) for f in required] or (
                [component_name(f) for f, _ in empty] if empty and len(empty) == len(shown) else []
            )
            check['blank_fields'] = [component_name(f) for f, _ in empty]
        return check

    async def _ready_or_cleared(self, control: dict[str, Any], url: str, sending: bool = True) -> ActionResult | None:
        """Ready, or once more after closing what covers it, if the cover has a way out the safety gate allows."""
        not_ready = await self._precondition_refusal(control, sending)
        if not_ready is None or not_ready.refused != CONTROL_COVERED:
            return not_ready
        way = await self._live_state(control, _COVER_WAY_OUT_JS)
        if not isinstance(way, dict) or not way.get('label'):
            return not_ready
        decision = self.safety_gate.evaluate_action('click', {}, {'tag_name': 'button', 'label': way['label']}, url)
        if decision.decision != SafetyDecisionStatus.ALLOWED or not await self._press_at(control, way['x'], way['y']):
            return not_ready
        self.dialogs = [*self.dialogs[-19:], f"closed what covered {component_name(control)[:40]}: pressed {way['label']}"]
        await asyncio.sleep(0.3)
        return await self._precondition_refusal(control, sending)

    async def _key(self, name: str, modifiers: int = 0) -> None:
        """A key pressed and released, through the browser's input events: Tab, Enter, Space, F10 (Shift is modifiers 8)."""
        raise NotImplementedError

    # What the page's own script could ask its server, asked the same way
    async def send_again(self, call: dict[str, Any], body: str, signed_out: bool = False) -> tuple[int | None, str]:
        """A write the page itself sent, sent again from the page with another body: same method, address, content type and
        cookies, or with no cookies at all when signed_out, as a visitor who never signed in would send it. Only a write the gate
        already let through, to an address a link could open, and never a delete. Redirects aren't followed: one answers 0.
        Gives the status and the start of the answer, or (None, '') when it was not sent or not answered."""
        method, url = str(call.get('method') or ''), str(call.get('url') or '')
        if method not in ('POST', 'PUT', 'PATCH') or self._judge_as_link(url, url).decision != SafetyDecisionStatus.ALLOWED:
            return None, ''
        script = (
            "(m, u, b, t, c) => fetch(u, {method: m, body: b, headers: t ? {'Content-Type': t} : {}, credentials: c, redirect: 'manual'})"
            ".then(async r => r.status + ' ' + (await r.text()).slice(0, 300)).catch(() => '')"
        )
        try:
            answer = str(await self._page_eval(script, method, url, body, call.get('sent_as') or '', 'omit' if signed_out else 'same-origin'))
        except Exception:
            return None, ''
        status, _, text = answer.partition(' ')
        return (int(status), text) if status.isdigit() else (None, '')

    async def read_json(self, path: str) -> Any:
        """A GET of the site's own address, from the page with its cookies, as the page's own script would: the JSON answer, or
        None. Only an address a link could open."""
        try:
            url = str(await self._page_eval('(p) => new URL(p, location.href).href', path))
            if self._judge_as_link(url, url).decision != SafetyDecisionStatus.ALLOWED:
                return None
            text = str(await self._page_eval("(u) => fetch(u, {credentials: 'same-origin'}).then(r => r.ok ? r.text() : '').catch(() => '')", url))
            return json.loads(text) if text else None
        except Exception:
            return None

    async def focus_walk(self, stops: int = 20) -> list[dict[str, Any]]:
        """Tab through the page as a keyboard user does, a few stops, and at each say whether the focused control looks any
        different than without the focus: an outline, a shadow, a colour. Those that don't are where the focus can't be seen."""
        from qa_agents.drivers.web_audit import FOCUS_LOOK_JS, UNFOCUSED_LOOK_JS

        seen, walked = set(), []
        for _ in range(stops):
            await self._key('Tab')
            await asyncio.sleep(0.15)  # a focus style may fade in
            try:
                focused = json.loads(await self._page_eval(FOCUS_LOOK_JS) or 'null')
                if not focused or focused['where'] in seen:
                    break  # back at the start, or out of the page
                seen.add(focused['where'])
                plain = await self._page_eval(UNFOCUSED_LOOK_JS)
            except Exception:
                break
            walked.append({'where': focused['where'], 'name': focused['name'], 'visible': focused.get('inside') or focused['look'] != plain})
        return walked

    # Keyboard-only mode: every control reached with Tab and used with keys, as a person who can't use a mouse. Each driver
    # gives _fingerprint (what an answer from the page would change) and _type_into (typing into a control that has the focus)
    keyboard_only = False
    keyboard_findings: list[dict[str, Any]] = []  # noqa: RUF012 - replaced, never changed in place
    gaps_seen: list[tuple[str, str]] = []  # noqa: RUF012 - replaced, never changed in place

    async def _fingerprint(self) -> str:
        raise NotImplementedError

    async def _type_into(self, control: dict[str, Any], text: str, way: str) -> bool:
        raise NotImplementedError

    async def _focus_by_keys(self, control: dict[str, Any]) -> bool:
        """Tabs through the page, as a keyboard user does, until the control has the focus: True, or False when it never does."""
        if await self._live_state(control, _HAS_FOCUS_JS) is True:
            return True
        with contextlib.suppress(Exception):
            await self._page_eval('() => { if (document.activeElement) document.activeElement.blur(); return "ok"; }')
        for _ in range(MAX_TABS):
            await self._key('Tab')
            if await self._live_state(control, _HAS_FOCUS_JS) is True:
                return True
        return False

    def _keyboard_finding(self, control: dict[str, Any], rule: str, why: str, url: str) -> ActionResult:
        name = component_name(control)[:60]
        finding = {'page': url, 'rule': rule, 'severity': 'serious', 'example': f'{name}: {why}'[:120], 'count': 1}
        if finding not in self.keyboard_findings:
            self.keyboard_findings.append(finding)
        return ActionResult(False, refused=NOT_BY_KEYBOARD, error=f'{name} {why}'[:200])

    async def _visible_controls(self) -> int:
        try:
            return int(await self._page_eval(_VISIBLE_CONTROLS_JS))
        except Exception:
            return 0

    async def _by_keyboard(self, action: str, control: dict[str, Any], value: str, url: str) -> ActionResult:
        """The action done with keys only: Tab until the control has the focus, then Enter, Space, typing, or the context-menu
        key. What can't be reached, or reached and not used, is an accessibility finding, and the step is not used."""
        if action == 'drag':
            return self._keyboard_finding(control, 'keyboard-drag-only', 'can only be moved by dragging with a mouse', url)
        if action == 'long_press':
            return self._keyboard_finding(control, 'keyboard-long-press-only', 'needs a press and hold', url)
        if not await self._focus_by_keys(control):
            if str(control.get('role') or (control.get('attributes') or {}).get('role') or '').lower() in ARROW_KEY_ROLES:
                # An option of a list, an item of a menu or a tab: ARIA has the arrow keys move among these, never Tab, so missing
                # Tab is no fault, and only a note that this way was not tried
                return self._keyboard_finding(control, 'keyboard-arrow-item', 'is reached with the arrow keys, not Tab: not tried', url)
            return self._keyboard_finding(control, 'keyboard-unreachable', 'cannot be reached with the Tab key', url)
        if action == 'hover':
            return ActionResult(True, content='focused with the keyboard')  # what pointing reveals, focus should too
        if action == 'right_click':
            await self._key('F10', modifiers=8)  # Shift+F10, the context-menu key
            return ActionResult(True, content='opened its menu with Shift+F10')
        if action == 'double_click':
            return self._keyboard_finding(control, 'keyboard-double-click-only', 'needs a double click', url)
        # Clicking a field, its label or a frame only puts the focus there. A read-only field is no such field: it is a picker,
        # like a calendar, typed into by no one, and must open with Enter or Space as it does on a click
        attrs = control.get('attributes') or {}
        picker = action_kind(control) == 'input' and await self._live_state(control, 'function() { return !!this.readOnly; }') in (True, 'true')
        if action == 'input' and not picker:
            await self._type_into(control, value, 'keys')
            return ActionResult(True, content='typed with the keyboard')
        if (
            (action_kind(control) == 'input' and not picker)
            or str(control.get('tag_name')).lower() in ('iframe', 'label')
            or str(attrs.get('contenteditable')).lower() == 'true'
        ):
            return ActionResult(True, content='focused with the keyboard')
        if picker:
            # Only its choices showing up opens it: Enter in a field sends its form, which is the page answering, not the picker
            shown = await self._visible_controls()
            for key in ('Space', 'Enter'):
                await self._key(key)
                await asyncio.sleep(0.3)
                if await self._visible_controls() > shown:
                    return ActionResult(True, content=f'opened with {key}')
            return self._keyboard_finding(control, 'keyboard-no-response', 'has the focus but its picker does not open on Enter or Space', url)
        # A box ticked changes nothing on the page but itself, so its own state is part of what is compared
        before = f"{await self._fingerprint()}|{await self._live_state(control, _TICKED_JS)}"
        kind = str((control.get('attributes') or {}).get('type') or '').lower()
        first = 'Space' if kind in ('checkbox', 'radio') or str(control.get('role')).lower() in ('checkbox', 'radio', 'switch') else 'Enter'
        for key in (first, 'Space' if first == 'Enter' else 'Enter'):
            await self._key(key)
            await asyncio.sleep(0.3)
            if f"{await self._fingerprint()}|{await self._live_state(control, _TICKED_JS)}" != before:
                return ActionResult(True, content=f'used with {key}')
        if await self._live_state(control, _FORM_WAITS_JS) in (True, 'true'):
            return ActionResult(True, content='used with Enter: its form asks for its fields first')  # as it would for a click
        return self._keyboard_finding(control, 'keyboard-no-response', 'has the focus but does nothing on Enter or Space', url)

    def take_gaps(self) -> list[tuple[str, str]]:
        found, self.gaps_seen = self.gaps_seen, []
        return found

    def take_keyboard_findings(self) -> list[dict[str, Any]]:
        found, self.keyboard_findings = self.keyboard_findings, []
        return found

    # Choosing in a list, and reading back what was put in a field. Each driver gives _point: where its pointer would press
    # the control, an ActionResult when something covers it, or None when it has no place on screen
    _typed_way = 'none'  # how the last input was typed: keys, pasted for a long text, or no focus ('none')
    cursor: Any = None

    async def _point(self, control: dict[str, Any]) -> tuple[float, float] | ActionResult | None:
        raise NotImplementedError

    async def _select(self, control: dict[str, Any], value: str) -> ActionResult:
        """A choice in a list, as a person makes it: the list pressed, then the arrow keys to the option. Never set by script."""
        wanted = value
        try:
            parsed = json.loads(value) if value.startswith('{') else None
            wanted = str(parsed.get('text') or parsed.get('value') or '') if isinstance(parsed, dict) else value
        except ValueError:
            pass
        name = component_name(control)[:60]
        where = await self._live_state(control, _OPTION_JS, wanted)
        if not isinstance(where, dict) or where.get('wanted', -1) < 0:
            return ActionResult(False, error=f"{name} has no option '{wanted[:40]}'")
        if where.get('disabled'):
            return ActionResult(False, error=f"'{wanted[:40]}' is switched off in {name}")
        if self.keyboard_only:
            if not await self._focus_by_keys(control):
                return self._keyboard_finding(control, 'keyboard-unreachable', 'cannot be reached with the Tab key', '')
        else:
            point = await self._point(control)
            if not isinstance(point, tuple):
                return (
                    point
                    if isinstance(point, ActionResult)
                    else ActionResult(False, refused=AUTOMATION_FAILED, deferred=True, error=f'{name} has no place on screen')
                )
            await self._press_at(control, *point)  # opens the list; the arrow keys move in it either way
            if await self._live_state(control, _HAS_FOCUS_JS) is not True:
                return ActionResult(False, refused=AUTOMATION_FAILED, deferred=True, error=f'{name} did not take the focus')
        steps = where['wanted'] - max(where.get('now', 0), 0)
        for _ in range(abs(steps)):
            await self._key('ArrowDown' if steps >= 0 else 'ArrowUp')
            if pause := self.cursor.key_pause():
                await asyncio.sleep(pause)
        # Enter on a closed list could send the form, so the open list is left as a person moves on to the next field: Tab
        await self._key('Tab')
        return ActionResult(True, content=f"chose '{wanted[:40]}' in {name}")

    async def _read_back(self, control: dict[str, Any], kind: str, wanted: str, result: ActionResult, url: str) -> ActionResult:
        """Reads the control back after it was filled, as a person glances at what they typed. A value that didn't land is the
        tool missing, not the site refusing, so it is tried another way: a click into the field and the text inserted, then the
        keys pressed one by one, as a hand types; a choice by the option's text. What real keys leave in a field that has the
        focus is the site's own doing, like a mask that drops letters, so it stands. If no way lands, the step is AUTOMATION_FAILED,
        and what follows, like "this field is required", is never learned as how the site treats a filled-in form."""
        if not wanted:
            return result
        state = await self._live_state(control)
        if state is None:
            return result  # can't be read, as in some iframes: no claim either way
        if landed(wanted, state['chosen'] if kind == 'select_dropdown' else state['value']):
            return result
        if kind == 'select_dropdown':
            again = await self._select(control, wanted)
            state = await self._live_state(control) if again.succeeded else state
            if state and landed(wanted, state['chosen']):
                return again
            return ActionResult(
                False,
                refused=AUTOMATION_FAILED,
                deferred=True,
                error=f"{VALUE_DID_NOT_LAND}: {component_name(control)[:60]} shows '{(state or {}).get('chosen', '')[:40]}'",
            )
        if state.get('read_only'):
            return ActionResult(
                False,
                refused=AUTOMATION_FAILED,
                deferred=True,
                error=f'{component_name(control)[:60]} is read-only: it is set through its own picker',
            )
        typed_by_keys = self._typed_way == 'keys'  # the agent's own keys already went to the focused field
        for way in ('keys', 'insert') if self._typed_way == 'none' else ('keys',) if self._typed_way == 'insert' else ('insert',):
            focused = await self._type_into(control, wanted, way)
            state = await self._live_state(control)
            if state is None:
                return result
            if landed(wanted, state['value']) or (way == 'keys' and focused):
                self.dialogs = [
                    *self.dialogs[-19:],
                    f"{component_name(control)[:40]}: the value landed only when {'inserted after a click' if way == 'insert' else 'typed key by key'}",
                ]
                return ActionResult(True, content=result.content)
        if typed_by_keys:
            # Real keys into the focused field and a paste both left something else: that is the site's doing, like a mask
            return ActionResult(True, content=result.content)
        return ActionResult(False, refused=AUTOMATION_FAILED, deferred=True, error=f'{VALUE_DID_NOT_LAND}: {component_name(control)[:60]}')
