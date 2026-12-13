"""
Decides what to do next, using only what is stored. This is where LLM use falls with experience: the
LLM is asked only when a page or control hasn't been understood yet. Flows are tried in order of what they would teach
(knowledge_gain), then the importance the LLM gave them.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from qa_agents.knowledge.memory_graph import page_type_of
from qa_agents.learning_agent.hints import matches
from qa_agents.learning_agent.learning_memory import DONE, TODO, LearnedFlow, LearningMemory
from qa_agents.learning_agent.understanding.site_state import SIGNED_IN

MAIN_FEATURE = 5  # the LLM's importance for what a site mainly exists for
# What a flow would teach, in points: what the site exists for, then a kind of component never explored (the first tab, the
# first page of a list), then breaking a form already sent, then any control never used. Re-opening a known page teaches nothing
GAIN_MAIN, GAIN_NEW_KIND, GAIN_NEW_CONTROL, GAIN_KNOWN_FORM, GAIN_KNOWN_PAGE = 3, 2, 2, 1, -2
# A section of the site where nothing was used yet, like a module the visit hasn't reached: a first pass touches every area once before
# going deep in any, as a QA's would, so one busy page, like a dashboard full of shortcuts, doesn't take the whole visit
GAIN_NEW_AREA = 4  # above GAIN_MAIN: reaching an area at all comes before more of the main feature where it was reached
MAX_NEGATIVE_FLOWS_PER_TARGET_PER_RUN = 3  # a form's standard checks (form_checks.py) spread over a few visits
MAX_NORMAL_FLOWS_PER_TARGET_PER_RUN = 2
MAX_SAME_CHECKS_PER_VISIT = 2  # checking the same controls again in one visit says nothing new
STUCK_PAGES = 5  # browser-use's own threshold for a page that no action changes
ASK_LLM, NOTE_CONTROLS, RUN_FLOW, OPEN_PAGE, FINISHED = 'ask_llm', 'note_controls', 'run_flow', 'open_page', 'finished'


def normal_ran_first(flow: LearnedFlow, flows: list[LearnedFlow]) -> bool:
    """A negative flow may run once a normal flow on the same button has really run, however it was ranked, and even if it
    failed. Every flow ending there counts, a one-step "See what Submit does" too: leaving it out let a one-step check, like
    "Submit with nothing filled in", run before the button was ever used properly."""
    if flow.intent != 'negative' or not flow.steps:
        return True
    target = flow.steps[-1].get('component')
    # On the same page: a button known by its id, like #save, may send another form on each page it is on
    normal = [f for f in flows if f.intent == 'normal' and f.steps and f.steps[-1].get('component') == target and f.page == flow.page]
    return not normal or any(f.times_done for f in normal)


def _negative_may_run(flow: LearnedFlow, flows: list[LearnedFlow], run: int) -> bool:
    """Breaking a form on purpose comes after using it properly, as a QA would, and only a little of it each run."""
    target = flow.steps[-1].get('component')
    same_target = [f for f in flows if f.steps and f.steps[-1].get('component') == target and f.page == flow.page and len(f.steps) + len(flow.steps) > 2]
    if flow.intent != 'negative':
        # Several flows that all end on one button mostly repeat each other, and other features are waiting
        return sum(f.intent == 'normal' and f.last_run == run and f.status == DONE for f in same_target) < MAX_NORMAL_FLOWS_PER_TARGET_PER_RUN
    if not normal_ran_first(flow, flows):
        return False
    return sum(f.intent == 'negative' and f.last_run == run and f.status == DONE for f in same_target) < MAX_NEGATIVE_FLOWS_PER_TARGET_PER_RUN


def _needs_first(flow: LearnedFlow, flows: list[LearnedFlow], memory: LearningMemory, facts: set[str] | None = None) -> LearnedFlow:
    """A flow learned to work only after another, like checkout after adding to the cart, gets that one run first in this session.
    A flow that needs a state the session lacks, like being signed in, gets a flow that produces it run first."""
    if facts is not None:
        for fact in memory.state.missing_for(flow.id, facts):
            producer = memory.state.producer_for(fact, flows)
            if producer is not None and producer.id != flow.id and producer.last_run < memory.run:
                return producer
    by_id = {f.id: f for f in flows}
    for need in memory.needs_of(flow.id):
        needed = by_id.get(need)
        if needed is not None and needed.last_run < memory.run and needed.status in (TODO, DONE):
            return needed
    return flow


def area_of(pages: set[str]) -> Any:
    """The section of the site a page is in, from its address: the first part after what every page's address shares, like
    /admin or /recruitment under /web/index.php. Two lists that look alike in different sections are still two areas."""
    parts = [p.strip('/').split('/') for p in pages] or [[]]
    shared = 0
    while all(len(x) > shared + 1 and x[shared] == parts[0][shared] for x in parts):
        shared += 1
    return lambda page: '/'.join(page.strip('/').split('/')[:shared + 1])


def knowledge_gain(memory: LearningMemory, all_flows: list[LearnedFlow]) -> Any:
    """How much running a flow would teach, from what is known now. Returns a function of a flow, as the known part is built once."""
    done = [f for f in all_flows if f.times_done]
    used = {step.get('component') for f in done for step in f.steps}
    kinds = memory.widgets.kinds_of(all_flows)
    explored = {kinds.get(step.get('component') or '') for f in done for step in f.steps}
    sent = {f.steps[-1].get('component') for f in done if f.intent == 'normal' and f.steps}
    opened = {f.steps[0].get('component') for f in done if len(f.steps) == 1}
    area = area_of({f.page for f in all_flows})
    tried_areas = {area(f.page) for f in done}

    def gain(flow: LearnedFlow) -> int:
        if len(flow.steps) == 1 and flow.steps[0].get('component') not in opened and memory.only_reopens_known_pages(flow, any_source=True):
            return GAIN_KNOWN_PAGE  # a link to a page already opened only shows the way there again
        points = 0
        # A refusal check is new until run, as its controls were often used by the normal flow already
        if flow.intent == 'negative' or any(step.get('component') not in used for step in flow.steps):
            points += GAIN_NEW_CONTROL
        if any(kinds.get(step.get('component') or '') not in explored for step in flow.steps):
            points += GAIN_NEW_KIND
        # Being what the site exists for, or breaking a form already sent, adds only to a flow that teaches something new:
        # an important flow made of controls already used, like a 2nd way to open one product, still waits
        if points and flow.intent == 'normal' and flow.importance >= MAIN_FEATURE:
            points += GAIN_MAIN
        if points and flow.intent == 'normal' and area(flow.page) not in tried_areas:
            points += GAIN_NEW_AREA
        if points and flow.intent == 'negative' and flow.steps and flow.steps[-1].get('component') in sent:
            points += GAIN_KNOWN_FORM
        return points
    return gain


FIELD_TAGS, CELL_TAGS, CELL_ROLES = ('input', 'select', 'textarea'), ('td', 'th', 'tr'), ('cell', 'gridcell', 'row', 'rowheader', 'columnheader')
SIGN_IN_FIRST, MAIN_OPERATION, PROBE, CELL = 2, 1, 0, -1


def _props(memory: LearningMemory, step: dict[str, Any]) -> dict[str, Any]:
    return (memory.node(str(step.get('component') or '')) or {}).get('props') or {}


def is_cell_probe(memory: LearningMemory, flow: LearnedFlow) -> bool:
    """A click on a table cell that is no link or button: it rarely does anything. A right click on a row that says it has a
    menu is no such probe: it opens the menu."""
    if len(flow.steps) != 1 or flow.steps[0].get('action'):
        return False
    props = _props(memory, flow.steps[0])
    return str(props.get('tag') or '').lower() in CELL_TAGS or str(props.get('role') or '').lower() in CELL_ROLES


def priority(memory: LearningMemory, all_flows: list[LearnedFlow], facts: set[str] | None) -> Any:
    """A tier over what a flow would teach, so the action budget goes to what the site is for before the LLM's probes: signing
    in while signed out, then a form's main operation (fields filled and its button used) with a field not yet sent in this visit, then the
    rest ("See what X does"), and a table cell last. Returns a function of a flow."""
    # A form is done in this visit once its fields went through: "Save the role as Viewer" worked, but the name was never sent
    sent = {(f.steps[-1].get('component'), s.get('component')) for f in all_flows
            if f.intent == 'normal' and f.steps and f.last_run == memory.run and f.verdict == 'worked' for s in f.steps[:-1]}
    signed_in = SIGNED_IN in (facts or set())

    def tier(flow: LearnedFlow) -> int:
        if is_cell_probe(memory, flow):
            return CELL
        if flow.intent != 'normal' or len(flow.steps) < 2:
            return PROBE
        button = str(flow.steps[-1].get('component') or '')
        if any(_props(memory, s).get('type') == 'password' for s in flow.steps) and not memory.test_data.creates_accounts(button):
            return SIGN_IN_FIRST if not signed_in else PROBE  # signed in already: signing in again teaches little
        fields = [s.get('component') for s in flow.steps[:-1] if str(_props(memory, s).get('tag') or '').lower() in FIELD_TAGS]
        return MAIN_OPERATION if any((button, f) not in sent for f in fields) else PROBE
    return tier


@dataclass
class VisitLoops:
    """What this visit keeps going round in: the last WINDOW flows done, and how many in a row left the page as it was. Once
    browser-use's ActionLoopDetector; only these two of its parts were used."""

    WINDOW = 20
    recent: list[str] = field(default_factory=list)
    consecutive_stagnant_pages: int = 0
    _last_page: tuple[str, int, str] | None = None

    def record_action(self, name: str, params: dict[str, Any]) -> None:
        self.recent = [*self.recent, action_key(name, params)][-self.WINDOW :]

    def record_page_state(self, url: str, text: str, controls: int) -> None:
        page = (url, controls, hashlib.sha256(text.encode('utf-8', errors='replace')).hexdigest()[:16])
        self.consecutive_stagnant_pages = self.consecutive_stagnant_pages + 1 if page == self._last_page else 0
        self._last_page = page


