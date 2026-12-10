"""
The mobile web tester: each known screen on a phone and a tablet (their size, pixel ratio, touch and mobile browser), judged by
what a person holding one meets. The page wider than the screen, so it scrolls sideways; targets too small to tap (WCAG 2.2
2.5.8: under 24 by 24 CSS pixels with another target within reach); text too small to read; fixed bars that cover much of the
screen; and a viewport that isn't the device's width or can't be zoomed.

It reads the driver's layout_facts() at the device's size, so any platform that fills them can be judged.
"""

from __future__ import annotations

import re
from typing import Any

from qa_agents.specialists.base import Fault

KIND = 'mobile'
DEVICES: dict[str, dict[str, Any]] = {
    'phone': {'width': 390, 'height': 844, 'dpr': 3, 'touch': True, 'mobile': True,
              'user_agent': 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36'},
    'tablet': {'width': 820, 'height': 1180, 'dpr': 2, 'touch': True, 'mobile': True,
               'user_agent': 'Mozilla/5.0 (Linux; Android 14; Pixel Tablet) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'},
}
CHECKED = ['viewport-meta', 'horizontal-overflow', 'target-size', 'text-too-small', 'fixed-covers']
FIXED_SHARE = 0.3  # fixed bars holding more of the screen than this leave too little for the page
TINY_SHARE = 0.2  # of the page's text under 12px


def judge(page: str, facts: dict[str, Any], device: str) -> list[Fault]:
    if not facts:
        return []
    faults: list[Fault] = []
    add = lambda rule, severity, title, evidence, standard='': faults.append(Fault(KIND, rule, severity, page, f'{title} on a {device}', evidence[:300], standard))
    view = facts.get('viewport') or {}
    meta = view.get('meta')
    content = {k.strip().lower(): v.strip().lower() for k, _s, v in (part.partition('=') for part in (meta or '').split(',')) if k.strip()}
    if meta is None or content.get('width') != 'device-width':
        add('viewport-meta', 'medium', 'The page is not sized for the screen', f'viewport meta: {meta!r}; it needs width=device-width')
    elif content.get('user-scalable') in ('no', '0') or _number(content.get('maximum-scale')) < 2:
        add('viewport-meta', 'medium', 'The page cannot be zoomed', f'viewport meta: {meta!r}', 'WCAG 2.2 AA 1.4.4')
    width = view.get('width') or 0
    if width and ((view.get('scroll_width') or 0) > width + 1 or facts.get('too_wide')):
        wide = facts.get('too_wide') or []
        what = ', '.join(f"{w['where']} ({w['width']}px)" for w in wide[:2]) or f"the page is {view.get('scroll_width')}px wide"
        add('horizontal-overflow', 'medium', 'The page scrolls sideways', f'On a {width}px screen: {what}', 'WCAG 2.2 AA 1.4.10')
    small = facts.get('small_targets') or []
    if small:
        add('target-size', 'medium', 'Targets too small to tap',
            '; '.join(f"{s['name'] or s['where']} {s['width']}x{s['height']}px" for s in small[:4]), 'WCAG 2.2 AA 2.5.8')
    tiny = facts.get('tiny_text') or {}
    if tiny.get('of') and tiny.get('chars', 0) / tiny['of'] > TINY_SHARE:
        add('text-too-small', 'low', 'Text too small to read', f"{tiny['chars']} of {tiny['of']} characters under 12px, like {tiny.get('sample', '')}")
    covered = sum(f.get('share', 0) for f in facts.get('fixed') or [])
    if covered > FIXED_SHARE:
        add('fixed-covers', 'medium', 'Fixed bars cover much of the screen',
            f"{covered:.0%} of the screen: " + ', '.join(f['where'] for f in (facts.get('fixed') or [])[:3]))
    return faults


def by_page(faults: list[Fault]) -> list[Fault]:
    """One fault per page and rule, naming every device it showed on: "on a phone and a tablet"."""
    merged: dict[tuple[str, str, str], Fault] = {}
    for f in faults:
        if f.key in merged:
            first = merged[f.key]
            device = f.title.rsplit(' on a ', 1)[-1]
            first.title = f'{first.title} and a {device}'
            first.evidence = f'{first.evidence}; on a {device}: {f.evidence}'[:300]
        else:
            merged[f.key] = Fault(**{**f.__dict__})
    return list(merged.values())


def _number(text: Any) -> float:
    found = re.match(r'\d+(\.\d+)?', str(text or ''))
    return float(found.group(0)) if found else 10.0


def look_as(device: str):
    async def look(driver: Any, screen: Any) -> tuple[list[Fault], str]:
        facts = await driver.layout_facts()
        return (judge(screen.page, facts, device), device) if facts else ([], 'none')
    return look
