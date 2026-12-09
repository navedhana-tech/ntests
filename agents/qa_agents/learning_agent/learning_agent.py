"""
The agent's loop: read the page, record it, decide from memory (or ask the LLM if something is new),
run a flow, and save what happened. See README.md in this folder for how the files connect.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from qa_agents.events import cancelled, emit, on as json_events_on, say
from qa_agents.learning_agent import hints
from qa_agents.exploration.views import SiteProfile
from qa_agents.knowledge.memory_graph import LINKS_TO, component_id, component_name, page_type_of
from qa_agents.learning_agent.browser_actions import CONTROL_COVERED, CONTROL_NOT_READY, REQUIRED_FIELDS_EMPTY, ActionResult, BrowserActions, PageView
from qa_agents.learning_agent.browser_actions_kinds import PATTERN_CANDIDATES, action_kind, as_date, date_format, fits, is_plain_text, is_search, is_search_box, value_that_fits
from qa_agents.learning_agent.control_locators import find_control
from qa_agents.learning_agent.form_checks import WRONG_PASSWORD, form_checks
from qa_agents.learning_agent.flow_verdict import DID_NOT_WORK, ERROR, GOES_TO_PAGE, SHOWS_MESSAGE, SUCCESS, UNCLEAR, WORKED, judge_flow, new_downloads, what_happened
from qa_agents.learning_agent.learning_memory import BLOCKED, DONE, NEEDS_LOGIN, TODO, LearnedFlow, LearningMemory, sign_in_flow
from qa_agents.learning_agent.task_groups import fields_for, is_submit_type
from qa_agents.learning_agent.llm_advisor import LlmAdvisor, ProposedFlow
from browser_use.agent.views import ActionLoopDetector
from qa_agents.learning_agent.next_step_decider import MAIN_FEATURE, ASK_LLM, FINISHED, NOTE_CONTROLS, OPEN_PAGE, decide_next_step, flow_action, is_cell_probe, normal_ran_first, times_done, MAX_SAME_CHECKS_PER_VISIT
from qa_agents.learning_agent.understanding.api_catalog import body_of
from qa_agents.learning_agent.understanding.data_checks import REFUSES, RELOAD, REORDER, RESULTS, check_reorder, check_results
from qa_agents.learning_agent.understanding.experiments import COLD, CONFIRM, REPEAT
from qa_agents.learning_agent.understanding.widgets import widget_flows
from qa_agents.learning_agent.understanding.journeys import Journey
from qa_agents.learning_agent.understanding.field_rules import build_value, satisfies
from qa_agents.learning_agent.understanding.test_data import shown_credentials
from qa_agents.learning_agent.understanding.site_state import SIGNED_IN, WRITE_METHODS, accepted_write_facts, facts_from_storage

NEEDS_TEST_LOGIN = 'NEEDS_TEST_LOGIN'
JOURNEY = 'journey'  # a step of the journey run end to end in this visit
FIELD_VALUE = 'field value:'  # in the memory's answers: the value to type into a field, learned from this site
FIELD_REFUSED = 'field refused:'  # and the values this site refused in it, never typed there again in a normal flow
DEFAULT_IMPORTANCE = 1  # what only structure found and no LLM has ranked
EMPTY_FORM_IMPORTANCE = 2  # above that, as what a form requires says a lot about the site
OPTION_ROLES = ('option', 'menuitem', 'menuitemradio', 'treeitem')  # ARIA's roles for one choice in a list


def _is_placeholder(control: dict[str, Any]) -> bool:
    """"-- Select --" is the empty choice a dropdown starts on, not a choice."""
    return bool(re.fullmatch(r'\W*(select|choose)?\W*', component_name(control), re.I))


def _looks_like_a_dropdown(control: dict[str, Any]) -> bool:
    """ARIA says so, or it shows the empty choice a dropdown starts on."""
    attrs = control.get('attributes') or {}
    return (str(control.get('role')).lower() in ('combobox', 'listbox') or str(attrs.get('aria-haspopup')).lower() == 'listbox'  # "true" is also an account menu
            or (_is_placeholder(control) and bool(component_name(control).strip(' -'))))


_NOT_ITEM_WORDS = {'home', 'about', 'contact', 'sign', 'login', 'register', 'account', 'cart', 'menu', 'more', 'next', 'previous',
                   'page', 'search', 'categories', 'category', 'privacy', 'terms', 'help', 'show', 'only', 'with', 'from', 'your', 'this'}


def search_word(controls: list[dict[str, Any]]) -> str:
    """A word that several things linked on the page share, like "Pliers" in "Combination Pliers" and "Slip Joint Pliers":
    a search for it should find them. Empty when nothing on the page repeats one."""
    names = [component_name(c) for c in controls if str(c.get('tag_name') or '').lower() == 'a' and len(component_name(c).split()) >= 2]
    counts: dict[str, tuple[int, str]] = {}
    for name in names:
        for word in {w.lower(): w for w in re.findall(r'[A-Za-z]{4,}', name)}.values():
            if word.lower() not in _NOT_ITEM_WORDS:
                n, shown = counts.get(word.lower(), (0, word))
                counts[word.lower()] = (n + 1, shown)
    # A word on most of the links is the layout's, like "Compare" on every product card, not an item's
    items = [c for c in counts.values() if c[0] >= 2 and (len(names) < 4 or c[0] <= 0.6 * len(names))]
    return max(items, default=(0, ''))[1]


def structural_flows(controls: list[dict[str, Any]], url: str, memory: LearningMemory, has_login: bool = False) -> list[ProposedFlow]:
    """What HTML alone says can be tried: fill a form and submit it, or use a control. Covers what the LLM left out or couldn't answer."""
    step_for = lambda control, value='': {'component': component_id(control), 'name': component_name(control), 'value': value}
    in_flows = {step['component'] for flow in memory.flows() for step in flow.steps}
    # Only a normal flow ending on a button stands in for using it properly. A negative one on it must not
    # and it stands in only for the fields it fills: "Save the role as Viewer" leaves the form's name never sent
    filled: dict[str, list[set[str]]] = {}
    for flow in memory.flows():
        if flow.steps and flow.intent == 'normal':
            filled.setdefault(flow.steps[-1]['component'], []).append({s['component'] for s in flow.steps})
    flows = []
    alone = {flow.steps[0]['component'] for flow in memory.flows() if len(flow.steps) == 1}
    # A submit button only ever runs together with its fields. Clicking it alone is never "trying a control"
    tasks = [(c, fields_for(c, controls)) for c in controls if is_submit_type(c)]
    used = {component_id(c) for c, fields in tasks if fields}
    for button, fields in tasks:
        usable = [f for f in fields if has_login or str((f.get('attributes') or {}).get('type')).lower() != 'password']
        if not fields:
            continue
        used.update(component_id(f) for f in fields)
        name = ', '.join(component_name(f) for f in usable[:4])
        if not any({component_id(f) for f in usable} <= done for done in filled.get(component_id(button), [])):
            flows.append(ProposedFlow(f'Fill in {name} and use {component_name(button)}', DEFAULT_IMPORTANCE, [*[step_for(f) for f in usable], step_for(button)], '', 'normal', len(usable) < len(fields)))
        if component_id(button) not in alone:
            # Everything left empty is how a site shows what it requires, on any kind of form
            flows.append(ProposedFlow(f'Use {component_name(button)} with nothing filled in', EMPTY_FORM_IMPORTANCE, [step_for(button)], SHOWS_MESSAGE, 'negative', outcome=ERROR))
        # A search box gets a real search: a word several items on the page share, so its results can be checked for it.
        # Typing whatever the box took last ("Test") found nothing on a real shop, and the LLM's "search" flows often only
        # ticked filters
        typed_here = {s['component'] for flow in memory.flows() for s in flow.steps if s.get('value')}
        if len(usable) == 1 and is_search_box(usable[0]) and component_id(usable[0]) not in typed_here and (word := search_word(controls)):
            flows.append(ProposedFlow(f"Search for products matching '{word}'", MAIN_FEATURE, [step_for(usable[0], word), step_for(button)], '', 'normal'))
        # Then the checks a QA engineer runs on every form, so they never depend on the LLM thinking of them
        form = str(component_id(button))
        flows += form_checks(button, fields, lambda field: memory.field_rules.of(str(component_id(field)), form), has_login)
    for control in controls:
        if control.get('unnamed') and not (control.get('attributes') or {}).get('href'):
            continue  # the safety rules won't click it, so it would only use up a turn
        if action_kind(control) == 'click' and not is_plain_text(control) and component_id(control) not in used | in_flows:
            flows.append(ProposedFlow(f'See what {component_name(control)} does', DEFAULT_IMPORTANCE, [step_for(control)]))
    return flows


