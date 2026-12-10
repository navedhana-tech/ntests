"""
`qa audit`: the specialists on the screens the learner knows. Each screen is opened and looked at; a screen with faults is
opened again and looked at once more, and only what both looks found is reported (see base.py). The driver is any platform's:
the specialists only call the contract's reading methods.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from qa_agents.knowledge.memory_graph import page_type_of
from qa_agents.specialists.base import Fault, Screen, confirmed

# One look at the open screen: its faults, and what read it ('none' when the platform can't, a coverage gap)
Look = Callable[[Any, Screen], Awaitable[tuple[list[Fault], str]]]


def known_screens(memory_db: Path, website: str, p0_pages: list[str] | None = None) -> list[Screen]:
    """The pages the learner opened, by page type, one address each. P0: the pages given, or else those of the flows it rated
    most important (5), as what a release can't ship broken."""
    db = sqlite3.connect(memory_db)
    db.row_factory = sqlite3.Row
    try:
        pages = {}
        for row in db.execute("SELECT props FROM nodes WHERE website = ? AND type = 'page'", (website,)):
            props = json.loads(row['props'] or '{}')
            if props.get('opened') and props.get('url'):
                pages.setdefault(page_type_of(props['url']), props['url'])
        try:
            important = {r['page'] for r in db.execute("SELECT page FROM learned_flows WHERE website = ? AND importance >= 5 AND intent = 'normal'", (website,))}
        except sqlite3.Error:
            important = set()
    finally:
        db.close()
    p0 = {page_type_of(p) if '://' in p else p for p in p0_pages} if p0_pages else important
    return [Screen(url, page, 'P0' if page in p0 else 'P1') for page, url in sorted(pages.items())]


async def audit(driver: Any, screens: list[Screen], look: Look, checks: list[str], say: Callable[[str], None] = print) -> tuple[list[Fault], list[str]]:
    """Every screen looked at; those with faults once more. Returns the confirmed faults and the coverage gaps."""
    first: dict[str, list[Fault]] = {}
    gaps = []
    for screen in screens:
        opened = await driver.open_url(screen.url)
        if not opened.succeeded:
            gaps.append(f'{screen.page}: could not be opened ({opened.error[:80]})')
            continue
        await driver.settle()
        faults, reader = await look(driver, screen)
        if reader == 'none':
            gaps.append(f'{screen.page}: this platform could not be read for this check')
            continue
        screen.checks = list(checks)
        first[screen.page] = faults
        say(f"  {screen.page} ({screen.priority}, {reader}): {len(faults)} found" + (f": {', '.join(f.rule for f in faults)}" if faults else ''))
    sure = []
    for screen in screens:
        if not first.get(screen.page):
            continue
        await driver.open_url(screen.url)
        await driver.settle()
        again, _ = await look(driver, screen)
        kept = confirmed(first[screen.page], again)
        if len(kept) < len(first[screen.page]):
            say(f"  {screen.page}: not found again, so not reported: {', '.join(f.rule for f in first[screen.page] if f not in kept and f.key not in {k.key for k in kept})}")
        sure += kept
    return sure, gaps
