"""
The driver contract: what the learner, the tester and the judge need from any platform, and nothing more. A driver shows a
Screen of Controls and does an Action; everything else (DOM, CDP, Android's accessibility tree) stays inside the driver.
See docs/DRIVERS.md.

The safety gate sits above every driver: act() and the convenience methods built on it pass action_refusal and the
approvals first, with the same code for every platform, before the platform does anything.
"""

from __future__ import annotations

import asyncio
import os
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from qa_agents.exploration.safety import SafetyDecisionStatus
from qa_agents.knowledge.memory_graph import component_name
from qa_agents.learning_agent.approvals import ASKABLE
from qa_agents.learning_agent.browser_actions_kinds import action_kind

# One vocabulary for every platform. A driver says in capabilities() which of these it can do
ACTIONS = ('click', 'tap', 'type', 'clear', 'key', 'select', 'check', 'scroll', 'hover', 'drag', 'long_press', 'swipe', 'back',
           'forward', 'reload', 'close_tab', 'upload', 'switch_target', 'open', 'wait_for')
# Why a driver didn't act, in words every platform shares
REQUIRED_FIELDS_EMPTY, CONTROL_NOT_READY, CONTROL_COVERED = 'REQUIRED_FIELDS_EMPTY', 'CONTROL_NOT_READY', 'CONTROL_COVERED'
VALUE_DID_NOT_LAND = 'the value typed did not land in the field: a miss of the tool, not an answer from the site'
# Every way the driver knows was tried and the control still didn't take the value: the tool failed, so nothing that follows is
# the site's behaviour, and nothing is learned from it
AUTOMATION_FAILED = 'AUTOMATION_FAILED'
# A CAPTCHA stops bots by design, so it is never solved or tried: it is reported as a gap the client opens for testing
CAPTCHA = 'CAPTCHA_NEEDS_TEST_BYPASS'
# In keyboard-only mode, a control the keys can't reach or use: an accessibility finding, and the step is not used
NOT_BY_KEYBOARD = 'NOT_BY_KEYBOARD'
CAPTCHA_GAP = 'a CAPTCHA guards this page: it needs a test-mode bypass from the client (a test key, or a switch that turns it off in the test environment)'
SIGNALS = ('network', 'console', 'app_log', 'dialogs', 'crashes', 'timings')
# The name the safety gate judges each action by: tapping is clicking, typing is input, whatever the platform
GATE_NAMES = {'click': 'click', 'tap': 'click', 'long_press': 'click', 'check': 'click', 'type': 'input', 'clear': 'input',
              'select': 'select_dropdown', 'key': 'send_keys', 'open': 'navigate', 'upload': 'upload_file', 'back': 'go_back',
              'forward': 'go_forward', 'reload': 'reload', 'close_tab': 'close',
              'wait_for': 'wait', 'scroll': 'scroll', 'swipe': 'scroll', 'switch_target': 'switch', 'hover': 'hover', 'drag': 'drag'}
# The knowledge layer still keys a control by tag and attributes, so a control of another platform is described in those terms
TAG_OF_ROLE = {'button': 'button', 'link': 'a', 'textbox': 'input', 'searchbox': 'input', 'checkbox': 'input', 'radio': 'input',
               'switch': 'input', 'combobox': 'select', 'listbox': 'select', 'option': 'option', 'cell': 'td', 'gridcell': 'td',
               'row': 'tr', 'tab': 'button', 'menuitem': 'button', 'image': 'img', 'heading': 'h2', 'text': 'span'}
TYPE_OF_ROLE = {'checkbox': 'checkbox', 'radio': 'radio', 'switch': 'checkbox', 'searchbox': 'search'}

def landed(wanted: str, got: str) -> bool:
    """Whether what a control holds is what was put in it, as a person reading it back would judge: the same letters and digits,
    whatever a mask added around them, like "(555) 123-4567" for 5551234567, or cut short by the field's own length limit."""
    norm = lambda text: ''.join(c for c in str(text).lower() if c.isalnum())
    w, g = norm(wanted), norm(got)
    if not g:
        return not w
    return g == w or w.startswith(g) or w in g


