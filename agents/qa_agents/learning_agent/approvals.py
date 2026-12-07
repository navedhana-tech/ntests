"""
Asking a person before a risky action, instead of always refusing it. With --ask-before-risky, an action the safety gate
refuses as consequential (deleting, paying, publishing, changing security settings, a submit whose intent is unclear) waits
for an answer: typed in the terminal, or, when the desktop app runs the agent, given in the app, which writes
`approvals/<id>.answer` in the project folder (backend/core/src/api.rs). No answer in time is a no. Never asked for what
the gate refuses outright, like another site or a card number.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import time
from pathlib import Path

from qa_agents import events

ASKABLE = {
    'CONSEQUENTIAL_DATA_DESTRUCTION', 'CONSEQUENTIAL_PAYMENT_OR_ORDER', 'CONSEQUENTIAL_PUBLISHING', 'CONSEQUENTIAL_SECURITY_SETTING',
    'CONSEQUENTIAL_ACTION_TYPE', 'AMBIGUOUS_SUBMISSION_INTENT',
}
YES = {'yes', 'y', 'approve', 'approved', 'ok'}


class Approvals:
    def __init__(self, folder: Path, wait_seconds: float = 120, poll_seconds: float = 1.0):
        self.folder = Path(folder) / 'approvals'
        self.wait_seconds = wait_seconds
        self.poll_seconds = poll_seconds
        self.answered: dict[str, bool] = {}  # one answer per action for the visit: a person isn't asked twice

    async def ask(self, what: str, why: str) -> bool:
        if what in self.answered:
            return self.answered[what]
        if not events.on() and sys.stdin.isatty():
            reply = await asyncio.to_thread(input, f'\nThe agent wants to {what} ({why}). Allow it? [y/N] ')
            yes = reply.strip().lower() in YES
        else:
            yes = await self._ask_by_file(what, why)
        self.answered[what] = yes
        return yes

    async def _ask_by_file(self, what: str, why: str) -> bool:
        ask_id = hashlib.sha1(f'{what}|{why}|{time.time()}'.encode()).hexdigest()[:12]
        self.folder.mkdir(parents=True, exist_ok=True)
        request, answer = self.folder / f'{ask_id}.json', self.folder / f'{ask_id}.answer'
        request.write_text(json.dumps({'id': ask_id, 'what': what, 'why': why, 'asked_at': time.time(), 'wait_seconds': self.wait_seconds}), encoding='utf-8')
        events.emit('approval_needed', f'May the agent {what}? ({why})', id=ask_id, what=what, why=why, wait_seconds=self.wait_seconds)
        yes, deadline = False, time.monotonic() + self.wait_seconds
        try:
            while time.monotonic() < deadline:
                if answer.is_file():
                    yes = answer.read_text(encoding='utf-8').strip().lower() in YES
                    break
                await asyncio.sleep(self.poll_seconds)
            events.emit('approval_answered', f'{"Allowed" if yes else "Not allowed"}: {what}', id=ask_id, allowed=yes)
            return yes
        finally:
            request.unlink(missing_ok=True)
            answer.unlink(missing_ok=True)
