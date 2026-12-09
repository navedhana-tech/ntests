"""What a control takes, from HTML alone."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from browser_use.agent.variable_detector import _detect_from_attributes
from qa_agents.knowledge.flows import FILLABLE_TYPES_EXCLUDED

# Sample values for what HTML's own vocabularies say a field holds: autocomplete tokens, inputmode and type. Card tokens are
# left out on purpose, as card fields are refused anyway. Passwords never come from here.
BY_AUTOCOMPLETE = {
    'email': 'learning.agent@example.com', 'username': 'learningagent', 'name': 'Alex Tester', 'given-name': 'Alex', 'family-name': 'Tester',
    'tel': '5550100', 'tel-national': '5550100', 'postal-code': '10001', 'street-address': '1 Test Street', 'address-line1': '1 Test Street',
    'address-level2': 'Springfield', 'address-level1': 'CA', 'country': 'US', 'country-name': 'United States', 'organization': 'Example Org',
    'url': 'https://example.com', 'bday': '1990-01-15', 'one-time-code': '123456',
}
BY_INPUTMODE = {'numeric': '12345', 'decimal': '10.5', 'tel': '5550100', 'email': 'learning.agent@example.com', 'url': 'https://example.com'}
BY_TYPE = {'email': 'learning.agent@example.com', 'number': '1', 'tel': '5550100', 'url': 'https://example.com', 'date': '2030-01-15'}
# What browser-use's variable detector calls a field, from its id, name, placeholder or label, as the autocomplete token it means
BY_DETECTED = {
    'email': 'email', 'phone': 'tel', 'first_name': 'given-name', 'last_name': 'family-name', 'full_name': 'name', 'name': 'name',
    'city': 'address-level2', 'state': 'address-level1', 'country': 'country-name', 'zip_code': 'postal-code', 'company': 'organization',
    'address': 'street-address', 'billing_address': 'street-address', 'shipping_address': 'street-address', 'url': 'url', 'date': 'bday',
}
COMMENT = 'This is a test message written by the learning agent.'
WRONG_PASSWORD = 'Wrong-Password-1'  # not a secret: it is meant not to work
# Tried in turn when a field's pattern refuses the value its kind suggests
PATTERN_CANDIDATES = ('12345', '5550100', 'Test', 'test123', 'ABC123', 'learning.agent@example.com', '2030-01-15')


def date_format(attrs: dict[str, Any]) -> str:
    """A date field's own hint, like yyyy-dd-mm or dd/mm/yyyy: what the site's script reads, whatever type the input has."""
    hint = str(attrs.get('placeholder') or '').strip().lower()
    parts = re.fullmatch(r'(yyyy|mm|dd)([-/. ])(yyyy|mm|dd)\2(yyyy|mm|dd)', hint)
    return hint if parts and sorted(parts.group(1, 3, 4)) == ['dd', 'mm', 'yyyy'] else ''


def as_date(value: str, fmt: str, planned: bool = False) -> str | None:
    """The date in the field's format: written that way already, or a yyyy-mm-dd date written again, keeping the day it meant.
    A planned value, like the LLM's, is read as yyyy-mm-dd first, as that is how it writes dates: 2023-10-01 is 1 October."""
    strf = lambda f: f.replace('yyyy', '%Y').replace('mm', '%m').replace('dd', '%d')
    for read in (('yyyy-mm-dd', fmt) if planned else (fmt, 'yyyy-mm-dd')):
        try:
            return datetime.strptime(value.strip(), strf(read)).strftime(strf(fmt))
        except ValueError:
            continue
    return None


def fits(attrs: dict[str, Any], value: str) -> bool:
    """Whether the field's own rules accept this value: its pattern, length limits, and the kind of text it asks for."""
    if (fmt := date_format(attrs)) and as_date(value, fmt) != value:
        return False
    pattern = attrs.get('pattern')
    try:
        if pattern and not re.fullmatch(str(pattern), value):
            return False
    except re.error:
        pass  # a JavaScript-only pattern Python can't read says nothing either way
    if attrs.get('maxlength') and str(attrs['maxlength']).isdigit() and len(value) > int(attrs['maxlength']):
        return False
    if attrs.get('minlength') and str(attrs['minlength']).isdigit() and len(value) < int(attrs['minlength']):
        return False
    wants = _kind_of(attrs)
    if wants == 'email':
        return '@' in value
    if wants in ('numeric', 'tel', 'decimal'):
        return bool(re.fullmatch(r'[\d\s+().,-]+', value))
    return True


