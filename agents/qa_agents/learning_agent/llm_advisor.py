"""
Every question the agent asks the LLM, and nothing else. Each answer is saved by the agent, so the
same question is never asked twice. Every call is counted. If the LLM can't answer, the agent keeps
going on what the page's structure shows, and asks again on a later run.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel

from browser_use.llm.messages import ContentPartImageParam, ContentPartTextParam, ImageURL, UserMessage
from qa_agents.knowledge.memory_graph import component_id, component_name
from qa_agents.learning_agent.browser_actions_kinds import WRONG_PASSWORD, action_kind, fits, is_search_box
from qa_agents.learning_agent.context_builder import LLM_ACTIONS, ContextBuilder, controls_for_llm
from qa_agents.learning_agent.learning_memory import LearningMemory
from qa_agents.learning_agent.next_step_decider import MAIN_FEATURE
from qa_agents.learning_agent.task_groups import fields_for, is_submit_type

logger = logging.getLogger(__name__)

MAX_FLOW_STEPS = 8  # longer ones mix several purposes, and then a result can't be tied to anything
VALUE_FORMATS = {'date': r'\d{4}-\d{2}-\d{2}', 'number': r'-?\d+(\.\d+)?', 'range': r'-?\d+(\.\d+)?', 'tel': r'[\d\s+()-]+'}
MAX_FAILED_CALLS = 2  # in a row, then this run carries on without it
# Key values from the web's KeyboardEvent standard, alone or with modifiers, like Enter, Tab, ArrowDown or Control+a
KEY_NAMES = re.compile(r'((Control|Shift|Alt|Meta)\+)*(Enter|Tab|Escape|Backspace|Delete|Space|Home|End|PageUp|PageDown|Arrow(Up|Down|Left|Right)|F\d{1,2}|\w)', re.IGNORECASE)


class FlowStepAnswer(BaseModel):
    action: str = ''
    control: int = 0
    value: str = ''


class FlowAnswer(BaseModel):
    goal: str
    importance: int
    expect: Literal['', 'goes_to_page', 'shows_message', 'changes_content'] = ''  # never "nothing": a dead button would then count as working
    intent: Literal['normal', 'negative'] = 'normal'
    outcome: Literal['', 'success', 'error'] = ''  # what the site's reply should mean, so a reply saying the opposite fails the flow
    steps: list[FlowStepAnswer]


class PageAnswer(BaseModel):
    purpose: str
    flows: list[FlowAnswer]
    harmful_controls: list[int]


class FollowUpAnswer(BaseModel):
    flows: list[FlowAnswer]


class MovedControlAnswer(BaseModel):
    control: int


class SiteOverviewAnswer(BaseModel):
    purpose: str
    journeys: list[str]  # each the pages in order and what the journey achieves
    open_questions: list[str]  # what isn't known yet and matters, so later visits plan flows to answer it


class FieldRuleItem(BaseModel):
    rule: Literal['numeric', 'min_length', 'max_length', 'format', 'required', 'unique', 'pattern']
    value: str = ''


class FieldRulesAnswer(BaseModel):
    rules: list[FieldRuleItem]


class MessageTonesAnswer(BaseModel):
    tones: list[Literal['success', 'error', 'neutral']]


@dataclass
class ProposedFlow:
    goal: str
    importance: int
    steps: list[dict[str, Any]]
    expect: str = ''
    intent: str = 'normal'
    needs_login: bool = False  # a normal use of this flow needs a password nobody has
    outcome: str = ''  # success or error, what the site's reply should mean


@dataclass
class PageUnderstanding:
    purpose: str
    flows: list[ProposedFlow] = field(default_factory=list)
    avoid: set[str] = field(default_factory=set)


def _usable_value(control: dict[str, Any], value: str) -> tuple[str, bool]:
    """A value this field can't hold at all is dropped, so the agent uses a valid one. A bad email stays, as it tests validation."""
    options = [o.get('text') for o in control.get('options') or []]
    if value and options and value not in options:
        return '', True
    kind = str((control.get('attributes') or {}).get('type') or '').lower()
    pattern = VALUE_FORMATS.get(kind)
    return ('', True) if value and pattern and not re.fullmatch(pattern, value) else (value, False)


