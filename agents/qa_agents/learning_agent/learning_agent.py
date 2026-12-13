"""
The agent's loop: read the screen, record it, decide from memory (or ask the LLM if something is new),
run a flow, and save what happened. It works through a Driver (qa_agents/drivers), so through any platform. The loop is
here; what to do next is in explorer.py, doing a flow in executor.py, and the verdicts in judge.py. See README.md in this
folder for how the files connect.
"""

from __future__ import annotations

import time
from pathlib import Path

from qa_agents.drivers.base import Driver
from qa_agents.events import cancelled, say
from qa_agents.exploration.views import SiteProfile
from qa_agents.learning_agent.executor import FIELD_REFUSED, FIELD_VALUE, JOURNEY, NEEDS_TEST_LOGIN, OPTION_ROLES, Executor  # noqa: F401  # where they were
from qa_agents.learning_agent.explorer import DEFAULT_IMPORTANCE, EMPTY_FORM_IMPORTANCE, Explorer, search_word, structural_flows  # noqa: F401
from qa_agents.learning_agent.flow_verdict import DID_NOT_WORK
from qa_agents.learning_agent.judge import Judge
from qa_agents.learning_agent.learning_memory import LearnedFlow, LearningMemory
from qa_agents.learning_agent.lessons import Lessons
from qa_agents.learning_agent.llm_advisor import LlmAdvisor
from qa_agents.learning_agent.next_step_decider import VisitLoops
from qa_agents.learning_agent.test_inbox import TestData
from qa_agents.learning_agent.understanding.journeys import Journey


class LearningAgent(Explorer, Executor, Judge):
    SETTLE_SECONDS = 1.0
    SETTLE_LOOKS = 4
    MAX_MESSAGES_JUDGED = 5
    MAX_RETRIES_PER_RUN = 3
    # Of a visit's actions, the most that experiments and retries may use: they check what is known, and new flows are where a
    # visit learns. Once spent, the rest wait for the next visit; a journey already started still runs to its end
    CHECKING_SHARE = 1 / 3
    MAX_FAILED_STEPS = 2  # in a row, then the site is probably down, so the run ends and keeps what it learned

    def __init__(self, driver: Driver, memory: LearningMemory, advisor: LlmAdvisor, start_url: str, site_profile: SiteProfile | None = None, test_password: str = ''):
        self.driver = driver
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
        self.lessons = Lessons.from_env()  # what other sites taught, tried where this site's memory has nothing
        self.outside_data = TestData.from_env()  # codes and links from a test inbox or an authenticator, when the project gave one
        self.one_time_code = ''  # read for the code field of the step running now, typed and forgotten
        self.links_opened: set[str] = set()  # links from the inbox already followed in this visit
        self.retried_after_sign_in: set[str] = set()
        self.submitted: tuple[str, bool] | None = None  # the form the running flow sent, if any: its button, and whether it has a password
        self.experiment_queue: list[tuple[str, LearnedFlow]] = []  # (kind, flow) to run first in this visit: see understanding/experiments.py
        self.journey: Journey | None = None  # the journey run end to end in this visit: see understanding/journeys.py
        self.journey_verdicts: list[str] = []
        self.journey_also: dict[str, str] = {}  # journey steps that are also a planned experiment, by flow: the experiment's kind
        self.actions_left = 0
        self.page_text = ''  # the page last read, for a login it offers
        self.checking_budget = self.checking_spent = 0  # actions experiments and retries may use in this visit, and have used
        self.loops = VisitLoops()  # flows repeated and pages left unchanged in this visit
        self.last_observation: int | None = None  # the observation before the next one in this visit, so each has its trail
        self.shown_from: list[str] = []  # pages whose typed values the page now open shows
        self.screens_dir: Path | None = None  # where a small screenshot of each page read is kept, for the app to show
        self.screens_taken = 0

    async def run_flows(self, flow_ids: list[str], open_start: bool = True, max_actions: int = 80) -> None:
        """Runs known flows in this order and nothing else: no exploring, no experiments, no retries. What another agent, like
        the functional tester, uses to repeat what was learned, with this agent's values, safety gate and evidence."""
        if open_start:
            self.actions_left = max_actions
            await self.driver.open_url(self.start_url)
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
        await self.driver.open_url(self.start_url)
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
                await self.driver.open_url(self.start_url)
        used = max_actions - self.actions_left
        why = (
            'a person stopped it'
            if cancelled()
            else 'the action budget is used up'
            if self.actions_left <= 0
            else 'steps kept failing'
            if failed_steps >= self.MAX_FAILED_STEPS
            else 'nothing was left to do'
        )
        spent = ', '.join(
            f'{name} {seconds:.0f}s'
            for name, seconds in sorted(
                (self.driver.signals().get('timings') or {} if hasattr(self.driver, 'signals') else {}).items(), key=lambda item: -item[1]
            )
        )
        say('note', f'  Visit ended after {used} actions in {time.perf_counter() - began:.0f}s: {why}. Browser time: {spent or "not measured"}')
        for url in self.pages_to_rethink:
            self.memory.rethink_page(url)  # asked again next run, with this run's results in front of the LLM
        self.memory.journeys.build()  # from what this visit learned, so the summary and the next visit have them
        await self._revise_overview()
        self.memory.finish_run()
