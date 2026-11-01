"""
Everything the agent does in the browser. All of browser-use's actions are available through its tools
registry, and every one passes action_refusal first. The answer there is final: nothing the LLM says
can get around it. An action added to the registry later stays refused until it is reviewed here.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import browser_use.agent.service  # noqa: F401  # tools and agent import each other, so the agent has to load first
from browser_use.browser import BrowserSession
from browser_use.dom.service import DomService
from browser_use.exploration.live_page import collect_page_evidence
from browser_use.exploration.safety import ExplorationSafetyGate, SafetyDecisionStatus
from browser_use.exploration.state_engine import StateEngine
from browser_use.filesystem.file_system import FileSystem
from browser_use.knowledge.flows import FILLABLE_TYPES_EXCLUDED
from browser_use.knowledge.memory_graph import component_name
from browser_use.tools.service import Tools

# Actions on a control, judged by the safety gate
CONTROL_ACTIONS = ('click', 'input', 'select_dropdown')
# Only read the page, move around it, or use the agent's own folder of files
NO_SITE_EFFECT_ACTIONS = (
    'done', 'go_back', 'wait', 'switch', 'close', 'extract', 'search_page', 'find_elements', 'scroll', 'find_text',
    'screenshot', 'save_as_pdf', 'dropdown_options', 'write_file', 'replace_file', 'read_file',
)
MAX_WAIT_SECONDS = 10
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
    return JSON.stringify({texts, canvases: document.querySelectorAll('canvas').length});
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


@dataclass
class ActionResult:
    succeeded: bool
    refused: str = ''  # why it wasn't allowed
    deferred: bool = False  # refused only because forms aren't allowed in this run
    error: str = ''
    content: str = ''  # what the action found, like text from extract


def action_kind(control: dict[str, Any]) -> str:
    """What HTML says this control takes. Standard across the web, so true on any site."""
    tag = str(control.get('tag_name') or '').lower()
    kind = str((control.get('attributes') or {}).get('type') or '').lower()
    if tag == 'select':
        return 'select_dropdown'
    if (tag in ('input', 'textarea') and kind not in FILLABLE_TYPES_EXCLUDED) or str(control.get('role') or '').lower() in ('textbox', 'searchbox'):
        return 'input'
    return 'click'


def can_be_used(control: dict[str, Any]) -> bool:
    attrs = control.get('attributes') or {}
    return attrs.get('disabled') is None and attrs.get('aria-disabled') != 'true'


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
    ):
        self.session = session
        self.safety_gate = safety_gate
        self.allow_forms = allow_forms
        self.allow_scripts = allow_scripts
        self.upload_files = upload_files or []
        self.file_system = FileSystem(files_dir) if files_dir else None
        self.extraction_llm = extraction_llm
        self.tools = Tools()
        self.state_engine = StateEngine(knowledge_store=None)  # only its element extraction is used, which stores nothing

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
        if action == 'wait':
            params['seconds'] = min(int(params.get('seconds') or 3), MAX_WAIT_SECONDS)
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
            new_height = await page.evaluate('() => { window.scrollTo(0, document.body.scrollHeight); return String(document.body.scrollHeight); }')
            if new_height == height:
                break
            height = new_height
            await asyncio.sleep(0.4)
        await page.evaluate('() => { window.scrollTo(0, 0); return "top"; }')

    async def current_url(self) -> str:
        return await self.session.get_current_page_url()

    async def screenshot(self) -> str | None:
        page = await self.session.get_current_page()
        return await page.screenshot() if page is not None else None

    async def read_page(self) -> PageView:
        self._read_beyond_the_viewport()
        state = await self.session.get_browser_state_summary(include_screenshot=False)
        selector_map = state.dom_state.selector_map if state.dom_state else {}
        controls = self.state_engine.extract_elements_from_dom_state(state.dom_state)
        for control in controls:
            # The page node keeps its visible text apart from its accessible name
            node = selector_map.get(control['index'])
            text = node.get_all_children_text() if node is not None and hasattr(node, 'get_all_children_text') else ''
            if isinstance(text, str) and text.strip():
                control['text_content'] = text.strip()[:200]
        name_the_nameless(controls)
        evidence: dict[str, Any] = {}
        survey: dict[str, Any] = {}
        page = await self.session.get_current_page()
        if page is not None:
            evidence = await collect_page_evidence(page)
            survey = json.loads(await page.evaluate(_SURVEY_JS))
        text = evidence.get('text') or ''
        return PageView(
            state.url, evidence.get('title') or state.title or '', text, [c for c in controls if can_be_used(c)], evidence.get('calls') or [],
            survey.get('texts') or [], bool(survey.get('canvases')) or len(text.strip()) < TOO_LITTLE_TEXT,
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
        return result

    async def _let_link_navigate(self, url_before: str) -> None:
        """A single-page app changes its URL a moment after the click."""
        for _ in range(10):
            if await self.session.get_current_page_url() != url_before:
                return
            await asyncio.sleep(0.2)

    async def left_the_site(self, start_url: str) -> bool:
        return urlsplit(await self.session.get_current_page_url()).hostname != urlsplit(start_url).hostname
