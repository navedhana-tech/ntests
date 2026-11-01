"""
Which fields does a button act on? Answered from the page's structure, so it holds for any site and language:
the button's <form> if it has one, otherwise the nearest container it shares with fields.
"""

from __future__ import annotations

from typing import Any

from browser_use.learning_agent.browser_actions_kinds import action_kind

MAX_FIELDS_IN_A_CONTAINER = 6  # more than this outside a form is a page layout, not one task
MAX_SHARE_OF_PAGE = 0.5  # a container holding most of the page's controls says nothing about what belongs together
MIN_CONTROLS_FOR_SHARE_RULE = 8


def _is_button_like(control: dict[str, Any]) -> bool:
    tag = str(control.get('tag_name') or '').lower()
    kind = str((control.get('attributes') or {}).get('type') or '').lower()
    return tag == 'button' or (tag == 'input' and kind in ('submit', 'image', 'button')) or str(control.get('role') or '').lower() == 'button'


def is_submit_type(control: dict[str, Any]) -> bool:
    """A control that sends what a task's fields hold. Inside a form, HTML says which: a button is a submit unless marked otherwise."""
    if not _is_button_like(control) or (control.get('attributes') or {}).get('href'):
        return False
    kind = str((control.get('attributes') or {}).get('type') or 'submit').lower()
    if control.get('form_id') is not None:
        return kind in ('submit', 'image')
    return kind != 'reset'


def fields_for(button: dict[str, Any], controls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The fields this button acts on, or none if nothing clearly belongs to it."""
    fields = [c for c in controls if action_kind(c) != 'click']
    if button.get('form_id') is not None:
        return [f for f in fields if f.get('form_id') == button['form_id']]
    for container in button.get('ancestors') or []:
        members = [f for f in fields if container in (f.get('ancestors') or [])]
        if not members:
            continue
        everything_inside = sum(container in (c.get('ancestors') or []) for c in controls)
        is_layout = len(controls) >= MIN_CONTROLS_FOR_SHARE_RULE and everything_inside > MAX_SHARE_OF_PAGE * len(controls)
        return [] if is_layout or len(members) > MAX_FIELDS_IN_A_CONTAINER else members
    return []
