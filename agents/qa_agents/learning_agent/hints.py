"""
What the people running the test tell the learner: hints sent mid-run (`hint` on stdin, docs/AGENT_PROTOCOL_V2.md) and the
client's notes, which the app leaves in the run's inbox (NTESTS_INBOX). A hint steers what is tried next: flows and pages
it names come first. Both go in front of the LLM as a person's words, which it follows where the safety rules allow.
Hints are kept for the whole process, so a hint given in visit 1 still holds in visit 2.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from qa_agents.events import take_hints

NOTES_LIMIT = 3000
# Words that say nothing about where to look, so "please try the contact form" steers by "contact" and "form"
STOP = set('''a an and are as at be but by can could do does for from go have i if in into is it its just me more my no not now of
on or our please should so some than that the their them then there these they this to too try trying us use want we what when where
which while who why will with would you your also again first next look check test page site'''.split())

_said: list[str] = []


def words_of(text: str) -> set[str]:
    """The words of a hint that name something: 3 letters or more, not a stop word."""
    return {w for w in re.findall(r'[a-z0-9]+', text.lower()) if len(w) >= 3 and w not in STOP}


def take_new() -> list[str]:
    """Hints that arrived since the last step, kept for the rest of the process."""
    new = take_hints()
    _said.extend(new)
    return new


def said() -> list[str]:
    return list(_said)


def focus() -> set[str]:
    """Every word the hints so far named."""
    return set().union(*(words_of(h) for h in _said)) if _said else set()


def matches(text: str, words: set[str]) -> int:
    """How many of the hints' words a flow's goal or a page's address names."""
    return len(words & set(re.findall(r'[a-z0-9]+', text.lower()))) if words else 0


def inbox_notes() -> str:
    """The client's notes for the staff, from the run's inbox, if the app left any."""
    inbox = os.environ.get('NTESTS_INBOX')
    if not inbox:
        return ''
    try:
        return (Path(inbox) / 'notes.md').read_text(encoding='utf-8').strip()[:NOTES_LIMIT]
    except OSError:
        return ''


def forget() -> None:
    """For tests: a new process."""
    _said.clear()