SCREENS_KEPT = 200  # the newest page screenshots kept per project; the app shows only the latest


class LearningAgent:
    SETTLE_SECONDS = 1.0
    SETTLE_LOOKS = 4
    MAX_MESSAGES_JUDGED = 5
    MAX_RETRIES_PER_RUN = 3
    # Of a visit's actions, the most that experiments and retries may use: they check what is known, and new flows are where a
    # visit learns. Once spent, the rest wait for the next visit; a journey already started still runs to its end
    CHECKING_SHARE = 1 / 3
    MAX_FAILED_STEPS = 2  # in a row, then the site is probably down, so the run ends and keeps what it learned

    def __init__(self, browser: BrowserActions, memory: LearningMemory, advisor: LlmAdvisor, start_url: str, site_profile: SiteProfile | None = None, test_password: str = ''):
        self.browser = browser
        self.memory = memory
        self.advisor = advisor
        self.start_url = start_url
        self.site_profile = site_profile
        self.test_password = test_password
        self.urls_tried: set[str] = set()
        self.cataloged: set[str] = set()  # calls already in the API catalog, by request id
        self.retried: set[str] = set()  # failed flows already tried again in this visit
        self.last_experiment: tuple[str, str] | None = None  # (kind, flow) of the experiment run last
        self.pages_asked_this_run: set[str] = set()
        self.pages_loaded_this_run: set[str] = set()
        self.pages_reloaded_empty: set[str] = set()  # read with no controls and given a wait and a reload, once per visit
        self.pages_followed_up_this_run: set[str] = set()
        self.api_calls_seen: set[tuple] = set()
        self.done_this_session: list[str] = []  # flows that changed the session's cookies or storage, in order: the state later flows depend on
        self.pages_to_rethink: set[str] = set()
        self.taught_by_flow = 0  # new relationships the flow running now has revealed
        self.outcome_void = False  # the agent filled in fields the flow left out, so its predicted outcome no longer applies
        self.tone_from_browser = False
        self.session_changes = 0  # flows so far in this session that changed its cookies or storage
        self.failed_at: dict[str, int] = {}  # failed flow -> session changes when it failed
        self.retries_left = self.MAX_RETRIES_PER_RUN
        self.state_before = ''
        self.flow_running: LearnedFlow | None = None
        self.flow_intent = 'normal'
        self.typed_this_flow: dict[str, str] = {}  # field -> what was typed into it in the flow running now
        self.secret_fields: set[str] = set()  # the fields of typed_this_flow that took a password, never shown in a result
        self.chosen_this_flow: list[str] = []  # options chosen in menus in the flow running now: shown in its result, not checked as a search word
        self.typed_given_password = False  # the flow running now typed the password of the login the person gave
        self.facts: set[str] = set()  # the state this session is in now, as facts: see understanding/site_state.py
        self.facts_before: set[str] = set()
        self.signed_in = False
        self.retried_after_conflict: set[str] = set()
        self.retried_after_sign_in: set[str] = set()
        self.submitted: tuple[str, bool] | None = None  # the form the running flow sent, if any: its button, and whether it has a password
        self.experiment_queue: list[tuple[str, LearnedFlow]] = []  # (kind, flow) to run first in this visit: see understanding/experiments.py
        self.journey: Journey | None = None  # the journey run end to end in this visit: see understanding/journeys.py
        self.journey_verdicts: list[str] = []
        self.journey_also: dict[str, str] = {}  # journey steps that are also a planned experiment, by flow: the experiment's kind
        self.actions_left = 0
        self.page_text = ''  # the page last read, for a login it offers
        self.checking_budget = self.checking_spent = 0  # actions experiments and retries may use in this visit, and have used
        self.loops = ActionLoopDetector()  # browser-use's: flows repeated and pages left unchanged in this visit
        self.last_observation: int | None = None  # the observation before the next one in this visit, so each has its trail
        self.shown_from: list[str] = []  # pages whose typed values the page now open shows
        self.screens_dir: Path | None = None  # where a small screenshot of each page read is kept, for the app to show
        self.screens_taken = 0

    async def run_flows(self, flow_ids: list[str], open_start: bool = True, max_actions: int = 80) -> None:
        """Runs known flows in this order and nothing else: no exploring, no experiments, no retries. What another agent, like
        the functional tester, uses to repeat what was learned, with this agent's values, safety gate and evidence."""
        if open_start:
            self.actions_left = max_actions
            await self.browser.open_url(self.start_url)
            self.facts = await self._current_facts()
        by_id = {f.id: f for f in self.memory.flows()}
        for flow_id in flow_ids:
            if flow_id in by_id and self.actions_left > 0:
                await self._run_flow(by_id[flow_id], await self._read_and_record_page())

    async def run(self, max_actions: int) -> None:
        began = time.perf_counter()
        self.actions_left = max_actions
        self.checking_budget = int(max_actions * self.CHECKING_SHARE)
        self.checking_spent = 0
        self.memory.forget_unanswered_pages()
        # What failed on an earlier visit may work once this session has what it lacked, so it's watched for a retry too
        earlier = sorted((f for f in self.memory.flows() if f.verdict == DID_NOT_WORK), key=lambda f: -f.importance)
        self.failed_at = {f.id: -1 for f in earlier}
        await self.browser.open_url(self.start_url)
        self.facts = await self._current_facts()
        self.experiment_queue = self._plan_experiments()
        self._take_notes()
        failed_steps = 0
        while self.actions_left > 0 and failed_steps < self.MAX_FAILED_STEPS and not cancelled():
            try:
                if not await self._take_one_step():
                    break
                failed_steps = 0
            except Exception as e:  # a page that times out must not lose the whole run
                failed_steps += 1
                say('error', f'  That step failed: {str(e)[:120] or type(e).__name__}')
                if self.flow_running is not None:
                    # Counted against the flow, so a broken one is dropped after a few tries instead of being picked again and again
                    self.memory.finish_flow(self.flow_running, self.flow_running.status, f'crashed: {str(e)[:150]}', failed=True)
                    self.flow_running = None
                await self.browser.open_url(self.start_url)
        used = max_actions - self.actions_left
        why = 'a person stopped it' if cancelled() else 'the action budget is used up' if self.actions_left <= 0 else 'steps kept failing' if failed_steps >= self.MAX_FAILED_STEPS else 'nothing was left to do'
        spent = ', '.join(f'{name} {seconds:.0f}s' for name, seconds in sorted(getattr(self.browser, 'seconds', {}).items(), key=lambda item: -item[1]))
        say('note', f'  Visit ended after {used} actions in {time.perf_counter() - began:.0f}s: {why}. Browser time: {spent or "not measured"}')
        for url in self.pages_to_rethink:
            self.memory.rethink_page(url)  # asked again next run, with this run's results in front of the LLM
        self.memory.journeys.build()  # from what this visit learned, so the summary and the next visit have them
        await self._revise_overview()
        self.memory.finish_run()

    async def _revise_overview(self) -> None:
        """After a run that changed what the evidence says, the picture of the whole site is redrawn from it. Otherwise it stands."""
        if not self.memory.overview_is_stale() or not self.advisor.available:
            return
        await self.browser.show_status('Asking the LLM what the whole site is for')
        overview = await self.advisor.site_overview()
        if overview is not None:
            say('overview', f'  Site overview: {overview.purpose[:120]}', text=overview.purpose[:120])
            self.memory.remember_overview(overview.purpose, overview.journeys, overview.open_questions)

    def _leave_checks_over_budget(self) -> None:
        """Once experiments have used their share of the visit, the rest wait for the next one. A journey already planned, and the
        second run of a repeat whose first run happened, still go ahead: stopping them halfway would prove nothing."""
        if self.checking_spent < self.checking_budget:
            return
        started = lambda kind, flow: kind == JOURNEY or (kind == REPEAT and self.last_experiment == (REPEAT, flow.id))
        kept = [(kind, flow) for kind, flow in self.experiment_queue if started(kind, flow)]
        if len(kept) < len(self.experiment_queue):
            say('note', f'  Leaving {len(self.experiment_queue) - len(kept)} experiments for the next visit, so this one has room to learn something new')
            self.experiment_queue = kept

    def _take_notes(self) -> None:
        """The client's notes for the staff, and hints from an earlier visit of this run, go in front of the LLM."""
        notes = hints.inbox_notes()
        person = self.advisor.context.person_notes
        if notes and not any(n.startswith('Notes from the client') for n in person):
            person.append(f"Notes from the client's team: {notes}")
            say('note', "  Read the client's notes for the staff", text="I read the notes your team left for me.")
        person.extend(h for h in hints.said() if h not in person)

    def _hear_hints(self, page: PageView) -> None:
        """A person's hint, sent mid-run: said back, put in front of the LLM, and it steers what is tried next. When nothing known
        matches it, the page at hand is asked about again with the hint in the prompt."""
        new = hints.take_new()
        for text in new:
            say('note', f'  Noted: {text}', text=f'Noted: {text}')
            self.advisor.context.person_notes.append(text)
        if not new:
            return
        focus = hints.focus()
        known = any(hints.matches(f'{f.goal} {f.page}', focus) for f in self.memory.flows() if f.last_run < self.memory.run)
        pages = any(hints.matches(g['url'], focus) for g in self.memory.gaps()['unopened_pages'] if g['url'] and g['url'] not in self.urls_tried)
        if not known and not pages and self.advisor.available:
            self.memory.rethink_page(page.url)
            self.pages_asked_this_run.discard(page_type_of(page.url))

    async def _keep_screen(self, route: str) -> None:
        """A small screenshot of a page as first read in this visit, kept for the app, which shows the latest one."""
        if self.screens_dir is None or not json_events_on():
            return
        try:
            shot = await self.browser.small_screenshot()
        except Exception:
            return  # a screenshot is a nicety: a page that can't be captured is still read
        if not shot:
            return
        self.screens_dir.mkdir(parents=True, exist_ok=True)
        self.screens_taken += 1
        path = self.screens_dir / f'{self.memory.run}-{self.screens_taken:03d}.jpg'
        path.write_bytes(shot)
        emit('artifact', route, path=str(path), artifact='screenshot')
        for old in sorted(self.screens_dir.glob('*.jpg'), key=lambda f: f.stat().st_mtime)[:-SCREENS_KEPT]:
            old.unlink(missing_ok=True)

    async def _take_one_step(self) -> bool:
        """Returns whether there is more to do."""
        page = await self._read_and_record_page()
        self._hear_hints(page)
        self._leave_checks_over_budget()
        if self.experiment_queue:
            kind, flow = self.experiment_queue.pop(0)
            self.last_experiment = (kind, flow.id)
            say('journey' if kind == JOURNEY else 'experiment', f"  {'Journey step' if kind == JOURNEY else f'Experiment ({kind})'}: {flow.goal[:90]}", text=f"{'step' if kind == JOURNEY else kind}: {flow.goal[:90]}")
            before = self.actions_left
            await self._run_flow(flow, page)
            if kind != JOURNEY:
                self.checking_spent += before - self.actions_left
            done = next((f for f in self.memory.flows() if f.id == flow.id), flow)
            verdict = done.verdict if done.last_run == self.memory.run else ''
            if kind == COLD and verdict == DID_NOT_WORK and flow.verdict == WORKED:
                # Failing without what the session had is what the experiment tests, not the flow breaking: it still works
                self.memory.finish_flow(done, done.status, f'{done.last_result} | without what it had before'[:300], verdict=WORKED)
            if kind == JOURNEY:
                kind = self.journey_also.pop(flow.id, JOURNEY)
                self._journey_step_done(verdict)
            if kind not in (JOURNEY, 'setup'):
                self.memory.experiments.record(kind, flow, verdict)
            return True
        step = decide_next_step(self.memory, page.url, page.controls, self.urls_tried, self.pages_asked_this_run, self.facts, self.loops, hints.focus())
        if step.kind == FINISHED:
            retry = self._retry_due()
            if retry is None:
                say('note', '  Nothing left to learn or check on what is reachable.')
                return False
            await self._run_flow(retry, page)  # nothing new is left, so the checking share no longer matters
            return True
        if step.kind == ASK_LLM:
            self.pages_asked_this_run.add(page_type_of(page.url))
            await self._understand_page(page, step.new_controls or [])
        elif step.kind == NOTE_CONTROLS:
            self._add_flows(page, [], set())
        elif step.kind == OPEN_PAGE:
            say('page_opened', f'  Opening a page not seen yet: {step.url}', text=step.url)
            self.urls_tried.add(step.url)  # some never open, like a download, so one try per run
            await self._open_unseen_page(step.url, page)
            landed = await self.browser.current_url()
            # Showing another page instead is where that address leads, so it isn't opened again on every visit. The start page is
            # left out: being sent there usually means the session ended, and the page is still to be opened once signed in again
            if page_type_of(landed) not in (page_type_of(step.url), page_type_of(self.start_url)):
                self.memory.mark_redirect(step.url, landed)
        else:
            retry = self._retry_due() if self.checking_spent < self.checking_budget else None
            before = self.actions_left
            await self._run_flow(retry or step.flow, page)
            if retry is not None:
                self.checking_spent += before - self.actions_left
        return True

    async def _read_and_record_page(self) -> PageView:
        route = page_type_of(await self.browser.current_url())
        if route not in self.pages_loaded_this_run:
            self.pages_loaded_this_run.add(route)
            await self.browser.show_status(f'Reading the page {route}')
            await self.browser.load_whole_page()
            await self.memory.quality.check(self.browser, await self.browser.current_url())
            await self._keep_screen(route)
        page = await self.browser.read_page()
        if not page.controls and route not in self.pages_reloaded_empty:
            # A page with nothing to use is almost always one still loading, as on a slow first load. Believing it once ended a whole
            # visit with "nothing left to learn", so it gets a wait, then one reload, before it counts as empty
            self.pages_reloaded_empty.add(route)
            await self.browser.settle()
            page = await self.browser.read_page()
            if not page.controls:
                await self.browser.open_url(page.url)
                await self.browser.settle()
                page = await self.browser.read_page()
        self.page_text = page.text  # read before secrets are hidden: a login the page offers is typed from it, never stored
        page.texts = [{**item, 'text': self._without_secrets(item['text'])} for item in page.texts]
        self.memory.see_texts(page.url, page.texts)
        self.memory.templates.see(page.url, page.structure)
        self.memory.entities.see(page.url, page.entities, len(page.items))
        hidden = [{'tag_name': 'a', 'ax_name': link['text'], 'attributes': {'href': link['href']}} for link in page.hidden_links if link.get('text')]
        self.memory.see_page(page.url, page.title, page.controls + hidden)  # a hidden link's page is known and gets opened, by URL
        self.memory.name_page(page.url, page.title)
        self.memory.save_locators(page.controls)
        self.shown_from = [source for _, source in self.memory.observations.follow_values(page_type_of(page.url), page.text)]
        await self._catalog_calls(page)
        self.memory.widgets.see(page.url, page.widgets, page.items)
        # Planned on every read, as a list's paging or filters may render after the page was first understood; a flow already known is kept
        explore = lambda goal, importance, steps, expect: ProposedFlow(goal, importance, steps, expect)
        for flow in widget_flows(page.widgets, [c for c in page.controls if not self.memory.is_avoided(str(component_id(c)))], explore):
            self._add_flow(page, flow, 'structure')
        return page

    async def _catalog_calls(self, page: PageView) -> None:
        """The site's own calls since the last read go into the API catalog, with what made them: a control, or the page loading."""
        site = urlsplit(self.start_url).hostname or ''
        flow = self.flow_running
        caller = str(flow.steps[-1].get('component')) if flow and flow.steps else f'page load: {page_type_of(page.url)}'
        for call in page.api_calls:
            host = urlsplit(str(call.get('url'))).hostname or ''
            if not call.get('id') or call['id'] in self.cataloged or call.get('status') is None or not (host == site or host.endswith('.' + site)):
                continue
            self.cataloged.add(call['id'])
            route = page_type_of(urlsplit(str(call['url'])).path)
            if f"accepted:{call['method']} {route}" in self.memory.state.background():
                continue  # something every page sends by itself, like an analytics beacon
            response = await self.browser.response_body(call) if hasattr(self.browser, 'response_body') else None
            self.memory.api.record(call['method'], route, body_of(call.get('body')), response, call['status'], caller)

    async def _open_unseen_page(self, url: str, page: PageView) -> None:
        """Clicks a link to it if this page has one, as that also teaches which control leads there. A URL is the last resort."""
        target = f'page:{page_type_of(url)}'
        link = next((c for c in page.controls if any(e['dst'] == target for e in self.memory.edges_from(component_id(c), LINKS_TO))), None)
        if link is None:
            await self._open(url)
            return
        result = await self.browser.use_control(link, '', page.url)
        self.actions_left -= 1
        wrong_place = '' if result.refused else await self.browser.place_refusal(self.start_url)
        if result.refused or wrong_place:
            self.memory.mark_blocked(component_id(link))
            self.memory.mark_blocked(target)
            say('flow_result', f'    Not opening it through {component_name(link)}: {result.refused or wrong_place}')
            if wrong_place:
                await self.browser.open_url(self.start_url)
            return
        after = await self._read_and_record_page()
        self.memory.record_action(link, page.url, after.url, page.controls, after.controls, result.succeeded, 'click')
        self._record_what_appeared(link, page, after)

    async def _open(self, url: str) -> None:
        result = await self.browser.open_url(url)
        if result.refused:
            self.memory.mark_blocked(f'page:{page_type_of(url)}')
        self.actions_left -= 1  # opening costs time like any action, and this also guarantees the loop ends

    async def _understand_page(self, page: PageView, new_controls: list[dict[str, Any]]) -> None:
        await self.browser.show_status(f'Asking the LLM what {page_type_of(page.url)} is for')
        headings = [item['text'] for item in page.texts if item['tag'] in ('h1', 'h2', 'h3')][:8]
        page_text = (f"Headings: {'; '.join(headings)}\n" if headings else '') + self._without_secrets(page.text)
        screenshot = await self.browser.screenshot() if page.hard_to_read and self.advisor.can_see_images else None
        understanding = await self.advisor.understand_page(page.url, page.title, page_text, page.controls, new_controls, screenshot, page.dialog_open)
        if understanding is None:
            # An empty meaning stops this run asking again, and the next run clears it and asks. Structure gives this run work to do.
            self.memory.remember_page_meaning(page.url, '')
            proposed, avoid = [], set()
        else:
            say('page_understood', f'  LLM on {page_type_of(page.url)}: {understanding.purpose[:110]}', text=f'{page_type_of(page.url)}: {understanding.purpose[:110]}')
            self.memory.remember_page_meaning(page.url, understanding.purpose)
            proposed, avoid = understanding.flows, understanding.avoid
        self._add_flows(page, proposed, avoid)

    def _add_flows(self, page: PageView, proposed: list[ProposedFlow], avoid: set[str]) -> None:
        self.memory.remember_controls_understood(page.controls, avoid)
        for flow in proposed:
            if not any(step['component'] in avoid for step in flow.steps):
                self._add_flow(page, flow, 'llm')
        for flow in structural_flows([c for c in page.controls if component_id(c) not in avoid], page.url, self.memory, bool(self.test_password) or bool(self.site_profile and self.site_profile.credentials)):
            self._add_flow(page, flow, 'structure')

    def _add_flow(self, page: PageView, flow: ProposedFlow, source: str) -> None:
        added = self.memory.add_flow(page.url, flow.goal, flow.importance, flow.steps, source, flow.expect, flow.intent, flow.outcome)
        if added and flow.needs_login:
            newest = next((f for f in self.memory.flows(TODO) if f.goal == flow.goal[:200] and f.page == page_type_of(page.url)), None)
            if newest is not None:
                self.memory.finish_flow(newest, NEEDS_LOGIN, 'needs a test login, so it was not attempted')

    async def _run_flow(self, flow: LearnedFlow, page: PageView) -> None:
        self.flow_running = flow
        await self._run_flow_steps(flow, page)
        self.flow_running = None

    async def _run_flow_steps(self, flow: LearnedFlow, page: PageView) -> None:
        replay = flow.status == DONE
        self.memory.count_activity('replayed_flow' if replay else 'new_flow')
        say('flow_started', f"  {'Checking' if replay else 'Trying'} [{flow.importance}] {flow.goal[:100]}", text=flow.goal[:100], importance=flow.importance, replay=replay)
        await self.browser.show_status(f"{'Checking' if replay else 'Trying'}{' (breaking it on purpose)' if flow.intent == 'negative' else ''}: {flow.goal[:100]}")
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
            if page_type_of(page.url) != flow.page and sign_in_flow(self.memory, flow.page) is not None and hasattr(self.browser, 'sign_out'):
                # A sign-in page sends a signed-in visitor on, so its own checks never ran. A tester signs out first; what needs
                # the login later signs in again when its page bounces
                say('flow_result', f'    {flow.page} shows only when signed out, so signing out first')
                await self.browser.sign_out()
                self.done_this_session = []  # what the session held is gone with it
                await self._open(flow.url)
                page = await self._read_and_record_page()
            if page_type_of(page.url) != flow.page:
                say('flow_result', f'    {flow.page} did not open, went to {page_type_of(page.url)}')
                self.memory.finish_flow(flow, flow.status, f'{flow.page} did not open, went to {page_type_of(page.url)}', failed=True)
                return

        if self._still_shows_a_reply(page) or (self.typed_this_flow and not opened):
            # An earlier flow's "Thanks for joining" still on screen would hide this flow's identical reply, and nothing
            # changing would then look like failure. Values it typed would stay in the boxes too, and only empty fields get
            # filled, so a retry would send the email that was refused again. Every flow starts from the page as it loads
            await self._open(flow.url)
            page = await self._read_and_record_page()
        self.state_before = await self.browser.session_state()
        self.facts_before = await self._current_facts()
        self.submitted = None
        self.browser.flow_intent = self.flow_intent = flow.intent
        self.browser.left_empty = set()
        self.typed_this_flow = {}
        self.secret_fields = set()
        self.chosen_this_flow = []
        self.typed_given_password = False
        self.browser.on_check = lambda check: self.memory.record_check(flow.page, flow, check, self._before_normal_flow(flow))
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
            result = await self._do_step(action, control, step, page)
            self.actions_left -= 1
            if result.refused == NEEDS_TEST_LOGIN:
                say('flow_result', f"    {step['name']} needs a test login, so not attempting it")
                await self.browser.show_status(f"{step['name'][:60]} needs a test login, skipping")
                self.memory.finish_flow(flow, NEEDS_LOGIN, 'needs a test login, so it was not attempted')
                return
            if result.refused in (REQUIRED_FIELDS_EMPTY, CONTROL_NOT_READY, CONTROL_COVERED):
                # Not the site's answer: the agent couldn't reach the control, so no verdict. A cover that never went is kept by name
                why = f'{result.refused} ({result.error})' if result.error else result.refused
                say('flow_result', f"    Not using {step['name']}: {why}")
                self.memory.finish_flow(flow, flow.status, f"not used: {why}"[:300], failed=True)
                return
            if result.refused:
                if not result.deferred and step.get('component'):
                    self.memory.mark_blocked(step['component'])
                say('refused', f"    Safety gate refused {step['name']}: {result.refused}", text=f"{step['name']}: {result.refused}")
                await self.browser.show_status(f"Refused by safety rules: {step['name'][:60]}")
                self.memory.finish_flow(flow, BLOCKED, f"refused {step['name']}: {result.refused}")
                return
            wrong_place = await self.browser.place_refusal(self.start_url)
            if wrong_place:
                # Checked before reading, so a page that isn't allowed, like another site's, never enters this site's graph. It isn't used again.
                say('flow_result', f"    {step['name']} went where it may not ({wrong_place}), so going back and not using it again")
                await self.browser.open_url(self.start_url)
                if step.get('component'):
                    self.memory.mark_blocked(step['component'])
                self.memory.finish_flow(flow, BLOCKED, f"{step['name']} goes where it may not: {wrong_place}")
                return
            await self.browser.settle()
            page = await self._read_and_record_page()
            if not action and control is not None and action_kind(control) == 'input' and self.flow_intent == 'normal':
                page = await self._take_a_suggestion(control, step, before, page, flow.steps[number + 1:])
            # An action with no control, like scroll, gets a place in the graph too, so what it reveals is learned
            subject = control or {'tag_name': 'page', 'ax_name': action}
            learned = self.memory.record_action(subject, before.url, page.url, before.controls, page.controls, result.succeeded, action or action_kind(control))
            self.taught_by_flow += len(learned.new_edges)
            messages = self._record_what_appeared(subject, before, page)
            all_messages += messages
            result_text = (self._last_outcome() + (f": {'; '.join(messages[:2])}" if messages else '') + (f' | {self._without_secrets(result.content)[:120]}' if action and result.content else ''))[:300]
            if not result.succeeded:
                self.memory.finish_flow(flow, flow.status, f"{step['name']} failed: {result.error}", failed=True)
                return
            for surprise in learned.surprises:
                say('surprise', f'    Surprise: {surprise[:150]}', text=surprise[:150])
            # A control going somewhere else means the site changed, so look again. What it reveals often depends on the page's state.
            if any('expected LEADS_TO' in surprise for surprise in learned.surprises):
                self.memory.forget_page_meaning(flow.url)
            is_last =number == len(flow.steps) - 1
            if not is_last and page_type_of(page.url) != flow.page:
                # The site answered sooner than the flow expected, which is what it does and not a failure
                await self._finish_with_verdict(flow, flow_start, page, all_messages, result_text)
                return

        page = await self._finish_with_verdict(flow, flow_start, page, all_messages, result_text)
        await self._follow_up_on_messages(flow, messages, page)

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
        await self.browser.show_status(f"Result: {verdict.replace('_', ' ') if flow.expect else 'recorded'}")
        self.memory.finish_flow(flow, DONE, result_text, verdict=verdict)
        self.loops.record_action(*flow_action(flow))
        self.loops.record_page_state(end.url, end.text, len(end.controls))
        self._revise_beliefs(flow, verdict, self.taught_by_flow)
        # The site now holds something new: kept in the browser (cookies, storage), or accepted by its server, like a new account
        accepted = [c for c in end.api_calls if c not in start.api_calls and c.get('method') not in ('GET', 'OPTIONS') and 200 <= (c.get('status') or 0) < 400]
        changed_facts = await self._learn_state(flow, verdict, start, end)
        changed_session = bool(accepted) or changed_facts or (bool(self.state_before) and await self.browser.session_state() != self.state_before)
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

    def _plan_experiments(self) -> list[tuple[str, LearnedFlow]]:
        """Planned at the start, while the session is fresh. A confirm run gets what produces its need queued just before it."""
        queue: list[tuple[str, LearnedFlow]] = []
        flows = self.memory.flows()
        for kind, flow in self.memory.experiments.plan(self.facts):
            if kind == CONFIRM:
                for fact in self.memory.state.missing_for(flow.id, self.facts):
                    producer = self.memory.state.producer_for(fact, flows)
                    if producer is not None and producer.id != flow.id and all(f.id != producer.id for _, f in queue):
                        queue.append(('setup', producer))
            queue.append((kind, flow))
        # Then one journey end to end, the one run least recently
        self.journey, self.journey_verdicts = self.memory.journeys.next_to_run(), []
        by_id = {f.id: f for f in flows}
        if self.journey is not None:
            say('journey', f'  Journey planned: {self.journey.goal[:90]} ({len(self.journey.steps)} steps)', text=f'planned: {self.journey.goal[:90]} ({len(self.journey.steps)} steps)')
            steps = [by_id[step] for step in self.journey.steps if step in by_id]
            # An experiment that runs the same flows in the same order, like confirming sign-in needs an account, is the journey:
            # run once, it counts for both, so a visit doesn't spend its steps repeating them
            if steps and [f.id for _, f in queue[-len(steps):]] == [f.id for f in steps]:
                self.journey_also = {f.id: kind for kind, f in queue[-len(steps):] if kind != 'setup'}
                del queue[-len(steps):]
            queue += [(JOURNEY, f) for f in steps]
        return queue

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
            say('journey', f'  Journey {result.replace("_", " ")}: {self.journey.goal[:80]}', text=f'{result.replace("_", " ")}: {self.journey.goal[:80]}', verdict=result if result in (WORKED, DID_NOT_WORK) else None)
            self.journey = None
            self.journey_also = {}

    def _check_data(self, flow: LearnedFlow, start: PageView, end: PageView, verdict: str, result_text: str) -> tuple[str, str]:
        """What the page shows against what was done: a sort must leave the list in order, a search's results should mention the
        word. A failed check decides an unclear flow; on one that worked it is kept as a finding, as relevance can explain it."""
        if page_type_of(start.url) != page_type_of(end.url) and not end.items:
            return verdict, result_text
        for kind, outcome in ((REORDER, check_reorder(start.items, end.items)), (RESULTS, check_results(list(self.typed_this_flow.values()), start.items, end.items))):
            if outcome is None:
                continue
            passed, detail = outcome
            self.memory.data_checks.record(flow.id, kind, passed, detail)
            result_text = f'{result_text} | check: {detail}'[:300]
            if verdict == UNCLEAR or not flow.expect:
                verdict = WORKED if passed else DID_NOT_WORK
        return verdict, result_text

    def _check_refused(self, flow: LearnedFlow, start: PageView, end: PageView, effects: list[str], tone: str, verdict: str, result_text: str) -> tuple[str, str]:
        """A check meant to be refused, like a required field left empty, that the site accepted: it said success, its server took
        the write, or it moved on with no error. That isn't the check working, it is a likely bug, kept as a finding."""
        if flow.intent != 'negative' or flow.outcome != ERROR or self.submitted is None:
            return verdict, result_text  # a check that sent no form, like one ending on a link, has nothing the site could accept
        if WRONG_PASSWORD in self.typed_this_flow.values() and self.memory.test_data.creates_accounts(self.submitted[0]):
            return UNCLEAR, f'{result_text} | a wrong password means nothing on a form that makes accounts'[:300]
        took_write = any(c not in start.api_calls and str(c.get('method')).upper() in WRITE_METHODS and 200 <= (c.get('status') or 0) < 300 for c in end.api_calls)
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
        await self.browser.open_url(await self.browser.current_url())
        self.actions_left -= 1
        lost = kept - facts_from_storage(await self.browser.storage_state() or {})
        what = ', '.join(sorted(kept))
        self.memory.data_checks.record(flow.id, RELOAD, not lost, f'{what} survives a reload' if not lost else f"a reload lost {', '.join(sorted(lost))}")

    async def _current_facts(self) -> set[str]:
        """What the site holds for this session now: browser storage, what its server accepted, and whether the agent is signed in."""
        facts = facts_from_storage(await self.browser.storage_state() or {}) | self.memory.state.server_facts()
        return facts | {SIGNED_IN} if self.signed_in else facts

    async def _learn_state(self, flow: LearnedFlow, verdict: str, start: PageView, end: PageView) -> bool:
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
        signs_in = verdict == WORKED and flow.intent == 'normal' and has_password and bool({f for f in after - self.facts_before if f.startswith(('cookie:', 'local:', 'session:'))})
        # The given test login typed into a password field, and the site moved on from the form: that is signing in, even where the
        # session cookie existed before (so no new fact) or the agent typed the password the flow left out (so no verdict)
        signs_in = signs_in or (flow.intent == 'normal' and self.typed_given_password and verdict not in (DID_NOT_WORK, ERROR) and page_type_of(end.url) != page_type_of(start.url))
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
            password = next((v for c, v in self.typed_this_flow.items() if (self.memory.node(c) or {'props': {}})['props'].get('type') == 'password'), '')
            if email:
                self.memory.test_data.created(email, self.submitted[0], password)  # the server took it: an account now exists with these
        refused_sign_in = flow.intent == 'normal' and has_password and self.submitted and not self.memory.test_data.creates_accounts(self.submitted[0])
        if refused_sign_in and any(c.get('status') in (401, 403) for c in new_calls):
            email = next((v for v in self.typed_this_flow.values() if '@' in v), None)
            if email and email == self.memory.test_data.latest_email():
                self.memory.test_data.forget(email)  # it worked before, so the site dropped it; the next sign-up makes another
        self._forget_account_a_form_may_change(flow, has_password, writes)
        unauthorised = not has_password and any(c.get('status') in (401, 403) and c.get('method') not in ('GET', 'OPTIONS') for c in new_calls)
        refused_session = not has_password and any(c.get('status') in (401, 403) for c in new_calls)  # a read it asked for too, like "Show my bookings"
        if refused_session and not self.signed_in and flow.intent == 'normal' and flow.id not in self.retried_after_sign_in:
            # Refused for want of a session: signing in comes next, then this again, or the visit may end with it only ever refused
            sign_in = self._a_way_to_sign_in()
            if sign_in is not None:
                self.retried_after_sign_in.add(flow.id)
                self.experiment_queue[:0] = [('setup', sign_in), ('setup', flow)]
        self.memory.state.learn(flow.id, verdict, self.facts_before, after, unauthorised)
        if self.submitted is not None:
            self.memory.state.note_touched(flow.id, {page_type_of(urlsplit(str(c.get('url'))).path) for c in new_calls if str(c.get('method')).upper() in WRITE_METHODS})
        self.facts = after
        return after != self.facts_before  # whether it changed the state of the session

    def _a_way_to_sign_in(self) -> LearnedFlow | None:
        """A flow that signed in before, on any page, or else an untried one with a password on a form not known to make accounts,
        one whose goal says sign or log in first."""
        flows = self.memory.flows()
        makes_accounts = lambda f: self.memory.test_data.creates_accounts(str(f.steps[-1].get('component') or ''))
        known = [f for page in dict.fromkeys(f.page for f in flows) if (f := sign_in_flow(self.memory, page)) is not None and not makes_accounts(f)]
        if known:
            return known[0]
        untried = [f for f in flows if f.intent == 'normal' and f.status != BLOCKED and self._has_password_step(f) and not makes_accounts(f)]
        return min(untried, key=lambda f: not re.search(r'sign|log', f.goal, re.IGNORECASE), default=None)

    def _has_login(self) -> bool:
        return bool(self.test_password) or bool(self.site_profile and self.site_profile.credentials)

    def _has_password_step(self, flow: LearnedFlow) -> bool:
        return any((self.memory.node(step.get('component') or '') or {'props': {}})['props'].get('type') == 'password' for step in flow.steps)

    def _retry_due(self) -> LearnedFlow | None:
        """A flow that failed is tried again once a later flow has changed the session, like filling the basket or signing in, as
        that may be what it lacked. Without another try, what it needs could never be seen. A few per run, as each costs actions."""
        if self.retries_left <= 0:
            return None
        # Once per visit: a flow that fails again after its retry isn't missing what the session just gained. A check whose button
        # was never used properly waits, as in the decider
        flows = self.memory.flows()
        by_id = {f.id: f for f in flows}
        due = next((flow_id for flow_id, changes in self.failed_at.items() if self.session_changes > max(changes, 0) and flow_id not in self.retried
                    and (flow_id not in by_id or (normal_ran_first(by_id[flow_id], flows) and not is_cell_probe(self.memory, by_id[flow_id])))), None)
        if due is None:
            return None
        self.retries_left -= 1
        self.retried.add(due)
        del self.failed_at[due]
        flow = by_id.get(due)
        if flow is not None and times_done(self.loops, flow) >= MAX_SAME_CHECKS_PER_VISIT:
            return None  # failed the same way twice in this visit already: another try is a loop, not a new chance
        if flow is not None:
            say('note', '  Trying a failed flow again, as the session has changed since')
        return flow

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
            problems = await self.browser.field_problems(button)
            if not problems and messages:
                # A reply that appeared in a field's own box after sending, with the page still there, is that field refused, in any
                # language, like a script's "Required" under it. Known from where it sits, not from what it says
                around = await self.browser.text_around_fields(button)
                problems = [m for m in messages if any(m in text for _, text in around)]
            if problems:
                self.memory.see_messages(button, problems)
        # The server's own answer to what was sent: 4xx refused it and 5xx broke, in any language. A 200 can still carry a refusal,
        # so success is left to what the page says
        refused = [f"The server answered {c.get('status')} to {c.get('method')} {urlsplit(str(c.get('url'))).path}"
                   for c in end.api_calls if c not in start.api_calls and c.get('method') not in ('GET', 'OPTIONS') and (c.get('status') or 0) >= 400]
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
            body = await self.browser.response_body(c) if status != 201 and hasattr(self.browser, 'response_body') else None
            if status == 201 or (isinstance(body, dict) and not any(body.get(key) for key in ('error', 'errors'))):
                created.append(f"The server answered {status}{' Created' if status == 201 else ''} to {c.get('method')} {urlsplit(str(c.get('url'))).path}")
        if created:
            self.tone_from_browser = True
            return what_happened(start, end, [*messages, *created]), SUCCESS, created
        return effects, (await self._tone_of(messages, flow.goal) if self._outcome(flow) else ''), messages

    def _outcome(self, flow: LearnedFlow) -> str:
        """What the site's reply should mean. A normal flow that sent a form means to succeed, whoever planned it: without this, a
        flow planned from structure alone was judged by the kind of effect, and "Email is not valid" counted as it working."""
        sent_a_form = self.submitted is not None and any(self.typed_this_flow.values())  # a bare button, like Refresh, sends no form
        return flow.outcome or (SUCCESS if flow.intent == 'normal' and sent_a_form else '')

    def _still_shows_a_reply(self, page: PageView) -> bool:
        """Only replies known to mean success or error count, so a page whose content just changes isn't reloaded before every flow."""
        return any(self.memory.recall_answer('tone:' + re.sub(r'\d+', '#', line.lower())) in (SUCCESS, ERROR) for line in self._lines(page.text))

    async def _tone_of(self, messages: list[str], goal: str = '') -> str:
        """Whether the site said it worked or that something was wrong. Each kind of message is asked about once, then known."""
        keys = {m: 'tone:' + re.sub(r'\d+', '#', m.lower()) for m in messages[:self.MAX_MESSAGES_JUDGED]}
        unknown = [m for m, key in keys.items() if self.memory.recall_answer(key) is None]
        if unknown and self.advisor.available:
            for message, tone in zip(unknown, await self.advisor.message_tones(unknown, goal) or []):
                self.memory.remember_answer(keys[message], tone)
        tones = {self.memory.recall_answer(key) for key in keys.values()}
        return ERROR if ERROR in tones else SUCCESS if SUCCESS in tones else ''

    async def _changes_by_itself(self, page: PageView) -> bool:
        """Any kind of page, on any site: look again with nothing done in between."""
        await asyncio.sleep(self.SETTLE_SECONDS)
        return (await self.browser.read_page()).text != page.text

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
            if self.flow_intent == 'negative' and self.flow_running is not None and hasattr(self.browser, 'clear_fields'):
                # What a check leaves out is meant to be empty, also on a form that opens filled in, like an edit form
                self.actions_left -= await self.browser.clear_fields(control, {str(s.get('component')) for s in self.flow_running.steps}, page.url)
        if action == 'send_keys' and 'enter' in str(step.get('value')).lower() and self.submitted is None:
            self.submitted = ('', False)  # Enter in a field sends its form too
        if not action and str(((control or {}).get('attributes') or {}).get('type')).lower() == 'file':
            # A file picker is often hidden behind a styled button, so clicking it gets nowhere. It takes a file the person allowed,
            # through browser-use's upload; with none, it is left empty as a person would leave an optional photo (a required one
            # is then refused by the form, which is what the flow learns)
            files = getattr(self.browser, 'upload_files', None)
            if not files:
                return ActionResult(True, content='left empty: no file to upload was given')
            return await self.browser.perform('upload_file', control, files[0], page.url)
        # A button or a link is never a dropdown, whatever value a plan gave it: only a box drawn by script, like a div, is
        picker = (control is not None and action_kind(control) == 'click' and not is_submit_type(control) and str(control.get('tag_name')).lower() not in ('a', 'button')
                  and str(control.get('role')).lower() not in ('button', 'link'))
        # A planned value says it is a dropdown; with none, a normal flow still picks one where the control looks like a dropdown,
        # as an empty one would only get the form refused. A negative flow may leave it empty on purpose
        if not action and picker and (step.get('value') or (self.flow_intent == 'normal' and _looks_like_a_dropdown(control))):
            return await self._choose(control, str(step.get('value') or ''), page)
        if not action:
            result = await self.browser.use_control(control, self._value_for(step, control), page.url)
            if result.missing:
                result = await self._fill_and_retry(result, control, step, page)
            return result
        if action == 'drag':
            # The value names where it goes, as a component, found the way any step's control is
            to = {'component': str(step.get('value') or ''), 'name': str(step.get('to_name') or step.get('value') or '')}
            target = await self._locate(to, page, self.flow_running) if to['component'] else None
            if target is None:
                return ActionResult(False, error=f"could not find {to['name']} to drag onto")
            return await self.browser.perform('drag', control, str(target.get('index')), page.url)
        started = time.perf_counter()
        result = await self.browser.perform(action, control, step.get('value') or '', page.url)
        if action == 'extract' and not result.refused:  # it asks the LLM itself, so it has to count
            self.memory.record_llm_call('extract', time.perf_counter() - started, result.succeeded)
        return result

    async def _choose(self, picker: dict[str, Any], value: str, page: PageView) -> ActionResult:
        """A value for something that is only clicked is a dropdown drawn by the site's script, not HTML's <select>: a person opens
        it and picks the option named like the value. The value was planned before the options could be seen, so the closest one is
        taken, and with none close, the first real one, as any valid choice lets the form go on."""
        opened = await self.browser.use_control(picker, '', page.url)
        if not opened.succeeded:
            return opened
        await self.browser.settle()
        shown = await self.browser.read_page()
        picked = await self._pick_option(picker, value, page, shown)
        return picked or opened  # nothing to choose from opened, so it was a plain control after all

    async def _take_a_suggestion(self, field: dict[str, Any], step: dict[str, Any], before: PageView, page: PageView, rest: list[dict[str, Any]]) -> PageView:
        """A field that offers suggestions as you type, like a person's name, takes only one of them: typed text alone is refused.
        So when options appear after typing, and the flow doesn't pick one itself next, the closest one is picked, as a person would."""
        known = {component_id(c) for c in before.controls}
        suggested = {component_id(c) for c in page.controls if component_id(c) not in known and str(c.get('role')).lower() in OPTION_ROLES}
        if not suggested or suggested & {s.get('component') for s in rest}:
            return page
        picked = await self._pick_option(field, str(step.get('value') or ''), before, page)
        if picked is None or not picked.succeeded:
            return page
        await self.browser.settle()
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
        named = (next((c for c in new if component_name(c).strip().lower() == wanted), None)
                 or next((c for c in listed or new if wanted in component_name(c).lower() or component_name(c).lower() in wanted), None)) if wanted else None
        option = named or (listed[0] if listed else None)
        if option is None:
            return None
        picked = await self.browser.use_control(option, '', shown.url)
        self.actions_left -= 1
        if picked.succeeded:
            self.typed_this_flow[str(component_id(field))] = component_name(option)
        return picked

    async def _fill_and_retry(self, refused: ActionResult, control: dict[str, Any], step: dict[str, Any], page: PageView) -> ActionResult:
        """A normal flow that left fields empty gets them filled. One whose required field can't be filled isn't attempted."""
        for field in refused.missing:
            await self.browser.show_status(f'{component_name(field)[:60]} is empty, filling it before submitting')
            value = self._value_for({'name': component_name(field), 'value': ''}, field)
            if not value:
                if component_name(field) in refused.required:
                    return ActionResult(False, refused=NEEDS_TEST_LOGIN, deferred=True)
                self.browser.left_empty.add(component_name(field))
                continue  # an optional field nothing can fill, like a password with no test login, is left as it is
            filled = await self.browser.use_control(field, value, page.url)
            self.actions_left -= 1
            if not filled.succeeded:
                return filled
        # Filling an optional field doesn't change what the flow tests. Filling a required one does, so the prediction no longer holds
        self.outcome_void = self.outcome_void or bool(refused.required)
        current = await self.browser.read_page()
        again, _ = find_control(step['component'], self.memory.ranked_locators(step['component']), current.controls)
        return await self.browser.use_control(again or control, '', page.url)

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
            if revealer is not None and not (await self.browser.use_control(revealer, '', page.url)).refused:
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
        if action_kind(control) == 'click':
            return ''
        if action_kind(control) == 'select_dropdown':
            options = [o['text'] for o in control.get('options') or [] if o.get('text')]
            chosen = step.get('value') if step.get('value') in options else (options[-1] if options else '')
            if chosen:
                self.chosen_this_flow.append(chosen)
            return chosen  # chosen, not typed: a search word is checked against results, an option isn't
        if (offered := self._offered_login(step, control, kind)) is not None:
            return offered
        made = self.memory.dependencies.value_for(self.flow_running.id, str(component_id(control))) if self.flow_running and self.flow_intent == 'normal' else None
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
        fresh = lambda: value if any(rule == 'unique' for rule, _ in rules) else             build_value(value if '@' in value else 'learning.agent@example.com', [('unique', '')], self.memory.test_data.fresh_suffix())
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
        controls = self.browser.controls
        if is_submit_type(control):
            button = control
        else:
            # By its place on this page, not its name: a sign-in and a sign-up form can both have a field called Email
            same = lambda f: f is control or (f.get('index') is not None and f.get('index') == control.get('index'))
            button = next((b for b in controls if is_submit_type(b) and any(same(f) for f in fields_for(b, controls))), None)
        if button is None:
            return '', False
        return str(component_id(button)), any(str((f.get('attributes') or {}).get('type')).lower() == 'password' for f in fields_for(button, controls))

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
            messages = self._new_lines(before, after)[:self.MAX_MESSAGES_JUDGED]
            self.memory.see_messages(control, messages)
        host = '.'.join((urlsplit(after.url).hostname or '').split('.')[-2:])
        for call in after.api_calls:
            key = (call.get('method'), call.get('url'), call.get('status'))
            if key not in self.api_calls_seen and call.get('method') not in ('GET', 'OPTIONS') and host in str(call.get('url')):
                self.memory.see_api_call(control, str(call.get('method')), str(call.get('url')), call.get('status'))
            self.api_calls_seen.add(key)
        return [m for m in messages if 2 < len(m) <= 200 and m.lower() not in {component_name(c).lower() for c in after.controls}]

    def _new_lines(self, before: PageView, after: PageView) -> list[str]:
        """A line with no letters is a changing number like a price, not the site saying something."""
        old = set(self._lines(before.text))
        return [line for line in self._lines(after.text) if line not in old and re.search(r'[^\W\d_]', line)][:20]

    async def _follow_up_on_messages(self, flow: LearnedFlow, messages: list[str], page: PageView) -> None:
        """A message nobody has asked about is something new, so this is one of the few times the LLM is used."""
        # A site answers what was submitted. New text after anything else, on a page with a live feed say, isn't a reply worth a call
        if not any(self._is_form_step(step, page) for step in flow.steps) or flow.page in self.pages_followed_up_this_run:
            return
        # A form that moved the browser on was accepted: the new lines are the next page's content, which is understood on its own,
        # not a reply asking for a fix
        if page_type_of(page.url) != flow.page:
            return
        keys = {m: 'message:' + re.sub(r'\d+', '#', m.lower()) for m in messages}
        new = [m for m, key in keys.items() if self.memory.recall_answer(key) is None]
        if not new or not self.advisor.available:
            return
        self.pages_followed_up_this_run.add(flow.page)
        for message in new:
            self.memory.remember_answer(keys[message], 'asked')
        for proposed in await self.advisor.flows_after_message(page.url, flow.goal, await self._tied_to_fields(flow, new, page), page.controls):
            self._add_flow(page, proposed, 'llm')
            if proposed.intent == 'normal':
                self._keep_proposed_values(proposed.steps)

    def _keep_proposed_values(self, steps: list[dict[str, Any]]) -> None:
        """A value proposed because the site refused the last one is the best guess for that field from now on, in every flow.
        A field that still holds a value the site accepted keeps it: the proposal may be about another field's message."""
        for step in steps:
            field = step.get('component')
            if field and step.get('value') and not step.get('action') and step['value'] not in self._refused_in(field) and not self.memory.recall_answer(FIELD_VALUE + field):
                self.memory.remember_answer(FIELD_VALUE + field, step['value'])

    async def _tied_to_fields(self, flow: LearnedFlow, messages: list[str], page: PageView, all_errors: bool = False) -> list[str]:
        """A reply sitting in one field's box is about that field: "Phone: Only numbers are allowed", so the LLM fixes the right one.
        A value remembered for a field the site has just refused there is dropped, so it isn't typed again."""
        last = flow.steps[-1].get('component') or ''
        button, _ = find_control(last, self.memory.ranked_locators(last), page.controls)
        if button is None or not is_submit_type(button):
            return messages
        around = await self.browser.text_around_fields(button)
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

    def _is_form_step(self, step: dict[str, Any], page: PageView) -> bool:
        control, _ = find_control(step.get('component') or '', [], page.controls)
        node = self.memory.node(step['component']) if step.get('component') else None
        return bool((control and (control.get('in_form') or action_kind(control) != 'click')) or (node and node['props'].get('in_form')))

    def _last_outcome(self) -> str:
        row = self.memory.db.execute('SELECT outcome FROM actions WHERE website = ? AND run = ? ORDER BY rowid DESC LIMIT 1', (self.memory.website, self.memory.run)).fetchone()
        return row['outcome'] if row else ''

    def _lines(self, text: str) -> list[str]:
        return [line.strip() for line in self._without_secrets(text).splitlines() if line.strip()]

    def _entered(self, flow: LearnedFlow | None = None) -> str:
        """What this flow used and what it typed or chose, for its result: a flow's goal is only what it meant to do, so a
        "search" that ticked category boxes says so, and a real one names its word. Passwords are left out."""
        used = [str(s['name'])[:30] for s in (flow.steps if flow else []) if s.get('name')]
        shown = [self._without_secrets(v)[:30] for f, v in self.typed_this_flow.items() if v and f not in self.secret_fields]
        shown += [c[:30] for c in self.chosen_this_flow if c not in shown]
        parts = [f"used {', '.join(used[:4])}{f' and {len(used) - 4} more' if len(used) > 4 else ''}" if used else '',
                 f"entered {', '.join(repr(v) for v in shown[:3])}" if shown else ('entered nothing' if used else '')]
        return '; '.join(p for p in parts if p)

    def _without_secrets(self, text: str) -> str:
        if self.test_password:
            text = text.replace(self.test_password, '[REDACTED]')
        for env_name in (self.site_profile.credentials.values() if self.site_profile else []):
            if os.environ.get(env_name):
                text = text.replace(os.environ[env_name], '[REDACTED]')
        return text

