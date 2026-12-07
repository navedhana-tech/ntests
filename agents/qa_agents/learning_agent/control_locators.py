"""
Ways to find a control again after a page changes, and which control on a page a saved one now is.

Each locator is plain text like #email, [data-test="login"] or role=button[name="Save"]. Finding a
control means comparing text, so this needs no browser and works the same for any site.
"""

from __future__ import annotations

from typing import Any

from qa_agents.knowledge.memory_graph import component_id, component_name


def locators_of(control: dict[str, Any]) -> list[str]:
    """Every saved form of this control, in browser-use's replay order (Agent._update_action_indices): its stable hash, which
    ignores changing CSS classes, then its attributes and accessible name, and its XPath last, as that breaks on any layout change."""
    found = [f'stable_hash={control["stable_hash"]}'] if control.get('stable_hash') is not None else []
    candidates = control.get('selector_candidates') or []
    is_xpath = lambda c: '/' in c.split('[')[0]
    found += [c for c in candidates if not is_xpath(c)]
    name = component_name(control)
    if name and control.get('role'):
        found.append(f'role={control["role"]}[name="{name}"]')
    if name:
        found.append(f'{control.get("tag_name")}:text("{name}")')
    return found + [f'xpath={c}' for c in candidates if is_xpath(c)]


def find_control(component: str, ranked_locators: list[str], controls: list[dict[str, Any]], row: str = '') -> tuple[dict[str, Any] | None, str | None]:
    """The control now on the page, and the saved locator that found it if its identity had changed. The same control repeated on
    every row, like Edit, is one component; a step that names a row (its text, like the record it made) gets that row's one."""
    same = [control for control in controls if component_id(control) == component]
    if row and len(same) > 1:
        in_row = [control for control in same if row.strip().lower() in str(control.get('row_text') or '').lower()]
        if in_row:
            return in_row[0], None
    if same:
        return same[0], None
    for locator in ranked_locators:
        matches = [control for control in controls if locator in locators_of(control)]
        if len(matches) == 1:  # more than one match would be a guess
            return matches[0], locator
    return None, None
