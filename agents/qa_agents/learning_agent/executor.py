# pyright: reportAttributeAccessIssue=false
# A part of LearningAgent: what it reads on self is the whole agent's, which the checker can't see from one part
"""
Doing a flow through the driver: finding each step's control on the screen, the value to type, and using it.
"""


import asyncio
import json
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from qa_agents.drivers.base import AUTOMATION_FAILED, CONTROL_COVERED, CONTROL_NOT_READY, NOT_BY_KEYBOARD, REQUIRED_FIELDS_EMPTY, ActionResult, PageView
from qa_agents.events import say
from qa_agents.knowledge.memory_graph import LINKS_TO, component_id, component_name, page_type_of
from qa_agents.learning_agent.browser_actions_kinds import PATTERN_CANDIDATES, action_kind, as_date, date_format, fits, is_search, opens_menu_on_right_click, value_that_fits
from qa_agents.learning_agent.control_locators import find_control
from qa_agents.learning_agent.learning_memory import BLOCKED, DONE, NEEDS_LOGIN, LearnedFlow, sign_in_flow
from qa_agents.learning_agent.sample_files import WRONG_FILE, forbidden_for, sample_for
from qa_agents.learning_agent.task_groups import fields_for, is_submit_type
from qa_agents.learning_agent.test_inbox import CODE_WORDS, address_on, is_code_field
from qa_agents.learning_agent.understanding.field_rules import build_value, satisfies
from qa_agents.learning_agent.understanding.test_data import shown_credentials

NEEDS_TEST_LOGIN = 'NEEDS_TEST_LOGIN'
COMBOBOX_LETTERS = 'aeo'  # typed one at a time into a combobox that offered nothing, until it offers something
JOURNEY = 'journey'  # a step of the journey run end to end in this visit
FIELD_VALUE = 'field value:'  # in the memory's answers: the value to type into a field, learned from this site
FIELD_REFUSED = 'field refused:'  # and the values this site refused in it, never typed there again in a normal flow
OPTION_ROLES = ('option', 'menuitem', 'menuitemradio', 'treeitem')  # ARIA's roles for one choice in a list


def _is_placeholder(control: dict[str, Any]) -> bool:
    """"-- Select --" is the empty choice a dropdown starts on, not a choice."""
    return bool(re.fullmatch(r'\W*(select|choose)?\W*', component_name(control), re.I))


def _looks_like_a_dropdown(control: dict[str, Any]) -> bool:
    """ARIA says so, or it shows the empty choice a dropdown starts on."""
    attrs = control.get('attributes') or {}
    return (str(control.get('role')).lower() in ('combobox', 'listbox') or str(attrs.get('aria-haspopup')).lower() == 'listbox'  # "true" is also an account menu
            or (_is_placeholder(control) and bool(component_name(control).strip(' -'))))