# Actions on a control, judged by the safety gate
CONTROL_ACTIONS = ('click', 'input', 'select_dropdown')
# Only read the page, move around it, or use the agent's own folder of files
NO_SITE_EFFECT_ACTIONS = (
    'done', 'go_back', 'go_forward', 'wait', 'switch', 'close', 'scroll_to_end', 'extract', 'search_page', 'find_elements', 'scroll', 'find_text',
    'screenshot', 'save_as_pdf', 'dropdown_options', 'write_file', 'replace_file', 'read_file',
)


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
    downloads: list[str] = field(default_factory=list)  # files the browser downloaded in this session, so far
    captcha: str = ''  # what shows the page asks to prove a person is there, like a reCAPTCHA: never to be solved


@dataclass
class ActionResult:
    succeeded: bool
    refused: str = ''  # why it wasn't allowed
    deferred: bool = False  # refused only because forms aren't allowed in this run
    error: str = ''
    content: str = ''  # what the action found, like text from extract
    missing: list[dict[str, Any]] = field(default_factory=list)  # fields a normal submit fills first: every empty one in its form
    required: list[str] = field(default_factory=list)  # of those, the ones the site requires, without which it can't succeed


@dataclass
class Control:
    """One thing on the screen a person can see or use, on any platform."""
    id: str
    role: str  # button, link, textbox, checkbox, combobox, cell...: ARIA's words, which Android's classes map onto too
    name: str = ''
    value: str = ''
    states: dict[str, bool] = field(default_factory=dict)  # enabled, checked, focused, visible, required, selected...
    bounds: tuple[float, float, float, float] | None = None  # x, y, width, height on the screen
    attributes: dict[str, Any] = field(default_factory=dict)  # the platform's extras. On the web, 'dom' is the page's own record
    children: list[Control] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """The record the knowledge layer reads. A web control gives back the page's own, so nothing about it is lost."""
        if isinstance(self.attributes.get('dom'), dict):
            return self.attributes['dom']
        attrs = {k: v for k, v in self.attributes.items() if k not in ('form', 'container')}
        if self.role in TYPE_OF_ROLE:
            attrs.setdefault('type', TYPE_OF_ROLE[self.role])
        if self.states.get('required'):
            attrs['required'] = ''
        if self.states.get('enabled') is False:
            attrs['disabled'] = ''
        record = {'index': self.id, 'tag_name': TAG_OF_ROLE.get(self.role, self.role), 'role': self.role, 'ax_name': self.name,
                  'text_content': self.name, 'attributes': attrs, 'value': self.value, 'states': dict(self.states)}
        if 'form' in self.attributes:  # what a submit button sends: the fields of the same form
            record['form_id'] = self.attributes['form']
        if 'container' in self.attributes:
            record['ancestors'] = [self.attributes['container']]
        return record

    @classmethod
    def from_dict(cls, record: dict[str, Any]) -> Control:
        """A web page's control as a Control, the page's record kept whole in attributes['dom']."""
        attrs = record.get('attributes') or {}
        role = str(record.get('role') or attrs.get('role') or '') or {'a': 'link', 'select': 'combobox', 'textarea': 'textbox', 'input': 'textbox'}.get(
            str(record.get('tag_name') or '').lower(), str(record.get('tag_name') or '').lower())
        states = {'enabled': 'disabled' not in attrs, 'required': 'required' in attrs, 'checked': 'checked' in attrs}
        return cls(str(record.get('index')), role, component_name(record), str(record.get('value') or attrs.get('value') or ''), states,
                   attributes={'dom': record})


@dataclass
class Action:
    kind: str  # one of ACTIONS, or a platform's own action named in its capabilities
    target: dict[str, Any] | None = None  # the control's record, as Control.to_dict() gives it
    value: str = ''
    where: str = ''  # the screen's identity when the action was planned, which the gate judges it on
    secret: bool = False  # a value kept out of logs, like a password
    as_the_control_takes: bool = False  # whatever the control takes: a click on a button, typing into a field


@dataclass
class Capabilities:
    actions: dict[str, dict[str, Any]]  # name -> {'params': [...], 'needs_control': bool}
    signals: tuple[str, ...] = ()  # of SIGNALS, what the platform can report


