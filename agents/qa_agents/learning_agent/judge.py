# pyright: reportAttributeAccessIssue=false
# A part of LearningAgent: what it reads on self is the whole agent's, which the checker can't see from one part
"""
Verdicts: what a flow did, from the evidence on the screen and in the driver's signals, and what that teaches.
"""


import asyncio
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from qa_agents.drivers.base import PageView
from qa_agents.events import say
from qa_agents.knowledge.memory_graph import component_id, component_name, page_type_of
from qa_agents.learning_agent.control_locators import find_control
from qa_agents.learning_agent.executor import FIELD_REFUSED, FIELD_VALUE, JOURNEY
from qa_agents.learning_agent.flow_verdict import DID_NOT_WORK, ERROR, GOES_TO_PAGE, SUCCESS, UNCLEAR, WORKED, download_problem, judge_flow, new_downloads, what_happened
from qa_agents.learning_agent.form_checks import WRONG_PASSWORD
from qa_agents.learning_agent.learning_memory import DONE, LearnedFlow
from qa_agents.learning_agent.lessons import tone_key
from qa_agents.learning_agent.next_step_decider import flow_action
from qa_agents.learning_agent.task_groups import is_submit_type
from qa_agents.learning_agent.understanding.data_checks import REFUSES, RELOAD, REORDER, RESULTS, check_reorder, check_results
from qa_agents.learning_agent.understanding.site_state import SIGNED_IN, WRITE_METHODS, accepted_write_facts, facts_from_storage


