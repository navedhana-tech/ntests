"""
The web driver: everything the agent does in the browser. All of browser-use's actions are available through its tools
registry, and every one passes action_refusal (drivers/base.py) first. The answer there is final: nothing the LLM says
can get around it. An action added to the registry later stays refused until it is reviewed there.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import time
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import browser_use.agent.service  # noqa: F401  # tools and agent import each other, so the agent has to load first
from browser_use.browser import BrowserSession
from browser_use.dom.service import DomService
from browser_use.filesystem.file_system import FileSystem
from browser_use.tools.service import Tools
from qa_agents.drivers.base import (
    AUTOMATION_FAILED,
    CAPTCHA,
    CAPTCHA_GAP,
    CONTROL_ACTIONS,
    CONTROL_COVERED,
    CONTROL_NOT_READY,
    GATE_NAMES,
    NOT_BY_KEYBOARD,
    REQUIRED_FIELDS_EMPTY,
    VALUE_DID_NOT_LAND,
    Action,
    ActionResult,
    Capabilities,
    Driver,
    PageView,
    Screen,
    landed,
)
from qa_agents.drivers.cursor import CURSOR_JS, HIDE_CURSOR_JS, LONG_TEXT, Cursor, point_in_quad
from qa_agents.exploration.live_page import ERROR_CAPTURE_SCRIPT, collect_page_evidence
from qa_agents.exploration.precommit import PreCommitNavigationEnforcer
from qa_agents.exploration.safety import ExplorationSafetyGate, SafetyDecisionStatus
from qa_agents.exploration.state_engine import StateEngine
from qa_agents.knowledge.memory_graph import component_id, component_name
from qa_agents.learning_agent.approvals import Approvals
from qa_agents.learning_agent.browser_actions_kinds import action_kind
from qa_agents.learning_agent.task_groups import fields_for, is_submit_type, scope_fields
from qa_agents.learning_agent.understanding.widgets import SURVEY_JS as WIDGETS_JS
from qa_agents.llm.vision import NO_VISION_GAP

CALL_TYPES = ('XHR', 'Fetch')  # requests a page script sends; a page load counts only when it sends a form


def _field_names(post_data: str | None) -> list[str]:
    """Of what a request sends, only the field names: the values can be secrets."""
    if not post_data:
        return []
    try:
        body = json.loads(post_data)
        return list(body) if isinstance(body, dict) else []
    except ValueError:
        return list(parse_qs(post_data, keep_blank_values=True))


# Done here with the mouse, as browser-use has no such actions: what a person does with a menu that opens on hover, or a list
# sorted by dragging. Each passes the gate and the same readiness check as a click
OWN_ACTIONS = {'hover': {'params': [], 'needs_control': True}, 'drag': {'params': ['to'], 'needs_control': True},
               'double_click': {'params': [], 'needs_control': True}, 'right_click': {'params': [], 'needs_control': True},
               'long_press': {'params': [], 'needs_control': True}, 'scroll_to_end': {'params': [], 'needs_control': False}}
MAX_TABS = 80  # Tab presses to reach a control before it counts as out of the keyboard's reach
KEYS = {'Tab': ('Tab', 9, ''), 'Enter': ('Enter', 13, '\r'), 'Space': (' ', 32, ' '), 'F10': ('F10', 121, ''), 'ArrowDown': ('ArrowDown', 40, ''),
        'Backspace': ('Backspace', 8, '')}
LONG_PRESS_SECONDS = 0.8  # held longer than a click, as a touch screen's press-and-hold
FEATURES = ('network', 'console', 'dialogs', 'timings', 'tabs', 'downloads', 'uploads', 'iframes', 'shadow_dom', 'infinite_scroll', 'read_back', 'keyboard_only', 'vision', 'agent_cursor')
DRAG_STEPS = 8  # mouse moves between press and release: sortable lists react to movement, not to a jump
MAX_WAIT_SECONDS = 10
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
        const said = ids.map(id => (document.getElementById(id)?.innerText || '').trim()).filter(Boolean).join(' ');
        return (field.validationMessage || said || `${(field.labels?.[0]?.innerText || field.name || 'A field').trim()} was marked invalid`).slice(0, 200);
    }
}"""
# Outside <body> and letting clicks through, so it isn't read as the site's text and can't get in the way of a click
_STATUS_JS = """(message) => {
    let line = document.getElementById('learning-agent-status');
    if (!line) {
        line = document.createElement('div');
        line.id = 'learning-agent-status';
        line.style.cssText = 'all:initial;position:fixed;left:50%;bottom:10px;transform:translateX(-50%);z-index:2147483647;pointer-events:none;'
            + 'background:rgba(20,20,20,.88);color:#fff;font:13px/1.4 sans-serif;padding:5px 12px;border-radius:6px;max-width:80vw;white-space:nowrap;'
            + 'overflow:hidden;text-overflow:ellipsis';
        document.documentElement.appendChild(line);
    }
    line.textContent = message;
    line.style.display = message ? 'block' : 'none';
    return 'ok';
}"""
# The text in a field's own box: the largest container holding this one field and no other, which is where a site puts that
# field's label and its error, plus what aria-describedby and aria-errormessage point to. Structure only, so any language
_AROUND_FIELD_JS = """function() {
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
    let active = document.activeElement;
    while (active && active.shadowRoot && active.shadowRoot.activeElement) active = active.shadowRoot.activeElement;
    return !!active && (active === this || this.contains(active));
}"""
_FILES_JS = 'function() { return this.files ? this.files.length : -1; }'
# Where in the control a person's pointer would press: the share of its box asked for if that point is the control's own,
# else another point in it. A control with no box of its own, like a styled checkbox, is pressed through its label. A
# point another element lies on, like a see-through layer, is never pressed: the cover is named instead
_AIM_JS = """function(fx, fy) {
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
READY_LOOKS = 6
READY_WAIT_SECONDS = 0.5
MAX_SCROLL_ROUNDS = 8  # an endless feed would otherwise never finish
MAX_SCROLL_TO_END_ROUNDS = 40  # when asked to reach the end of one
WHOLE_PAGE = 10_000_000  # px beyond the viewport still read: every page, however long
TOO_LITTLE_TEXT = 50  # characters, below which the page's meaning must be in pictures

_SURVEY_JS = (
    """() => {
    const seen = new Set(), texts = [];
    const selector = 'h1,h2,h3,h4,h5,h6,p,li,label,legend,caption,figcaption,th,td,[role=alert],[role=status]';
    for (const element of document.querySelectorAll(selector)) {
        if (texts.length >= 80 || element.closest('a,button,script,style,nav')) continue;
        const text = (element.innerText || '').trim().replace(/\\s+/g, ' ');
        if (text.length < 3 || text.length > 200 || seen.has(text) || !element.getClientRects().length) continue;
        seen.add(text);
        texts.push({tag: element.tagName.toLowerCase(), text});
    }
    const dialog = [...document.querySelectorAll('dialog[open],[role=dialog],[aria-modal=true]')].some(e => e.getClientRects().length);
    // Links hidden until hovered or opened, like a menu's items, kept when what holds them is on show and small. A hidden link
    // on its own, which a site may set as a trap for bots, has no such holder
    const hidden_links = [];
    for (const a of document.querySelectorAll('a[href]')) {
        if (hidden_links.length >= 40 || a.getClientRects().length) continue;
        let holder = a.parentElement;
        while (holder && !holder.getClientRects().length) holder = holder.parentElement;
        if (!holder || holder === document.body || holder === document.documentElement || holder.querySelectorAll('a[href]').length > 30) continue;
        hidden_links.push({href: a.getAttribute('href'), text: (a.textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 80)});
    }
    // The page's repeated items, like product cards or result rows: the container with the most look-alike children on show,
    // outside navigation. Found by structure, so it works on any site
    const kind = c => c.tagName + '.' + String(c.className || '').split(' ')[0];
    // Children that each hold a checkbox or radio are a filter's options, not the items: such a list counts only when the page has
    // no other, or a long brand filter would be taken for the products it filters
    // A table row with a checkbox to select it also holds its own buttons or links, like edit and delete: an option does not
    const option = c => !!c.querySelector('input[type=checkbox],input[type=radio]') && !c.querySelector('button,a[href]');
    let best = null, options = null, looked = 0;
    for (const el of document.body ? document.body.querySelectorAll('*') : []) {
        if (++looked > 4000) break;
        // A table row's cells are one item's fields, and a header names the columns: neither is the list of items
        if (el.children.length < 3 || el.tagName === 'TR' || el.closest('thead') || el.closest('nav,header,footer,select,[role=navigation],[role=menu]')) continue;
        const counts = {}, picked = {};
        // Only children with text: a slider's handles and bars are many look-alike empty spans, not the page's items
        for (const c of el.children) if (c.getClientRects().length && (c.textContent || '').trim()) {
            counts[kind(c)] = (counts[kind(c)] || 0) + 1;
            picked[kind(c)] = (picked[kind(c)] || 0) + (option(c) ? 1 : 0);
        }
        for (const [k, n] of Object.entries(counts)) {
            if (n < 3) continue;
            if (picked[k] === n) { if (!options || n > options.n) options = {el, k, n}; }
            else if (!best || n > best.n) best = {el, k, n};
        }
    }
    best = best || options;
    const items = best ? [...best.el.children].filter(c => kind(c) === best.k && c.getClientRects().length)
        .map(c => (c.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 150)).filter(Boolean).slice(0, 200) : [];  // 200: a feed scrolled through is checked for rows shown twice
    // The page's structure as tag paths outside navigation, for telling pages built from one template apart from others
    const structure = [], skip = new Set(['NAV', 'HEADER', 'FOOTER', 'SCRIPT', 'STYLE', 'SVG', 'NOSCRIPT']);
    const walk = (el, path, depth) => {
        for (const c of el.children) {
            if (structure.length >= 800 || depth > 12 || skip.has(c.tagName)) continue;
            const p = path + '>' + c.tagName.toLowerCase();
            structure.push(p);
            walk(c, p, depth + 1);
        }
    };
    if (document.body) walk(document.body, 'body', 0);
    // What the page declares it is about, by web standards: schema.org types and the columns of its tables
    const types = new Set(), collect = node => {
        if (Array.isArray(node)) return node.forEach(collect);
        if (!node || typeof node !== 'object') return;
        [].concat(node['@type'] || []).forEach(t => types.add(String(t).split('/').pop()));
        if (node['@graph']) collect(node['@graph']);
    };
    for (const s of document.querySelectorAll('script[type="application/ld+json"]')) { try { collect(JSON.parse(s.textContent)); } catch (e) {} }
    for (const e of document.querySelectorAll('[itemtype]')) types.add(String(e.getAttribute('itemtype')).split('/').pop());
    const tables = [...document.querySelectorAll('table')].filter(t => t.getClientRects().length).slice(0, 3)
        .map(t => [...t.querySelectorAll('th')].map(th => (th.innerText || '').trim()).filter(Boolean).slice(0, 8));
"""
    + WIDGETS_JS
    + """
    // A CAPTCHA, by the widgets every provider ships and the words every one uses
    const captchaFrame = [...document.querySelectorAll('iframe')].find(f => /recaptcha|hcaptcha|turnstile|captcha|arkoselabs|funcaptcha/i.test(f.src || ''));
    const captchaBox = document.querySelector('.g-recaptcha,.h-captcha,.cf-turnstile,[data-sitekey],[id*=captcha i],[class*=captcha i],[name*=captcha i],img[alt*=captcha i]');
    const captchaWords = /\\b(i'?m not a robot|verify (that )?you are (a )?human|verify you are not a robot|are you a robot)\\b/i.exec(document.body ? document.body.innerText : '');
    const captcha = captchaFrame ? 'a CAPTCHA frame from ' + new URL(captchaFrame.src, location.href).hostname
        : captchaBox ? 'a CAPTCHA widget' : captchaWords ? 'the words "' + captchaWords[0] + '"' : '';
    return JSON.stringify({texts, canvases: document.querySelectorAll('canvas').length, dialog, hidden_links, items, structure, entities: {types: [...types].slice(0, 10), tables}, widgets, captcha});
}"""
)


def _place_on_page(node: Any) -> dict[str, Any]:
    """Where a control sits, so fields and buttons can be grouped into tasks. Nearest container first."""
    ancestors: list[int] = []
    form_id = None
    parent = getattr(node, 'parent_node', None)
    for _ in range(50):
        if parent is None:
            break
        ancestors.append(parent.backend_node_id)
        if form_id is None and str(getattr(parent, 'tag_name', '') or '').lower() == 'form':
            form_id = parent.backend_node_id
        parent = parent.parent_node
    return {'backend_id': getattr(node, 'backend_node_id', None), 'ancestors': ancestors, 'form_id': form_id}


ROW_TAGS = {'tr', 'li', 'article'}
ROW_ROLES = {'row', 'listitem', 'article'}


def _row_of(node: Any) -> str:
    """The text of the row or list item a control sits in, which tells apart an Edit on every row of a table."""
    parent = getattr(node, 'parent_node', None)
    for _ in range(12):
        if parent is None:
            return ''
        role = str((getattr(parent, 'attributes', None) or {}).get('role') or '').lower()
        if str(getattr(parent, 'tag_name', '') or '').lower() in ROW_TAGS or role in ROW_ROLES:
            text = parent.get_all_children_text() if hasattr(parent, 'get_all_children_text') else ''
            return ' '.join(str(text).split())[:200]
        parent = parent.parent_node
    return ''


def name_the_nameless(controls: list[dict[str, Any]]) -> None:
    """A control with no name still exists, so it gets one from its class and its place among others like it."""
    counts: dict[str, int] = {}
    for control in controls:
        if component_name(control):
            continue
        attrs = control.get('attributes') or {}
        kind = f"{control.get('tag_name')} {str(attrs.get('class') or '').split(' ')[0]}".strip()
        counts[kind] = counts.get(kind, 0) + 1
        control['label'] = f'unnamed {kind} {counts[kind]}'
        control['unnamed'] = True


class _EveryPageLoadAsALink:
    """The gate, judging each page load as if a link went there. A control that reaches /checkout through JavaScript then meets
    the same rule as a link to /checkout, before the page loads. Everything else is the gate's own network policy."""

    def __init__(self, actions: WebDriver):
        self.actions = actions
        self.policy = actions.safety_gate.policy

    def validate_url(self, url: str, action_type: str = '', **_: Any) -> Any:
        return self.actions._judge_as_link(url, url)

    def validate_network_request(self, url: str, resource_type: str | None = None, is_redirect: bool = False, **_: Any) -> Any:
        decision = self.actions.safety_gate.validate_network_request(url, resource_type, is_redirect)
        if decision.decision == SafetyDecisionStatus.ALLOWED and (is_redirect or resource_type == 'Document'):
            return self.validate_url(url)
        return decision


class WebDriver(Driver):
    platform = 'web'

    def __init__(
        self,
        session: BrowserSession,
        safety_gate: ExplorationSafetyGate,
        allow_forms: bool = False,
        allow_scripts: bool = False,
        upload_files: list[str] | None = None,
        files_dir: Any = None,
        extraction_llm: Any = None,
        show_status: bool = False,
    ):
        self.session = session
        self.safety_gate = safety_gate
        self.allow_forms = allow_forms
        self.allow_scripts = allow_scripts
        self.upload_files = upload_files or []
        self.file_system = FileSystem(files_dir) if files_dir else None
        self.files_dir = files_dir  # where files the agent makes, like samples to upload, are kept
        self.extraction_llm = extraction_llm
        self.show_status_line = show_status
        self.status = ''
        self.tools = Tools()
        self.state_engine = StateEngine(knowledge_store=None)  # only its element extraction is used, which stores nothing
        self.controls: list[dict[str, Any]] = []
        self._nodes: dict[Any, Any] = {}
        self.flow_intent = 'normal'
        self.approvals: Approvals | None = None  # set to ask a person before a risky action instead of refusing it
        self.left_empty: set[str] = set()  # optional fields the agent chose not to fill in this flow, so they don't stop the submit
        self.on_check: Any = lambda check: None
        self._drag_data: Any = None  # what Chrome handed over when an HTML5 drag started, to drop it where the mouse goes
        self._drags_heard: set[int] = set()  # CDP clients already listening for that
        self._dragged: dict[str, Any] | None = None
        self.captcha = ''  # what showed the page read last has a CAPTCHA
        self.vision: Any = None  # a vision model, for a control only a picture shows (qa_agents/llm/vision.py)
        self.wanted = ''  # what the flow running now means to do, said to the vision model
        self.gaps_seen: list[tuple[str, str]] = []  # (page, why) the agents could not cover, for the memory
        self.cursor = Cursor('fast')  # the agent's own pointer, moved with page input events only, never the computer's mouse
        self.show_cursor = False  # drawn in the page as a coloured arrow named "agent", when a person watches
        self._typed_way = 'none'  # how the last input was typed: keys, or pasted for a long text
        self.keyboard_only = False  # every control reached with Tab and used with keys, as a person who can't use a mouse
        self.keyboard_findings: list[dict[str, Any]] = []  # what the keyboard could not reach or use, for the page's quality
        self.opener: str | None = None  # the tab a visit started in, while it is in one a control opened
        self.errors_seen: list[str] = []  # JavaScript errors and failed requests, as pages were read
        self.dialogs: list[str] = []  # what the site asked in its own boxes, and the answer given
        if hasattr(session, 'answer_dialogs_with'):
            session.answer_dialogs_with(self.answer_dialog)
        self.calls: list[dict[str, Any]] = []  # what the page sent and the server answered, from the browser's network events
        self._call_by_request: dict[str, dict[str, Any]] = {}
        self.network_capture = False
        # Where a visit's time goes, by kind of browser work. use_control includes the perform inside it
        self.seconds: dict[str, float] = {}
        for name in ('open_url', 'read_page', 'load_whole_page', 'settle', 'use_control', 'perform'):
            setattr(self, name, self._timed(name, getattr(self, name)))

    def _timed(self, name: str, method: Any) -> Any:
        async def run(*args: Any, **kwargs: Any) -> Any:
            started = time.perf_counter()
            try:
                return await method(*args, **kwargs)
            finally:
                self.seconds[name] = self.seconds.get(name, 0) + time.perf_counter() - started

        return run

    def capabilities(self) -> Capabilities:
        """Every action browser-use has, read from its registry, so what it adds later shows up here too, and this agent's own."""
        return Capabilities(
            {
                **{
                    name: {
                        'params': [k for k, f in action.param_model.model_fields.items() if f.is_required() and k != 'index'],
                        'needs_control': 'index' in action.param_model.model_fields and action.param_model.model_fields['index'].is_required(),
                    }
                    for name, action in self.tools.registry.registry.actions.items()
                },
                **OWN_ACTIONS,
            },
            FEATURES,
        )

    async def open(self, target: str) -> ActionResult:
        return await self.open_url(target)

    async def observe(self) -> Screen:
        return Screen.of(await self._read_view())

    async def act(self, action: Action) -> ActionResult:
        """The gate runs inside, on browser-use's own parameters: in _perform and _own_action."""
        await self._keep_pace()
        if action.as_the_control_takes and action.target is not None:
            return await self._use(action.target, action.value, action.where)
        known = action.kind in self.tools.registry.registry.actions or action.kind in OWN_ACTIONS
        return await self._perform(
            action.kind if known else GATE_NAMES.get(action.kind, action.kind), action.target, action.value, action.where, action.secret
        )

    def signals(self) -> dict[str, Any]:
        return {'network': list(self.calls), 'console': list(self.errors_seen), 'dialogs': list(self.dialogs), 'timings': dict(self.seconds)}

    async def close(self) -> None:
        await self.session.kill()

    async def control_state(self, control: dict[str, Any]) -> dict[str, Any] | None:
        return await self._live_state(control)

    def params_for(self, action: str, control: dict[str, Any] | None, value: str) -> dict[str, Any]:
        """One value fits most actions. A JSON object gives several parameters to those that need them."""
        fields = self.tools.registry.registry.actions[action].param_model.model_fields
        params: dict[str, Any] = {'index': control['index']} if control and 'index' in fields else {}
        try:
            parsed = json.loads(value) if value.startswith('{') else None
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            return {**{k: v for k, v in parsed.items() if k in fields and k != 'index'}, **params}
        main = next((k for k, f in fields.items() if k != 'index' and f.is_required()), None)
        if main and value:
            params[main] = value
        elif action == 'wait' and value:
            params['seconds'] = value
        elif action == 'scroll':
            params['down'] = value.strip().lower() != 'up'
        return params

    async def _perform(self, action: str, control: dict[str, Any] | None, value: str, url: str, is_secret: bool = False) -> ActionResult:
        if action in OWN_ACTIONS:
            return await self._own_action(action, control, value, url)
        if action not in self.tools.registry.registry.actions:
            return ActionResult(False, error=f'browser-use has no action named {action}')
        params = self.params_for(action, control, value)
        if (
            self.captcha
            and control is not None
            and action in CONTROL_ACTIONS
            and (is_submit_type(control) or 'captcha' in json.dumps(control).lower())
        ):
            return ActionResult(False, refused=CAPTCHA, error=f'{CAPTCHA_GAP} ({self.captcha})')  # never sent, never solved
        refusal = await self._refusal_or_approval(action, params, control, url)
        if refusal is not None:
            return refusal
        if control is not None and action in CONTROL_ACTIONS:
            not_ready = await self._ready_or_cleared(control, url)
            if not_ready is not None:
                return not_ready
            await self.show_status(f'{ACTION_WORDS[action]} {component_name(control)[:60]}')
            if self.keyboard_only and action in ('click', 'input'):
                return await self._by_keyboard(action, control, _typed(value), url)
            if action == 'click' and str(control.get('tag_name')).lower() == 'canvas':
                return await self._click_by_sight(control, url)
            # browser-use's own click and typing fall back to element.click() and setting values by script, which no person can
            # do: every click, keystroke and choice goes through the page's input events, with the agent's pointer
            if action == 'click':
                return await self._click(control)
            if action == 'input':
                return await self._input(control, _typed(value))
            if action == 'select_dropdown':
                return await self._select(control, value)
        if (
            action == 'send_keys'
            and 'enter' in str(params.get('keys')).lower()
            and self.flow_intent == 'normal'
            and await self._focused_field_is_empty()
        ):
            return ActionResult(False, refused=REQUIRED_FIELDS_EMPTY, deferred=True)  # Enter submits, so it passes the same rule as a button
        if action == 'wait':
            seconds = str(params.get('seconds') or '')
            params['seconds'] = min(int(seconds) if seconds.isdigit() else 3, MAX_WAIT_SECONDS)  # whoever planned it, a wait never crashes
        secrets: Any = None
        if is_secret:  # browser-use then keeps the value out of its logs
            params['text'], secrets = '<secret>value</secret>', {'value': value}
        try:
            result = await self.tools.registry.execute_action(
                action,
                params,
                browser_session=self.session,
                page_extraction_llm=self.extraction_llm,
                file_system=self.file_system,
                sensitive_data=secrets,
                available_file_paths=self.upload_files,
            )
        except Exception as e:
            return ActionResult(False, error=str(e)[:200])
        if isinstance(result, str):
            return ActionResult(True, content=result)
        error = getattr(result, 'error', None)
        done = ActionResult(not error, error=str(error or '')[:200], content=str(getattr(result, 'extracted_content', '') or ''))
        if action == 'upload_file' and control is not None:
            return await self._file_landed(control, str(params.get('path') or value), done)
        return done

    async def _file_landed(self, control: dict[str, Any], path: str, result: ActionResult) -> ActionResult:
        """Reads a file field back after an upload: no file in it is the tool missing, so the file is put straight into the field
        through the browser, as a file chooser does, and read again."""
        if await self._live_state(control, _FILES_JS) != 0:
            return result
        node = self._nodes.get(control.get('index'))
        if node is not None and path:
            try:
                cdp = await self.session.cdp_client_for_node(node)
                await cdp.cdp_client.send.DOM.setFileInputFiles(
                    params={'files': [path], 'backendNodeId': node.backend_node_id}, session_id=cdp.session_id
                )
            except Exception:
                pass
            if await self._live_state(control, _FILES_JS) not in (0, None):
                return ActionResult(True, content=f'{path}: put into the field directly')
        return ActionResult(False, refused=AUTOMATION_FAILED, deferred=True, error=f'the file did not land in {component_name(control)[:60]}')

    async def _own_action(self, action: str, control: dict[str, Any] | None, value: str, url: str) -> ActionResult:
        """Hover, press and hold, double or right click, scroll to the end of an endless list, or drag onto the control whose
        index is the value."""
        if action == 'scroll_to_end':
            loaded = await self.load_whole_page(rounds=MAX_SCROLL_TO_END_ROUNDS)
            return ActionResult(True, content=f'scrolled to the end: the page grew {loaded} time(s)')
        target = next((c for c in self.controls if str(c.get('index')) == str(value)), None) if action == 'drag' else None
        if action == 'drag' and target is None:
            return ActionResult(False, error='where to drag it is not on the page')
        refusal = await self._refusal_or_approval(action, {'to': target}, control, url)
        if refusal is not None:
            return refusal
        for end in (control, target):
            if end is not None:
                not_ready = await self._ready_or_cleared(end, url, sending=False)
                if not_ready is not None:
                    return not_ready
        await self.show_status(f'{ACTION_WORDS[action]} {component_name(control or {})[:60]}')
        if self.keyboard_only and control is not None:
            return await self._by_keyboard(action, control, '', url)
        try:
            start = await self._aim(control)
            if isinstance(start, ActionResult):
                return start
            if start is None:
                return ActionResult(False, error=f'{component_name(control or {})} has no place on screen')
            cdp, x, y = start
            await self._move_to(cdp, x, y)
            if action == 'hover':
                await asyncio.sleep(self.cursor.settle_pause() + 0.15)  # a menu that opens on pointing waits to see the pointer rest
                return ActionResult(True)
            if action == 'long_press':
                await self._press(cdp, x, y, hold=LONG_PRESS_SECONDS)
                return ActionResult(True)
            if action in ('double_click', 'right_click'):
                button, count = ('right', 1) if action == 'right_click' else ('left', 2)
                for clicks in range(1, count + 1):  # a double click is two clicks, the second counted as such
                    await self._press(cdp, x, y, button=button, clicks=clicks)
                return ActionResult(True)
            self._dragged = control
            return await self._drag(cdp, x, y, target)
        except Exception as e:
            return ActionResult(False, error=str(e)[:200])

    async def _key(self, name: str, modifiers: int = 0) -> None:
        cdp = await self.session.get_or_create_cdp_session()
        key, code, text = KEYS[name]
        down = {
            'type': 'keyDown' if text else 'rawKeyDown',
            'key': key,
            'code': 'Space' if name == 'Space' else name,
            'windowsVirtualKeyCode': code,
            'modifiers': modifiers,
        }
        await cdp.cdp_client.send.Input.dispatchKeyEvent(
            params=cast(Any, {**down, **({'text': text, 'unmodifiedText': text} if text else {})}), session_id=cdp.session_id
        )
        await cdp.cdp_client.send.Input.dispatchKeyEvent(
            params={'type': 'keyUp', 'key': key, 'code': down['code'], 'windowsVirtualKeyCode': code, 'modifiers': modifiers},
            session_id=cdp.session_id,
        )

    async def _focus_by_keys(self, control: dict[str, Any]) -> bool:
        """Tabs through the page, as a keyboard user does, until the control has the focus: True, or False when it never does."""
        if await self._live_state(control, _HAS_FOCUS_JS) is True:
            return True
        page = await self.session.get_current_page()
        if page is not None:
            await page.evaluate('() => { if (document.activeElement) document.activeElement.blur(); return "ok"; }')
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

    async def _fingerprint(self) -> str:
        page = await self.session.get_current_page()
        try:
            # A same-site frame's text too, as a form in a frame answers there
            text = (
                await page.evaluate(
                    '() => { const t = [document.body, ...[...document.querySelectorAll("iframe")]'
                    '.map(f => { try { return f.contentDocument && f.contentDocument.body; } catch (e) { return null; } })]'
                    '.filter(Boolean).map(b => b.innerText).join(" "); return location.href + "|" + t.length + ":" + t.slice(0, 400); }'
                )
                if page
                else ''
            )
        except Exception:
            text = ''
        return f'{text}|{len(self.calls)}|{len(await self._tab_ids())}|{len(getattr(self.session, "downloaded_files", None) or [])}'  # a file arriving is an answer

    async def _visible_controls(self) -> int:
        page = await self.session.get_current_page()
        try:
            return int(await page.evaluate(_VISIBLE_CONTROLS_JS)) if page else 0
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

    async def _click_by_sight(self, control: dict[str, Any], url: str) -> ActionResult:
        """A canvas has no parts a screen reader or the agents can read: the vision model is shown it and says where what the flow
        wants is, the click goes there, and the page must change, or the click did not land on anything. With no vision model,
        its middle is clicked, as before, and the canvas is a coverage gap."""
        start = await self._centre(control)
        if start is None:
            return ActionResult(False, error=f'{component_name(control)} has no place on screen')
        cdp, x, y = start
        if self.vision is None:
            self.gaps_seen.append((url, NO_VISION_GAP))
            await self._move_to(cdp, x, y)
            await self._press(cdp, x, y)
            return ActionResult(True, content='clicked the middle of the canvas: no vision model to find its parts')
        node = self._nodes[control.get('index')]
        quads = (await cdp.cdp_client.send.DOM.getContentQuads(params={'backendNodeId': node.backend_node_id}, session_id=cdp.session_id)).get(
            'quads'
        ) or []
        left, top = min(quads[0][0::2]), min(quads[0][1::2])
        width, height = max(quads[0][0::2]) - left, max(quads[0][1::2]) - top
        picture = base64.b64decode(await self.screenshot() or '')
        picture = _cropped(picture, left, top, width, height)
        target = self.wanted or component_name(control)
        try:
            point = await asyncio.to_thread(self.vision.point, picture, target)
        except Exception as e:
            return ActionResult(False, refused=AUTOMATION_FAILED, deferred=True, error=f'the vision model did not answer: {e}'[:200])
        if point is None:
            return ActionResult(False, refused=AUTOMATION_FAILED, deferred=True, error=f'the vision model saw nothing that would {target[:80]}')
        before = await self._fingerprint()
        at_x, at_y = left + point[0] * width, top + point[1] * height
        await self._move_to(cdp, at_x, at_y)
        await self._press(cdp, at_x, at_y)
        await self.settle(1.5)
        if await self._fingerprint() == before:
            return ActionResult(
                False,
                refused=AUTOMATION_FAILED,
                deferred=True,
                error=f'clicked where the vision model pointed ({point[0]:.2f}, {point[1]:.2f}), and nothing changed',
            )
        return ActionResult(True, content=f'clicked where the vision model saw it ({point[0]:.2f}, {point[1]:.2f} of the canvas)')

    def take_gaps(self) -> list[tuple[str, str]]:
        found, self.gaps_seen = self.gaps_seen, []
        return found

    def take_keyboard_findings(self) -> list[dict[str, Any]]:
        found, self.keyboard_findings = self.keyboard_findings, []
        return found

    async def _ready_or_cleared(self, control: dict[str, Any], url: str, sending: bool = True) -> ActionResult | None:
        """Ready, or once more after closing what covers it, if the cover has a way out the safety gate allows."""
        not_ready = await self._precondition_refusal(control, sending)
        if not_ready is None or not_ready.refused != CONTROL_COVERED:
            return not_ready
        way = await self._live_state(control, _COVER_WAY_OUT_JS)
        if not isinstance(way, dict) or not way.get('label'):
            return not_ready
        decision = self.safety_gate.evaluate_action('click', {}, {'tag_name': 'button', 'label': way['label']}, url)
        node = self._nodes.get(control.get('index'))
        if decision.decision != SafetyDecisionStatus.ALLOWED or node is None:
            return not_ready
        cdp = await self.session.cdp_client_for_node(node)
        await self._move_to(cdp, way['x'], way['y'])
        await self._press(cdp, way['x'], way['y'])
        self.dialogs = [*self.dialogs[-19:], f"closed what covered {component_name(control)[:40]}: pressed {way['label']}"]
        await asyncio.sleep(0.3)
        return await self._precondition_refusal(control, sending)

    async def _bring_into_view(self, cdp: Any, backend_node_id: int) -> list[Any]:
        """Scrolls with the wheel, where the pointer is, until the element's middle is on screen, as a person scrolls to what they
        want: a few turns at most, then straight to it if the wheel moved something else, like a side panel. Gives its quads."""
        params = {'backendNodeId': backend_node_id}
        quads: list[Any] = []
        for _ in range(6):
            quads = (await cdp.cdp_client.send.DOM.getContentQuads(params=params, session_id=cdp.session_id)).get('quads') or []
            if not quads:
                break
            metrics = await cdp.cdp_client.send.Page.getLayoutMetrics(session_id=cdp.session_id)
            view = metrics.get('cssLayoutViewport') or metrics.get('layoutViewport') or {}
            width, height = view.get('clientWidth') or 1280, view.get('clientHeight') or 720
            middle = sum(quads[0][1::2]) / 4
            if 0 <= middle <= height:
                return quads
            at_x = min(max(self.cursor.x if self.cursor.x is not None else width / 2, 1), width - 1)
            at_y = min(max(self.cursor.y if self.cursor.y is not None else height / 2, 1), height - 1)
            await cdp.cdp_client.send.Input.dispatchMouseEvent(
                params={'type': 'mouseWheel', 'x': at_x, 'y': at_y, 'deltaX': 0, 'deltaY': middle - height / 2}, session_id=cdp.session_id
            )
            await asyncio.sleep(0.15 if self.cursor.human else 0.06)
        await cdp.cdp_client.send.DOM.scrollIntoViewIfNeeded(params=params, session_id=cdp.session_id)
        return (await cdp.cdp_client.send.DOM.getContentQuads(params=params, session_id=cdp.session_id)).get('quads') or []

    async def _aim(self, control: dict[str, Any] | None, at: tuple[float, float] | None = None, through_covers: bool = False) -> Any:
        """Where the pointer presses the control: (cdp, x, y) at a point of its own box, an ActionResult when something else lies
        over it there (never pressed through), or None when it has no place on screen."""
        node = self._nodes.get((control or {}).get('index'))
        if node is None:
            return None
        cdp = await self.session.cdp_client_for_node(node)
        quads = await self._bring_into_view(cdp, node.backend_node_id)
        fx, fy = at or self.cursor.aim()
        aim = await self._live_state(control, _AIM_JS, fx, fy)
        if not isinstance(aim, dict):  # can't be asked, as in some frames: the middle of Chrome's own box for it
            return (cdp, *point_in_quad(quads[0], 0.5, 0.5)) if quads else None
        if not aim.get('ok') and not through_covers:
            if aim.get('covered_by'):
                return ActionResult(False, refused=CONTROL_COVERED, deferred=True, error=f"covered by {aim['covered_by']}"[:200])
            return None
        fx, fy = (aim.get('fx', fx), aim.get('fy', fy)) if aim.get('ok') else (0.5, 0.5)
        if aim.get('via') == 'label':
            quads = await self._label_quads(cdp, control)
        return (cdp, *point_in_quad(quads[0], fx, fy)) if quads else None

    async def _label_quads(self, cdp: Any, control: dict[str, Any] | None) -> list[Any]:
        node = self._nodes[(control or {}).get('index')]
        try:
            resolved = await cdp.cdp_client.send.DOM.resolveNode(params={'backendNodeId': node.backend_node_id}, session_id=cdp.session_id)
            label = await cdp.cdp_client.send.Runtime.callFunctionOn(
                params={'objectId': resolved['object']['objectId'], 'functionDeclaration': _LABEL_JS}, session_id=cdp.session_id
            )
            described = await cdp.cdp_client.send.DOM.describeNode(params={'objectId': label['result']['objectId']}, session_id=cdp.session_id)
            return await self._bring_into_view(cdp, described['node']['backendNodeId'])
        except Exception:
            return []

    async def _move_to(self, cdp: Any, x: float, y: float, held: bool = False, least: int = 0) -> None:
        """The pointer goes along a path to (x, y), as a hand moves a mouse: the page sees every point, so a menu that opens on
        movement, or a list that follows a drag, reacts as it would for a person."""
        points = self.cursor.path(x, y)
        if len(points) < least:  # a drag moves in small steps whatever the pace: sortable lists follow movement, not jumps
            x0, y0 = x if self.cursor.x is None else self.cursor.x, y if self.cursor.y is None else self.cursor.y
            points = [(x0 + (x - x0) * i / least, y0 + (y - y0) * i / least) for i in range(1, least + 1)]
        for px, py in points:
            await self._mouse(cdp, 'mouseMoved', px, py, held=held)
            self.cursor.arrived(px, py)
            await self._draw_cursor(px, py)
            if pause := self.cursor.step_pause() or (0.03 if held else 0):
                await asyncio.sleep(pause)

    async def _press(self, cdp: Any, x: float, y: float, button: str = 'left', clicks: int = 1, hold: float = 0) -> None:
        if pause := self.cursor.settle_pause():
            await asyncio.sleep(pause)
        await self._draw_cursor(x, y, pressed=True)
        await self._mouse(cdp, 'mousePressed', x, y, button=button, clicks=clicks)
        if hold or self.cursor.human:
            await asyncio.sleep(hold or self.cursor.rng.uniform(0.05, 0.11))
        await self._mouse(cdp, 'mouseReleased', x, y, button=button, clicks=clicks)

    async def _draw_cursor(self, x: float, y: float, pressed: bool = False) -> None:
        if not self.show_cursor:
            return
        try:
            page = await self.session.get_current_page()
            if page is not None:
                await page.evaluate(CURSOR_JS, x, y, pressed)
        except Exception:
            pass  # a page in the middle of loading has none for a moment: drawn again on the next move

    async def _hide_cursor(self, hidden: bool) -> None:
        if not self.show_cursor:
            return
        try:
            page = await self.session.get_current_page()
            if page is not None:
                await page.evaluate(HIDE_CURSOR_JS, hidden)
        except Exception:
            pass

    async def _click(self, control: dict[str, Any]) -> ActionResult:
        """A click as a person makes one: the pointer goes to a point of the control's own, and presses there. Something lying
        over that point, even a see-through layer, takes a person's click: it is named and never clicked through."""
        name = component_name(control)[:60]
        try:
            aim = await self._aim(control)
            if isinstance(aim, ActionResult):
                return aim
            if aim is None:
                return ActionResult(False, refused=AUTOMATION_FAILED, deferred=True, error=f'{name} has no place on screen to click')
            cdp, x, y = aim
            await self._move_to(cdp, x, y)
            await self._press(cdp, x, y)
        except Exception as e:
            return ActionResult(False, error=str(e)[:200])
        return ActionResult(True, content=f'clicked {name}')

    async def _input(self, control: dict[str, Any], text: str) -> ActionResult:
        """Typed as a person types: a click into the field, what was there selected and deleted, then the keys one by one; a long
        text is pasted. Read back after (_read_back), which tries the other way if it didn't land."""
        way = 'insert' if len(text) > LONG_TEXT else 'keys'
        try:
            focused = await self._type_into(control, text, way)
        except Exception as e:
            return ActionResult(False, error=str(e)[:200])
        self._typed_way = way if focused else 'none'
        if not focused:
            covered = await self._aim(control)
            if isinstance(covered, ActionResult):
                return covered
            return ActionResult(False, refused=AUTOMATION_FAILED, deferred=True, error=f'{component_name(control)[:60]} did not take the focus')
        return ActionResult(True, content=f'typed into {component_name(control)[:60]}')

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
        node = self._nodes[control.get('index')]
        cdp = await self.session.cdp_client_for_node(node)
        if self.keyboard_only:
            if not await self._focus_by_keys(control):
                return self._keyboard_finding(control, 'keyboard-unreachable', 'cannot be reached with the Tab key', '')
        else:
            aim = await self._aim(control)
            if not isinstance(aim, tuple):
                return (
                    aim
                    if isinstance(aim, ActionResult)
                    else ActionResult(False, refused=AUTOMATION_FAILED, deferred=True, error=f'{name} has no place on screen')
                )
            _, x, y = aim
            await self._move_to(cdp, x, y)
            await self._press(cdp, x, y)  # opens the list; the arrow keys move in it either way
            if await self._live_state(control, _HAS_FOCUS_JS) is not True:
                return ActionResult(False, refused=AUTOMATION_FAILED, deferred=True, error=f'{name} did not take the focus')
        steps = where['wanted'] - max(where.get('now', 0), 0)
        key = ('ArrowDown', 40) if steps >= 0 else ('ArrowUp', 38)
        for _ in range(abs(steps)):
            await cdp.cdp_client.send.Input.dispatchKeyEvent(
                params={'type': 'rawKeyDown', 'key': key[0], 'code': key[0], 'windowsVirtualKeyCode': key[1]}, session_id=cdp.session_id
            )
            await cdp.cdp_client.send.Input.dispatchKeyEvent(
                params={'type': 'keyUp', 'key': key[0], 'code': key[0], 'windowsVirtualKeyCode': key[1]}, session_id=cdp.session_id
            )
            if pause := self.cursor.key_pause():
                await asyncio.sleep(pause)
        # Enter on a closed list could send the form, so the open list is left as a person moves on to the next field: Tab
        await self._key('Tab')
        return ActionResult(True, content=f"chose '{wanted[:40]}' in {name}")

    async def _centre(self, control: dict[str, Any] | None) -> tuple[Any, float, float] | None:
        """Where the control's middle is on screen, after bringing it into view. From Chrome's own layout, so a control in an
        iframe gets the place a mouse must go, not its place inside the frame."""
        node = self._nodes.get((control or {}).get('index'))
        if node is None:
            return None
        cdp = await self.session.cdp_client_for_node(node)
        params: Any = {'backendNodeId': node.backend_node_id}
        await cdp.cdp_client.send.DOM.scrollIntoViewIfNeeded(params=params, session_id=cdp.session_id)
        quads = (await cdp.cdp_client.send.DOM.getContentQuads(params=params, session_id=cdp.session_id)).get('quads') or []
        if not quads:
            return None
        quad = quads[0]
        return cdp, sum(quad[0::2]) / 4, sum(quad[1::2]) / 4

    @staticmethod
    async def _mouse(cdp: Any, kind: str, x: float, y: float, held: bool = False, button: str = 'left', clicks: int = 1) -> None:
        pressing = kind in ('mousePressed', 'mouseReleased')
        await cdp.cdp_client.send.Input.dispatchMouseEvent(
            params={
                'type': kind,
                'x': x,
                'y': y,
                'button': button if pressing or held else 'none',
                'buttons': ({'left': 1, 'right': 2}[button] if held or kind == 'mousePressed' else 0),
                'clickCount': clicks if pressing else 0,
            },
            session_id=cdp.session_id,
        )

    async def _drag(self, cdp: Any, x: float, y: float, target: dict[str, Any] | None) -> ActionResult:
        """Press, move in steps, release, as a hand does. A list sorted by script follows the mouse; an HTML5 drag (draggable=true)
        doesn't start from synthetic moves in a headless browser, so Chrome is asked to hand the drag over and it is dropped on the
        target the same way a real one would be."""
        client = cdp.cdp_client
        if id(client) not in self._drags_heard:
            client.register.Input.dragIntercepted(lambda event, session_id=None: setattr(self, '_drag_data', event.get('data')))
            self._drags_heard.add(id(client))
        self._drag_data = None
        await client.send.Input.setInterceptDrags(params={'enabled': True}, session_id=cdp.session_id)
        try:
            # Moving the mouse can move the page: a menu open under it closes and everything below shifts. So the mouse goes to
            # the item first, and the press is where the item is once the page has settled
            await asyncio.sleep(0.15)
            settled = await self._aim(self._dragged)
            if isinstance(settled, tuple):
                _, x, y = settled
                await self._move_to(cdp, x, y)
            await self._mouse(cdp, 'mousePressed', x, y)
            end = await self._aim(target, through_covers=True)
            if not isinstance(end, tuple):
                await self._mouse(cdp, 'mouseReleased', x, y)
                return ActionResult(False, error=f'{component_name(target or {})} has no place on screen')
            _, to_x, to_y = end
            await self._move_to(cdp, to_x, to_y, held=True, least=DRAG_STEPS)
            if self._drag_data is not None:
                for kind in ('dragEnter', 'dragOver', 'drop'):
                    await client.send.Input.dispatchDragEvent(
                        params={'type': kind, 'x': to_x, 'y': to_y, 'data': self._drag_data}, session_id=cdp.session_id
                    )
            await self._mouse(cdp, 'mouseReleased', to_x, to_y)
        finally:
            await client.send.Input.setInterceptDrags(params={'enabled': False}, session_id=cdp.session_id)
        return ActionResult(True, content=f'dropped on {component_name(target or {})}')

    def _read_beyond_the_viewport(self) -> None:
        """browser-use skips elements over 1000 px off screen, which suits an LLM choosing one action but not learning a whole page.
        A huge distance, not None: with None browser-use also skips moving iframe content to where the frame sits, so a button
        in an iframe seemed to lie over the page's own control at the same spot, and paint order dropped that control"""
        watchdog = self.session._dom_watchdog
        if watchdog is None:
            return
        if watchdog._dom_service is None:
            profile = self.session.browser_profile
            watchdog._dom_service = DomService(
                browser_session=self.session,
                logger=watchdog.logger,
                cross_origin_iframes=profile.cross_origin_iframes,
                paint_order_filtering=profile.paint_order_filtering,
                max_iframes=profile.max_iframes,
                max_iframe_depth=profile.max_iframe_depth,
                viewport_threshold=WHOLE_PAGE,
            )
        watchdog._dom_service.viewport_threshold = WHOLE_PAGE

    async def load_whole_page(self, rounds: int = MAX_SCROLL_ROUNDS) -> int:
        """Scrolls to the bottom and back, so content that loads on scrolling exists before the page is read: until the page stops
        growing, or rounds have passed, as an endless feed never stops. A request the scroll started is waited for, as a feed
        asks its server for the next items. Gives how many times the page grew."""
        page = await self.session.get_current_page()
        if page is None:
            return 0
        height, grew = None, 0
        for _ in range(rounds):
            # A page still loading may have no body yet: its height reads as 0, and the next round reads it again
            new_height = await page.evaluate('() => String(document.body ? document.body.scrollHeight : 0)')
            await self._wheel_to(page, 'end')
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
        await self._wheel_to(page, 'top')
        return grew

    async def _wheel_to(self, page: Any, where: str) -> None:
        """Turns the wheel to the end of the page or back to its top, where the pointer is, as a person scrolls. A page whose
        scrolling the wheel doesn't move, like one that scrolls an inner panel, is moved by the browser instead."""
        try:
            cdp = await self.session.get_or_create_cdp_session()
            metrics = await cdp.cdp_client.send.Page.getLayoutMetrics(session_id=cdp.session_id)
            view = metrics.get('cssLayoutViewport') or {}
            width, height = view.get('clientWidth') or 1280, view.get('clientHeight') or 720
            before = await page.evaluate('() => String(window.scrollY)')
            delta = 10**6 if where == 'end' else -(10**6)
            await cdp.cdp_client.send.Input.dispatchMouseEvent(
                params={'type': 'mouseWheel', 'x': self.cursor.x or width / 2, 'y': self.cursor.y or height / 2, 'deltaX': 0, 'deltaY': delta},
                session_id=cdp.session_id,
            )
            await asyncio.sleep(0.15)
            if await page.evaluate('() => String(window.scrollY)') != before:
                return
        except Exception:
            pass
        await page.evaluate(
            '() => { window.scrollTo({top: %s, left: 0, behavior: "instant"}); return "ok"; }' % ('document.body ? document.body.scrollHeight : 0' if where == 'end' else '0')
        )

    async def current_url(self) -> str:
        return await self.session.get_current_page_url()

    async def page_quality(self) -> dict[str, Any]:
        """Accessibility, speed and timing of the open page: see understanding/page_quality.py."""
        from qa_agents.learning_agent.understanding.page_quality import QUALITY_JS

        page = await self.session.get_current_page()
        return json.loads(await page.evaluate(QUALITY_JS)) if page else {}

    async def accessibility_violations(self) -> tuple[str, list[dict[str, Any]]]:
        """axe-core's violations of WCAG A and AA on the open page, when a copy is kept locally; else the same rules checked by the
        driver. Returns which of the two read it, and the violations, axe-shaped."""
        from qa_agents.drivers.web_audit import AXE_RUN_JS, OWN_RULES_JS, SHOWN_PAGE_JS, axe_source, with_stricter

        page = await self.session.get_current_page()
        if page is None:
            return 'none', []
        if str(await page.evaluate(SHOWN_PAGE_JS)).lower() != 'true':  # this driver answers in text: 'False' is no page
            return 'none', []  # an XML or JSON answer, or an empty one, shown by the browser: no page for a person to use
        if source := axe_source():
            try:
                if await page.evaluate('() => typeof window.axe') != 'object':
                    await page.evaluate('() => {' + source + '\n}')
                return 'axe-core', with_stricter(json.loads(await page.evaluate(AXE_RUN_JS)), json.loads(await page.evaluate(OWN_RULES_JS)))
            except Exception as e:
                self.gaps_seen.append((await self.current_url(), f'axe-core did not run, so the own checks were used: {e}'[:200]))
        return 'own checks', json.loads(await page.evaluate(OWN_RULES_JS))

    async def focus_walk(self, stops: int = 20) -> list[dict[str, Any]]:
        """Tab through the page as a keyboard user does, a few stops, and at each say whether the focused control looks any
        different than without the focus: an outline, a shadow, a colour. Those that don't are where the focus can't be seen."""
        from qa_agents.drivers.web_audit import FOCUS_LOOK_JS, UNFOCUSED_LOOK_JS

        page = await self.session.get_current_page()
        if page is None:
            return []
        seen, walked = set(), []
        for _ in range(stops):
            await self._key('Tab')
            await asyncio.sleep(0.15)  # a focus style may fade in
            try:
                focused = json.loads(await page.evaluate(FOCUS_LOOK_JS) or 'null')
                if not focused or focused['where'] in seen:
                    break  # back at the start, or out of the page
                seen.add(focused['where'])
                plain = await page.evaluate(UNFOCUSED_LOOK_JS)
            except Exception:
                break
            walked.append({'where': focused['where'], 'name': focused['name'], 'visible': focused.get('inside') or focused['look'] != plain})
        return walked

    async def web_vitals(self) -> dict[str, Any]:
        """The open page's Core Web Vitals and weight, once it has loaded (up to MAX_WAIT_SECONDS): lcp, cls, inp and ttfb in
        ms (cls unitless), weight_kb, requests. INP needs an interaction, so one Tab is pressed first, as a keyboard user would."""
        from qa_agents.drivers.web_audit import VITALS_JS

        page = await self.session.get_current_page()
        if page is None:
            return {}
        for _ in range(MAX_WAIT_SECONDS * 4):
            if await page.evaluate('() => document.readyState') == 'complete':
                break
            await asyncio.sleep(0.25)
        await asyncio.sleep(0.3)  # the largest paint comes after the load
        await self._key('Tab')
        try:
            return json.loads(await page.evaluate(VITALS_JS))
        except Exception:
            return {}

    async def security_surface(self) -> dict[str, Any]:
        """What the open page shows of its security, without sending anything a visitor wouldn't: its headers, cookies, markup and
        text, its same-site scripts, what it loads insecurely, and the answers of its same-site links that the safety gate would
        let a click open (a link to sign out or delete is never followed)."""
        from qa_agents.drivers.web_audit import LINK_TEXT_JS, SECURITY_JS

        page = await self.session.get_current_page()
        if page is None:
            return {}
        try:
            surface = json.loads(await page.evaluate(SECURITY_JS))
        except Exception:
            return {}
        cdp = await self.session.get_or_create_cdp_session()
        try:
            cookies = (await cdp.cdp_client.send.Network.getCookies(params={'urls': [surface['url']]}, session_id=cdp.session_id)).get(
                'cookies'
            ) or []
        except Exception:
            cookies = []
        surface['cookies'] = [
            {'name': c.get('name'), 'httpOnly': bool(c.get('httpOnly')), 'secure': bool(c.get('secure')), 'sameSite': c.get('sameSite') or ''}
            for c in cookies
        ]
        answers = []
        for link in surface.pop('links', []):
            if self._judge_as_link(link, surface['url']).decision != SafetyDecisionStatus.ALLOWED:
                continue
            try:
                answers.append(json.loads(await page.evaluate(LINK_TEXT_JS, link)))
            except Exception:
                continue
        surface['link_answers'] = answers
        return surface

    async def broken_images(self) -> list[dict[str, str]] | None:
        from qa_agents.drivers.web_audit import BROKEN_IMAGES_JS

        page = await self.session.get_current_page()
        if page is None:
            return None
        try:
            return json.loads(await page.evaluate(BROKEN_IMAGES_JS))
        except Exception:
            return None

    async def screen_picture(self, width: int, height: int) -> tuple[bytes, list[list[int]]] | None:
        """The viewport at this size as a PNG, without the agent's pointer or status line, and the boxes of what changes on its
        own (times, dates, frames, live regions): what a visual comparison masks."""
        from qa_agents.drivers.web_audit import MASKS_JS

        page = await self.session.get_current_page()
        if page is None:
            return None
        cdp = await self.session.get_or_create_cdp_session()
        await cdp.cdp_client.send.Emulation.setDeviceMetricsOverride(
            params={'width': width, 'height': height, 'deviceScaleFactor': 1, 'mobile': width < 768}, session_id=cdp.session_id
        )
        try:
            await page.evaluate('() => { window.scrollTo({top: 0, left: 0, behavior: "instant"}); return document.fonts ? document.fonts.ready.then(() => 1) : 1; }')
            await asyncio.sleep(0.4)  # the layout settles at the new size
            masks = json.loads(await page.evaluate(MASKS_JS))
            shot = await self.screenshot()
        finally:
            await cdp.cdp_client.send.Emulation.clearDeviceMetricsOverride(session_id=cdp.session_id)
        return (base64.b64decode(shot), masks) if shot else None

    async def screenshot(self) -> str | None:
        page = await self.session.get_current_page()
        if page is None:
            return None
        await self._draw_status('')  # the LLM and the visual checks see the site, not our status line or pointer
        await self._hide_cursor(True)
        try:
            shot = await page.screenshot()
        finally:
            await self._draw_status(self.status)
            await self._hide_cursor(False)
        return shot

    async def small_screenshot(self, width: int = 640) -> bytes | None:
        """The page as a small JPEG, for a person watching in the app: a fraction of a full screenshot's size."""
        page = await self.session.get_current_page()
        if page is None:
            return None
        await self._draw_status('')
        try:
            shot = base64.b64decode(await page.screenshot(format='jpeg', quality=55))
        finally:
            await self._draw_status(self.status)
        try:
            from PIL import Image

            image = Image.open(io.BytesIO(shot))
            if image.width > width:
                image = image.convert('RGB').resize((width, round(image.height * width / image.width)))
                out = io.BytesIO()
                image.save(out, 'JPEG', quality=60)
                return out.getvalue()
        except Exception:
            pass  # without Pillow, or for an image it can't read, the full-size JPEG is still small enough
        return shot

    async def _live_state(self, control: dict[str, Any] | None, script: str = _LIVE_STATE_JS, *args: Any) -> Any:
        """What the element really holds right now. None if it can't be read, like inside some iframes."""
        node = self._nodes.get((control or {}).get('index'))
        if node is None:
            return None
        try:
            cdp = await self.session.cdp_client_for_node(node)
            resolved: Any = await cdp.cdp_client.send.DOM.resolveNode(params={'backendNodeId': node.backend_node_id}, session_id=cdp.session_id)
            result: Any = await cdp.cdp_client.send.Runtime.callFunctionOn(
                params=cast(Any, {
                    'objectId': resolved['object']['objectId'],
                    'functionDeclaration': script,
                    'returnByValue': True,
                    **({'arguments': [{'value': a} for a in args]} if args else {}),
                }),
                session_id=cdp.session_id,
            )
            return result['result']['value']
        except Exception:
            return None

    async def show_status(self, message: str) -> None:
        """One short line in the browser saying what's happening. Names of fields only, never what's typed. It can never stop a run."""
        self.status = message[:150]
        await self._draw_status(self.status)

    async def _draw_status(self, message: str) -> None:
        if not self.show_status_line:
            return
        try:
            page = await self.session.get_current_page()
            if page is not None:
                await page.evaluate(_STATUS_JS, message)
        except Exception:
            pass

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
        page = await self.session.get_current_page()
        if page is None:
            return False
        answer = await page.evaluate("() => { const e = document.activeElement; return String(!!e && 'value' in e && !String(e.value).trim()); }")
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

    async def _read_view(self) -> PageView:
        self._read_beyond_the_viewport()
        await self._draw_status(self.status)  # a new page has lost it
        state = await self.session.get_browser_state_summary(include_screenshot=False)
        selector_map = state.dom_state.selector_map if state.dom_state else {}
        controls = self.state_engine.extract_elements_from_dom_state(state.dom_state)
        for control in controls:
            # The page node keeps its visible text apart from its accessible name
            node = selector_map.get(control['index'])
            text = node.get_all_children_text() if node is not None and hasattr(node, 'get_all_children_text') else ''
            if isinstance(text, str) and text.strip():
                control['text_content'] = text.strip()[:200]
            control.update(_place_on_page(node))
            row = _row_of(node)
            if row:
                control['row_text'] = row
        name_the_nameless(controls)
        scope_fields(controls)
        self.controls = controls
        self._nodes = selector_map
        evidence: dict[str, Any] = {}
        survey: dict[str, Any] = {}
        page = await self.session.get_current_page()
        if page is not None:
            evidence = await collect_page_evidence(page)
            survey = json.loads(await page.evaluate(_SURVEY_JS))
        # What a site said in an alert or a confirm box, closed by browser-use's popups watchdog, is a reply like any text on the page
        said_in_popups = [m.split('] ', 1)[-1] for m in state.closed_popup_messages or []]
        text = '\n'.join([evidence.get('text') or '', *said_in_popups]).strip()
        self.errors_seen = [*self.errors_seen, *(evidence.get('errors') or [])][-100:]
        self.captcha = str(survey.get('captcha') or '')
        return PageView(
            state.url,
            evidence.get('title') or state.title or '',
            text,
            controls,
            list(self.calls) if self.network_capture else evidence.get('calls') or [],
            survey.get('texts') or [],
            bool(survey.get('canvases')) or len(text.strip()) < TOO_LITTLE_TEXT,
            bool(survey.get('dialog')),
            survey.get('hidden_links') or [],
            evidence.get('errors') or [],
            survey.get('items') or [],
            survey.get('structure') or [],
            survey.get('entities') or {},
            survey.get('widgets') or [],
            list(getattr(self.session, 'downloaded_files', None) or []),
            str(survey.get('captcha') or ''),
        )

    async def open_url(self, url: str) -> ActionResult:
        await self.back_to_first_tab()
        return await self.perform('navigate', None, url, url)

    async def _tab_ids(self) -> list[str]:
        try:
            return [t.target_id for t in await self.session.get_tabs()]
        except Exception:
            return []

    async def switch_target(self, target_id: str | None) -> ActionResult:
        """Moves to another tab or window, like one a link or a button just opened; None: the one opened last."""
        from browser_use.browser.events import SwitchTabEvent

        try:
            event = self.session.event_bus.dispatch(SwitchTabEvent(target_id=target_id))
            await event
            await event.event_result(raise_if_any=False, raise_if_none=False)
            return ActionResult(True, content=f'now in {await self.current_url()}')
        except Exception as e:
            return ActionResult(False, error=f'could not switch tab: {e}'[:200])

    async def _follow_new_tab(self, before: list[str], likely: bool = True) -> str:
        """A control that opened a tab or a window shows its answer there, as a person's eyes go to it: the driver moves there.
        Gives its address, or '' when nothing opened. A link that says it opens one is given longer, so every other click isn't
        slowed by waiting for a window that never comes."""
        for _ in range(12 if likely else 3):  # a window a script opens takes a moment to register
            new = [t for t in await self._tab_ids() if t not in before]
            if new:
                self.opener = self.opener or self.session.agent_focus_target_id
                await self.switch_target(new[-1])
                await self.settle()
                return await self.current_url()
            await asyncio.sleep(0.1)
        return ''

    async def back_to_first_tab(self) -> None:
        """Closes the tabs and windows the visit opened and goes back to the one it started in, so each flow starts there."""
        if not self.opener:
            return
        from browser_use.browser.events import CloseTabEvent

        opener, self.opener = self.opener, None
        for tab in await self._tab_ids():
            if tab != opener:
                with contextlib.suppress(Exception):
                    await self.session.event_bus.dispatch(CloseTabEvent(target_id=tab))
        await self.switch_target(opener)

    async def _use(self, control: dict[str, Any], value: str, current_url: str) -> ActionResult:
        """The action HTML says this control takes."""
        kind = action_kind(control)
        is_secret = kind == 'input' and str((control.get('attributes') or {}).get('type') or '').lower() == 'password' and bool(value)
        tabs = await self._tab_ids() if kind == 'click' else []
        result = await self.perform(kind, control, value, current_url, is_secret)
        likely = bool((control.get('attributes') or {}).get('target')) or 'window' in component_name(control).lower()
        if result.succeeded and kind == 'click' and tabs and (opened := await self._follow_new_tab(tabs, likely)):
            return ActionResult(True, content=f'opened a new tab or window: {opened}')
        if result.succeeded and kind == 'click' and (control.get('attributes') or {}).get('href'):
            await self._let_link_navigate(current_url)
        if result.succeeded and kind in ('input', 'select_dropdown') and value:
            return await self._read_back(control, kind, _typed(value), result, current_url)
        return result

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

    async def _type_into(self, control: dict[str, Any], text: str, way: str) -> bool:
        """Clicks into the control, empties it with select-all and delete, and puts the text in: inserted at once, as a paste
        does, or key by key. Gives whether the control had the focus, so keys went to it and nowhere else."""
        kind = str((control.get('attributes') or {}).get('type') or '').lower()
        segmented = kind in ('date', 'time', 'datetime-local')
        if self.keyboard_only:
            node = self._nodes.get(control.get('index'))
            if node is None:
                return False
            cdp = await self.session.cdp_client_for_node(node)
            focused = await self._focus_by_keys(control)
        else:
            # A date or time field is typed from its first part, so it is pressed near its left edge, where that part is
            start = await self._aim(control, at=(0.08, 0.5) if segmented else None)
            if not isinstance(start, tuple):
                return False
            cdp, x, y = start
            await self._move_to(cdp, x, y)
            await self._press(cdp, x, y)
            focused = await self._live_state(control, _HAS_FOCUS_JS) is True
        if segmented and way == 'keys':
            text = await self._segment_keys(kind, text)
        if not focused:
            return False
        send = lambda params: cdp.cdp_client.send.Input.dispatchKeyEvent(params=params, session_id=cdp.session_id)
        await send({'type': 'keyDown', 'key': 'a', 'code': 'KeyA', 'windowsVirtualKeyCode': 65, 'modifiers': 2, 'commands': ['selectAll']})
        await send({'type': 'keyUp', 'key': 'a', 'code': 'KeyA', 'windowsVirtualKeyCode': 65, 'modifiers': 2})
        await send({'type': 'keyDown', 'key': 'Backspace', 'code': 'Backspace', 'windowsVirtualKeyCode': 8})
        await send({'type': 'keyUp', 'key': 'Backspace', 'code': 'Backspace', 'windowsVirtualKeyCode': 8})
        if way == 'insert':
            await cdp.cdp_client.send.Input.insertText(params={'text': text}, session_id=cdp.session_id)
        else:
            for char in text:
                if char == '\n':
                    await send(
                        {'type': 'keyDown', 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13, 'text': '\r', 'unmodifiedText': '\r'}
                    )
                    await send({'type': 'keyUp', 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13})
                else:
                    await send({'type': 'keyDown', 'key': char, 'text': char, 'unmodifiedText': char})
                    await send({'type': 'keyUp', 'key': char})
                if pause := self.cursor.key_pause():
                    await asyncio.sleep(pause)
        await asyncio.sleep(0.1)
        return True

    async def _segment_keys(self, kind: str, value: str) -> str:
        """What a person types into a date or time field for an ISO value: its parts in the order the browser shows them, as
        12/09/2026 in the US and 09/12/2026 elsewhere, and a time's hour on a 12-hour clock with A or P where it shows one."""
        page = await self.session.get_current_page()
        try:
            language = str(await page.evaluate('() => navigator.language') or 'en-US') if page else 'en-US'
        except Exception:
            language = 'en-US'
        return segment_keys(kind, value, language)

    async def _let_link_navigate(self, url_before: str) -> None:
        """A single-page app changes its URL a moment after the click."""
        for _ in range(10):
            if await self.session.get_current_page_url() != url_before:
                return
            await asyncio.sleep(0.2)

    async def sign_out(self) -> None:
        """Forgets the session the way a new visitor has none: cookies, and this site's local and session storage, where single-page
        apps keep their tokens. Used to test a sign-in form, which a signed-in session never shows."""
        await self.session._cdp_clear_cookies()  # the public clear_cookies sends a command the browser connection lacks
        page = await self.session.get_current_page()
        if page is not None:
            with contextlib.suppress(Exception):  # a page without storage, like an error page, has nothing to forget
                await page.evaluate('() => { localStorage.clear(); sessionStorage.clear(); }')

    async def session_state(self) -> str:
        """A fingerprint of what the browser keeps for this site: cookies, including those scripts can't read, and local and session
        storage, from browser-use's own reader. When it changes, an action changed the session, like filling a basket or signing in."""
        # ponytail: a tracking cookie that changes on every page makes every flow look like it changed the session; ignore such
        # cookies by name if that shows up
        state = await self.storage_state()
        if state is None:
            return ''
        cookies = sorted((c.get('name'), c.get('value')) for c in state.get('cookies') or [])
        # The agent's own record of calls lives in session storage and changes on every request, so it isn't the site's state
        origins = [
            {**o, 'sessionStorage': [i for i in o.get('sessionStorage') or [] if not str(i.get('name')).startswith('__exploration')]}
            for o in state.get('origins') or []
        ]
        return json.dumps([cookies, origins], sort_keys=True, default=str)

    async def storage_state(self) -> dict[str, Any] | None:
        """Cookies and local and session storage, from browser-use's own reader. None if the browser can't say."""
        try:
            return await self.session._cdp_get_storage_state()
        except Exception:
            return None

    async def settle(self, longest: float = 3.0) -> None:
        """Waits until the requests an action started are answered and the page's text stops changing, up to a few seconds, so
        what is read next is the site's whole answer, not half of it."""
        page = await self.session.get_current_page()
        if page is None:
            return
        # A fingerprint of the text, not its length: the next page of a list is often the same length. Two unchanged looks in a row,
        # as a click's request can take a moment to start
        fingerprint = '() => { const t = document.body ? document.body.innerText : ""; let h = 0; for (let i = 0; i < t.length; i++) h = (h * 31 + t.charCodeAt(i)) | 0; return t.length + ":" + h; }'
        last, steady, waited = None, 0, 0.0
        while waited < longest:
            try:
                now = await page.evaluate(fingerprint)
            except Exception:
                return  # the page is loading another; reading it will wait for that
            pending = any(c['status'] is None and time.time() - c['at'] < longest for c in self.calls)
            steady = steady + 1 if now == last and not pending else 0
            if steady >= 2:
                return
            last, waited = now, waited + 0.3
            await asyncio.sleep(0.3)

    async def capture_calls_and_errors(self) -> None:
        """Records every API call and JavaScript error from the moment each page starts, since neither can be read afterwards.
        Without it the server's answers, the plainest evidence of what an action did, are never seen. Calls come from the browser's
        own network events, as browser-use's HAR watchdog reads them, so a classic form post and its redirect count too, and a page
        load loses nothing. Each event has one handler in cdp_use, so only events no watchdog listens to are used."""
        await self.session._cdp_add_init_script(ERROR_CAPTURE_SCRIPT)
        cdp_session = await self.session.get_or_create_cdp_session()
        await cdp_session.cdp_client.send.Network.enable(session_id=cdp_session.session_id)
        self.session.cdp_client.register.Network.requestWillBeSent(self._on_request)
        self.session.cdp_client.register.Network.responseReceivedExtraInfo(self._on_response)
        self.network_capture = True

    def _on_request(self, params: Any, session_id: str | None = None) -> None:
        request_id, request = params.get('requestId'), params.get('request') or {}
        if params.get('redirectResponse') and request_id in self._call_by_request:
            self._call_by_request[request_id]['status'] = params['redirectResponse'].get('status')  # a form answered with a redirect
            del self._call_by_request[request_id]
        if request_id in self._call_by_request:
            return  # the same event again, from another session watching this tab, like a watchdog's
        method = str(request.get('method') or 'GET').upper()
        if params.get('type') not in CALL_TYPES and not (params.get('type') == 'Document' and method != 'GET'):
            return
        # The body stays in this session only: the API catalog keeps its shape, never its values
        call = {
            'method': method,
            'url': request.get('url'),
            'fields': _field_names(request.get('postData')),
            'status': None,
            'id': request_id,
            'at': time.time(),
            'body': request.get('postData'),
            'session': session_id,
            'sent_as': next((str(v) for k, v in (request.get('headers') or {}).items() if k.lower() == 'content-type'), ''),
        }
        self.calls = [*self.calls[-99:], call]
        self._call_by_request[request_id] = call

    def _on_response(self, params: Any, session_id: str | None = None) -> None:
        call = self._call_by_request.get(params.get('requestId'))
        if call is not None:
            call['status'] = params.get('statusCode')
            call['type'] = next((str(v) for k, v in (params.get('headers') or {}).items() if k.lower() == 'content-type'), '')

    async def response_body(self, call: dict[str, Any]) -> Any:
        """What the server answered a call, if it answered JSON, read from the browser's own record of it."""
        if 'json' not in str(call.get('type')) or not call.get('id'):
            return None
        try:
            cdp_session = await self.session.get_or_create_cdp_session()
            answer = await cdp_session.cdp_client.send.Network.getResponseBody(
                params={'requestId': call['id']}, session_id=call.get('session') or cdp_session.session_id
            )
            body = answer.get('body') or ''
            return json.loads(base64.b64decode(body) if answer.get('base64Encoded') else body)
        except Exception:
            return None  # gone from the browser's buffer, or not JSON after all

    async def send_again(self, call: dict[str, Any], body: str, signed_out: bool = False) -> tuple[int | None, str]:
        """A write the page itself sent, sent again from the page with another body: same method, address, content type and
        cookies, or with no cookies at all when signed_out, as a visitor who never signed in would send it. Only a write the gate
        already let through, to an address a link could open, and never a delete. Redirects aren't followed: one answers 0.
        Gives the status and the start of the answer, or (None, '') when it was not sent or not answered."""
        method, url = str(call.get('method') or ''), str(call.get('url') or '')
        if method not in ('POST', 'PUT', 'PATCH') or self._judge_as_link(url, url).decision != SafetyDecisionStatus.ALLOWED:
            return None, ''
        page = await self.session.get_current_page()
        if page is None:
            return None, ''
        script = (
            "(m, u, b, t, c) => fetch(u, {method: m, body: b, headers: t ? {'Content-Type': t} : {}, credentials: c, redirect: 'manual'})"
            ".then(async r => r.status + ' ' + (await r.text()).slice(0, 300)).catch(() => '')"
        )
        try:
            answer = str(await page.evaluate(script, method, url, body, call.get('sent_as') or '', 'omit' if signed_out else 'same-origin'))
        except Exception:
            return None, ''
        status, _, text = answer.partition(' ')
        return (int(status), text) if status.isdigit() else (None, '')

    async def read_json(self, path: str) -> Any:
        """A GET of the site's own address, from the page with its cookies, as the page's own script would: the JSON answer, or
        None. Only an address a link could open."""
        page = await self.session.get_current_page()
        if page is None:
            return None
        try:
            url = str(await page.evaluate('(p) => new URL(p, location.href).href', path))
            if self._judge_as_link(url, url).decision != SafetyDecisionStatus.ALLOWED:
                return None
            text = str(await page.evaluate("(u) => fetch(u, {credentials: 'same-origin'}).then(r => r.ok ? r.text() : '').catch(() => '')", url))
            return json.loads(text) if text else None
        except Exception:
            return None

    async def guard_page_loads(self) -> None:
        """Stops a page load that isn't allowed before it happens, whatever started it: a script, a redirect, or a new tab."""
        await PreCommitNavigationEnforcer(self.session, _EveryPageLoadAsALink(self)).attach()  # type: ignore[arg-type]

    async def left_the_site(self, start_url: str) -> bool:
        return urlsplit(await self.session.get_current_page_url()).hostname != urlsplit(start_url).hostname

    async def place_refusal(self, start_url: str) -> str:
        """Why the browser must not stay where it is now, or ''. A single-page app changes its URL without loading a page, so
        guard_page_loads can't see it, and this catches it straight after the action, before anything else is done there."""
        # ponytail: after the fact for in-app URL changes; wrapping history.pushState would stop them before, if this proves too late
        if await self.left_the_site(start_url):
            return 'LEAVES_THE_SITE'
        url = await self.session.get_current_page_url()
        decision = self._judge_as_link(url, url)
        return '' if decision.decision == SafetyDecisionStatus.ALLOWED else decision.reason_code


async def start_web_driver(
    url: str,
    gate: ExplorationSafetyGate,
    *,
    headless: bool,
    files_dir: Any,
    downloads_path: Any,
    storage_state: Any = None,
    allow_forms: bool = False,
    allow_scripts: bool = False,
    upload_files: list[str] | None = None,
    extraction_llm: Any = None,
    approvals: Approvals | None = None,
    keyboard_only: bool = False,
    vision: Any = None,
    pace: str | None = None,
) -> WebDriver:
    """A browser of its own on the site, every page load guarded and every call recorded. Its close() ends the browser."""
    from browser_use.browser import BrowserProfile

    session = BrowserSession(
        browser_profile=BrowserProfile(
            headless=headless,
            keep_alive=False,
            allowed_domains=[urlsplit(url).hostname or ''],
            minimum_wait_page_load_time=0.3,
            wait_for_network_idle_page_load_time=0.7,
            storage_state=storage_state,
            downloads_path=downloads_path,
        )
    )
    try:
        await session.start()
        driver = WebDriver(
            session,
            gate,
            allow_forms=allow_forms,
            allow_scripts=allow_scripts,
            upload_files=upload_files,
            files_dir=files_dir,
            extraction_llm=extraction_llm,
            show_status=not headless,
        )
        driver.approvals = approvals
        driver.keyboard_only = keyboard_only
        driver.vision = vision
        driver.cursor = Cursor(pace or ('fast' if headless else 'human'))  # benches fast; a watched run at a person's pace
        driver.show_cursor = not headless  # the agent's own pointer drawn in the page, never the computer's
        await driver.guard_page_loads()
        await driver.capture_calls_and_errors()
        return driver
    except BaseException:
        await session.kill()
        raise
