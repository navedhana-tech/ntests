# pyright: reportAttributeAccessIssue=false
# A part of LearningAgent: what it reads on self is the whole agent's, which the checker can't see from one part
"""
What to do next: reading the screen, recording what is new, asking the LLM about it, and picking the next flow.
"""


import re
from typing import Any
from urllib.parse import urlsplit

from qa_agents.drivers.base import CAPTCHA_GAP, PageView
from qa_agents.events import emit, say
from qa_agents.events import on as json_events_on
from qa_agents.knowledge.memory_graph import LINKS_TO, component_id, component_name, page_type_of
from qa_agents.learning_agent import hints
from qa_agents.learning_agent.browser_actions_kinds import action_kind, is_plain_text, is_search_box, opens_menu_on_right_click
from qa_agents.learning_agent.executor import FIELD_VALUE, JOURNEY
from qa_agents.learning_agent.flow_verdict import DID_NOT_WORK, ERROR, SHOWS_MESSAGE, SUCCESS, WORKED
from qa_agents.learning_agent.form_checks import form_checks
from qa_agents.learning_agent.learning_memory import BLOCKED, NEEDS_LOGIN, TODO, LearnedFlow, LearningMemory, sign_in_flow
from qa_agents.learning_agent.llm_advisor import ProposedFlow
from qa_agents.learning_agent.next_step_decider import (
    ASK_LLM,
    FINISHED,
    MAIN_FEATURE,
    MAX_SAME_CHECKS_PER_VISIT,
    NOTE_CONTROLS,
    OPEN_PAGE,
    decide_next_step,
    is_cell_probe,
    normal_ran_first,
    times_done,
)
from qa_agents.learning_agent.task_groups import fields_for, is_submit_type
from qa_agents.learning_agent.understanding.api_catalog import body_of
from qa_agents.learning_agent.understanding.experiments import COLD, CONFIRM, REPEAT
from qa_agents.learning_agent.understanding.site_state import SIGNED_IN
from qa_agents.learning_agent.understanding.widgets import widget_flows

DEFAULT_IMPORTANCE = 1  # what only structure found and no LLM has ranked
# A control whose HTML says how it is used, dragged or opened with a right click: used that way before the LLM's guesses at it,
# which click or press keys on it and can't move it
HOW_IT_IS_USED = 5
EMPTY_FORM_IMPORTANCE = 2  # above that, as what a form requires says a lot about the site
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
        if not any({component_id(f) for f in usable} <= done for done in filled.get(component_id(button) or '', [])):
            flows.append(ProposedFlow(f'Fill in {name} and use {component_name(button)}', DEFAULT_IMPORTANCE, [*[step_for(f) for f in usable], step_for(button)],
                                      SHOWS_MESSAGE, 'normal', len(usable) < len(fields), outcome=SUCCESS))  # sent properly, the site should take it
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
        flows += form_checks(button, fields, lambda field: memory.field_rules.of(str(component_id(field)), form), has_login)  # noqa: B023 - called within this iteration
    # Items a person drags, like a list sorted by hand: the last dragged above the first, then the page's one button, like Save
    draggable = [c for c in controls if str((c.get('attributes') or {}).get('draggable')).lower() == 'true' and not c.get('unnamed')]
    if len(draggable) >= 2 and not any(s.get('action') == 'drag' for flow in memory.flows() for s in flow.steps if s['component'] == component_id(draggable[-1])):
        buttons = [c for c in controls if (str(c.get('tag_name')).lower() == 'button' or str(c.get('role')).lower() == 'button') and not c.get('form_id')
                   and c not in draggable]
        drag = {**step_for(draggable[-1], str(component_id(draggable[0]))), 'action': 'drag', 'to_name': component_name(draggable[0])}
        flows.append(ProposedFlow(f'Drag {component_name(draggable[-1])} onto {component_name(draggable[0])}' + (f' and use {component_name(buttons[0])}' if len(buttons) == 1 else ''),
                                  HOW_IT_IS_USED, [drag, *([step_for(buttons[0])] if len(buttons) == 1 else [])],
                                  *((SHOWS_MESSAGE, 'normal', False, SUCCESS) if len(buttons) == 1 else ())))  # pyright: ignore[reportArgumentType]
    for control in controls:
        if control.get('unnamed') and not (control.get('attributes') or {}).get('href'):
            continue  # the safety rules won't click it, so it would only use up a turn
        # Something that says it has a menu but isn't a button or a link opens it on a right click, like a file in a list
        if opens_menu_on_right_click(control) and not any(s.get('action') == 'right_click' and s['component'] == component_id(control) for flow in memory.flows() for s in flow.steps):
            flows.append(ProposedFlow(f'Open the menu of {component_name(control)}', HOW_IT_IS_USED, [{**step_for(control), 'action': 'right_click'}]))
        if action_kind(control) == 'click' and not is_plain_text(control) and component_id(control) not in used | in_flows:
            flows.append(ProposedFlow(f'See what {component_name(control)} does', DEFAULT_IMPORTANCE, [step_for(control)]))
    return flows