def action_key(name: str, params: dict[str, Any]) -> str:
    return f'{name}|{json.dumps({k: v for k, v in params.items() if v is not None}, sort_keys=True, default=str)}'


def flow_action(flow: LearnedFlow) -> tuple[str, dict[str, Any]]:
    """A flow as one action for the visit's loop count (VisitLoops): the controls it uses, whatever is typed, so a re-check with another
    value still counts as the same check."""
    return 'flow', {'controls': [step.get('component') for step in flow.steps]}


def _check_of(flow: LearnedFlow) -> tuple:
    """What a flow checks. A normal flow that sends a form is the form and its fields: the agent picks the values itself, so the
    LLM's three ways of signing in are one check once one got through. A negative one is also its values, as each wrong value
    is its own check."""
    # How a control is used is part of the check: dragging an item or opening its menu with a right click is not clicking it
    how = tuple(sorted({str(step.get('action')) for step in flow.steps if step.get('action')}))
    if flow.intent == 'normal' and len(flow.steps) > 1:
        return ('form', flow.steps[-1].get('component'), tuple(sorted(str(step.get('component')) for step in flow.steps)), how)
    return tuple((step.get('component'), step.get('value') or '', step.get('action') or '') for step in flow.steps)


def times_done(loops: VisitLoops | None, flow: LearnedFlow) -> int:
    return loops.recent.count(action_key(*flow_action(flow))) if loops else 0


