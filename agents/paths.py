"""Turns verified transitions into test paths. Shared by the automation and manual agents."""

from __future__ import annotations

import logging
import re
from collections import deque

from browser_use.knowledge.views import (
    AutomationTransitionView,
)

logger = logging.getLogger(__name__)


SIGN_OUT_LABEL = re.compile(r'\b(log ?out|sign ?out)\b', re.IGNORECASE)


def _control_name(tr: AutomationTransitionView) -> str:
    element = tr.target_element
    return (element.ax_name if element else None) or (element.tag_name if element else None) or 'element'


def _path_title(path: list[AutomationTransitionView]) -> str:
    last = path[-1]
    if last.action_type == 'navigate':
        return f"{last.source_route}: open {last.target_route}"
    destination = f" reaches {last.target_route}" if last.target_route and last.target_route != last.source_route else ''
    return f"{last.source_route}: {last.action_type} '{_control_name(last)}'{destination}"


def _submits_form(tr: AutomationTransitionView) -> bool:
    element = tr.target_element
    if tr.action_type != 'click' or not element:
        return False
    return element.tag_name.lower() == 'button' and str(element.attributes.get('type') or 'submit').lower() == 'submit'


def _shortest_paths(start: str, transitions: list[AutomationTransitionView]) -> dict[str, list[AutomationTransitionView]]:
    paths: dict[str, list[AutomationTransitionView]] = {start: []}
    queue = deque([start])
    while queue:
        state = queue.popleft()
        for tr in transitions:
            if tr.source_state_id == state and tr.target_state_id and tr.target_state_id not in paths:
                paths[tr.target_state_id] = [*paths[state], tr]
                queue.append(tr.target_state_id)
    return paths


def plan_test_paths(transitions: list[AutomationTransitionView]) -> list[list[AutomationTransitionView]]:
    """
    Turns verified transitions into test paths: the shortest way from the first page to each
    behaviour. Later behaviours go first because their paths also cover the earlier ones.
    Pages first reached after logging in get a path that logs in first, even if exploration
    went there by URL, since a test starts with no session.
    """
    if not transitions:
        return []
    fills = ('input', 'fill', 'type', 'select', 'select_option', 'select_dropdown')
    fills_by_route: dict[str, list[AutomationTransitionView]] = {}
    for tr in transitions:
        if tr.action_type in fills:
            known = fills_by_route.setdefault(tr.source_route, [])
            if all(t.target_element_id != tr.target_element_id for t in known):
                known.append(tr)

    def needs_login_form(tr: AutomationTransitionView) -> bool:
        return _submits_form(tr) and tr.target_route != tr.source_route and any(
            t.target_element and str(t.target_element.attributes.get('type')).lower() == 'password'
            for t in fills_by_route.get(tr.source_route, [])
        )

    login = next((tr for tr in transitions if needs_login_form(tr)), None)
    public_routes = {transitions[0].source_route}
    if login:
        for tr in transitions:
            if tr is login:
                break
            public_routes.update(r for r in (tr.source_route, tr.target_route) if r)
    is_public = lambda tr: not login or (tr.source_route in public_routes and (tr.target_route or tr.source_route) in public_routes)

    # Signing out mid-path would undo the session the rest of the path relies on
    usable = [tr for tr in transitions if not SIGN_OUT_LABEL.search(_control_name(tr))]
    public_paths = _shortest_paths(transitions[0].source_state_id, [t for t in usable if is_public(t)])
    session_paths = _shortest_paths(login.target_state_id, usable) if login and login.target_state_id else {}

    def expand(steps: list[AutomationTransitionView]) -> list[AutomationTransitionView]:
        expanded: list[AutomationTransitionView] = []
        for step in steps:
            if step.action_type in fills:
                continue  # added once, right before the control that submits them
            if _submits_form(step):
                expanded.extend(fills_by_route.get(step.source_route, []))
            expanded.append(step)
        return expanded

    paths, covered, seen = [], set(), set()
    for tr in reversed(transitions):
        behaviour = (tr.source_route, tr.action_type, tr.target_element_id or tr.target_route, tr.target_route)
        if tr.transition_id in covered or behaviour in seen:
            continue
        seen.add(behaviour)
        if is_public(tr) or tr is login:
            # A public page with no recorded path can simply be opened directly
            steps = [*public_paths.get(tr.source_state_id, []), tr]
        else:
            if tr.source_state_id not in session_paths or login.source_state_id not in public_paths:
                logger.info(f"Left out a test for {tr.source_route}: no verified path to it from a login")
                continue
            steps = [*public_paths[login.source_state_id], login, *session_paths[tr.source_state_id], tr]
        path = expand(steps)
        if tr.action_type in fills and not any(t.transition_id == tr.transition_id for t in path):
            path.append(tr)
        covered.update(t.transition_id for t in path)
        paths.append(path)
    return paths
