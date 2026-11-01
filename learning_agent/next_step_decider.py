"""
Decides what to do next, using only what is stored. This is where LLM use falls with experience: the
LLM is asked only when a page or control hasn't been understood yet. Order comes from the importance
the LLM gave each flow, not from rules about kinds of control.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from browser_use.knowledge.memory_graph import page_type_of
from browser_use.learning_agent.learning_memory import DONE, TODO, LearnedFlow, LearningMemory

ASK_LLM, NOTE_CONTROLS, RUN_FLOW, OPEN_PAGE, FINISHED = 'ask_llm', 'note_controls', 'run_flow', 'open_page', 'finished'


@dataclass
class NextStep:
    kind: str
    flow: LearnedFlow | None = None
    url: str | None = None
    new_controls: list[dict[str, Any]] | None = None


def decide_next_step(memory: LearningMemory, url: str, controls: list[dict[str, Any]], urls_tried: set[str], pages_asked_this_run: set[str]) -> NextStep:
    new_controls = memory.controls_not_understood(controls)
    here = page_type_of(url)
    if memory.page_meaning(url) is None:
        return NextStep(ASK_LLM, new_controls=new_controls)
    if new_controls:
        # New links on a known page are usually more content, like results after a filter. Only something new to operate is a new
        # feature, and asking once per page per run stops a page that keeps changing from using the LLM over and over.
        only_links = all(str(c.get('tag_name')).lower() == 'a' for c in new_controls)
        return NextStep(NOTE_CONTROLS if only_links or here in pages_asked_this_run else ASK_LLM, new_controls=new_controls)

    # The whole site comes first: a page nobody has seen could matter more than anything on this one
    unopened = [g for g in memory.gaps()['unopened_pages'] if g['url'] and g['url'] not in urls_tried]
    if unopened:
        return NextStep(OPEN_PAGE, url=unopened[0]['url'])

    not_this_run = [f for f in memory.flows(TODO) if f.last_run < memory.run and not memory.only_reopens_known_pages(f)]
    # Staying on this page wins ties, so one flow follows on from the last
    not_this_run.sort(key=lambda f: (-f.importance, f.page != here))
    if not_this_run:
        return NextStep(RUN_FLOW, flow=not_this_run[0])

    # Nothing new left, so check known flows still hold. This costs no LLM calls and is how a change on the site gets noticed.
    known = [f for f in memory.flows(DONE) if f.last_run < memory.run]
    known.sort(key=lambda f: (-f.importance, f.page != here))
    return NextStep(RUN_FLOW, flow=known[0]) if known else NextStep(FINISHED)
