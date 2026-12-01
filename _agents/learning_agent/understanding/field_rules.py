"""
The rules a site's fields follow, as data: "numeric", "min_length 50", "format YYYY-MM-DD", "unique". Learned from what the
site said when it refused a value, turned into a rule once by the LLM and kept for that field in that form. Values are then
built to satisfy every rule, so a form gets through, and the rules are there for edge-case testing later.
"""

from __future__ import annotations

import re
from typing import Any

RULE_KINDS = ('numeric', 'min_length', 'max_length', 'format', 'required', 'unique', 'pattern')
SAMPLE_DATE = {'YYYY': '1990', 'YY': '90', 'MM': '05', 'DD': '15', 'HH': '10', 'mm': '30', 'ss': '00'}

SCHEMA = """
CREATE TABLE IF NOT EXISTS field_rules (
    website TEXT, field TEXT, form TEXT, rule TEXT, value TEXT DEFAULT '', source TEXT, support INTEGER DEFAULT 1,
    PRIMARY KEY (website, field, form, rule)
);
"""


def _number(arg: str) -> int | None:
    """The number in a rule's value, however it was written: 50, {50} or "50 characters"."""
    match = re.search(r'\d+', str(arg))
    return int(match.group()) if match else None


def _matches(pattern: str, value: str) -> bool:
    try:
        return re.fullmatch(pattern, value) is not None
    except re.error:
        return True  # a pattern Python can't read says nothing either way


def satisfies(value: str, rules: list[tuple[str, str]]) -> bool:
    for rule, arg in rules:
        if rule == 'numeric' and not value.isdigit():
            return False
        if rule == 'min_length' and _number(arg) is not None and len(value) < _number(arg):
            return False
        if rule == 'max_length' and _number(arg) is not None and len(value) > _number(arg):
            return False
        if rule == 'format' and arg and not re.fullmatch(_format_pattern(arg), value):
            return False
        if rule == 'pattern' and arg and not _matches(arg, value):
            return False
    return True


def _format_pattern(form: str) -> str:
    """YYYY-MM-DD as a regex: each letter run becomes that many digits, everything else stays as written."""
    return ''.join(rf'\d{{{len(m.group())}}}' if m.group()[0].isalpha() else re.escape(m.group()) for m in re.finditer(r'([A-Za-z])\1*|.', form))


def build_value(base: str, rules: list[tuple[str, str]], fresh: str = '') -> str:
    """Bends a value to the rules: a date in the asked format, digits only, long enough, short enough, and unique when asked."""
    rule = dict(rules)
    value = base
    if 'format' in rule and rule['format']:
        value = re.sub('|'.join(sorted(SAMPLE_DATE, key=len, reverse=True)), lambda m: SAMPLE_DATE[m.group()], rule['format'])
    if 'numeric' in rule:
        value = re.sub(r'\D', '', value) or '5550100'
    if 'unique' in rule and fresh:
        # Built from a value that may be fresh already, like the email accepted last visit: its old suffix goes first, or they pile up
        value = re.sub(r'\+[^@]*@', '@', value, count=1) if '@' in value else re.sub(r'r\d+n\d+c\d+(?:t\d+)?$', '', value)
        value = value.replace('@', f'+{fresh}@', 1) if '@' in value else f'{value}{fresh}'
    shortest, longest = _number(rule.get('min_length', '')), _number(rule.get('max_length', ''))
    if shortest is not None and len(value) < shortest:
        filler = '7' if 'numeric' in rule else ' This is a test message written by the learning agent.'
        value = (value + filler * shortest)[: max(shortest, len(value))]
    if longest is not None:
        value = value[:longest]
    if rule.get('pattern') and not _matches(rule['pattern'], value):
        # Bent to the pattern: its digits alone, then common shapes, the first the pattern takes
        tries = [re.sub(r'\D', '', value), '12345', '5550100', 'Test', 'test123', 'ABC123', 'learning.agent@example.com', '1990-05-15']
        value = next((t for t in tries if t and _matches(rule['pattern'], t)), value)
    return value


class FieldRules:
    def __init__(self, memory: Any):
        self.memory = memory
        self.db = memory.db
        self.website = memory.website
        self.db.executescript(SCHEMA)

    def learn(self, field: str, form: str, rules: list[tuple[str, str]], source: str) -> None:
        for rule, value in rules:
            if rule in RULE_KINDS:
                self.db.execute(
                    'INSERT INTO field_rules VALUES (?, ?, ?, ?, ?, ?, 1) ON CONFLICT DO UPDATE SET value = excluded.value, support = support + 1',
                    (self.website, field, form, rule, str(value or ''), source),
                )
        self.db.commit()

    def of(self, field: str, form: str) -> list[tuple[str, str]]:
        """Rules for this field in this form. A field in no form shares the rules learned for it anywhere."""
        return [(row['rule'], row['value']) for row in self.db.execute(
            'SELECT rule, value FROM field_rules WHERE website = ? AND field = ? AND (form = ? OR form = ?)', (self.website, field, form, ''),
        )]

    def summary(self, names: dict[str, str]) -> list[str]:
        rows = self.db.execute('SELECT field, rule, value FROM field_rules WHERE website = ? ORDER BY field', (self.website,)).fetchall()
        by_field: dict[str, list[str]] = {}
        for row in rows:
            by_field.setdefault(row['field'], []).append(f"{row['rule']} {row['value']}".strip())
        return [f"Field rule: {names.get(field, field)[:40]}: {', '.join(rules)}" for field, rules in by_field.items()]
