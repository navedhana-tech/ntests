"""
What kind of things a page has, read from its HTML rather than its words, so this is the same on any site and in any language.
The prompt library uses these to choose which guidance fits the current page.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from browser_use.knowledge.memory_graph import page_type_of
from browser_use.learning_agent.browser_actions_kinds import action_kind
from browser_use.learning_agent.task_groups import fields_for, is_submit_type

MANY_REPEATED_LINKS = 4  # links to the same kind of page, like product cards or search results


def _type_of(control: dict[str, Any]) -> str:
    return str((control.get('attributes') or {}).get('type') or '').lower()


def page_features(controls: list[dict[str, Any]], dialog_open: bool = False) -> set[str]:
    features: set[str] = {'any_page'}
    tasks = [fields_for(c, controls) for c in controls if is_submit_type(c)]
    tasks = [fields for fields in tasks if fields]
    attributes = lambda c: c.get('attributes') or {}
    if tasks:
        features.add('form')
    if any(len(fields) >= 2 for fields in tasks):
        features.add('multi_field_form')
    if any(_type_of(c) == 'password' for c in controls):
        features.add('password_field')
    if any('required' in attributes(c) or attributes(c).get('aria-required') == 'true' for c in controls):
        features.add('required_fields')
    if any(_type_of(c) == 'search' or str(c.get('role') or '').lower() == 'searchbox' for c in controls) or any(len(fields) == 1 for fields in tasks):
        features.add('single_input_task')
    if any(_type_of(c) == 'file' for c in controls):
        features.add('file_upload')
    if any(_type_of(c) in ('date', 'datetime-local', 'month', 'time') for c in controls):
        features.add('date_field')
    if any(str(c.get('tag_name')).lower() == 'select' or action_kind(c) == 'select_dropdown' for c in controls):
        features.add('choice_field')
    if any(_type_of(c) in ('checkbox', 'radio') for c in controls):
        features.add('filters')
    links = Counter(page_type_of(attributes(c)['href']) for c in controls if isinstance(attributes(c).get('href'), str) and attributes(c)['href'])
    if any(count >= MANY_REPEATED_LINKS for count in links.values()):
        features.add('repeated_items')
    if dialog_open:
        features.add('dialog_open')
    return features
