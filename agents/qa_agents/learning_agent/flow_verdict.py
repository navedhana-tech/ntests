"""
Did a flow do what was expected? Answered from what was seen, with no LLM: the page before and after,
messages, and API calls. A flow that ran is not a flow that worked.
"""

from __future__ import annotations

from typing import Any

from qa_agents.knowledge.memory_graph import component_id, page_type_of

GOES_TO_PAGE, SHOWS_MESSAGE, CHANGES_CONTENT, DOWNLOADS_FILE = 'goes_to_page', 'shows_message', 'changes_content', 'downloads_file'
ON_THE_PAGE = {SHOWS_MESSAGE, CHANGES_CONTENT}
# A file arriving is the control answering as surely as new text is: an "Export" or "Download" button leaves the page as it was
ANSWERED = ON_THE_PAGE | {DOWNLOADS_FILE}
WORKED, DID_NOT_WORK, UNCLEAR = 'worked', 'did_not_work', 'unclear'
SUCCESS, ERROR = 'success', 'error'


def what_happened(before: Any, after: Any, messages: list[str]) -> list[str]:
    """Every kind of effect seen, in the terms an expectation uses."""
    effects = []
    if page_type_of(before.url) != page_type_of(after.url):
        effects.append(GOES_TO_PAGE)
    if messages:
        effects.append(SHOWS_MESSAGE)
    controls_before = {component_id(c) for c in before.controls}
    controls_after = {component_id(c) for c in after.controls}
    if controls_before != controls_after or before.text != after.text or _writes(before) != _writes(after):
        effects.append(CHANGES_CONTENT)
    if new_downloads(before, after):
        effects.append(DOWNLOADS_FILE)
    return effects


def new_downloads(before: Any, after: Any) -> list[str]:
    return [f for f in getattr(after, 'downloads', None) or [] if f not in (getattr(before, 'downloads', None) or [])]


def _writes(page: Any) -> set[tuple]:
    return {(c.get('method'), c.get('url')) for c in page.api_calls if c.get('method') not in ('GET', 'OPTIONS')}


def judge_flow(expected: str, effects: list[str], outcome: str = '', tone: str = '') -> str:
    """What the reply meant decides first: a valid email answered with "invalid" didn't work, whatever kind of effect it had.
    Then nothing happening when something should is a failure, and something else happening needs a person to judge."""
    if outcome and tone:
        return WORKED if tone == outcome else DID_NOT_WORK
    if not expected:
        return UNCLEAR
    # New text and new controls are both the page answering in place, and which it uses isn't worth failing a flow over
    if expected in effects or (expected in ANSWERED and ANSWERED & set(effects)):
        return WORKED
    return UNCLEAR if effects else DID_NOT_WORK
