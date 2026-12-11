"""
The accessibility auditor: WCAG 2.2 A and AA, judged on what the driver reads of each screen.

The driver gives axe-shaped results: a rule id, its impact and the parts it failed on. On the web that is axe-core when a copy
is kept locally (agents/vendor/axe/axe.min.js, never fetched from a CDN at run time), or the driver's own checks of the same
rules when there is none. Added to them are what only using the screen shows: what the keyboard can't reach or use (from the
keyboard-only run), and whether the focus can be seen as it moves. Each fault names the WCAG success criterion it breaks.

Severity follows axe's impact: critical, serious (high), moderate (medium), minor (low). A critical fault on a P0 screen stops
the release; the rest are risks.
"""

from __future__ import annotations

import re
from typing import Any

from qa_agents.specialists.base import Fault

KIND = 'accessibility'
IMPACT = {'critical': 'critical', 'serious': 'high', 'moderate': 'medium', 'minor': 'low'}
# Rules the driver checks itself, by axe's ids, with the criterion each breaks and the impact axe gives it
RULES = {
    'image-alt': ('1.1.1', 'A', 'critical', 'An image has no text alternative'),
    'label': ('4.1.2', 'A', 'critical', 'A form field has no label'),
    'button-name': ('4.1.2', 'A', 'critical', 'A button has no name'),
    'link-name': ('2.4.4', 'A', 'serious', 'A link has no name'),
    'html-has-lang': ('3.1.1', 'A', 'serious', 'The page does not say its language'),
    'document-title': ('2.4.2', 'A', 'serious', 'The page has no title'),
    'color-contrast': ('1.4.3', 'AA', 'serious', 'Text contrast is under 4.5:1 (3:1 for large text)'),
    'tabindex': ('2.4.3', 'A', 'serious', 'A forced tab order (tabindex above 0)'),
    'landmark-one-main': ('1.3.1', 'A', 'moderate', 'The page has no main landmark'),
    'heading-order': ('1.3.1', 'A', 'moderate', 'Headings skip a level'),
    'focus-visible': ('2.4.7', 'AA', 'serious', 'The keyboard focus cannot be seen'),
    'keyboard': ('2.1.1', 'A', 'critical', 'Something can only be used with a mouse'),
}
CHECKED = list(RULES)
SURE_KEYBOARD_RULES = ('keyboard-unreachable', 'keyboard-drag-only', 'keyboard-long-press-only', 'keyboard-double-click-only')
_WCAG_TAG = re.compile(r'^wcag(\d)(\d)(\d+)$')


def criterion(rule: str, tags: list[str] | None = None) -> str:
    """WCAG 2.2's criterion for a rule: the driver's own table, or axe's wcag### tags."""
    if rule in RULES:
        number, level = RULES[rule][:2]
        return f'WCAG 2.2 {level} {number}'
    for tag in tags or []:
        if m := _WCAG_TAG.match(tag):
            level = 'AA' if 'wcag2aa' in (tags or []) or 'wcag21aa' in (tags or []) or 'wcag22aa' in (tags or []) else 'A'
            return f'WCAG 2.2 {level} {m.group(1)}.{m.group(2)}.{m.group(3)}'
    return ''


def judge(page: str, violations: list[dict[str, Any]], keyboard: list[dict[str, Any]] | None = None) -> list[Fault]:
    """Faults from axe-shaped violations ({id, impact, tags, help, nodes: [{target, summary}]}) and keyboard-only findings. A
    best-practice rule that breaks no WCAG criterion is left out: this auditor reports what the standard asks."""
    faults = []
    for v in violations:
        rule = str(v.get('id') or '')
        standard = criterion(rule, v.get('tags'))
        if not rule or not standard:
            continue
        nodes = v.get('nodes') or []
        where = '; '.join(str((n.get('target') or [''])[0] if isinstance(n.get('target'), list) else n.get('target') or '') for n in nodes[:3])
        title = RULES[rule][3] if rule in RULES else str(v.get('help') or rule)
        impact = str(v.get('impact') or (RULES.get(rule, ('', '', 'moderate'))[2]))
        faults.append(Fault(KIND, rule, IMPACT.get(impact, 'medium'), page, title, f'{standard}: {where}'[:300], standard, max(1, len(nodes))))
    # What the keys can't reach, or what only a drag or a press and hold does, is sure. A control that has the focus and doesn't
    # answer Enter or Space may answer what a person would do next, so it stays the keyboard run's note, not a fault
    mouse_only = [k for k in keyboard or [] if k.get('rule') in SURE_KEYBOARD_RULES]
    if mouse_only:
        faults.append(Fault(KIND, 'keyboard', 'critical', page, RULES['keyboard'][3], f"{criterion('keyboard')}: {mouse_only[0].get('example', '')}"[:300],
                            criterion('keyboard'), len(mouse_only)))
    return faults


def judge_focus(page: str, walked: list[dict[str, Any]]) -> list[Fault]:
    """The stops of a focus walk where the focused control looks no different: WCAG 2.4.7, focus visible."""
    hidden = [w for w in walked if not w.get('visible')]
    if not hidden:
        return []
    names = ', '.join(str(w.get('name') or w.get('where')) for w in hidden[:3])
    return [Fault(KIND, 'focus-visible', 'high', page, RULES['focus-visible'][3], f"{criterion('focus-visible')}: {names}"[:300], criterion('focus-visible'), len(hidden))]


async def look(driver, page: str, keyboard: list[dict[str, Any]] | None = None) -> tuple[list[Fault], str]:
    """One look at the open screen: its violations, its focus walk, and what the keyboard-only run found there."""
    reader, violations = await driver.accessibility_violations()
    walked = await driver.focus_walk()
    return [*judge(page, violations, keyboard), *judge_focus(page, walked)], reader
