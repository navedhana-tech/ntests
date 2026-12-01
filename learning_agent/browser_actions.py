"""
Everything the agent does in the browser. All of browser-use's actions are available through its tools
registry, and every one passes action_refusal first. The answer there is final: nothing the LLM says
can get around it. An action added to the registry later stays refused until it is reviewed here.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

import browser_use.agent.service  # noqa: F401  # tools and agent import each other, so the agent has to load first
from browser_use.browser import BrowserSession
from browser_use.dom.service import DomService
from browser_use.exploration.live_page import ERROR_CAPTURE_SCRIPT, collect_page_evidence
from browser_use.exploration.precommit import PreCommitNavigationEnforcer
from browser_use.exploration.safety import ExplorationSafetyGate, SafetyDecisionStatus
from browser_use.exploration.state_engine import StateEngine
from browser_use.filesystem.file_system import FileSystem
from browser_use.knowledge.memory_graph import component_id, component_name
from browser_use.learning_agent.browser_actions_kinds import action_kind
from browser_use.learning_agent.task_groups import fields_for, is_submit_type, scope_fields
from browser_use.learning_agent.understanding.widgets import SURVEY_JS as WIDGETS_JS
from browser_use.tools.service import Tools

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


# Actions on a control, judged by the safety gate
CONTROL_ACTIONS = ('click', 'input', 'select_dropdown')
# Only read the page, move around it, or use the agent's own folder of files
NO_SITE_EFFECT_ACTIONS = (
    'done', 'go_back', 'wait', 'switch', 'close', 'extract', 'search_page', 'find_elements', 'scroll', 'find_text',
    'screenshot', 'save_as_pdf', 'dropdown_options', 'write_file', 'replace_file', 'read_file',
)
MAX_WAIT_SECONDS = 10
_LIVE_STATE_JS = """function() {
    const box = this.getBoundingClientRect(), style = getComputedStyle(this);
    return {
        value: this.isContentEditable ? this.innerText : (this.value ?? ''),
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
        line.style.cssText = 'all:initial;position:fixed;left:50%;bottom:10px;transform:translateX(-50%);z-index:2147483647;pointer-events:none;background:rgba(20,20,20,.88);color:#fff;font:13px/1.4 sans-serif;padding:5px 12px;border-radius:6px;max-width:80vw;white-space:nowrap;overflow:hidden;text-overflow:ellipsis';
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
    while (box.parentElement && box.parentElement !== document.body && box.parentElement.querySelectorAll(fields).length === 1) box = box.parentElement;
    const ids = [this.getAttribute('aria-errormessage'), this.getAttribute('aria-describedby')].join(' ').split(/\\s+/).filter(Boolean);
    const linked = ids.map(id => (document.getElementById(id)?.innerText || '').trim()).filter(Boolean);
    return [box.innerText || '', ...linked].join('\\n');
}"""
ACTION_WORDS = {'click': 'Clicking', 'input': 'Typing into', 'select_dropdown': 'Choosing in'}
REQUIRED_FIELDS_EMPTY, CONTROL_NOT_READY = 'REQUIRED_FIELDS_EMPTY', 'CONTROL_NOT_READY'
READY_LOOKS = 6
READY_WAIT_SECONDS = 0.5
MAX_SCROLL_ROUNDS = 5  # an endless feed would otherwise never finish
TOO_LITTLE_TEXT = 50  # characters, below which the page's meaning must be in pictures

_SURVEY_JS = """() => {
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
        .map(c => (c.innerText || '').trim().replace(/\\s+/g, ' ').slice(0, 150)).filter(Boolean).slice(0, 30) : [];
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
""" + WIDGETS_JS + """
    return JSON.stringify({texts, canvases: document.querySelectorAll('canvas').length, dialog, hidden_links, items, structure, entities: {types: [...types].slice(0, 10), tables}, widgets});
}"""


@dataclass
class PageView:
    url: str
    title: str
    text: str
    controls: list[dict[str, Any]]
    api_calls: list[dict[str, Any]] = field(default_factory=list)
    texts: list[dict[str, str]] = field(default_factory=list)  # headings, paragraphs and other text that isn't a control
    hard_to_read: bool = False  # its meaning may be in pictures or canvas, not in text
    dialog_open: bool = False
    hidden_links: list[dict[str, str]] = field(default_factory=list)  # in menus that open on hover, say: pages to open by URL, never controls to click
    errors: list[str] = field(default_factory=list)  # JavaScript errors and failed requests since this page started loading
    items: list[str] = field(default_factory=list)  # the page's repeated items, like product cards or result rows, in order
    structure: list[str] = field(default_factory=list)  # tag paths outside navigation, to tell templates apart
    entities: dict[str, Any] = field(default_factory=dict)  # schema.org types and table columns the page declares
    widgets: list[dict[str, Any]] = field(default_factory=list)  # tabs, tables, pagination, filters, dialogs, search: understanding/widgets.py


VALUE_DID_NOT_LAND = 'the value typed did not land in the field: a miss of the tool, not an answer from the site'


@dataclass
class ActionResult:
    succeeded: bool
    refused: str = ''  # why it wasn't allowed
    deferred: bool = False  # refused only because forms aren't allowed in this run
    error: str = ''
    content: str = ''  # what the action found, like text from extract
    missing: list[dict[str, Any]] = field(default_factory=list)  # fields a normal submit fills first: every empty one in its form
    required: list[str] = field(default_factory=list)  # of those, the ones the site requires, without which it can't succeed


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

    def __init__(self, actions: BrowserActions):
        self.actions = actions
        self.policy = actions.safety_gate.policy

    def validate_url(self, url: str, action_type: str = '', **_: Any) -> Any:
        return self.actions._judge_as_link(url, url)

    def validate_network_request(self, url: str, resource_type: str | None = None, is_redirect: bool = False, **_: Any) -> Any:
        decision = self.actions.safety_gate.validate_network_request(url, resource_type, is_redirect)
        if decision.decision == SafetyDecisionStatus.ALLOWED and (is_redirect or resource_type == 'Document'):
            return self.validate_url(url)
        return decision


class BrowserActions:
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
        self.extraction_llm = extraction_llm
        self.show_status_line = show_status
        self.status = ''
        self.tools = Tools()
        self.state_engine = StateEngine(knowledge_store=None)  # only its element extraction is used, which stores nothing
        self.controls: list[dict[str, Any]] = []
        self._nodes: dict[int, Any] = {}
        self.flow_intent = 'normal'
        self.left_empty: set[str] = set()  # optional fields the agent chose not to fill in this flow, so they don't stop the submit
        self.on_check: Any = lambda check: None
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

    def capabilities(self) -> dict[str, dict[str, Any]]:
        """Every action browser-use has, read from its registry, so what it adds later shows up here too."""
        return {
            name: {
                'params': [k for k, f in action.param_model.model_fields.items() if f.is_required() and k != 'index'],
                'needs_control': 'index' in action.param_model.model_fields and action.param_model.model_fields['index'].is_required(),
            }
            for name, action in self.tools.registry.registry.actions.items()
        }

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

    def action_refusal(self, action: str, params: dict[str, Any], control: dict[str, Any] | None, url: str) -> ActionResult | None:
        """Why this action may not run, or None. Fails closed: what isn't listed here is refused."""
        if control and control.get('unnamed') and action != 'input' and not (control.get('attributes') or {}).get('href'):
            return ActionResult(False, refused='UNREADABLE_CONTROL')  # nothing says what it does, so the gate couldn't judge it
        if action in CONTROL_ACTIONS:
            decision = self.safety_gate.evaluate_action(action, params, control or {}, url)
        elif action == 'navigate':
            decision = self._judge_as_link(str(params.get('url') or ''), url)
        elif action == 'search':
            decision = self._judge_as_link('https://duckduckgo.com/', url)  # it leaves the site for a search engine
        elif action == 'send_keys':
            if 'enter' in str(params.get('keys')).lower() and not self.allow_forms:
                return ActionResult(False, refused='ENTER_CAN_SUBMIT_A_FORM', deferred=True)
            decision = self.safety_gate.evaluate_action('input', {'text': params.get('keys')}, {}, url)  # catches card numbers
        elif action == 'upload_file':
            return None if params.get('path') in self.upload_files else ActionResult(False, refused='FILE_NOT_ALLOWED')
        elif action == 'evaluate':
            # JavaScript could press anything on the page without the gate seeing it, so people have to turn it on
            return None if self.allow_scripts else ActionResult(False, refused='SCRIPTS_NOT_ALLOWED')
        elif action in NO_SITE_EFFECT_ACTIONS:
            return None
        else:
            return ActionResult(False, refused='ACTION_NOT_REVIEWED')
        if decision.decision == SafetyDecisionStatus.ALLOWED:
            return None
        return ActionResult(False, refused=decision.reason_code, deferred=decision.decision == SafetyDecisionStatus.DEFERRED)

    def _judge_as_link(self, destination: str, url: str) -> Any:
        """Judged as a link, because the gate only reads where a link goes for clicks, and /delete-account must be refused here too."""
        return self.safety_gate.evaluate_action('click', {}, {'tag_name': 'a', 'attributes': {'href': destination}}, url)

    async def perform(self, action: str, control: dict[str, Any] | None, value: str, url: str, is_secret: bool = False) -> ActionResult:
        if action not in self.tools.registry.registry.actions:
            return ActionResult(False, error=f'browser-use has no action named {action}')
        params = self.params_for(action, control, value)
        refusal = self.action_refusal(action, params, control, url)
        if refusal is not None:
            return refusal
        if control is not None and action in CONTROL_ACTIONS:
            not_ready = await self._precondition_refusal(control)
            if not_ready is not None:
                return not_ready
            await self.show_status(f'{ACTION_WORDS[action]} {component_name(control)[:60]}')
        if action == 'send_keys' and 'enter' in str(params.get('keys')).lower() and self.flow_intent == 'normal' and await self._focused_field_is_empty():
            return ActionResult(False, refused=REQUIRED_FIELDS_EMPTY, deferred=True)  # Enter submits, so it passes the same rule as a button
        if action == 'wait':
            seconds = str(params.get('seconds') or '')
            params['seconds'] = min(int(seconds) if seconds.isdigit() else 3, MAX_WAIT_SECONDS)  # whoever planned it, a wait never crashes
        secrets = None
        if is_secret:  # browser-use then keeps the value out of its logs
            params['text'], secrets = '<secret>value</secret>', {'value': value}
        try:
            result = await self.tools.registry.execute_action(
                action, params, browser_session=self.session, page_extraction_llm=self.extraction_llm, file_system=self.file_system,
                sensitive_data=secrets, available_file_paths=self.upload_files,
            )
        except Exception as e:
            return ActionResult(False, error=str(e)[:200])
        if isinstance(result, str):
            return ActionResult(True, content=result)
        error = getattr(result, 'error', None)
        return ActionResult(not error, error=str(error or '')[:200], content=str(getattr(result, 'extracted_content', '') or ''))

    def _read_beyond_the_viewport(self) -> None:
        """browser-use skips elements over 1000 px off screen, which suits an LLM choosing one action but not learning a whole page."""
        watchdog = self.session._dom_watchdog
        if watchdog is None:
            return
        if watchdog._dom_service is None:
            profile = self.session.browser_profile
            watchdog._dom_service = DomService(
                browser_session=self.session, logger=watchdog.logger, cross_origin_iframes=profile.cross_origin_iframes, paint_order_filtering=profile.paint_order_filtering,
                max_iframes=profile.max_iframes, max_iframe_depth=profile.max_iframe_depth, viewport_threshold=None,
            )
        watchdog._dom_service.viewport_threshold = None

    async def load_whole_page(self) -> None:
        """Scrolls to the bottom and back, so content that loads on scrolling exists before the page is read."""
        page = await self.session.get_current_page()
        if page is None:
            return
        height = None
        for _ in range(MAX_SCROLL_ROUNDS):
            # A page still loading may have no body yet: its height reads as 0, and the next round reads it again
            new_height = await page.evaluate('() => { const h = document.body ? document.body.scrollHeight : 0; window.scrollTo(0, h); return String(h); }')
            if new_height == height:
                break
            height = new_height
            await asyncio.sleep(0.4)
        await page.evaluate('() => { window.scrollTo(0, 0); return "top"; }')

    async def current_url(self) -> str:
        return await self.session.get_current_page_url()

    async def screenshot(self) -> str | None:
        page = await self.session.get_current_page()
        if page is None:
            return None
        await self._draw_status('')  # the LLM should see the site, not our status line
        shot = await page.screenshot()
        await self._draw_status(self.status)
        return shot

    async def _live_state(self, control: dict[str, Any], script: str = _LIVE_STATE_JS) -> Any:
        """What the element really holds right now. None if it can't be read, like inside some iframes."""
        node = self._nodes.get(control.get('index'))
        if node is None:
            return None
        try:
            cdp = await self.session.cdp_client_for_node(node)
            resolved = await cdp.cdp_client.send.DOM.resolveNode(params={'backendNodeId': node.backend_node_id}, session_id=cdp.session_id)
            result = await cdp.cdp_client.send.Runtime.callFunctionOn(
                params={'objectId': resolved['object']['objectId'], 'functionDeclaration': script, 'returnByValue': True}, session_id=cdp.session_id,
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

    async def _precondition_refusal(self, control: dict[str, Any]) -> ActionResult | None:
        """The one place every use of a control passes, whoever planned it: the LLM, the agent's rules, or a replay."""
        check = await self.check_before_action(control)
        # Empty fields come first: many forms keep their submit button disabled until the fields are filled
        # A normal flow means to succeed, as a person filling the form in would, so every empty field is filled, not only those the
        # site marks required: many sites check some fields, like a password, only in their own script
        if check['submit_type'] and self.flow_intent == 'normal' and (check['empty_fields'] or set(check['blank_fields']) - self.left_empty):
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
            'control': component_name(control), 'submit_type': is_submit_type(control), 'empty_fields': [], 'fields': 0, 'unreadable': int(state is None),
            'page_ready': state is None or state['page_loaded'], 'control_ready': state is None or (state['visible'] and state['enabled']),
            'blank_fields': [],
        }
        if check['submit_type']:
            fields = fields_for(control, self.controls)
            states = [(field, await self._live_state(field)) for field in fields]
            shown = [(field, s) for field, s in states if s is None or s['visible']]
            check['fields'] = len(shown)
            check['unreadable'] += sum(s is None for _, s in shown)  # never counted as fine: a meter that can't read must say so
            empty = [(field, s) for field, s in shown if s is not None and not str(s['value']).strip()]
            required = [field for field, s in empty if s['required']]
            # With no field marked required, a form with every field empty still has nothing to send, like a search box
            check['empty_fields'] = [component_name(f) for f in required] or ([component_name(f) for f, _ in empty] if empty and len(empty) == len(shown) else [])
            check['blank_fields'] = [component_name(f) for f, _ in empty]
        return check

    async def read_page(self) -> PageView:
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
        return PageView(
            state.url, evidence.get('title') or state.title or '', text, controls, list(self.calls) if self.network_capture else evidence.get('calls') or [],
            survey.get('texts') or [], bool(survey.get('canvases')) or len(text.strip()) < TOO_LITTLE_TEXT, bool(survey.get('dialog')),
            survey.get('hidden_links') or [], evidence.get('errors') or [], survey.get('items') or [], survey.get('structure') or [], survey.get('entities') or {},
            survey.get('widgets') or [],
        )

    async def open_url(self, url: str) -> ActionResult:
        return await self.perform('navigate', None, url, url)

    async def use_control(self, control: dict[str, Any], value: str, current_url: str) -> ActionResult:
        """The action HTML says this control takes."""
        kind = action_kind(control)
        is_secret = kind == 'input' and str((control.get('attributes') or {}).get('type') or '').lower() == 'password' and bool(value)
        result = await self.perform(kind, control, value, current_url, is_secret)
        if result.succeeded and kind == 'click' and (control.get('attributes') or {}).get('href'):
            await self._let_link_navigate(current_url)
        if result.succeeded and kind == 'input' and value:
            # Typing that left the field empty is the tool missing, not the site refusing: said here, so what follows, like
            # "this field is required", is never learned as how the site treats a filled-in form
            # ponytail: only an empty field counts; a value the site reformats (a date mask) still passes. Compare text if misses show up
            state = await self._live_state(control)
            if state is not None and not str(state.get('value') or '').strip():
                return ActionResult(False, error=VALUE_DID_NOT_LAND)
        return result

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
            try:
                await page.evaluate('() => { localStorage.clear(); sessionStorage.clear(); }')
            except Exception:
                pass  # a page without storage, like an error page, has nothing to forget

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
        origins = [{**o, 'sessionStorage': [i for i in o.get('sessionStorage') or [] if not str(i.get('name')).startswith('__exploration')]}
                   for o in state.get('origins') or []]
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
        call = {'method': method, 'url': request.get('url'), 'fields': _field_names(request.get('postData')), 'status': None,
                'id': request_id, 'at': time.time(), 'body': request.get('postData'), 'session': session_id}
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
            answer = await cdp_session.cdp_client.send.Network.getResponseBody(params={'requestId': call['id']}, session_id=call.get('session') or cdp_session.session_id)
            body = answer.get('body') or ''
            return json.loads(base64.b64decode(body) if answer.get('base64Encoded') else body)
        except Exception:
            return None  # gone from the browser's buffer, or not JSON after all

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
