"""
The agent's loop: read the page, record it, decide from memory (or ask the LLM if something is new),
run a flow, and save what happened. See README.md in this folder for how the files connect.
"""

from __future__ import annotations

import os
import re
import time
from typing import Any
from urllib.parse import urlsplit

from browser_use.exploration.views import SiteProfile
from browser_use.knowledge.memory_graph import component_id, component_name, page_type_of
from browser_use.learning_agent.browser_actions import ActionResult, BrowserActions, PageView, action_kind
from browser_use.learning_agent.control_locators import find_control
from browser_use.learning_agent.learning_memory import BLOCKED, DONE, LearnedFlow, LearningMemory
from browser_use.learning_agent.llm_advisor import LlmAdvisor, ProposedFlow
from browser_use.learning_agent.next_step_decider import ASK_LLM, FINISHED, NOTE_CONTROLS, OPEN_PAGE, decide_next_step

FORM_DEFAULT_VALUES = {'email': 'learning.agent@example.com', 'number': '1', 'tel': '5550100', 'url': 'https://example.com', 'date': '2030-01-15'}
DEFAULT_IMPORTANCE = 1  # what only structure found and no LLM has ranked


def structural_flows(controls: list[dict[str, Any]], url: str, memory: LearningMemory, has_login: bool = False) -> list[ProposedFlow]:
    """What HTML alone says can be tried: fill a form and submit it, or use a control. Covers what the LLM left out or couldn't answer."""
    step_for = lambda control, value='': {'component': component_id(control), 'name': component_name(control), 'value': value}
    in_flows = {step['component'] for flow in memory.flows() for step in flow.steps}
    flows = []
    fields = [c for c in controls if c.get('in_form') and action_kind(c) != 'click' and (has_login or str((c.get('attributes') or {}).get('type')).lower() != 'password')]
    buttons = [c for c in controls if c.get('in_form') and action_kind(c) == 'click' and str(c.get('tag_name')).lower() in ('button', 'input')]
    if fields and buttons and not any(component_id(c) in in_flows for c in buttons[:1]):
        name = ', '.join(component_name(f) for f in fields[:4])
        flows.append(ProposedFlow(f'Fill in {name} and use {component_name(buttons[0])}', DEFAULT_IMPORTANCE, [*[step_for(f) for f in fields], step_for(buttons[0])]))
    used = {component_id(c) for c in fields + buttons[:1]}
    for control in controls:
        if control.get('unnamed') and not (control.get('attributes') or {}).get('href'):
            continue  # the safety rules won't click it, so it would only use up a turn
        if action_kind(control) == 'click' and component_id(control) not in used | in_flows:
            flows.append(ProposedFlow(f'See what {component_name(control)} does', DEFAULT_IMPORTANCE, [step_for(control)]))
    return flows