class Executor:
    """The learning agent's hands: runs one flow's steps on the driver. Mixed into LearningAgent."""

    async def _run_flow(self, flow: LearnedFlow, page: PageView) -> None:
        self.flow_running = flow
        await self._run_flow_steps(flow, page)
        self.flow_running = None

    async def _run_flow_steps(self, flow: LearnedFlow, page: PageView) -> None:
        replay = flow.status == DONE
        self.memory.count_activity('replayed_flow' if replay else 'new_flow')
        say('flow_started', f"  {'Checking' if replay else 'Trying'} [{flow.importance}] {flow.goal[:100]}", text=flow.goal[:100], importance=flow.importance, replay=replay)
        await self.driver.show_status(f"{'Checking' if replay else 'Trying'}{' (breaking it on purpose)' if flow.intent == 'negative' else ''}: {flow.goal[:100]}")
        opened = page_type_of(page.url) != flow.page
        if opened:
            await self._open(flow.url)
            page = await self._read_and_record_page()
            sign_in = sign_in_flow(self.memory, page_type_of(page.url)) if page_type_of(page.url) != flow.page and self._has_login() else None
            if sign_in is not None and sign_in.id != flow.id:
                # Sent to a page where the agent knows how to sign in, as when a new visit starts signed out: it signs in, as a
                # person would, and opens the page again
                say('flow_result', f'    {flow.page} needs signing in first')
                await self._run_flow(sign_in, page)
                self.flow_running = flow
                await self._open(flow.url)
                page = await self._read_and_record_page()
            if page_type_of(page.url) != flow.page and sign_in_flow(self.memory, flow.page) is not None and hasattr(self.driver, 'sign_out'):
                # A sign-in page sends a signed-in visitor on, so its own checks never ran. A tester signs out first; what needs
                # the login later signs in again when its page bounces
                say('flow_result', f'    {flow.page} shows only when signed out, so signing out first')
                await self.driver.sign_out()
                self.done_this_session = []  # what the session held is gone with it
                await self._open(flow.url)
                page = await self._read_and_record_page()
            if page_type_of(page.url) != flow.page:
                say('flow_result', f'    {flow.page} did not open, went to {page_type_of(page.url)}')
                self.memory.finish_flow(flow, flow.status, f'{flow.page} did not open, went to {page_type_of(page.url)}', failed=True)
                return
            if (sender := self._code_sender(flow)) is not None:
                # A code page opened cold has nothing pending, like a sign-in waiting for its authenticator code: a person gets
                # there by sending the form that sends the code, so that form runs first and its answer is where this starts
                say('flow_result', f'    {flow.page} takes a one-time code, so first: {sender.goal[:80]}')
                await self._run_flow(sender, page)
                self.flow_running = flow
                page = await self._read_and_record_page()
                opened = page_type_of(page.url) != flow.page
                if opened:
                    await self._open(flow.url)
                    page = await self._read_and_record_page()

        first = next((str(step['component']) for step in flow.steps if step.get('component')), '')
        # The same address showing something else, like a form's answer page after it was sent: the form is back on a fresh load
        gone = bool(first) and not opened and first not in {str(component_id(c)) for c in page.controls}
        # Only boxes on this page keep what was typed: after a setup flow that went on (sign up, then its confirm page), opening
        # the flow's own address again would lose where the setup left off, like the ?email= the code was sent to
        still_typed = not opened and bool(set(self.typed_this_flow) & {str(component_id(c)) for c in page.controls})
        if gone or self._still_shows_a_reply(page) or still_typed:
            # An earlier flow's "Thanks for joining" still on screen would hide this flow's identical reply, and nothing
            # changing would then look like failure. Values it typed would stay in the boxes too, and only empty fields get
            # filled, so a retry would send the email that was refused again. Every flow starts from the page as it loads, at the
            # address it is at now: a confirm page's ?email= is the account just made, where the address learned names an old one
            await self._open(page.url if page_type_of(page.url) == flow.page else flow.url)
            page = await self._read_and_record_page()
        self.state_before = await self.driver.session_state()
        self.facts_before = await self._current_facts()
        self.submitted = None
        self.driver.flow_intent = self.flow_intent = flow.intent
        self.driver.left_empty = set()
        self.typed_this_flow = {}
        self.secret_fields = set()
        self.chosen_this_flow = []
        self.typed_given_password = False
        self.driver.on_check = lambda check: self.memory.record_check(flow.page, flow, check, self._before_normal_flow(flow))
        messages: list[str] = []
        all_messages: list[str] = []
        flow_start = page
        result_text = ''
        self.taught_by_flow = 0
        self.outcome_void = False
        for number, step in enumerate(flow.steps):
            action = step.get('action') or ''
            control = await self._locate(step, page, flow) if step.get('component') else None
            if step.get('component') and control is None:
                say('flow_result', f"    could not find {step['name']}")
                self.memory.finish_flow(flow, flow.status, f"could not find {step['name']}", failed=True)
                return
            before = page
            self.driver.wanted = flow.goal  # what a vision model is asked to find, where only a picture shows it
            result = await self._do_step(action, control, step, page)
            self.actions_left -= 1
            if result.refused == NEEDS_TEST_LOGIN:
                say('flow_result', f"    {step['name']} needs a test login, so not attempting it")
                await self.driver.show_status(f"{step['name'][:60]} needs a test login, skipping")
                self.memory.finish_flow(flow, NEEDS_LOGIN, 'needs a test login, so it was not attempted')
                return
            if result.refused in (REQUIRED_FIELDS_EMPTY, CONTROL_NOT_READY, CONTROL_COVERED, AUTOMATION_FAILED, NOT_BY_KEYBOARD):
                # Not the site's answer: the agent couldn't reach or fill the control, so no verdict. A cover that never went is kept by name
                why = f'{result.refused} ({result.error})' if result.error else result.refused
                say('flow_result', f"    Not using {step['name']}: {why}")
                self.memory.finish_flow(flow, flow.status, f"not used: {why}"[:300], failed=True)
                return
            if result.refused:
                if not result.deferred and step.get('component'):
                    self.memory.mark_blocked(step['component'])
                say('refused', f"    Safety gate refused {step['name']}: {result.refused}", text=f"{step['name']}: {result.refused}")
                await self.driver.show_status(f"Refused by safety rules: {step['name'][:60]}")
                self.memory.finish_flow(flow, BLOCKED, f"refused {step['name']}: {result.refused}")
                return
            wrong_place = await self.driver.place_refusal(self.start_url)
            if wrong_place:
                # Checked before reading, so a page that isn't allowed, like another site's, never enters this site's graph. It isn't used again.
                say('flow_result', f"    {step['name']} went where it may not ({wrong_place}), so going back and not using it again")
                await self.driver.open_url(self.start_url)
                if step.get('component'):
                    self.memory.mark_blocked(step['component'])
                self.memory.finish_flow(flow, BLOCKED, f"{step['name']} goes where it may not: {wrong_place}")
                return
            await self.driver.settle()
            page = await self._read_and_record_page()
            if not action and control is not None and action_kind(control) == 'input' and self.flow_intent == 'normal':
                page = await self._take_a_suggestion(control, step, before, page, flow.steps[number + 1:])
            # An action with no control, like scroll, gets a place in the graph too, so what it reveals is learned
            subject = control or {'tag_name': 'page', 'ax_name': action}
            learned = self.memory.record_action(subject, before.url, page.url, before.controls, page.controls, result.succeeded, action or action_kind(subject))
            self.taught_by_flow += len(learned.new_edges)
            messages = self._record_what_appeared(subject, before, page)
            all_messages += messages
            result_text = (
                self._last_outcome()
                + (f": {'; '.join(messages[:2])}" if messages else '')
                + (f' | {self._without_secrets(result.content)[:120]}' if action and result.content else '')
            )[:300]
            if not result.succeeded:
                self.memory.finish_flow(flow, flow.status, f"{step['name']} failed: {result.error}", failed=True)
                return
            for surprise in learned.surprises:
                say('surprise', f'    Surprise: {surprise[:150]}', text=surprise[:150])
            # A control going somewhere else means the site changed, so look again. What it reveals often depends on the page's state.
            if any('expected LEADS_TO' in surprise for surprise in learned.surprises):
                self.memory.forget_page_meaning(flow.url)
            is_last = number == len(flow.steps) - 1
            if not is_last and page_type_of(page.url) != flow.page:
                # The site answered sooner than the flow expected, which is what it does and not a failure
                await self._finish_with_verdict(flow, flow_start, page, all_messages, result_text)
                return

        page = await self._finish_with_verdict(flow, flow_start, page, all_messages, result_text)
        await self._follow_up_on_messages(flow, messages, page)
        if self.flow_intent == 'normal' and self.submitted is not None:
            await self._open_mailed_link()

    def _ends_on_a_field(self, flow: LearnedFlow) -> bool:
        node = self.memory.node(flow.steps[-1].get('component') or '')
        if node is None:
            return False
        props = node['props']
        return action_kind({'tag_name': props.get('tag'), 'role': props.get('role'), 'attributes': {'type': props.get('type')}}) != 'click'

    def _before_normal_flow(self, flow: LearnedFlow) -> bool:
        last = flow.steps[-1].get('component')
        return not any(f.steps and f.steps[-1].get('component') == last and f.intent == 'normal' and f.times_done for f in self.memory.flows())

    def _links_to_page_already_open(self, flow: LearnedFlow, start: PageView) -> bool:
        component = flow.steps[-1].get('component')
        here = f'page:{page_type_of(start.url)}'
        return bool(component) and any(e['dst'] == here for e in self.memory.edges_from(component, LINKS_TO))

    async def _do_step(self, action: str, control: dict[str, Any] | None, step: dict[str, Any], page: PageView) -> ActionResult:
        if control is not None and is_submit_type(control):
            self.submitted = self._form_of(control)  # read before sending, while the form is still on screen
            if self.flow_intent == 'negative' and self.flow_running is not None and hasattr(self.driver, 'clear_fields'):
                # What a check leaves out is meant to be empty, also on a form that opens filled in, like an edit form
                self.actions_left -= await self.driver.clear_fields(control, {str(s.get('component')) for s in self.flow_running.steps}, page.url)
        if action == 'send_keys' and 'enter' in str(step.get('value')).lower() and self.submitted is None:
            self.submitted = ('', False)  # Enter in a field sends its form too
        if not action and str(((control or {}).get('attributes') or {}).get('type')).lower() == 'file':
            # A file picker is often hidden behind a styled button, so clicking it gets nowhere. It takes a file the person allowed,
            # through browser-use's upload; with none, it is left empty as a person would leave an optional photo (a required one
            # is then refused by the form, which is what the flow learns)
            accept = str(((control or {}).get('attributes') or {}).get('accept') or '')
            folder = getattr(self.driver, 'files_dir', None)
            samples = Path(folder) / 'samples' if folder else None
            files = getattr(self.driver, 'upload_files', None)
            if step.get('value') == WRONG_FILE:
                path = forbidden_for(accept, samples) if samples else None
                if path is None:
                    return ActionResult(False, refused=AUTOMATION_FAILED, deferred=True, error='no file this field refuses could be made')
            else:  # a file the person gave, else a small one made of a type the field accepts
                path = files[0] if files else (sample_for(accept, samples) if samples else None)
                if path is None:
                    return ActionResult(True, content='left empty: no file to upload was given')
            if files is not None and str(path) not in files:
                files.append(str(path))  # browser-use uploads only files on its list
            return await self.driver.perform('upload_file', control, str(path), page.url)
        # A button or a link is never a dropdown, whatever value a plan gave it: only a box drawn by script, like a div, is
        picker = (
            control is not None
            and action_kind(control) == 'click'
            and not is_submit_type(control)
            and str(control.get('tag_name')).lower() not in ('a', 'button')
            and str(control.get('role')).lower() not in ('button', 'link')
        )
        # A planned value says it is a dropdown; with none, a normal flow still picks one where the control looks like a dropdown,
        # as an empty one would only get the form refused. A negative flow may leave it empty on purpose
        if not action:
            if control is None:
                return ActionResult(False, error=f"{step.get('name') or 'that control'} is not on the page")
            if picker and (step.get('value') or (self.flow_intent == 'normal' and _looks_like_a_dropdown(control))):
                return await self._choose(control, str(step.get('value') or ''), page)
            await self._read_code_for(control, step['name'], page)
            result = await self.driver.use_control(control, self._value_for(step, control), page.url)
            if result.refused == AUTOMATION_FAILED and 'read-only' in result.error and self.flow_intent == 'normal':
                return await self._choose(control, str(step.get('value') or ''), page)  # set through its own picker, like a calendar
            if result.missing:
                result = await self._fill_and_retry(result, control, step, page)
            return result
        if action == 'drag':
            # The value names where it goes, as a component, found the way any step's control is
            to = {'component': str(step.get('value') or ''), 'name': str(step.get('to_name') or step.get('value') or '')}
            target = await self._locate(to, page, self.flow_running) if to['component'] and self.flow_running else None
            if target is None:
                return ActionResult(False, error=f"could not find {to['name']} to drag onto")
            return await self.driver.perform('drag', control, str(target.get('index')), page.url)
        started = time.perf_counter()
        result = await self.driver.perform(action, control, step.get('value') or '', page.url)
        if action == 'extract' and not result.refused:  # it asks the LLM itself, so it has to count
            self.memory.record_llm_call('extract', time.perf_counter() - started, result.succeeded)
        return result

    async def _choose(self, picker: dict[str, Any], value: str, page: PageView) -> ActionResult:
        """A value for something that is only clicked is a dropdown drawn by the site's script, not HTML's <select>: a person opens
        it and picks the option named like the value. The value was planned before the options could be seen, so the closest one is
        taken, and with none close, the first real one, as any valid choice lets the form go on."""
        opened = await self.driver.use_control(picker, '', page.url)
        if not opened.succeeded:
            return opened
        await self.driver.settle()
        shown = await self.driver.read_page()
        picked = await self._pick_option(picker, value, page, shown)
        return picked or opened  # nothing to choose from opened, so it was a plain control after all

    async def _take_a_suggestion(
        self, field: dict[str, Any], step: dict[str, Any], before: PageView, page: PageView, rest: list[dict[str, Any]]
    ) -> PageView:
        """A field that offers suggestions as you type, like a person's name, takes only one of them: typed text alone is refused.
        So when options appear after typing, and the flow doesn't pick one itself next, the closest one is picked, as a person would."""
        known = {component_id(c) for c in before.controls}
        offered = lambda shown: {
            component_id(c) for c in shown.controls if component_id(c) not in known and str(c.get('role')).lower() in OPTION_ROLES
        }
        suggested = offered(page)
        value = str(step.get('value') or '')
        # A combobox that takes only its own choices and offered none for the planned value, like a city it doesn't ship to:
        # a person types a letter and looks at what it offers. Common letters first, a few at most
        attrs = field.get('attributes') or {}
        if not suggested and (str(field.get('role')).lower() == 'combobox' or str(attrs.get('aria-autocomplete')).lower() in ('list', 'both')):
            for letter in COMBOBOX_LETTERS:
                if self.actions_left <= 0:
                    break
                typed = await self.driver.use_control(field, letter, page.url)
                self.actions_left -= 1
                if not typed.succeeded:
                    break
                await self.driver.settle()
                page = await self._read_and_record_page()
                if suggested := offered(page):
                    value = ''  # the first offered: any of them is a valid choice
                    break
        if not suggested or suggested & {s.get('component') for s in rest}:
            return page
        picked = await self._pick_option(field, value, before, page)
        if picked is None or not picked.succeeded:
            return page
        await self.driver.settle()
        return await self._read_and_record_page()

    async def _pick_option(self, field: dict[str, Any], value: str, before: PageView, shown: PageView) -> ActionResult | None:
        """Clicks the option that appeared for a field, like a dropdown's list or a type-ahead's suggestions: the one named like
        the value, else the first in a real list of options. Gives None when no option appeared."""
        known = {component_id(c) for c in before.controls}
        new = [c for c in shown.controls if component_id(c) not in known and not _is_placeholder(c)]
        listed = [c for c in new if str(c.get('role')).lower() in OPTION_ROLES]
        wanted = value.strip().lower()
        # Matched by name among whatever appeared; the first one only from a real list, as what else appeared, like a tab's content,
        # is no choice to guess
        named = (
            (
                next((c for c in new if component_name(c).strip().lower() == wanted), None)
                or next((c for c in listed or new if wanted in component_name(c).lower() or component_name(c).lower() in wanted), None)
            )
            if wanted
            else None
        )
        option = named or (listed[0] if listed else None)
        if option is None:
            return None
        picked = await self.driver.use_control(option, '', shown.url)
        self.actions_left -= 1
        if picked.succeeded:
            # What the field holds now, as a person reads what the picker put in it: "2026-12-01" for the day "1" clicked
            state = await self.driver.control_state(field) if hasattr(self.driver, 'control_state') else None
            held = str((state or {}).get('value') or '').strip()
            self.typed_this_flow[str(component_id(field))] = held or component_name(option)
        return picked

    async def _fill_and_retry(self, refused: ActionResult, control: dict[str, Any], step: dict[str, Any], page: PageView) -> ActionResult:
        """A normal flow that left fields empty gets them filled. One whose required field can't be filled isn't attempted."""
        for field in refused.missing:
            await self.driver.show_status(f'{component_name(field)[:60]} is empty, filling it before submitting')
            await self._read_code_for(field, component_name(field), page)
            value = self._value_for({'name': component_name(field), 'value': ''}, field)
            if not value:
                if component_name(field) in refused.required:
                    return ActionResult(False, refused=NEEDS_TEST_LOGIN, deferred=True)
                self.driver.left_empty.add(component_name(field))
                continue  # an optional field nothing can fill, like a password with no test login, is left as it is
            filled = await self.driver.use_control(field, value, page.url)
            if filled.refused == AUTOMATION_FAILED and 'read-only' in filled.error:
                filled = await self._choose(field, value, page)  # set through its own picker, like a calendar
            self.actions_left -= 1
            if not filled.succeeded:
                return filled
        # Filling an optional field doesn't change what the flow tests. Filling a required one does, so the prediction no longer holds
        self.outcome_void = self.outcome_void or bool(refused.required)
        current = await self.driver.read_page()
        again, _ = find_control(step['component'], self.memory.ranked_locators(step['component']), current.controls)
        return await self.driver.use_control(again or control, '', page.url)

    async def _locate(self, step: dict[str, Any], page: PageView, flow: LearnedFlow) -> dict[str, Any] | None:
        """Saved identity, then saved locators, then a control that reveals it, and only then the LLM."""
        component = step['component']
        if self.memory.is_avoided(component):
            return None
        ranked = self.memory.ranked_locators(component)
        control, healed_by = find_control(component, ranked, page.controls, str(step.get('row') or ''))
        if control is not None:
            if healed_by:
                self.memory.locator_result(component, healed_by, True)
                self.memory.link_moved_control(component, control)
                self.memory.count_activity('control_found_again')
            return control
        for edge in self.memory.edges_to(component, 'REVEALS'):
            revealer, _ = find_control(edge['src'], self.memory.ranked_locators(edge['src']), page.controls)
            if revealer is None:
                continue
            # A menu opened with a right click, like a file's, is opened the same way again to reach its items
            reveal = (
                self.driver.perform('right_click', revealer, '', page.url)
                if opens_menu_on_right_click(revealer)
                else self.driver.use_control(revealer, '', page.url)
            )
            if not (await reveal).refused:
                self.actions_left -= 1
                page.controls = (await self._read_and_record_page()).controls
                control, _ = find_control(component, ranked, page.controls)
                if control is not None:
                    return control
        control = await self.advisor.find_moved_control(page.url, step['name'], flow.goal, page.controls)
        if control is not None:
            self.memory.link_moved_control(component, control)
            self.memory.count_activity('control_found_again')
        return control

    def _code_sender(self, flow: LearnedFlow) -> LearnedFlow | None:
        """The form that leads to this flow's page and sends the one-time code it types, as sign-in sends to its code page: a
        normal flow on another page that worked and went here. None for a flow typing no code, or a page nothing was seen lead to."""
        if flow.intent != 'normal' or not any(str(s.get('component') or '').startswith('component:input:') and CODE_WORDS.search(str(s.get('name') or ''))
                                              for s in flow.steps):
            return None
        senders = [o['flow'] for o in self.memory.observations._rows('AND went_to = ? AND page != ? AND verdict = ? AND intent = ?',
                                                                     (flow.page, flow.page, 'worked', 'normal'))]
        by_id = {f.id: f for f in self.memory.flows()}
        return next((by_id[f] for f in reversed(senders) if f in by_id and f != flow.id), None)

    async def _read_code_for(self, control: dict[str, Any] | None, name: str, page: PageView) -> None:
        """A one-time code a normal flow types, read as a person would: from the authenticator, or from the mail the site sent to
        the account made last, waiting a little for it to arrive. Read in a thread, as a mailbox can take seconds to answer."""
        self.one_time_code = ''
        if control is None or self.flow_intent != 'normal' or not is_code_field(control, name):
            return
        data = getattr(self, 'outside_data', None)
        if data is None or not (data.inbox or data.totp_secret):
            return
        account = self.memory.test_data.latest_account()
        text = getattr(self, 'page_text', '') or page.text
        # The address the page says the code went to, as a person reads "We sent a code to ...": else the account made last
        to = address_on(page.url, text) or (account[0] if account else '')
        await self.driver.show_status(f'Reading the code for {name[:60]}')
        self.one_time_code = await asyncio.to_thread(data.code_for, text, name, to)
        if self.one_time_code:
            say(
                'note',
                f'    {name}: a one-time code was read from the {"authenticator" if len(self.one_time_code) == 6 and data.totp_secret else "test inbox"}',
            )

    async def _open_mailed_link(self) -> None:
        """A link the site mailed, like one confirming an email or signing in, followed as a person clicks it in their inbox."""
        data = getattr(self, 'outside_data', None)
        if data is None or data.inbox is None:
            return
        account = self.memory.test_data.latest_account()
        link = await asyncio.to_thread(data.link_for, urlsplit(self.start_url).hostname or '', account[0] if account else '', 2)
        if not link or link in self.links_opened:
            return
        self.links_opened.add(link)
        say('note', f'    Following the link the site mailed: {urlsplit(link).path}')
        if (await self.driver.open_url(link)).succeeded:
            await self.driver.settle()
            await self._read_and_record_page()

    def _value_for(self, step: dict[str, Any], control: dict[str, Any]) -> str:
        """The site profile first, as it may hold a test login. Passwords come only from there, never from the LLM."""
        attrs = control.get('attributes') or {}
        kind = str(attrs.get('type') or '').lower()
        description = ' '.join(str(v) for v in (step['name'], attrs.get('name'), attrs.get('id'), attrs.get('placeholder')) if v)
        configured = self.site_profile.value_for(description) if self.site_profile else None
        # A check's planned value, like a wrong password, is the point of the check: the given login must not replace it
        if configured is not None and not (self.flow_intent == 'negative' and step.get('value')):
            self.typed_given_password = self.typed_given_password or kind == 'password'  # known without keeping the value anywhere else
            return configured
        if self.one_time_code and self.flow_intent == 'normal' and is_code_field(control, step['name']):
            code, self.one_time_code = self.one_time_code, ''
            self.secret_fields.add(str(component_id(control)))  # never shown in a result, never kept as what this field takes
            return code
        if action_kind(control) == 'click':
            return ''
        if action_kind(control) == 'select_dropdown':
            options = [o['text'] for o in control.get('options') or [] if o.get('text')]
            chosen = step.get('value') if step.get('value') in options else (options[-1] if options else '')
            if chosen:
                self.chosen_this_flow.append(chosen)
            return str(chosen or '')  # chosen, not typed: a search word is checked against results, an option isn't
        if (offered := self._offered_login(step, control, kind)) is not None:
            return offered
        made = (
            self.memory.dependencies.value_for(self.flow_running.id, str(component_id(control)))
            if self.flow_running and self.flow_intent == 'normal'
            else None
        )
        if made and not self.memory.test_data.creates_accounts(self._form_of(control)[0]):  # a sign-up always gets fresh values
            if kind == 'password':
                self.typed_this_flow[str(component_id(control))] = made
                self.secret_fields.add(str(component_id(control)))
            return made  # this flow uses what another made, like signing in with the account registering made
        if kind == 'password':
            form, _ = self._form_of(control)
            account = self.memory.test_data.latest_account()
            if self.flow_intent == 'negative' and step.get('value'):
                value = step['value']  # a wrong password, planned by the agent to see how the site refuses it; never the real one
            elif account and account[1] and not self.memory.test_data.creates_accounts(form):
                value = account[1]  # signing in: the password the account was made with, even if the made-up one has changed since
            else:
                value = self.test_password
            if value:
                self.typed_this_flow[str(component_id(control))] = value  # remembered like any value, so an account keeps its password
                self.secret_fields.add(str(component_id(control)))
            return value  # with neither, the flow is marked as needing a login and isn't attempted
        # What this site already accepted in this field, or what the LLM proposed after the site refused it, beats a fresh guess,
        # so each attempt keeps the fixes before it. A negative flow keeps its own value, as it's wrong on purpose
        field = str(component_id(control))
        if self.flow_intent == 'negative':
            # Only the field it means to break is wrong: the rest get what this site accepted, and a sign-in form the account made
            value = step.get('value')
            if not value:
                value = self.memory.recall_answer(FIELD_VALUE + field) or value_that_fits(attrs)
                form, has_password = self._form_of(control)
                value = self._account_email(value, attrs, self.memory.field_rules.of(field, form), form, has_password)
        else:
            # After a refusal, something different, as a person would: the next candidate that fits the field and wasn't refused
            # Then every rule the site taught for this field in this form: a value built to them when no candidate keeps them all
            refused = set(self._refused_in(field))
            form, has_password = self._form_of(control)
            rules = self.memory.field_rules.of(field, form)
            candidates = [self.memory.recall_answer(FIELD_VALUE + field), step.get('value'), value_that_fits(attrs), *PATTERN_CANDIDATES]
            if is_search(attrs, description):
                candidates[0], candidates[1] = candidates[1], candidates[0]  # a search is for its word: "Drill", not the last one the box took
            if fmt := date_format(attrs):  # the planned day, written the way the field's hint asks, so a date range keeps its order
                candidates[1] = step.get('value') and (as_date(step['value'], fmt, planned=True) or step['value'])
                candidates = [as_date(v, fmt) or v for v in candidates if v]
            value = next((v for v in candidates if v and v not in refused and fits(attrs, v) and satisfies(v, rules)), None)
            if value is None or any(rule == 'unique' for rule, _ in rules):
                value = build_value(value or next(v for v in candidates if v), rules, self.memory.test_data.fresh_suffix())
            value = self._account_email(value, attrs, rules, form, has_password)
        self.typed_this_flow[field] = value
        return value

    def _offered_login(self, step: dict[str, Any], control: dict[str, Any], kind: str) -> str | None:
        """A login the page itself offers for its sign-in form, like "Try the demo account: demo@x.test with password Demo-1":
        typed into that form when the flow plans that very login, or when the agent has no account of its own that still works.
        Its own account stays first otherwise, as a flow may mean to sign in with what it just made."""
        form, has_password = self._form_of(control)
        if self.flow_intent != 'normal' or not has_password or self.memory.test_data.creates_accounts(form) or kind in ('checkbox', 'radio'):
            return None
        login = shown_credentials(self.page_text)
        planned = bool(self.flow_running) and any(s.get('value') == login[0] for s in self.flow_running.steps) if login else False
        if login is None or (self.memory.test_data.latest_account() is not None and not planned):
            return None
        field = str(component_id(control))
        value = login[1] if kind == 'password' else login[0]
        if kind == 'password':
            self.secret_fields.add(field)
        self.typed_this_flow[field] = value
        return value

    def _account_email(self, value: str, attrs: dict[str, Any], rules: list[tuple[str, str]], form: str, has_password: bool) -> str:
        """An email in a form with a password: a fresh one where accounts are made, so "already exists" can't block it, and
        the account the agent made everywhere else, like signing in. A form without a password, like "forgot password", gets the
        account's email once one exists: it is about that account, and an email the site doesn't know only shows the refusal."""
        if '@' not in value and str(attrs.get('type')).lower() != 'email':
            return value
        fresh = lambda: (
            value
            if any(rule == 'unique' for rule, _ in rules)
            else build_value(value if '@' in value else 'learning.agent@example.com', [('unique', '')], self.memory.test_data.fresh_suffix())
        )
        if not has_password:
            data = self.memory.test_data
            if data.creates_accounts(form):
                return fresh()  # it makes records that must not exist already, as its 409 said, like adding a person by email
            # A spare account first: such a form may change what signs in, and the account in use must keep working
            return data.spare_email() or data.latest_email() or value
        # A form known to make accounts, or any form before an account exists: with nothing to sign in to, a fresh email costs
        # nothing, and a sign-up form isn't refused for an email that an earlier start already used
        if self.memory.test_data.creates_accounts(form) or self.memory.test_data.latest_account() is None:
            return fresh()
        return self.memory.test_data.latest_email() or value

    def _form_of(self, control: dict[str, Any]) -> tuple[str, bool]:
        """The form a control belongs to, from the page's structure: the submit button that sends it (or the control itself, if it
        is one), and whether that form has a password field. Rules and accounts belong to a form, not to whatever the flow did last."""
        controls = self.driver.controls
        if is_submit_type(control):
            button = control
        else:
            # By its place on this page, not its name: a sign-in and a sign-up form can both have a field called Email
            same = lambda f: f is control or (f.get('index') is not None and f.get('index') == control.get('index'))
            button = next((b for b in controls if is_submit_type(b) and any(same(f) for f in fields_for(b, controls))), None)
        if button is None:
            return '', False
        return str(component_id(button)), any(
            str((f.get('attributes') or {}).get('type')).lower() == 'password' for f in fields_for(button, controls)
        )

    def _refused_in(self, field: str) -> list[str]:
        return json.loads(self.memory.recall_answer(FIELD_REFUSED + field) or '[]')

    def _record_what_appeared(self, control: dict[str, Any], before: PageView, after: PageView) -> list[str]:
        """New text at the same route is what the site said in reply. After sending a form, a site often answers on another page,
        like "could not be verified" on its login page: there, what the page it came from didn't show is the reply, as the layout
        both share drops out. A plain link only opens content, so it isn't read this way. API calls that followed belong here too."""
        messages: list[str] = []
        if page_type_of(before.url) == page_type_of(after.url):
            messages = self._new_lines(before, after)
            self.memory.see_messages(control, messages)
        elif is_submit_type(control) or control.get('in_form'):
            messages = self._new_lines(before, after)[: self.MAX_MESSAGES_JUDGED]
            self.memory.see_messages(control, messages)
        host = '.'.join((urlsplit(after.url).hostname or '').split('.')[-2:])
        for call in after.api_calls:
            key = (call.get('method'), call.get('url'), call.get('status'))
            if key not in self.api_calls_seen and call.get('method') not in ('GET', 'OPTIONS') and host in str(call.get('url')):
                self.memory.see_api_call(control, str(call.get('method')), str(call.get('url')), call.get('status'))
            self.api_calls_seen.add(key)
        # What the agent typed, still in an editor that shows it as text, like a note's box, is its own words, not the site's reply
        own = {' '.join(line.split()).lower() for value in self.typed_this_flow.values() for line in str(value).splitlines() if line.strip()}
        return [
            m
            for m in messages
            if 2 < len(m) <= 200 and m.lower() not in {component_name(c).lower() for c in after.controls} and ' '.join(m.split()).lower() not in own
        ]

    def _is_form_step(self, step: dict[str, Any], page: PageView) -> bool:
        control, _ = find_control(step.get('component') or '', [], page.controls)
        node = self.memory.node(step['component']) if step.get('component') else None
        return bool((control and (control.get('in_form') or action_kind(control) != 'click')) or (node and node['props'].get('in_form')))

    def _entered(self, flow: LearnedFlow | None = None) -> str:
        """What this flow used and what it typed or chose, for its result: a flow's goal is only what it meant to do, so a
        "search" that ticked category boxes says so, and a real one names its word. Passwords are left out."""
        used = [str(s['name'])[:30] for s in (flow.steps if flow else []) if s.get('name')]
        shown = [self._without_secrets(v)[:30] for f, v in self.typed_this_flow.items() if v and f not in self.secret_fields]
        shown += [c[:30] for c in self.chosen_this_flow if c not in shown]
        parts = [
            f"used {', '.join(used[:4])}{f' and {len(used) - 4} more' if len(used) > 4 else ''}" if used else '',
            f"entered {', '.join(repr(v) for v in shown[:3])}" if shown else ('entered nothing' if used else ''),
        ]
        return '; '.join(p for p in parts if p)

    def _without_secrets(self, text: str) -> str:
        if self.test_password:
            text = text.replace(self.test_password, '[REDACTED]')
        for env_name in self.site_profile.credentials.values() if self.site_profile else []:
            if os.environ.get(env_name):
                text = text.replace(os.environ[env_name], '[REDACTED]')
        return text