class Judge:
    """The learning agent's verdicts on what a flow did. Mixed into LearningAgent."""

    async def _finish_with_verdict(self, flow: LearnedFlow, start: PageView, end: PageView, messages: list[str], result_text: str) -> PageView:
        """A page can answer a moment late, so nothing happening gets one more look before it counts as a failure."""
        effects, tone, said = await self._evidence(flow, start, end, messages)
        verdict = judge_flow(flow.expect, effects, self._outcome(flow), tone)
        # What it entered first, then a short what happened, so the facts added below (errors, what the site said, a check) fit
        result_text = ' | '.join(t for t in (self._entered(flow), result_text[:150]) if t)
        if verdict == DID_NOT_WORK and not tone and (self._links_to_page_already_open(flow, start) or self._ends_on_a_field(flow)):
            verdict = UNCLEAR  # going where it already is, or filling a field and stopping, says nothing about the site
        if verdict == DID_NOT_WORK and not tone:
            for _ in range(self.SETTLE_LOOKS):  # a slow site isn't a broken one
                await asyncio.sleep(self.SETTLE_SECONDS)
                end = await self._read_and_record_page()
                effects, tone, said = await self._evidence(flow, start, end, [*messages, *self._new_lines(start, end)])
                verdict = judge_flow(flow.expect, effects, self._outcome(flow), tone)
                if verdict != DID_NOT_WORK:
                    break
        page_errors = [e for e in end.errors if e not in start.errors]
        if page_errors:
            self.memory.count_activity('page_error')  # a script error or a failed request after an action is a likely bug, kept for the bug finder
            result_text = f"{result_text} | page errors: {'; '.join(e[:80] for e in page_errors[:2])}"[:300]
        if tone and said:
            result_text = f'{result_text} | site said ({tone}): {"; ".join(said[:2])}'[:300]
        if downloaded := new_downloads(start, end):
            result_text = f"{result_text} | downloaded {', '.join(Path(f).name for f in downloaded[:3])}"[:300]
            # A file that arrives empty, or isn't what its name says, is a download that didn't work, as a person opening it finds
            if broken := [f'{Path(f).name}: {why}' for f in downloaded if (why := download_problem(f))]:
                verdict, result_text = DID_NOT_WORK, f"{result_text}, but {'; '.join(broken[:2])}"[:300]
            elif self.flow_intent == 'normal' and verdict in (UNCLEAR, DID_NOT_WORK) and not tone:
                verdict = WORKED  # a good file arriving is what a download link is for, whatever the page around it shows
        if tone == ERROR and self.flow_intent == 'normal':
            await self._tied_to_fields(flow, said, end, all_errors=self.tone_from_browser)  # every refusal teaches which value a field won't take, not only those asked about
        if verdict == WORKED and not self.tone_from_browser and GOES_TO_PAGE not in effects and await self._changes_by_itself(end):
            verdict = UNCLEAR  # a live feed or a timer could explain the change, so this flow can't take credit for it
        verdict, result_text = self._check_data(flow, start, end, verdict, result_text)
        verdict, result_text = self._check_refused(flow, start, end, effects, tone, verdict, result_text)
        if flow.intent == 'negative' and verdict == DID_NOT_WORK and not effects and not tone:
            # Nothing at all happened: a form that needs nothing, like a search, or a button switched off until it does. Neither is
            # the site failing, and only a person can say which was meant
            verdict, result_text = UNCLEAR, f'{result_text} | nothing happened: it may need nothing, or its button stays off until it does'[:300]
        verdict, result_text = self.memory.corrections.judge(flow, verdict, result_text)  # last: a person's word outranks the agent's reading
        say('flow_result', f"    {result_text[:120]}{f' [{verdict}]' if flow.expect else ''}", text=result_text[:300], verdict=verdict if flow.expect else None)
        await self.driver.show_status(f"Result: {verdict.replace('_', ' ') if flow.expect else 'recorded'}")
        self.memory.finish_flow(flow, DONE, result_text, verdict=verdict)
        self.loops.record_action(*flow_action(flow))
        self.loops.record_page_state(end.url, end.text, len(end.controls))
        # What it opened in place, like a dialog's form, is used next while it is open: closed again, its controls aren't seen
        known = {component_id(c) for c in start.controls}
        if page_type_of(start.url) == page_type_of(end.url) and any(component_id(c) not in known for c in end.controls) and hasattr(self, '_add_flows'):
            self._add_flows(end, [], set())
        self._revise_beliefs(flow, verdict, self.taught_by_flow)
        # The site now holds something new: kept in the browser (cookies, storage), or accepted by its server, like a new account
        accepted = [c for c in end.api_calls if c not in start.api_calls and c.get('method') not in ('GET', 'OPTIONS') and 200 <= (c.get('status') or 0) < 400]
        changed_facts = await self._learn_state(flow, verdict, start, end, refused_input=tone == ERROR)
        changed_session = bool(accepted) or changed_facts or (bool(self.state_before) and await self.driver.session_state() != self.state_before)
        if changed_session:
            self.done_this_session.append(flow.id)
            self.session_changes += 1
        await self._observe(flow, start, end, said, tone, verdict)
        return end

    async def _observe(self, flow: LearnedFlow, start: PageView, end: PageView, said: list[str], tone: str, verdict: str) -> None:
        """Every run goes into the observation log, and what can be read across runs is read again. No LLM reads a result: the rules
        it wrote from single results were often false, so a rule now comes only from what the site did (see docs/audit-and-target-architecture.md)."""
        calls = [f"{c.get('method')} {page_type_of(urlsplit(str(c.get('url'))).path)} {c.get('status')}" for c in end.api_calls
                 if c not in start.api_calls and str(c.get('method')).upper() in WRITE_METHODS]
        typed = {field: value for field, value in self.typed_this_flow.items() if value}
        observations = self.memory.observations
        observation_id = observations.record(flow, typed, self.facts_before, self.facts, page_type_of(end.url), said, tone, calls, verdict, self.last_observation)
        self.last_observation = observation_id
        observation = observations.get(observation_id)
        made_by = self.memory.dependencies.learn(observation) + self.memory.dependencies.learn_shown(observation, start.text, end.text) if observation else []
        goal_of = lambda flow_id: next((f.goal for f in self.memory.flows() if f.id == flow_id), flow_id)[:70]
        for maker in made_by:
            say('flow_result', f'    Uses data made by: {goal_of(maker)}')
        for breaker, maker in self.memory.dependencies.learn_breaks(observation) if observation else []:
            say('flow_result', f'    Learned that {goal_of(breaker)} makes data from {goal_of(maker)} unusable')
        for maker in self.memory.dependencies.apply_breaks(observation) if observation else []:
            say('flow_result', f'    Data made by {goal_of(maker)} is no longer usable, so it is made again when needed')
        for flow_id, fact, _, _, times in observations.state_dependent():
            self.memory.state.need_from_answers(flow_id, fact, times)

    def _forget_account_a_form_may_change(self, flow: LearnedFlow, has_password: bool, writes: set[str]) -> None:
        """A form that took nothing but the account's email, like a password reset, can change what signs in to that account:
        a new account is safer than a password that may no longer work.
        ponytail: judged by the form's shape, not its effect; a newsletter form given that email also retires it, costing one sign-up."""
        typed = [v for v in self.typed_this_flow.values() if v]
        made_here = self.submitted is not None and self.memory.test_data.creates_accounts(self.submitted[0])
        if flow.intent == 'normal' and not has_password and writes and not made_here and len(typed) == 1 and self.memory.test_data.is_account_email(typed[0]):
            self.memory.test_data.forget(typed[0])

    def _journey_step_done(self, verdict: str) -> None:
        """A step that didn't work ends the journey there: the rest would only show what that step broke."""
        if self.journey is None:
            return
        self.journey_verdicts.append(verdict)
        if verdict != WORKED or len(self.journey_verdicts) == len(self.journey.steps):
            self.experiment_queue = [(kind, flow) for kind, flow in self.experiment_queue if kind != JOURNEY]
            result = self.memory.journeys.finish(self.journey, self.journey_verdicts)
            say(
                'journey',
                f'  Journey {result.replace("_", " ")}: {self.journey.goal[:80]}',
                text=f'{result.replace("_", " ")}: {self.journey.goal[:80]}',
                verdict=result if result in (WORKED, DID_NOT_WORK) else None,
            )
            self.journey = None
            self.journey_also = {}

    def _check_data(self, flow: LearnedFlow, start: PageView, end: PageView, verdict: str, result_text: str) -> tuple[str, str]:
        """What the page shows against what was done: a sort must leave the list in order, a search's results should mention the
        word. A failed check decides an unclear flow; on one that worked it is kept as a finding, as relevance can explain it."""
        if page_type_of(start.url) != page_type_of(end.url) and not end.items:
            return verdict, result_text
        for kind, outcome in (
            (REORDER, check_reorder(start.items, end.items)),
            (RESULTS, check_results(list(self.typed_this_flow.values()), start.items, end.items)),
        ):
            if outcome is None:
                continue
            passed, detail = outcome
            self.memory.data_checks.record(flow.id, kind, passed, detail)
            result_text = f'{result_text} | check: {detail}'[:300]
            if verdict == UNCLEAR or not flow.expect:
                verdict = WORKED if passed else DID_NOT_WORK
        return verdict, result_text

    def _check_refused(
        self, flow: LearnedFlow, start: PageView, end: PageView, effects: list[str], tone: str, verdict: str, result_text: str
    ) -> tuple[str, str]:
        """A check meant to be refused, like a required field left empty, that the site accepted: it said success, its server took
        the write, or it moved on with no error. That isn't the check working, it is a likely bug, kept as a finding."""
        if flow.intent != 'negative' or flow.outcome != ERROR or self.submitted is None:
            return verdict, result_text  # a check that sent no form, like one ending on a link, has nothing the site could accept
        if WRONG_PASSWORD in self.typed_this_flow.values() and self.memory.test_data.creates_accounts(self.submitted[0]):
            return UNCLEAR, f'{result_text} | a wrong password means nothing on a form that makes accounts'[:300]
        took_write = any(
            c not in start.api_calls and str(c.get('method')).upper() in WRITE_METHODS and 200 <= (c.get('status') or 0) < 300 for c in end.api_calls
        )
        accepted = tone == SUCCESS or (tone != ERROR and (took_write or GOES_TO_PAGE in effects))
        if not accepted:
            self.memory.data_checks.record(flow.id, REFUSES, True, 'refused, as it should')
            return verdict, result_text
        if flow.source == 'llm':
            # The LLM guessed the site would refuse it, like an empty optional note: the site may be right, so a person decides
            return UNCLEAR, f'{result_text} | the site accepted it; check whether it should'[:300]
        self.memory.data_checks.record(flow.id, REFUSES, False, f'accepted what it should refuse: {flow.goal[:80]}')
        return DID_NOT_WORK, f'{result_text} | check: the site accepted what it should refuse, a likely bug'[:300]

    async def _check_reload_keeps(self, flow: LearnedFlow, kept: set[str]) -> None:
        """What a flow left in the browser, a session or a basket, against a reload, once per flow, right after it happens."""
        await self.driver.open_url(await self.driver.current_url())
        self.actions_left -= 1
        lost = kept - facts_from_storage(await self.driver.storage_state() or {})
        what = ', '.join(sorted(kept))
        self.memory.data_checks.record(
            flow.id, RELOAD, not lost, f'{what} survives a reload' if not lost else f"a reload lost {', '.join(sorted(lost))}"
        )

    async def _current_facts(self) -> set[str]:
        """What the site holds for this session now: browser storage, what its server accepted, and whether the agent is signed in."""
        facts = facts_from_storage(await self.driver.storage_state() or {}) | self.memory.state.server_facts()
        return facts | {SIGNED_IN} if self.signed_in else facts

    async def _learn_state(self, flow: LearnedFlow, verdict: str, start: PageView, end: PageView, refused_input: bool = False) -> bool:
        """What this flow needed and changed. Signing in is a flow with a password that worked and left something in the browser,
        like a session token. Registering usually leaves nothing there, so it isn't taken for signing in."""
        new_calls = [c for c in end.api_calls if c not in start.api_calls]
        writes = accepted_write_facts(new_calls, self.memory.state.background())
        conflict = self.submitted is not None and any(c.get('status') == 409 for c in new_calls)
        if conflict and self.submitted[0]:
            # 409 Conflict: what was sent already exists, so this form makes things and needs fresh values. Tried again at once
            self.memory.test_data.mark_creating(self.submitted[0])
            if flow.id not in self.retried_after_conflict:
                self.retried_after_conflict.add(flow.id)
                self.experiment_queue.insert(0, ('setup', flow))
        if self.submitted is None:
            self.memory.state.note_background(writes)  # nothing was sent, so the site wrote these by itself
            writes = set()
        self.memory.state.remember_server_facts(writes, self.memory.run)
        has_password = self._has_password_step(flow)
        after = await self._current_facts()
        signs_in = (
            verdict == WORKED
            and flow.intent == 'normal'
            and has_password
            and bool({f for f in after - self.facts_before if f.startswith(('cookie:', 'local:', 'session:'))})
        )
        # The given test login typed into a password field, and the site moved on from the form: that is signing in, even where the
        # session cookie existed before (so no new fact) or the agent typed the password the flow left out (so no verdict)
        signs_in = signs_in or (
            flow.intent == 'normal'
            and self.typed_given_password
            and verdict not in (DID_NOT_WORK, ERROR)
            and page_type_of(end.url) != page_type_of(start.url)
        )
        if signs_in and self.submitted:
            self.memory.test_data.mark_signing_in(self.submitted[0])
        if signs_in:
            first_time = not self.signed_in
            self.signed_in = True
            after |= {SIGNED_IN}
            if first_time:
                self.facts = after
        # Whatever a flow left in the browser, like a session or a basket, is checked once against a reload
        kept = {f for f in after - self.facts_before if f.startswith(('cookie:', 'local:', 'session:'))}
        if verdict == WORKED and flow.intent == 'normal' and kept and not self.memory.data_checks.done(flow.id, RELOAD):
            await self._check_reload_keeps(flow, kept)
        if flow.intent == 'normal' and self.submitted and writes and self.typed_this_flow:
            self.memory.test_data.made(flow.id, self.submitted[0], {f: v for f, v in self.typed_this_flow.items() if v})
        # A form with a password that the site took without signing in made an account; signing in leaves a session behind
        if verdict == WORKED and flow.intent == 'normal' and self.submitted and self.submitted[1] and writes and not signs_in:
            email = next((v for v in self.typed_this_flow.values() if '@' in v), None)
            password = next(
                (v for c, v in self.typed_this_flow.items() if (self.memory.node(c) or {'props': {}})['props'].get('type') == 'password'), ''
            )
            if email:
                self.memory.test_data.created(email, self.submitted[0], password)  # the server took it: an account now exists with these
        refused_sign_in = (
            flow.intent == 'normal' and has_password and self.submitted and not self.memory.test_data.creates_accounts(self.submitted[0])
        )
        if refused_sign_in and any(c.get('status') in (401, 403) for c in new_calls):
            email = next((v for v in self.typed_this_flow.values() if '@' in v), None)
            if email and email == self.memory.test_data.latest_email():
                self.memory.test_data.forget(email)  # it worked before, so the site dropped it; the next sign-up makes another
        self._forget_account_a_form_may_change(flow, has_password, writes)
        unauthorised = not has_password and any(c.get('status') in (401, 403) and c.get('method') not in ('GET', 'OPTIONS') for c in new_calls)
        refused_session = not has_password and any(
            c.get('status') in (401, 403) for c in new_calls
        )  # a read it asked for too, like "Show my bookings"
        if refused_session and not self.signed_in and flow.intent == 'normal' and flow.id not in self.retried_after_sign_in:
            # Refused for want of a session: signing in comes next, then this again, or the visit may end with it only ever refused
            sign_in = self._a_way_to_sign_in()
            if sign_in is not None:
                self.retried_after_sign_in.add(flow.id)
                self.experiment_queue[:0] = [('setup', sign_in), ('setup', flow)]
        self.memory.state.learn(flow.id, verdict, self.facts_before, after, unauthorised, refused_input=refused_input and not refused_session)
        if self.submitted is not None:
            self.memory.state.note_touched(
                flow.id, {page_type_of(urlsplit(str(c.get('url'))).path) for c in new_calls if str(c.get('method')).upper() in WRITE_METHODS}
            )
        self.facts = after
        return after != self.facts_before  # whether it changed the state of the session

    def _revise_beliefs(self, flow: LearnedFlow, verdict: str, taught: int) -> None:
        """Learning from the result, as a person would: what it needed, whether it's worth more turns, whether the page was misread."""
        self.memory.revise_from_verdict(flow, verdict, taught)
        # A planned flow tests the reading of its page it was planned from: results across visits raise or lower trust in it
        if flow.source == 'llm' and self.memory.weigh_page_meaning(flow.page, verdict):
            self.pages_to_rethink.add(flow.url)
        needs = self.memory.needs_of(flow.id)
        needs_ran = bool(needs) and all(n in self.done_this_session for n in needs)
        if verdict == DID_NOT_WORK:
            if needs_ran:
                self.memory.weigh_needs(flow, held=False)  # failed even with what it supposedly needs, so that guess weakens
            self.memory.note_failure(flow, self.done_this_session)
            self.failed_at[flow.id] = self.session_changes  # retried only after something changes the session again
        elif verdict == WORKED:
            if not self.memory.note_success(flow, self.done_this_session) and needs_ran:
                self.memory.weigh_needs(flow, held=True)
            if flow.intent == 'normal':
                for component, value in self.typed_this_flow.items():
                    self.memory.remember_answer(FIELD_VALUE + component, value)  # accepted here, so used again wherever this field appears
            self.failed_at.pop(flow.id, None)

    async def _evidence(self, flow: LearnedFlow, start: PageView, end: PageView, messages: list[str]) -> tuple[list[str], str, list[str]]:
        """The kinds of effect seen, what the reply meant, and the lines that said so. The browser's own field checks come first, as they need no one to read them."""
        problems: list[str] = []
        last = flow.steps[-1].get('component')
        button, _ = find_control(last or '', self.memory.ranked_locators(last) if last else [], end.controls)
        if button is not None and is_submit_type(button) and page_type_of(start.url) == page_type_of(end.url):
            problems = await self.driver.field_problems(button)
            if not problems and messages:
                # A reply that appeared in a field's own box after sending, with the page still there, is that field refused, in any
                # language, like a script's "Required" under it. Known from where it sits, not from what it says
                around = await self.driver.text_around_fields(button)
                problems = [m for m in messages if any(m in text for _, text in around)]
            if problems:
                self.memory.see_messages(button, problems)
        # The server's own answer to what was sent: 4xx refused it and 5xx broke, in any language. A 200 can still carry a refusal,
        # so success is left to what the page says
        refused = [
            f"The server answered {c.get('status')} to {c.get('method')} {urlsplit(str(c.get('url'))).path}"
            for c in end.api_calls
            if c not in start.api_calls and c.get('method') not in ('GET', 'OPTIONS') and (c.get('status') or 0) >= 400
        ]
        problems += refused
        effects = what_happened(start, end, [*messages, *problems])
        # The browser's and server's word can't come from a live feed. New lines on the page can, so only those face that check
        self.tone_from_browser = bool(problems)
        if problems:
            return effects, ERROR, problems
        if self.outcome_void and self._outcome(flow) != SUCCESS:
            # The agent filled in what the flow left out, so a predicted refusal no longer applies. A flow meant to succeed still
            # is, and the site saying "Required" after it is a refusal, not content that changed
            return effects, '', messages
        # The server's own answer to what the form sent comes before anyone's reading of the page: 201 Created, or 2xx with a JSON
        # object that names no error, is the server taking it, in any language. A new line on the page, like a post's timestamp,
        # was once read as a refusal of a write the server had accepted. A 2xx page of HTML may still be the form shown again
        # with errors, so that is left to what the page says
        created = []
        for c in end.api_calls:
            status = c.get('status') or 0
            if c in start.api_calls or str(c.get('method')).upper() not in WRITE_METHODS or not 200 <= status < 300 or self.submitted is None:
                continue
            body = await self.driver.response_body(c) if status != 201 and hasattr(self.driver, 'response_body') else None
            if status == 201 or (isinstance(body, dict) and not any(body.get(key) for key in ('error', 'errors'))):
                created.append(
                    f"The server answered {status}{' Created' if status == 201 else ''} to {c.get('method')} {urlsplit(str(c.get('url'))).path}"
                )
        if created:
            self.tone_from_browser = True
            # What the page said too, after the server's word: "Shipping to Paris" tells whether what was sent came back
            return what_happened(start, end, [*messages, *created]), SUCCESS, [*created, *messages]
        return effects, (await self._tone_of(messages, flow.goal) if self._outcome(flow) else ''), messages

    def _outcome(self, flow: LearnedFlow) -> str:
        """What the site's reply should mean. A normal flow that sent a form means to succeed, whoever planned it: without this, a
        flow planned from structure alone was judged by the kind of effect, and "Email is not valid" counted as it working."""
        sent_a_form = self.submitted is not None and any(self.typed_this_flow.values())  # a bare button, like Refresh, sends no form
        return flow.outcome or (SUCCESS if flow.intent == 'normal' and sent_a_form else '')

    def _still_shows_a_reply(self, page: PageView) -> bool:
        """Only replies known to mean success or error count, so a page whose content just changes isn't reloaded before every flow."""
        return any(self._known_tone(tone_key(line)) in (SUCCESS, ERROR) for line in self._lines(page.text))

    def _known_tone(self, key: str) -> str | None:
        """The tone this site gave a message, else the one other sites agree on. Never written to this site's memory, so a
        lesson is not counted as this site's own evidence when lessons are harvested."""
        known = self.memory.recall_answer(key)
        lessons = getattr(self, 'lessons', None)
        return known if known is not None or lessons is None else lessons.tone(key)

    async def _tone_of(self, messages: list[str], goal: str = '') -> str:
        """Whether the site said it worked or that something was wrong. Each kind of message is asked about once, then known."""
        keys = {m: tone_key(m) for m in messages[: self.MAX_MESSAGES_JUDGED]}
        unknown = [m for m, key in keys.items() if self._known_tone(key) is None]
        for key in keys.values():
            if self.memory.recall_answer(key) is None and self._known_tone(key) is not None:
                self.memory.count_activity('tone_from_lesson')  # an LLM call saved, counted to measure lessons
        if unknown and self.advisor.available:
            for message, tone in zip(unknown, await self.advisor.message_tones(unknown, goal) or [], strict=False):
                self.memory.remember_answer(keys[message], tone)
        tones = {self._known_tone(key) for key in keys.values()}
        return ERROR if ERROR in tones else SUCCESS if SUCCESS in tones else ''

    async def _changes_by_itself(self, page: PageView) -> bool:
        """Any kind of page, on any site: look again with nothing done in between."""
        await asyncio.sleep(self.SETTLE_SECONDS)
        return (await self.driver.read_page()).text != page.text

    def _new_lines(self, before: PageView, after: PageView) -> list[str]:
        """A line with no letters is a changing number like a price, not the site saying something."""
        old = set(self._lines(before.text))
        return [line for line in self._lines(after.text) if line not in old and re.search(r'[^\W\d_]', line)][:20]

    async def _tied_to_fields(self, flow: LearnedFlow, messages: list[str], page: PageView, all_errors: bool = False) -> list[str]:
        """A reply sitting in one field's box is about that field: "Phone: Only numbers are allowed", so the LLM fixes the right one.
        A value remembered for a field the site has just refused there is dropped, so it isn't typed again."""
        last = flow.steps[-1].get('component') or ''
        button, _ = find_control(last, self.memory.ranked_locators(last), page.controls)
        if button is None or not is_submit_type(button):
            return messages
        around = await self.driver.text_around_fields(button)
        tied = []
        for message in messages:
            field = next((f for f, text in around if message in text), None)
            if field is None:
                tied.append(message)
                continue
            tied.append(f'{component_name(field)}: {message}')
            component = str(component_id(field))
            # The browser's own field check needs no tone: what it reports is a refusal in any language
            if all_errors or self.memory.recall_answer('tone:' + re.sub(r'\d+', '#', message.lower())) == ERROR:
                self.memory.remember_answer(FIELD_VALUE + component, '')
                typed = self.typed_this_flow.get(component)
                if typed and typed not in self._refused_in(component):
                    self.memory.remember_answer(FIELD_REFUSED + component, json.dumps([*self._refused_in(component), typed][-10:]))
                rules = await self._rules_from(component_name(field), message)
                if rules:
                    self.memory.field_rules.learn(component, last, rules, 'message')
        return tied

    async def _rules_from(self, field_name: str, message: str) -> list[tuple[str, str]]:
        """What a refusal says the field must hold, asked once per kind of message and kept."""
        key = 'rule:' + re.sub(r'\d+', '#', message.lower())
        known = self.memory.recall_answer(key)
        if known is None and self.advisor.available:
            rules = await self.advisor.field_rules(field_name, message)
            if rules is not None:
                known = json.dumps(rules)
                self.memory.remember_answer(key, known)
        return [tuple(rule) for rule in json.loads(known)] if known else []

    def _last_outcome(self) -> str:
        row = self.memory.db.execute(
            'SELECT outcome FROM actions WHERE website = ? AND run = ? ORDER BY rowid DESC LIMIT 1', (self.memory.website, self.memory.run)
        ).fetchone()
        return row['outcome'] if row else ''

    def _lines(self, text: str) -> list[str]:
        return [line.strip() for line in self._without_secrets(text).splitlines() if line.strip()]