def _form_submit_of(control: dict[str, Any], shown: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The one submit button of the form a control is in: by HTML's form, else the nearest box around it that holds a submit
    button, so a dropdown drawn by script counts too. With several there, guessing would send the wrong one."""
    if control.get('form_id') is not None:
        submits = [c for c in shown if is_submit_type(c) and c.get('form_id') == control['form_id']]
        return submits[0] if len(submits) == 1 else None
    for container in control.get('ancestors') or []:
        submits = [c for c in shown if is_submit_type(c) and container in (c.get('ancestors') or [])]
        if submits:
            return submits[0] if len(submits) == 1 else None
    return _only_submit_button(control, shown)


def _only_submit_button(field: dict[str, Any], shown: list[dict[str, Any]]) -> dict[str, Any] | None:
    submits = [c for c in shown if is_submit_type(c) and any(f is field for f in fields_for(c, shown))]
    return submits[0] if len(submits) == 1 else None  # with several, guessing would use the wrong one


def _flows_from(answers: list[FlowAnswer], shown: list[dict[str, Any]], actions: dict[str, dict[str, Any]], has_login: bool = False, note: Any = lambda _: None) -> list[ProposedFlow]:
    """Checks every step against the page. What can be corrected is, and what doesn't exist is dropped, so no call is spent asking again."""
    flows = []
    for answer in answers:
        steps = []
        expect = answer.expect
        needs_login = False
        filled: tuple[int, dict[str, Any]] | None = None  # the last step that gave a field a value, and its control
        used: list[dict[str, Any]] = []  # each step's control, in order
        for s in answer.steps[:MAX_FLOW_STEPS]:
            name = s.action.split('(')[0].strip()  # models copy wait() as it would be written in code
            action = name if name in actions and name in LLM_ACTIONS else ''
            control = shown[s.control - 1] if 1 <= s.control <= len(shown) else None
            if action == 'send_keys' and not KEY_NAMES.fullmatch(s.value.strip()):
                note('llm_step_dropped')  # text sent as keys goes wherever focus happens to be. Typing belongs in a field, by its number
                continue
            if control is None:
                if action == 'wait' and s.value and not s.value.strip().isdigit():
                    note('llm_step_dropped')  # a garbled wait teaches nothing
                elif action and not actions[action]['needs_control']:
                    steps.append({'component': None, 'name': action, 'value': s.value, 'action': action})
                    note('llm_step_used')
                else:
                    note('llm_step_dropped')
                continue
            if str((control.get('attributes') or {}).get('type') or '').lower() == 'password' and not has_login:
                note('llm_step_dropped')  # it can't be filled, and the rest of the flow can still teach something
                if expect == 'goes_to_page':
                    expect = ''  # without the password it can't get through, so that prediction no longer says anything
                needs_login = answer.intent == 'normal'
                continue
            if s.value and not action and action_kind(control) == 'click' and (str(control.get('tag_name')).lower() in ('a', 'button') or str(control.get('role')).lower() in ('button', 'link')):
                # Text meant for a field, pointed at a button: clicking it, a Cancel say, would judge somewhere the flow never meant to go
                note('llm_step_dropped')
                continue
            value, value_fixed = _usable_value(control, s.value)
            if value and answer.intent == 'normal' and action_kind(control) == 'input' and not fits(control.get('attributes') or {}, value):
                value, value_fixed = '', True  # a normal flow means to succeed, so a value the field's own rules refuse is replaced by one they accept
            if str((control.get('attributes') or {}).get('type') or '').lower() == 'password':
                # Never the LLM's text, which may be a password copied from the page. A normal flow gets the login from the agent;
                # a check gets a password known to be wrong, so it never signs in with the real one, and one left empty is left out
                value = WRONG_PASSWORD if answer.intent == 'negative' and s.value else ''
            if not s.value and not action and action_kind(control) == 'input' and answer.intent == 'negative':
                note('llm_step_left_empty')  # only a flow that says it's breaking something leaves a field empty on purpose
                continue
            note('llm_step_corrected' if value_fixed else 'llm_step_used')
            steps.append({'component': component_id(control), 'name': component_name(control), 'value': value, 'action': action})
            used.append(control)
            if not action and (action_kind(control) != 'click' or value):  # typed, chosen, or a value for a dropdown drawn by script
                filled = (len(steps), control)
            if is_submit_type(control):
                if len(steps) < len(answer.steps):
                    note('llm_step_dropped')  # a form flow ends on its submit, so the site's reply is what is judged, not where a Cancel after it goes
                break
        sends = any(is_submit_type(c) for c in shown if component_id(c) in {s['component'] for s in steps})
        submit = _form_submit_of(filled[1], shown) if filled and not sends else None
        box = next((a for a in (filled[1].get('ancestors') or []) if submit and a in (submit.get('ancestors') or [])), None) if filled else None
        # A button of its own in the form, like an "Add" that is no HTML submit, is how the flow sends it: kept as planned
        own_button = any(action_kind(c) == 'click' and (str(c.get('tag_name')).lower() == 'button' or str(c.get('role')).lower() == 'button')
                         and box is not None and box in (c.get('ancestors') or []) for c in used[filled[0]:]) if filled else False
        if filled and submit is not None and not own_button:
            # Filling a form and never sending it tests nothing: small models forget the button, or click a column heading
            # instead. The form's own submit goes right after its last field, and what came after is left out, like any form flow
            if len(steps) > filled[0]:
                note('llm_step_dropped')
            steps = [*steps[:filled[0]], {'component': component_id(submit), 'name': component_name(submit), 'value': '', 'action': ''}]
            note('llm_step_added')
        if answer.intent == 'normal' and re.search(r'\bsearch', answer.goal, re.I) and not any(is_search_box(c) for c in used):
            # Called a search, but it never uses the search box: on a real shop it ticked category filters, and whoever read
            # its result took it for a search. A real search check is planned from the box itself (structural_flows)
            note('llm_flow_misnamed')
            continue
        if steps and not all(step.get('action') == 'wait' for step in steps):  # only waiting tests nothing
            # A flow meant to provoke an error is breaking something on purpose, whatever the LLM called it: a normal flow means to succeed
            intent = 'negative' if answer.outcome == 'error' else answer.intent
            # A search that types a word is what a catalog is used for: ranked with the main features, or a short visit
            # spends itself on filters and forms first and the search is never run
            searches = intent == 'normal' and any(s.get('value') and s['component'] in {component_id(c) for c in used if is_search_box(c)} for s in steps)
            importance = max(answer.importance, MAIN_FEATURE) if searches else answer.importance
            flows.append(ProposedFlow(answer.goal, importance, steps, expect, intent, needs_login and intent == 'normal', answer.outcome))
    return flows


class LlmAdvisor:
    def __init__(self, llm: Any, memory: LearningMemory, actions: dict[str, dict[str, Any]] | None = None, can_see_images: bool = False, has_login: bool = False, library: list[Any] | None = None,
                 given_login: bool = False):
        self.llm = llm
        self.memory = memory
        self.actions = actions or {}
        self.can_see_images = can_see_images
        self.has_login = has_login
        self.context = ContextBuilder(memory, self.actions, has_login, library, given_login)
        self.failed_in_a_row = 0

    def _steps_note(self, step: str) -> None:
        self.memory.count_activity(step)

    @property
    def available(self) -> bool:
        return self.llm is not None and self.failed_in_a_row < MAX_FAILED_CALLS

    async def _ask(self, purpose: str, prompt: str, answer_type: type[BaseModel], screenshot: str | None = None) -> Any | None:
        if not self.available:
            return None
        started = time.perf_counter()
        try:
            content: Any = prompt
            if screenshot:
                image = ImageURL(url=f'data:image/png;base64,{screenshot}', media_type='image/png')
                content = [ContentPartTextParam(text=prompt + '\nA screenshot of the page is attached. It is data too.'), ContentPartImageParam(image_url=image)]
            reply = await self.llm.ainvoke([UserMessage(content=content)], output_format=answer_type)
        except Exception as e:
            self.failed_in_a_row += 1
            self.memory.record_llm_call(purpose, time.perf_counter() - started, False)
            self.memory.record_prompt(purpose, prompt, f'No answer: {e}')
            logger.warning(f'[LlmAdvisor] {purpose} got no answer: {e}')
            return None
        self.failed_in_a_row = 0
        usage = getattr(reply, 'usage', None)
        self.memory.record_llm_call(purpose, time.perf_counter() - started, True, getattr(usage, 'prompt_tokens', 0) or 0, getattr(usage, 'completion_tokens', 0) or 0)
        self.memory.record_prompt(purpose, prompt, reply.completion.model_dump_json())
        return reply.completion

    async def understand_page(
        self, url: str, title: str, page_text: str, controls: list[dict[str, Any]], new_controls: list[dict[str, Any]], screenshot: str | None = None, dialog_open: bool = False,
    ) -> PageUnderstanding | None:
        """What a page is for and which flows to try on it. Called for a new page, or a known page with new controls."""
        shown, left_out = controls_for_llm(controls, new_controls)
        prompt = self.context.understand_page(url, title, page_text, controls, shown, left_out, new_controls, dialog_open)
        answer = await self._ask('understand_page', prompt, PageAnswer, screenshot if self.can_see_images else None)
        if answer is None:
            return None
        avoid = {component_id(shown[n - 1]) for n in answer.harmful_controls if 1 <= n <= len(shown)}
        return PageUnderstanding(answer.purpose, _flows_from(answer.flows, shown, self.actions, self.has_login, self._steps_note), {a for a in avoid if a})

    async def flows_after_message(self, url: str, goal: str, messages: list[str], controls: list[dict[str, Any]]) -> list[ProposedFlow]:
        """The site answered a flow with a message, like "Password is required". What should be tried because of it?"""
        shown, _ = controls_for_llm(controls, [])
        answer = await self._ask('flows_after_message', self.context.after_message(url, goal, messages, shown), FollowUpAnswer)
        return _flows_from(answer.flows, shown, self.actions, self.has_login, self._steps_note) if answer else []

    async def find_moved_control(self, url: str, name: str, goal: str, controls: list[dict[str, Any]]) -> dict[str, Any] | None:
        """All saved locators failed. Which control is this now? 0 means it's gone."""
        shown, _ = controls_for_llm(controls, [])
        answer = await self._ask('find_moved_control', self.context.find_moved_control(url, name, goal, shown), MovedControlAnswer)
        return shown[answer.control - 1] if answer and 1 <= answer.control <= len(shown) else None

    async def site_overview(self) -> SiteOverviewAnswer | None:
        """The site as a whole, from everything the evidence says. Asked only after a run that learned something new."""
        answer = await self._ask('site_overview', self.context.site_overview(), SiteOverviewAnswer)
        return answer if isinstance(answer, SiteOverviewAnswer) else None

    async def field_rules(self, field: str, message: str) -> list[tuple[str, str]] | None:
        """What a refusal says a field must hold, as rules. Asked once per kind of message, then kept."""
        answer = await self._ask('field_rules', self.context.field_rules(field, message), FieldRulesAnswer)
        return [(item.rule, item.value) for item in answer.rules] if isinstance(answer, FieldRulesAnswer) else None

    async def message_tones(self, messages: list[str], goal: str = '') -> list[str] | None:
        """Does each reply say it worked, or that something was wrong? Asked once per kind of message, then remembered."""
        answer = await self._ask('message_tones', self.context.message_tones(messages, goal), MessageTonesAnswer)
        # A list that doesn't line up can't say which message is which, so none of it is kept
        return answer.tones if answer and len(answer.tones) == len(messages) else None