SCREENS_KEPT = 200  # the newest page screenshots kept per project; the app shows only the latest


class Explorer:
    """The learning agent's choice of what to do next. Mixed into LearningAgent."""

    async def _revise_overview(self) -> None:
        """After a run that changed what the evidence says, the picture of the whole site is redrawn from it. Otherwise it stands."""
        if not self.memory.overview_is_stale() or not self.advisor.available:
            return
        await self.driver.show_status('Asking the LLM what the whole site is for')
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
            shot = await self.driver.small_screenshot()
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
            say(
                'journey' if kind == JOURNEY else 'experiment',
                f"  {'Journey step' if kind == JOURNEY else f'Experiment ({kind})'}: {flow.goal[:90]}",
                text=f"{'step' if kind == JOURNEY else kind}: {flow.goal[:90]}",
            )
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
        step = decide_next_step(
            self.memory, page.url, page.controls, self.urls_tried, self.pages_asked_this_run, self.facts, self.loops, hints.focus(), self.start_url
        )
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
            await self._open_unseen_page(step.url or '', page)
            landed = await self.driver.current_url()
            # Showing another page instead is where that address leads, so it isn't opened again on every visit. The start page is
            # left out: being sent there usually means the session ended, and the page is still to be opened once signed in again
            if page_type_of(landed) not in (page_type_of(step.url or ''), page_type_of(self.start_url)):
                self.memory.mark_redirect(step.url, landed)
        else:
            retry = self._retry_due() if self.checking_spent < self.checking_budget else None
            before = self.actions_left
            await self._run_flow(retry or step.flow, page)
            if retry is not None:
                self.checking_spent += before - self.actions_left
        return True

    async def _read_and_record_page(self) -> PageView:
        route = page_type_of(await self.driver.current_url())
        if route not in self.pages_loaded_this_run:
            self.pages_loaded_this_run.add(route)
            if json_events_on():
                # Every page this visit reached, known or new, once: what one role reaches set against another's. The page's
                # kind only, as an address may hold a token or an email
                emit('page_visited', route, page=route, known=self.memory.node(f'page:{route}') is not None)
            await self.driver.show_status(f'Reading the page {route}')
            await self.driver.load_whole_page()
            await self.memory.quality.check(self.driver, await self.driver.current_url())
            await self._keep_screen(route)
        page = await self.driver.read_page()
        if not page.controls and route not in self.pages_reloaded_empty:
            # A page with nothing to use is almost always one still loading, as on a slow first load. Believing it once ended a whole
            # visit with "nothing left to learn", so it gets a wait, then one reload, before it counts as empty
            self.pages_reloaded_empty.add(route)
            await self.driver.settle()
            page = await self.driver.read_page()
            if not page.controls:
                await self.driver.open_url(page.url)
                await self.driver.settle()
                page = await self.driver.read_page()
        for finding in self.driver.take_keyboard_findings() if hasattr(self.driver, 'take_keyboard_findings') else []:
            say('note', f"  Keyboard: {finding['example']}")
            self.memory.quality.add_issue(finding.pop('page'), finding)
        for where, why in self.driver.take_gaps() if hasattr(self.driver, 'take_gaps') else []:
            if self.memory.note_coverage_gap(page_type_of(where), why):
                say('note', f'  {page_type_of(where)}: {why}')
        if getattr(page, 'captcha', '') and self.memory.note_coverage_gap(page_type_of(page.url), CAPTCHA_GAP):
            say('note', f'  {page_type_of(page.url)}: {CAPTCHA_GAP} (found {page.captcha})')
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
            response = await self.driver.response_body(call) if hasattr(self.driver, 'response_body') else None
            self.memory.api.record(
                call['method'],
                route,
                body_of(call.get('body')),
                response,
                call['status'],
                caller,
                str(call.get('sent_as') or ''),
                SIGNED_IN in self.facts,
            )

    async def _open_unseen_page(self, url: str, page: PageView) -> None:
        """Clicks a link to it if this page has one, as that also teaches which control leads there. A URL is the last resort."""
        target = f'page:{page_type_of(url)}'
        link = next((c for c in page.controls if any(e['dst'] == target for e in self.memory.edges_from(component_id(c), LINKS_TO))), None)
        if link is None:
            await self._open(url)
            return
        result = await self.driver.use_control(link, '', page.url)
        self.actions_left -= 1
        wrong_place = '' if result.refused else await self.driver.place_refusal(self.start_url)
        if result.refused or wrong_place:
            self.memory.mark_blocked(component_id(link))
            self.memory.mark_blocked(target)
            say('flow_result', f'    Not opening it through {component_name(link)}: {result.refused or wrong_place}')
            if wrong_place:
                await self.driver.open_url(self.start_url)
            return
        after = await self._read_and_record_page()
        self.memory.record_action(link, page.url, after.url, page.controls, after.controls, result.succeeded, 'click')
        self._record_what_appeared(link, page, after)

    async def _open(self, url: str) -> None:
        result = await self.driver.open_url(url)
        if result.refused:
            self.memory.mark_blocked(f'page:{page_type_of(url)}')
        self.actions_left -= 1  # opening costs time like any action, and this also guarantees the loop ends

    async def _understand_page(self, page: PageView, new_controls: list[dict[str, Any]]) -> None:
        await self.driver.show_status(f'Asking the LLM what {page_type_of(page.url)} is for')
        headings = [item['text'] for item in page.texts if item['tag'] in ('h1', 'h2', 'h3')][:8]
        page_text = (f"Headings: {'; '.join(headings)}\n" if headings else '') + self._without_secrets(page.text)
        screenshot = await self.driver.screenshot() if page.hard_to_read and self.advisor.can_see_images else None
        understanding = await self.advisor.understand_page(page.url, page.title, page_text, page.controls, new_controls, screenshot, page.dialog_open)
        if understanding is None:
            # An empty meaning stops this run asking again, and the next run clears it and asks. Structure gives this run work to do.
            self.memory.remember_page_meaning(page.url, '')
            proposed, avoid = [], set()
        else:
            say(
                'page_understood',
                f'  LLM on {page_type_of(page.url)}: {understanding.purpose[:110]}',
                text=f'{page_type_of(page.url)}: {understanding.purpose[:110]}',
            )
            self.memory.remember_page_meaning(page.url, understanding.purpose)
            proposed, avoid = understanding.flows, understanding.avoid
        self._add_flows(page, proposed, avoid)

    def _add_flows(self, page: PageView, proposed: list[ProposedFlow], avoid: set[str]) -> None:
        self.memory.remember_controls_understood(page.controls, avoid)
        for flow in proposed:
            if not any(step['component'] in avoid for step in flow.steps):
                self._add_flow(page, flow, 'llm')
        for flow in structural_flows(
            [c for c in page.controls if component_id(c) not in avoid],
            page.url,
            self.memory,
            bool(self.test_password) or bool(self.site_profile and self.site_profile.credentials),
        ):
            self._add_flow(page, flow, 'structure')

    def _add_flow(self, page: PageView, flow: ProposedFlow, source: str) -> None:
        added = self.memory.add_flow(page.url, flow.goal, flow.importance, flow.steps, source, flow.expect, flow.intent, flow.outcome)
        if added and flow.needs_login:
            newest = next((f for f in self.memory.flows(TODO) if f.goal == flow.goal[:200] and f.page == page_type_of(page.url)), None)
            if newest is not None:
                self.memory.finish_flow(newest, NEEDS_LOGIN, 'needs a test login, so it was not attempted')

    def _plan_experiments(self) -> list[tuple[str, LearnedFlow]]:
        """Planned at the start, while the session is fresh. A confirm run gets what produces its need queued just before it."""
        queue: list[tuple[str, LearnedFlow]] = []
        flows = self.memory.flows()
        # A visit sent to one page checks only what is on that page (and what a check there needs first): checks elsewhere would
        # take the budget the page was given, and wait for a visit of their own
        sent_to = page_type_of(self.start_url) if urlsplit(self.start_url).path.strip('/') else None
        for kind, flow in [planned for planned in self.memory.experiments.plan(self.facts) if sent_to is None or planned[1].page == sent_to]:
            if kind == CONFIRM:
                for fact in self.memory.state.missing_for(flow.id, self.facts):
                    producer = self.memory.state.producer_for(fact, flows)
                    if producer is not None and producer.id != flow.id and all(f.id != producer.id for _, f in queue):
                        queue.append(('setup', producer))
            queue.append((kind, flow))
        # Then one journey end to end, the one run least recently
        self.journey, self.journey_verdicts = self.memory.journeys.next_to_run(), []
        by_id = {f.id: f for f in flows}
        # A visit sent to one page is about that page: a journey elsewhere would take its budget, so only one through it runs
        if self.journey is not None and sent_to and all(by_id[step].page != sent_to for step in self.journey.steps if step in by_id):
            self.journey = None
        if self.journey is not None:
            say(
                'journey',
                f'  Journey planned: {self.journey.goal[:90]} ({len(self.journey.steps)} steps)',
                text=f'planned: {self.journey.goal[:90]} ({len(self.journey.steps)} steps)',
            )
            steps = [by_id[step] for step in self.journey.steps if step in by_id]
            # An experiment that runs the same flows in the same order, like confirming sign-in needs an account, is the journey:
            # run once, it counts for both, so a visit doesn't spend its steps repeating them
            if steps and [f.id for _, f in queue[-len(steps) :]] == [f.id for f in steps]:
                self.journey_also = {f.id: kind for kind, f in queue[-len(steps) :] if kind != 'setup'}
                del queue[-len(steps) :]
            queue += [(JOURNEY, f) for f in steps]
        return queue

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
        due = next(
            (
                flow_id
                for flow_id, changes in self.failed_at.items()
                if self.session_changes > max(changes, 0)
                and flow_id not in self.retried
                and (flow_id not in by_id or (normal_ran_first(by_id[flow_id], flows) and not is_cell_probe(self.memory, by_id[flow_id])))
            ),
            None,
        )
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
            if (
                field
                and step.get('value')
                and not step.get('action')
                and step['value'] not in self._refused_in(field)
                and not self.memory.recall_answer(FIELD_VALUE + field)
            ):
                self.memory.remember_answer(FIELD_VALUE + field, step['value'])
