"""
The checks a QA engineer runs on every form, planned by the agent itself so they don't depend on the LLM thinking of them:
each required field left empty, each field given a value of the wrong kind, and a wrong password on a sign-in form. All of it
comes from HTML's own attributes and from rules the site taught (understanding/field_rules.py), so it holds on any site, in any
domain or language. The LLM still proposes its own checks; these make sure the basic ones always run.
"""

from __future__ import annotations

from typing import Any

from browser_use.knowledge.memory_graph import component_id, component_name
from browser_use.learning_agent.browser_actions_kinds import _kind_of, action_kind
from browser_use.learning_agent.flow_verdict import ERROR, SHOWS_MESSAGE
from browser_use.learning_agent.llm_advisor import ProposedFlow

CHECK_IMPORTANCE = 3  # with the LLM's own ordinary flows: what a form refuses says as much about a site as what it accepts
MAX_EMPTY_CHECKS = 3  # per form, the first required fields; one empty field shows how the site says "required"
MAX_WRONG_KIND_CHECKS = 3
WRONG_PASSWORD = 'Wrong-Password-1'  # not a secret: it is meant not to work
# A value of the wrong kind for what a field holds, by HTML's own vocabulary or a rule the site taught
WRONG_FOR_KIND = {'email': 'not-an-email', 'tel': 'abc', 'numeric': 'abc', 'decimal': 'abc', 'number': 'abc', 'url': 'not a url'}
WRONG_FOR_RULE = {'numeric': 'abc', 'min_length': 'x', 'format': 'x', 'pattern': '~'}


def _required(field: dict[str, Any], rules: list[tuple[str, str]]) -> bool:
    attrs = field.get('attributes') or {}
    return 'required' in attrs or str(attrs.get('aria-required')).lower() == 'true' or any(rule == 'required' for rule, _ in rules)


def _wrong_value(field: dict[str, Any], rules: list[tuple[str, str]]) -> str | None:
    attrs = field.get('attributes') or {}
    if str(attrs.get('type') or '').lower() in ('date', 'time', 'datetime-local', 'month', 'week', 'color', 'range'):
        return None  # the browser's own picker won't take a wrong value
    wrong = WRONG_FOR_KIND.get(_kind_of(attrs))
    if wrong is None and (attrs.get('pattern') or attrs.get('minlength')):
        wrong = '~' if attrs.get('pattern') else 'x'
    return wrong or next((WRONG_FOR_RULE[rule] for rule, _ in rules if rule in WRONG_FOR_RULE), None)


def form_checks(button: dict[str, Any], fields: list[dict[str, Any]], rules_of: Any, can_sign_in: bool) -> list[ProposedFlow]:
    """The standard checks of one form. rules_of(field) gives what the site taught about a field in this form."""
    step = lambda control, value='': {'component': component_id(control), 'name': component_name(control), 'value': value}
    inputs = [f for f in fields if action_kind(f) == 'input']
    passwords = [f for f in inputs if str((f.get('attributes') or {}).get('type')).lower() == 'password']
    fillable = [f for f in fields if can_sign_in or f not in passwords]
    if not fillable:
        return []
    send = component_name(button)
    checks: list[ProposedFlow] = []
    required = [f for f in inputs if f in fillable and _required(f, rules_of(f))]
    for field in required[:MAX_EMPTY_CHECKS]:
        checks.append(ProposedFlow(f'Leave {component_name(field)} empty and use {send}', CHECK_IMPORTANCE,
                                   [*[step(f) for f in fillable if f is not field], step(button)], SHOWS_MESSAGE, 'negative', outcome=ERROR))
    wrong_kind = [(f, _wrong_value(f, rules_of(f))) for f in inputs if f in fillable and f not in passwords]
    for field, wrong in [(f, w) for f, w in wrong_kind if w][:MAX_WRONG_KIND_CHECKS]:
        checks.append(ProposedFlow(f'Enter a {component_name(field)} of the wrong kind and use {send}', CHECK_IMPORTANCE,
                                   [*[step(f, wrong if f is field else '') for f in fillable], step(button)], SHOWS_MESSAGE, 'negative', outcome=ERROR))
    # One password among a few fields is how a sign-in form looks in any language; a form that makes accounts usually asks twice
    if can_sign_in and len(passwords) == 1 and len(inputs) <= 3:
        checks.append(ProposedFlow(f'Use {send} with a wrong password', CHECK_IMPORTANCE,
                                   [*[step(f, WRONG_PASSWORD if f in passwords else '') for f in fillable], step(button)], SHOWS_MESSAGE, 'negative', outcome=ERROR))
    return checks