def _kind_of(attrs: dict[str, Any]) -> str:
    token = str(attrs.get('autocomplete') or '').split()[-1:] or ['']
    if token[0] in ('email', 'tel', 'tel-national', 'postal-code', 'one-time-code'):
        return {'tel-national': 'tel', 'postal-code': 'numeric', 'one-time-code': 'numeric'}.get(token[0], token[0])
    return str(attrs.get('inputmode') or attrs.get('type') or '').lower()


def value_that_fits(attrs: dict[str, Any]) -> str:
    """A valid value from what HTML says the field holds, checked against its own rules."""
    # ponytail: postal-code and tel samples are US-shaped; a site wanting another country's format refuses them, and its reply
    # then reaches the LLM, which suggests a value that fits
    token = (str(attrs.get('autocomplete') or '').split() or [''])[-1]
    kind = str(attrs.get('type') or '').lower()
    if fmt := date_format(attrs):
        return as_date(BY_TYPE['date'], fmt) or BY_TYPE['date']
    value = BY_AUTOCOMPLETE.get(token) or BY_INPUTMODE.get(str(attrs.get('inputmode') or '').lower()) or BY_TYPE.get(kind) or _by_words(attrs) or 'Test'
    if kind in ('number', 'range') and attrs.get('min') not in (None, ''):
        value = str(attrs['min'])
    if not fits(attrs, value):
        value = next((v for v in PATTERN_CANDIDATES if fits(attrs, v)), value)
    if attrs.get('maxlength') and str(attrs['maxlength']).isdigit():
        value = value[: int(attrs['maxlength'])]
    return value


def _by_words(attrs: dict[str, Any]) -> str | None:
    """A sample from what the field's own words say it holds, when HTML's vocabularies say nothing."""
    words = ' '.join(str(attrs.get(k) or '') for k in ('id', 'name', 'placeholder', 'aria-label')).lower()
    if 'user' in words:
        return BY_AUTOCOMPLETE['username']  # the detector would read "username" as a person's name
    detected = _detect_from_attributes({k: str(v) for k, v in attrs.items() if v is not None})
    if detected is None:
        return None
    return COMMENT if detected[0] == 'comment' else BY_AUTOCOMPLETE.get(BY_DETECTED.get(detected[0], ''))


TEXT_HOLDERS = ('td', 'th', 'tr', 'li', 'div', 'span', 'p', 'section', 'article', 'img', 'label')  # a label only names a field
NOT_OPERABLE_ROLES = ('', 'cell', 'gridcell', 'row', 'rowheader', 'columnheader', 'listitem', 'generic', 'paragraph', 'img', 'presentation', 'none')


def is_plain_text(control: dict[str, Any]) -> bool:
    """A table cell, list item or block of text a page reader lists as clickable without anything saying it acts: no role that
    operates, no link, no click handler, no tab stop. Trying each one, like every cell of a table, teaches nothing."""
    attrs = control.get('attributes') or {}
    return (str(control.get('tag_name') or '').lower() in TEXT_HOLDERS and str(control.get('role') or '').lower() in NOT_OPERABLE_ROLES
            and not any(attrs.get(a) is not None for a in ('href', 'onclick', 'tabindex', 'aria-expanded', 'aria-controls')))


def action_kind(control: dict[str, Any]) -> str:
    """What HTML says this control takes. Standard across the web, so true on any site."""
    tag = str(control.get('tag_name') or '').lower()
    kind = str((control.get('attributes') or {}).get('type') or '').lower()
    if tag == 'select':
        return 'select_dropdown'
    if (tag in ('input', 'textarea') and kind not in FILLABLE_TYPES_EXCLUDED) or str(control.get('role') or '').lower() in ('textbox', 'searchbox'):
        return 'input'
    return 'click'


def is_search(attrs: dict[str, Any], description: str) -> bool:
    """A search box, by its HTML or its name: the word typed is the point of the flow, so the flow's planned word comes first."""
    return (str(attrs.get('type') or '').lower() == 'search' or str(attrs.get('role') or '').lower() == 'searchbox'
            or 'search' in description.lower())


def is_search_box(control: dict[str, Any]) -> bool:
    attrs = control.get('attributes') or {}
    name = ' '.join(str(v) for v in (control.get('ax_name'), control.get('label'), attrs.get('aria-label'), attrs.get('name'), attrs.get('id'),
                                     attrs.get('placeholder')) if v)
    return str(control.get('tag_name') or '').lower() in ('input', 'textarea') and is_search(attrs, name)


def opens_menu_on_right_click(control: dict[str, Any]) -> bool:
    """Something that says it has a menu but isn't a button or a link opens it on a right click, like a file in a list."""
    popup = str((control.get('attributes') or {}).get('aria-haspopup') or '').lower()
    return (popup in ('menu', 'true') and str(control.get('tag_name')).lower() not in ('button', 'a', 'select')
            and str(control.get('role')).lower() not in ('button', 'link', 'combobox'))
