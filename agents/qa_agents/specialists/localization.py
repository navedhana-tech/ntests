"""
The localization tester: each known screen in the site's own language and again in others (German, Arabic right to left,
Japanese by default), with the browser's language and time zone set as a visitor there has them, compared side by side.

What it finds: a string left in the first language where the rest of the page is translated; text cut off in the new language;
an Arabic or Hebrew page that isn't mirrored (no right-to-left direction, rows still running left to right, text pinned left);
dates and numbers written another locale's way (11/22/2033 in German, 1,234.50 where 1.234,50 is meant), as the locale's own
formats (Intl) say.

It reads the driver's layout_facts() for each locale, so any platform that fills them can be judged. Time zones: a time shown
in the visitor's zone can't be told from one in the server's without knowing the event, so it is not judged yet and is said so.
"""

from __future__ import annotations

import re
from typing import Any

from qa_agents.specialists.base import Fault

KIND = 'localization'
REFERENCE = ('en-US', 'America/New_York')
LOCALES = {'de-DE': 'Europe/Berlin', 'ar-SA': 'Asia/Riyadh', 'ja-JP': 'Asia/Tokyo'}
RTL = ('ar', 'he', 'fa', 'ur')
CHECKED = ['untranslated', 'text-truncated', 'rtl-direction', 'rtl-not-mirrored', 'date-format', 'number-format']
NOT_JUDGED = 'time zones: a time in the visitor\'s zone cannot be told from the server\'s without the event it names'
DATE = re.compile(r'(?<![\d.,/-])(\d{1,4})([./-])(\d{1,2})\2(\d{1,4})(?![\d/-]|\.\d)')
NUMBER = re.compile(r'(?<![\d.,])\d{1,3}(?:([.,])\d{3})+([.,])\d{1,2}(?![\d.,])')
ASCII = set('0123456789./- ,  ')


def judge(page: str, reference: dict[str, Any], localized: dict[str, Any], locale: str) -> list[Fault]:
    if not reference or not localized:
        return []
    faults: list[Fault] = []
    add = lambda rule, severity, title, evidence: faults.append(Fault(KIND, rule, severity, page, f'{title} in {locale}', evidence[:300], 'W3C i18n'))
    # A block left in the first language, where the page around it is translated
    before = dict(_placed(reference.get('blocks') or []))
    pairs = [(text, before[at]) for at, text in _placed(localized.get('blocks') or []) if at in before and re.search(r'[^\W\d_]{2,}', before[at])]
    changed = sum(now != then for now, then in pairs)
    if pairs and changed / len(pairs) >= 0.5:  # the page is translated, so what stayed the same was missed
        same = sorted({now for now, then in pairs if now == then and _wordy(now)})
        if same:
            add('untranslated', 'medium', 'Text left untranslated', '; '.join(f'"{t[:80]}"' for t in same[:3]))
    cut_before = {c['where'] for c in reference.get('cut') or []}
    cut = [c for c in localized.get('cut') or [] if c['where'] not in cut_before]
    if cut:
        add('text-truncated', 'medium', 'Text cut off', '; '.join(f"\"{c['text'][:40]}\" needs {c['needs']}px of {c['has']}px" for c in cut[:3]))
    if locale.split('-')[0].lower() in RTL:
        if str(localized.get('dir')).lower() != 'rtl':
            add('rtl-direction', 'high', 'The page does not read right to left', f"<html dir> is {localized.get('dir')!r}, lang {localized.get('lang')!r}")
        else:
            rows = [r for r in localized.get('rows') or [] if r.get('runs') == 'ltr']
            pinned = [a for a in localized.get('aligned') or [] if a.get('align') == 'left']
            if rows or pinned:
                add('rtl-not-mirrored', 'medium', 'The layout is not mirrored for right to left',
                    '; '.join([f"{r['where']} runs left to right" for r in rows[:2]] + [f"{a['where']} is aligned left" for a in pinned[:2]]))
    form = localized.get('locale') or {}
    if wrong := _wrong_dates(localized.get('text') or '', form.get('date') or []):
        add('date-format', 'medium', 'Dates written another locale\'s way', f"{', '.join(wrong[:3])}; {locale} writes {_shown(form.get('date') or [])}")
    if wrong := _wrong_numbers(localized.get('text') or '', form.get('group') or '', form.get('decimal') or ''):
        add('number-format', 'medium', 'Numbers written another locale\'s way',
            f"{', '.join(wrong[:3])}; {locale} writes 1{form.get('group')}234{form.get('decimal')}5")
    return faults


def _placed(blocks: list[dict[str, str]]) -> list[tuple[tuple[str, int], str]]:
    """Each block by where it sits and which of the blocks there it is, so two paragraphs side by side aren't taken for one."""
    count: dict[str, int] = {}
    out = []
    for b in blocks:
        n = count[b['where']] = count.get(b['where'], -1) + 1
        out.append(((b['where'], n), b['text']))
    return out


def _wordy(text: str) -> bool:
    return len(re.findall(r'[^\W\d_]{2,}', text)) >= 3


def _shown(parts: list[list[str]]) -> str:
    return ''.join(value for _type, value in parts)


def _wrong_dates(text: str, parts: list[list[str]]) -> list[str]:
    """Dates whose separator or year position differ from the locale's own, as Intl formats 22 November 2033. Locales that write
    their own digits or calendar are left alone: a Western date there may be meant."""
    sample = _shown(parts)
    if not parts or not set(sample) <= ASCII:
        return []
    order = [t for t, _v in parts if t in ('day', 'month', 'year')]
    separator = next((v.strip() for t, v in parts if t == 'literal' and v.strip()), '')
    wrong = []
    for m in DATE.finditer(text):
        values = [m.group(1), m.group(3), m.group(4)]
        year_at = next((i for i, v in enumerate(values) if len(v) == 4), None)
        if year_at is None:
            continue
        if m.group(2) != separator or order.index('year') != year_at or not _could_be(values, order):
            wrong.append(m.group(0))
    return wrong


def _could_be(values: list[str], order: list[str]) -> bool:
    return all(not (t == 'month' and int(v) > 12) and not (t == 'day' and int(v) > 31) for v, t in zip(values, order, strict=False))


def _wrong_numbers(text: str, group: str, decimal: str) -> list[str]:
    if not decimal or not set(group + decimal) <= ASCII:
        return []
    return [m.group(0) for m in NUMBER.finditer(text) if m.group(2) != decimal or (group in '.,' and m.group(1) != group)]


def site_wide(faults: list[Fault]) -> list[Fault]:
    """A part every page shares, like the menu, found the same way on several pages, is one fault, on the first."""
    kept, seen = [], set()
    for f in faults:
        key = (f.rule, f.title, re.sub(r'"[^"]*"', '', f.evidence) if f.rule != 'untranslated' else f.evidence)
        if key not in seen:
            seen.add(key)
            kept.append(f)
    return kept