@dataclass
class NextStep:
    kind: str
    flow: LearnedFlow | None = None
    url: str | None = None
    new_controls: list[dict[str, Any]] | None = None


def decide_next_step(memory: LearningMemory, url: str, controls: list[dict[str, Any]], urls_tried: set[str], pages_asked_this_run: set[str], facts: set[str] | None = None,
                     loops: VisitLoops | None = None, focus: set[str] | None = None, start: str = '') -> NextStep:
    """`focus` is the words of what a person hinted mid-run (hints.py): flows and pages naming them come right after what a
    person asked through triage. `start` is the address the visit was sent to: one sent to a page of its own, not the site's
    home, is about that page, so what is on it comes before the rest of the site, as a person sent to a page uses it first."""
    new_controls = memory.controls_not_understood(controls)
    here = page_type_of(url)
    if memory.page_meaning(url) is None or (memory.needs_rethinking(url) and here not in pages_asked_this_run):
        return NextStep(ASK_LLM, new_controls=new_controls)
    if new_controls:
        # New links on a known page are usually more content, like results after a filter. Only something new to operate is a new
        # feature, and asking once per page per run stops a page that keeps changing from using the LLM over and over.
        only_links = all(str(c.get('tag_name')).lower() == 'a' for c in new_controls)
        return NextStep(NOTE_CONTROLS if only_links or here in pages_asked_this_run else ASK_LLM, new_controls=new_controls)

    # What a person asked about, a fix or a failure they could not reproduce, is answered before anything else
    if due := memory.corrections.due(memory.flows()):
        return NextStep(RUN_FLOW, flow=_needs_first(due[0], memory.flows(), memory, facts))
    # Then flows whose exported Playwright tests broke: replaying one finds its moved controls again (qa repair-tests)
    repair = getattr(memory, 'repair_first', ())
    if broken := [f for f in memory.flows() if f.id in repair and f.last_run < memory.run and f.status in (DONE, TODO)]:
        return NextStep(RUN_FLOW, flow=_needs_first(broken[0], memory.flows(), memory, facts))
    unopened = [g for g in memory.gaps()['unopened_pages'] if g['url'] and g['url'] not in urls_tried]
    # What a person hinted at: a flow it names, not yet run this visit, then a page it names, not yet opened
    if focus:
        all_flows = memory.flows()
        hinted = [f for f in all_flows if f.last_run < memory.run and f.status in (DONE, TODO) and matches(f'{f.goal} {f.page}', focus)
                  and _negative_may_run(f, all_flows, memory.run)]
        hinted.sort(key=lambda f: (-matches(f'{f.goal} {f.page}', focus), f.intent != 'normal', -f.importance, f.page != here))
        if hinted:
            return NextStep(RUN_FLOW, flow=_needs_first(hinted[0], all_flows, memory, facts))
        pages = sorted((g for g in unopened if matches(g['url'], focus)), key=lambda g: -matches(g['url'], focus))
        if pages:
            return NextStep(OPEN_PAGE, url=pages[0]['url'])
    # The whole site comes first: a page nobody has seen could matter more than anything on this one
    # Probably another copy of a template already understood, like the 5th category page: opened only when nothing else is left
    unopened.sort(key=lambda g: memory.templates.likely_known(g['url']))

    all_flows = memory.flows()
    not_this_run = [f for f in all_flows if f.status == TODO and f.last_run < memory.run and not memory.only_reopens_known_pages(f) and _negative_may_run(f, all_flows, memory.run)]
    # Staying on this page wins ties, so one flow follows on from the last
    # At equal importance, the template tried least comes first, so the budget spreads over the site's features
    template_of = {page: n for n, pages in enumerate(memory.templates.groups()) for page in pages}
    tried = Counter(template_of.get(f.page, f.page) for f in all_flows if f.times_done)
    # The same controls with the same values, like one sign-in form shown on every page, is one check however many pages list it
    # A form that got through is checked; one the site refused isn't, as another flow with other values is how to get it through
    done_checks = {_check_of(f) for f in all_flows if f.times_done and (_check_of(f)[0] != 'form' or f.verdict == 'worked')}
    not_this_run = [f for f in not_this_run if _check_of(f) not in done_checks]
    # A table cell is clicked at most once per page template: one tells what all of them do
    clicked_cells = {template_of.get(f.page, f.page) for f in all_flows if f.times_done and is_cell_probe(memory, f)}
    not_this_run = [f for f in not_this_run if not (is_cell_probe(memory, f) and template_of.get(f.page, f.page) in clicked_cells)]
    gain, tier = knowledge_gain(memory, all_flows), priority(memory, all_flows, facts)
    # An area where nothing was tried comes first (gain); then what is on the page in front, as a person finishes the page they
    # are on before going elsewhere: opening another page costs a step
    sent_to = page_type_of(start) if urlsplit(start).path.strip('/') else None
    not_this_run.sort(key=lambda f: (f.page != sent_to, -tier(f), -gain(f), f.page != here, -f.importance, tried[template_of.get(f.page, f.page)]))
    # With nothing new on the page it was sent to, the visit uses what is known there once before going elsewhere: what that
    # leads to, like the code page after a sign-in reached on an earlier visit's last step, may never have been read
    if sent_to and not (not_this_run and not_this_run[0].page == sent_to):
        known_here = [f for f in all_flows if f.page == sent_to and f.status == DONE and f.intent == 'normal' and f.last_run < memory.run]
        if known_here:
            return NextStep(RUN_FLOW, flow=_needs_first(max(known_here, key=lambda f: f.importance), all_flows, memory, facts))
    if unopened and not (not_this_run and not_this_run[0].page == sent_to):
        return NextStep(OPEN_PAGE, url=unopened[0]['url'])
    if not_this_run:
        return NextStep(RUN_FLOW, flow=_needs_first(not_this_run[0], all_flows, memory, facts))

    # Nothing new left, so check known flows still hold. This costs no LLM calls and is how a change on the site gets noticed.
    # Repeating a check already made twice this visit is a loop, and a page no flow has changed in a while is left for another
    known = [f for f in all_flows if f.status == DONE and f.last_run < memory.run and times_done(loops, f) < MAX_SAME_CHECKS_PER_VISIT
             and normal_ran_first(f, all_flows)]
    stuck = bool(loops) and loops.consecutive_stagnant_pages >= STUCK_PAGES
    known.sort(key=lambda f: (-f.importance, (f.page == here) if stuck else (f.page != here)))
    return NextStep(RUN_FLOW, flow=_needs_first(known[0], all_flows, memory, facts)) if known else NextStep(FINISHED)
