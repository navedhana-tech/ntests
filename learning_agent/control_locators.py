"""
Ways to find a control again after a page changes, and which control on a page a saved one now is.

Each locator is plain text like #email, [data-test="login"] or role=button[name="Save"]. Finding a
control means comparing text, so this needs no browser and works the same for any site.
"""

from __future__ import annotations

from typing import Any

from browser_use.knowledge.memory_graph import component_id, component_name


def locators_of(control: dict[str, Any]) -> list[str]:
    """Every saved form of this control, most stable first. XPaths are left out: they break on any layout change."""
    found = [c for c in control.get('selector_candidates') or [] if '/' not in c.split('[')[0]]
    name = component_name(control)
    if name and control.get('role'):
        found.append(f'role={control["role"]}[name="{name}"]')
    if name:
        found.append(f'{control.get("tag_name")}:text("{name}")')
    return found


def find_control(component: str, ranked_locators: list[str], controls: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, str | None]:
    """The control now on the page, and the saved locator that found it if its identity had changed."""
    for control in controls:
        if component_id(control) == component:
            return control, None
    for locator in ranked_locators:
        matches = [control for control in controls if locator in locators_of(control)]
        if len(matches) == 1:  # more than one match would be a guess
            return matches[0], locator
    return None, None