@dataclass
class Screen:
    """What a driver sees: its controls, its identity (a URL, an activity, a window title), its text, and what else it can tell."""
    identity: str
    title: str
    text: str
    controls: list[Control]
    screenshot: str | None = None
    details: dict[str, Any] = field(default_factory=dict)  # PageView's other fields the platform can fill: texts, items, widgets...

    def view(self) -> PageView:
        return PageView(self.identity, self.title, self.text, [c.to_dict() for c in self.controls], **self.details)

    @classmethod
    def of(cls, page: PageView) -> Screen:
        details = {k: getattr(page, k) for k in PageView.__dataclass_fields__ if k not in ('url', 'title', 'text', 'controls')}
        return cls(page.url, page.title, page.text, [Control.from_dict(c) for c in page.controls], details=details)


class Driver(ABC):
    """One platform, behind the contract. A subclass implements the abstract methods; the rest have answers that are right for a
    platform that can't do them (nothing to wait for, no page beyond the screen), so the agents never ask which platform it is.

    Every action is performed as a user would perform it, through the platform's own input system (on the web, Chrome's Input
    events from the agent's own pointer; on a phone, touches), never by changing the app's state directly, and never with the
    computer's own mouse or keyboard. A control something else lies over is not pressed through (docs/DRIVERS.md)."""

    platform = ''
    safety_gate: Any = None  # the ExplorationSafetyGate every action passes
    approvals: Any = None  # set to ask a person before a risky action instead of refusing it
    allow_forms = False
    upload_files: list[str] = []  # noqa: RUF012 - each driver sets its own; never changed in place
    flow_intent = 'normal'
    controls: list[dict[str, Any]] = []  # noqa: RUF012 - replaced, never changed in place. the records of the screen read last, as read_page() gave them

    # The contract
    @abstractmethod
    async def open(self, target: str) -> ActionResult:
        """Go to a screen by its identity: a URL, an activity, a deep link."""

    @abstractmethod
    async def observe(self) -> Screen: ...

    async def act(self, action: Action) -> ActionResult:
        """The action, once the safety gate allows it, and no sooner after the last one than the pace allows."""
        refusal = await self.gate(action)
        if refusal is not None:
            return refusal
        await self._keep_pace()
        return await self._act(action)

    async def _keep_pace(self) -> None:
        """Waits so actions on the app are at least QA_PACE_SECONDS apart: politeness on a site somebody else runs, like a
        public demo. 0, the default, never waits."""
        try:
            pace = float(os.getenv('QA_PACE_SECONDS', '0') or 0)
        except ValueError:
            pace = 0.0
        last = getattr(self, '_last_action_at', None)
        if pace > 0 and last is not None:
            await asyncio.sleep(max(0.0, pace - (time.monotonic() - last)))
        self._last_action_at = time.monotonic()

    async def _act(self, action: Action) -> ActionResult:
        raise NotImplementedError

    @abstractmethod
    def capabilities(self) -> Capabilities: ...

    @abstractmethod
    def signals(self) -> dict[str, Any]:
        """What the platform reported so far, by kind of SIGNALS: network calls, console or app logs, dialogs, crashes, timings."""

    @abstractmethod
    async def screenshot(self) -> str | None:
        """The screen as a base64 image, or None."""

    @abstractmethod
    async def sign_out(self) -> None:
        """Forget the session, as a new visitor has none."""

    @abstractmethod
    async def close(self) -> None: ...

    async def storage_state(self) -> dict[str, Any] | None:
        """What the platform keeps for the app, as cookies and origins' storage. None if it can't say."""
        return None

    async def session_state(self) -> str:
        """A fingerprint of storage_state(): when it changes, an action changed the session."""
        return ''

    # What the agents call, built on the contract
    async def read_page(self) -> PageView:
        view = (await self.observe()).view()
        self.controls = view.controls
        return view

    async def open_url(self, url: str) -> ActionResult:
        return await self.open(url)

    async def current_url(self) -> str:
        return (await self.observe()).identity

    async def use_control(self, control: dict[str, Any], value: str, current_url: str) -> ActionResult:
        """The action the control takes: a click on a button, typing into a field, a choice in a list."""
        kind = {'input': 'type', 'select_dropdown': 'select'}.get(action_kind(control), 'click')
        secret = kind == 'type' and str((control.get('attributes') or {}).get('type') or '').lower() == 'password' and bool(value)
        return await self.act(Action(kind, control, value, current_url, secret, as_the_control_takes=True))

    async def perform(self, action: str, control: dict[str, Any] | None, value: str, url: str, is_secret: bool = False) -> ActionResult:
        return await self.act(Action(action, control, value, url, is_secret))

    # The safety gate, the same for every platform
    async def gate(self, action: Action) -> ActionResult | None:
        name = GATE_NAMES.get(action.kind, action.kind)
        if name == 'drag':  # both ends meet the rule: the value is the index of the control it is dropped on
            to = next((c for c in self.controls if str(c.get('index')) == str(action.value)), None)
            return await self._refusal_or_approval(name, {'to': to}, action.target, action.where)
        key = {'input': 'text', 'navigate': 'url', 'send_keys': 'keys', 'upload_file': 'path', 'wait': 'seconds'}.get(name)
        return await self._refusal_or_approval(name, {key: action.value} if key and action.value else {}, action.target, action.where)

    def action_refusal(self, action: str, params: dict[str, Any], control: dict[str, Any] | None, url: str) -> ActionResult | None:
        """Why this action may not run, or None. Fails closed: what isn't listed here is refused."""
        if control and control.get('unnamed') and action != 'input' and not (control.get('attributes') or {}).get('href'):
            return ActionResult(False, refused='UNREADABLE_CONTROL')  # nothing says what it does, so the gate couldn't judge it
        if action in CONTROL_ACTIONS:
            decision = self.safety_gate.evaluate_action(action, params, control or {}, url)
        elif action == 'hover':
            return None if control else ActionResult(False, error='hover needs a control')  # pointing changes nothing a click would
        elif action in ('double_click', 'right_click', 'long_press'):
            decision = self.safety_gate.evaluate_action('click', params, control or {}, url)  # still a click on what it says
        elif action == 'drag':
            # Dropping can reorder or move a record, so both ends meet the rule a click on them would: no dragging onto "Delete"
            for end in (control, params.get('to')):
                decision = self.safety_gate.evaluate_action('click', {}, end or {}, url)
                if decision.decision != SafetyDecisionStatus.ALLOWED:
                    return ActionResult(False, refused=decision.reason_code, deferred=decision.decision == SafetyDecisionStatus.DEFERRED)
            return None
        elif action == 'navigate':
            decision = self._judge_as_link(str(params.get('url') or ''), url)
        elif action == 'search':
            decision = self._judge_as_link('https://duckduckgo.com/', url)  # it leaves the site for a search engine
        elif action == 'send_keys':
            if 'enter' in str(params.get('keys')).lower() and not self.allow_forms:
                return ActionResult(False, refused='ENTER_CAN_SUBMIT_A_FORM', deferred=True)
            decision = self.safety_gate.evaluate_action('input', {'text': params.get('keys')}, {}, url)  # catches card numbers
        elif action == 'reload':
            # The answer to a form is sent again when reloaded, as the browser warns a person: only a page fetched plainly is reloaded
            if str(getattr(self, 'document_method', 'GET')).upper() != 'GET':
                return ActionResult(False, refused='RELOAD_SENDS_THE_FORM_AGAIN', deferred=True)
            return None
        elif action == 'upload_file':
            return None if params.get('path') in self.upload_files else ActionResult(False, refused='FILE_NOT_ALLOWED')
        elif action in NO_SITE_EFFECT_ACTIONS:
            return None
        else:
            return ActionResult(False, refused='ACTION_NOT_REVIEWED')
        if decision.decision == SafetyDecisionStatus.ALLOWED:
            return None
        return ActionResult(False, refused=decision.reason_code, deferred=decision.decision == SafetyDecisionStatus.DEFERRED)

    async def _refusal_or_approval(self, action: str, params: dict[str, Any], control: dict[str, Any] | None, url: str) -> ActionResult | None:
        """The gate's refusal, unless it is one a person may overrule (see approvals.py) and the person said yes."""
        refusal = self.action_refusal(action, params, control, url)
        if refusal is None or self.approvals is None or refusal.refused not in ASKABLE:
            return refusal
        what = f'{action.replace("_", " ")} "{component_name(control)[:60]}"' if control else action.replace('_', ' ')
        return None if await self.approvals.ask(what, refusal.refused) else refusal

    def answer_dialog(self, kind: str, message: str) -> bool:
        """The site's own OK/Cancel box, answered as a person would who reads it. OK on "Delete this record?" is the delete, so
        it meets the rule a button with that text would; browser-use pressed OK on every one. A prompt is cancelled: nothing was
        planned to type into it."""
        accept = kind in ('alert', 'beforeunload')
        if kind == 'confirm':
            decision = self.safety_gate.evaluate_action('click', {}, {'tag_name': 'button', 'label': message}, '')
            accept = decision.decision == SafetyDecisionStatus.ALLOWED
        self.dialogs = [*self.dialogs[-19:], f"{kind}: {message[:150]} -> {'OK' if accept else 'Cancel'}"]
        return accept

    def _judge_as_link(self, destination: str, url: str) -> Any:
        """Judged as a link, because the gate only reads where a link goes for clicks, and /delete-account must be refused here too."""
        return self.safety_gate.evaluate_action('click', {}, {'tag_name': 'a', 'attributes': {'href': destination}}, url)

    # What a platform may not have: these answers are right for one that doesn't
    async def show_status(self, message: str) -> None:
        return None

    async def load_whole_page(self) -> None:
        return None

    async def settle(self, longest: float = 3.0) -> None:
        return None

    async def guard_page_loads(self) -> None:
        return None

    async def capture_calls_and_errors(self) -> None:
        return None

    async def small_screenshot(self, width: int = 640) -> bytes | None:
        return None

    async def page_quality(self) -> dict[str, Any]:
        return {}

    # What the specialists read of a screen (qa_agents/specialists). A platform that can't read one says so by its empty answer,
    # which the specialist reports as a coverage gap, never as a pass

    async def accessibility_violations(self) -> tuple[str, list[dict[str, Any]]]:
        """axe-shaped violations of WCAG A and AA ({id, impact, tags, help, nodes: [{target}]}), and what read them: on the web
        axe-core or the driver's own checks, elsewhere the platform's accessibility tree. ('none', []) if it can't be read."""
        return 'none', []

    async def web_vitals(self) -> dict[str, Any]:
        """How fast the screen came up and answered: lcp, cls, inp, ttfb (ms, cls unitless), weight_kb, requests. A platform
        names what it can measure; {} if nothing."""
        return {}

    async def security_surface(self) -> dict[str, Any]:
        """What the screen shows of its security, read passively: {https, status, headers, cookies: [{name, httpOnly, secure,
        sameSite}], html, text, scripts: [{url, text}], insecure: [urls], link_answers: [{url, status, text}]}. {} if unread."""
        return {}

    async def screen_picture(self, width: int, height: int) -> tuple[bytes, list[list[int]]] | None:
        """The screen at this size as a PNG, with the boxes [left, top, right, bottom] of what changes on its own, to mask."""
        return None

    async def broken_images(self) -> list[dict[str, str]] | None:
        """The pictures the screen shows that did not load: [{src, alt}]. None if the platform can't tell."""
        return None

    async def layout_facts(self) -> dict[str, Any]:
        """What the mobile and localization specialists judge: the screen's size, what sticks out, small targets and text, fixed
        bars, cut-off text, the direction rows run in, the text blocks and the locale's own formats (drivers/web_layout.py)."""
        return {}

    async def focus_walk(self, stops: int = 20) -> list[dict[str, Any]]:
        """The keyboard focus moved stop by stop: [{where, name, visible}], visible when the focused control looks different."""
        return []

    async def control_state(self, control: dict[str, Any]) -> dict[str, Any] | None:
        """What the control really holds now: value, enabled, checked. None if the platform can't read it apart from observe()."""
        return None

    async def response_body(self, call: dict[str, Any]) -> Any:
        return None

    async def send_again(self, call: dict[str, Any], body: str, signed_out: bool = False) -> tuple[int | None, str]:
        return None, ''

    async def read_json(self, path: str) -> Any:
        return None

    async def left_the_site(self, start_url: str) -> bool:
        return False

    async def place_refusal(self, start_url: str) -> str:
        return ''

    async def field_problems(self, button: dict[str, Any]) -> list[str]:
        return []

    async def text_around_fields(self, button: dict[str, Any]) -> list[tuple[dict[str, Any], str]]:
        return []

    async def clear_fields(self, button: dict[str, Any], keep: set[str], url: str) -> int:
        return 0

    async def check_before_action(self, control: dict[str, Any]) -> dict[str, Any]:
        return {}