class LearningAgent:
    def __init__(self, browser: BrowserActions, memory: LearningMemory, advisor: LlmAdvisor, start_url: str, site_profile: SiteProfile | None = None):
        self.browser = browser
        self.memory = memory
        self.advisor = advisor
        self.start_url = start_url
        self.site_profile = site_profile
        self.urls_tried: set[str] = set()
        self.pages_asked_this_run: set[str] = set()
        self.pages_loaded_this_run: set[str] = set()
        self.pages_followed_up_this_run: set[str] = set()
        self.api_calls_seen: set[tuple] = set()
        self.actions_left = 0

    async def run(self, max_actions: int) -> None:
        self.actions_left = max_actions
        self.memory.forget_unanswered_pages()
        await self.browser.open_url(self.start_url)
        while self.actions_left > 0:
            page = await self._read_and_record_page()
            step = decide_next_step(self.memory, page.url, page.controls, self.urls_tried, self.pages_asked_this_run)
            if step.kind == FINISHED:
                print('  Nothing left to learn or check on what is reachable.', flush=True)
                break
            if step.kind == ASK_LLM:
                self.pages_asked_this_run.add(page_type_of(page.url))
                await self._understand_page(page, step.new_controls or [])
            elif step.kind == NOTE_CONTROLS:
                self._add_flows(page, [], set())
            elif step.kind == OPEN_PAGE:
                print(f'  Opening a page not seen yet: {step.url}', flush=True)
                self.urls_tried.add(step.url)  # some never open, like a download, so one try per run
                await self._open(step.url)
            else:
                await self._run_flow(step.flow, page)
        self.memory.finish_run()

    async def _read_and_record_page(self) -> PageView:
        route = page_type_of(await self.browser.current_url())
        if route not in self.pages_loaded_this_run:
            self.pages_loaded_this_run.add(route)
            await self.browser.load_whole_page()
        page = await self.browser.read_page()
        page.texts = [{**item, 'text': self._without_secrets(item['text'])} for item in page.texts]
        self.memory.see_texts(page.url, page.texts)
        self.memory.see_page(page.url, page.title, page.controls)
        self.memory.name_page(page.url, page.title)
        self.memory.save_locators(page.controls)
        return page

    async def _open(self, url: str) -> None:
        result = await self.browser.open_url(url)
        if result.refused:
            self.memory.mark_blocked(f'page:{page_type_of(url)}')
        self.actions_left -= 1  # opening costs time like any action, and this also guarantees the loop ends

    async def _understand_page(self, page: PageView, new_controls: list[dict[str, Any]]) -> None:
        headings = [item['text'] for item in page.texts if item['tag'] in ('h1', 'h2', 'h3')][:8]
        page_text = (f"Headings: {'; '.join(headings)}\n" if headings else '') + self._without_secrets(page.text)
        screenshot = await self.browser.screenshot() if page.hard_to_read and self.advisor.can_see_images else None
        understanding = await self.advisor.understand_page(page.url, page.title, page_text, page.controls, new_controls, screenshot)
        if understanding is None:
            # An empty meaning stops this run asking again, and the next run clears it and asks. Structure gives this run work to do.
            self.memory.remember_page_meaning(page.url, '')
            proposed, avoid = [], set()
        else:
            print(f'  LLM on {page_type_of(page.url)}: {understanding.purpose[:110]}', flush=True)
            self.memory.remember_page_meaning(page.url, understanding.purpose)
            proposed, avoid = understanding.flows, understanding.avoid
        self._add_flows(page, proposed, avoid)

    def _add_flows(self, page: PageView, proposed: list[ProposedFlow], avoid: set[str]) -> None:
        self.memory.remember_controls_understood(page.controls, avoid)
        for flow in proposed:
            if not any(step['component'] in avoid for step in flow.steps):
                self.memory.add_flow(page.url, flow.goal, flow.importance, flow.steps, 'llm')
        for flow in structural_flows([c for c in page.controls if component_id(c) not in avoid], page.url, self.memory, bool(self.site_profile and self.site_profile.credentials)):
            self.memory.add_flow(page.url, flow.goal, flow.importance, flow.steps, 'structure')

    async def _run_flow(self, flow: LearnedFlow, page: PageView) -> None:
        replay = flow.status == DONE
        self.memory.count_activity('replayed_flow' if replay else 'new_flow')
        print(f"  {'Checking' if replay else 'Trying'} [{flow.importance}] {flow.goal[:100]}", flush=True)
        if page_type_of(page.url) != flow.page:
            await self._open(flow.url)
            page = await self._read_and_record_page()
            if page_type_of(page.url) != flow.page:
                self.memory.finish_flow(flow, flow.status, f'{flow.page} did not open, went to {page_type_of(page.url)}', failed=True)
                return

        messages: list[str] = []
        result_text = ''
        for number, step in enumerate(flow.steps):
            action = step.get('action') or ''
            control = await self._locate(step, page, flow) if step.get('component') else None
            if step.get('component') and control is None:
                self.memory.finish_flow(flow, flow.status, f"could not find {step['name']}", failed=True)
                return
            before = page
            result = await self._do_step(action, control, step, page)
            self.actions_left -= 1
            if result.refused:
                if not result.deferred and step.get('component'):
                    self.memory.mark_blocked(step['component'])
                print(f"    Safety gate refused {step['name']}: {result.refused}", flush=True)
                self.memory.finish_flow(flow, BLOCKED, f"refused {step['name']}: {result.refused}")
                return
            if await self.browser.left_the_site(self.start_url):
                # Checked before reading, so another site's page never enters this site's graph. It isn't used again.
                print(f"    {step['name']} left the site, so going back and not using it again", flush=True)
                await self.browser.open_url(self.start_url)
                if step.get('component'):
                    self.memory.mark_blocked(step['component'])
                self.memory.finish_flow(flow, BLOCKED, f"{step['name']} leaves the site")
                return
            page = await self._read_and_record_page()
            # An action with no control, like scroll, gets a place in the graph too, so what it reveals is learned
            subject = control or {'tag_name': 'page', 'ax_name': action}
            learned = self.memory.record_action(subject, before.url, page.url, before.controls, page.controls, result.succeeded, action or action_kind(control))
            messages = self._record_what_appeared(subject, before, page)
            result_text = (self._last_outcome() + (f": {'; '.join(messages[:2])}" if messages else '') + (f' | {self._without_secrets(result.content)[:120]}' if action and result.content else ''))[:300]
            if not result.succeeded:
                self.memory.finish_flow(flow, flow.status, f"{step['name']} failed: {result.error}", failed=True)
                return
            for surprise in learned.surprises:
                print(f'    Surprise: {surprise[:150]}', flush=True)
            # A control going somewhere else means the site changed, so look again. What it reveals often depends on the page's state.
            if any('expected LEADS_TO' in surprise for surprise in learned.surprises):
                self.memory.forget_page_meaning(flow.url)
            is_last =number == len(flow.steps) - 1
            if not is_last and page_type_of(page.url) != flow.page:
                # The site answered sooner than the flow expected, which is what it does and not a failure
                print(f'    {result_text[:140]}', flush=True)
                self.memory.finish_flow(flow, DONE, result_text)
                return

        print(f'    {result_text[:140]}', flush=True)
        self.memory.finish_flow(flow, DONE, result_text)
        await self._follow_up_on_messages(flow, messages, page)

    async def _do_step(self, action: str, control: dict[str, Any] | None, step: dict[str, Any], page: PageView) -> ActionResult:
        if not action:
            return await self.browser.use_control(control, self._value_for(step, control), page.url)
        started = time.perf_counter()
        result = await self.browser.perform(action, control, step.get('value') or '', page.url)
        if action == 'extract' and not result.refused:  # it asks the LLM itself, so it has to count
            self.memory.record_llm_call('extract', time.perf_counter() - started, result.succeeded)
        return result

    async def _locate(self, step: dict[str, Any], page: PageView, flow: LearnedFlow) -> dict[str, Any] | None:
        """Saved identity, then saved locators, then a control that reveals it, and only then the LLM."""
        component = step['component']
        if self.memory.is_avoided(component):
            return None
        ranked = self.memory.ranked_locators(component)
        control, healed_by = find_control(component, ranked, page.controls)
        if control is not None:
            if healed_by:
                self.memory.locator_result(component, healed_by, True)
                self.memory.link_moved_control(component, control)
                self.memory.count_activity('control_found_again')
            return control
        for edge in self.memory.edges_to(component, 'REVEALS'):
            revealer, _ = find_control(edge['src'], self.memory.ranked_locators(edge['src']), page.controls)
            if revealer is not None and not (await self.browser.use_control(revealer, '', page.url)).refused:
                self.actions_left -= 1
                page.controls = (await self._read_and_record_page()).controls
                control, _ = find_control(component, ranked, page.controls)
                if control is not None:
                    return control
        control = await self.advisor.find_moved_control(step['name'], flow.goal, page.controls)
        if control is not None:
            self.memory.link_moved_control(component, control)
            self.memory.count_activity('control_found_again')
        return control

    def _value_for(self, step: dict[str, Any], control: dict[str, Any]) -> str:
        """The site profile first, as it may hold a test login. Passwords come only from there, never from the LLM."""
        attrs = control.get('attributes') or {}
        kind = str(attrs.get('type') or '').lower()
        description = ' '.join(str(v) for v in (step['name'], attrs.get('name'), attrs.get('id'), attrs.get('placeholder')) if v)
        configured = self.site_profile.value_for(description) if self.site_profile else None
        if configured is not None:
            return configured
        if action_kind(control) == 'click':
            return ''
        if action_kind(control) == 'select_dropdown':
            options = [o['text'] for o in control.get('options') or [] if o.get('text')]
            return step.get('value') if step.get('value') in options else (options[-1] if options else '')
        if kind == 'password':
            return ''  # with no profile value the safety gate refuses this field anyway
        return step.get('value') or FORM_DEFAULT_VALUES.get(kind, 'Test')

    def _record_what_appeared(self, control: dict[str, Any], before: PageView, after: PageView) -> list[str]:
        """New text at the same route is what the site said in reply. API calls that followed belong to this action too."""
        messages: list[str] = []
        if page_type_of(before.url) == page_type_of(after.url):
            old = set(self._lines(before.text))
            # A line with no letters is a changing number like a price, not the site saying something
            messages = [line for line in self._lines(after.text) if line not in old and re.search(r'[^\W\d_]', line)][:20]
            self.memory.see_messages(control, messages)
        host = '.'.join((urlsplit(after.url).hostname or '').split('.')[-2:])
        for call in after.api_calls:
            key = (call.get('method'), call.get('url'), call.get('status'))
            if key not in self.api_calls_seen and call.get('method') not in ('GET', 'OPTIONS') and host in str(call.get('url')):
                self.memory.see_api_call(control, str(call.get('method')), str(call.get('url')), call.get('status'))
            self.api_calls_seen.add(key)
        return [m for m in messages if 2 < len(m) <= 200 and m.lower() not in {component_name(c).lower() for c in after.controls}]

    async def _follow_up_on_messages(self, flow: LearnedFlow, messages: list[str], page: PageView) -> None:
        """A message nobody has asked about is something new, so this is one of the few times the LLM is used."""
        # A site answers what was submitted. New text after anything else, on a page with a live feed say, isn't a reply worth a call
        if not any(self._is_form_step(step, page) for step in flow.steps) or flow.page in self.pages_followed_up_this_run:
            return
        keys = {m: 'message:' + re.sub(r'\d+', '#', m.lower()) for m in messages}
        new = [m for m, key in keys.items() if self.memory.recall_answer(key) is None]
        if not new or not self.advisor.available:
            return
        self.pages_followed_up_this_run.add(flow.page)
        for message in new:
            self.memory.remember_answer(keys[message], 'asked')
        for proposed in await self.advisor.flows_after_message(flow.goal, new, page.controls):
            self.memory.add_flow(page.url, proposed.goal, proposed.importance, proposed.steps, 'llm')

    def _is_form_step(self, step: dict[str, Any], page: PageView) -> bool:
        control, _ = find_control(step.get('component') or '', [], page.controls)
        node = self.memory.node(step['component']) if step.get('component') else None
        return bool((control and (control.get('in_form') or action_kind(control) != 'click')) or (node and node['props'].get('in_form')))

    def _last_outcome(self) -> str:
        row = self.memory.db.execute('SELECT outcome FROM actions WHERE website = ? AND run = ? ORDER BY rowid DESC LIMIT 1', (self.memory.website, self.memory.run)).fetchone()
        return row['outcome'] if row else ''

    def _lines(self, text: str) -> list[str]:
        return [line.strip() for line in self._without_secrets(text).splitlines() if line.strip()]

    def _without_secrets(self, text: str) -> str:
        for env_name in (self.site_profile.credentials.values() if self.site_profile else []):
            if os.environ.get(env_name):
                text = text.replace(os.environ[env_name], '[REDACTED]')
        return text

