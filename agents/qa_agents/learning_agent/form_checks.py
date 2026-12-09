"""
The checks a QA engineer runs on every form, planned by the agent itself so they don't depend on the LLM thinking of them:
each required field left empty, each field given a value of the wrong kind, and a wrong password on a sign-in form. All of it
comes from HTML's own attributes and from rules the site taught (understanding/field_rules.py), so it holds on any site, in any
domain or language. The LLM still proposes its own checks; these make sure the basic ones always run.
"""

from __future__ import annotations

from typing import Any

from qa_agents.knowledge.memory_graph import component_id, component_name
from qa_agents.learning_agent.browser_actions_kinds import WRONG_PASSWORD, _kind_of, action_kind  # noqa: F401  # kept here for its users
from qa_agents.learning_agent.flow_verdict import ERROR, SHOWS_MESSAGE
from qa_agents.learning_agent.llm_advisor import ProposedFlow
from qa_agents.learning_agent.sample_files import WRONG_FILE

CHECK_IMPORTANCE = 3  # with the LLM's own ordinary flows: what a form refuses says as much about a site as what it accepts
MAX_EMPTY_CHECKS = 3  # per form, the first required fields; one empty field shows how the site says "required"
MAX_WRONG_KIND_CHECKS = 3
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
    # 'x' breaks a least length of 2 or more only: "write something first" taught a length rule with no number, which is required
    breaks = lambda rule, arg: rule in WRONG_FOR_RULE and (rule != 'min_length' or (str(arg).isdigit() and int(arg) > 1))
    return wrong or next((WRONG_FOR_RULE[rule] for rule, arg in rules if breaks(rule, arg)), None)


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
        checks.append(ProposedFlow(f'Enter {wrong!r} in {component_name(field)} and use {send}', CHECK_IMPORTANCE,
                                   [*[step(f, wrong if f is field else '') for f in fillable], step(button)], SHOWS_MESSAGE, 'negative', outcome=ERROR))
    # A file field that names the types it takes must refuse others; the browser's picker hides them, the server must too
    files = [f for f in fields if f in fillable and str((f.get('attributes') or {}).get('type')).lower() == 'file' and (f.get('attributes') or {}).get('accept')]
    for field in files[:1]:
        checks.append(ProposedFlow(f'Upload {WRONG_FILE} in {component_name(field)} and use {send}', CHECK_IMPORTANCE,
                                   [*[step(f, WRONG_FILE if f is field else '') for f in fillable], step(button)], SHOWS_MESSAGE, 'negative', outcome=ERROR))
    # One password among a few fields is how a sign-in form looks in any language; a form that makes accounts usually asks twice
    if can_sign_in and len(passwords) == 1 and len(inputs) <= 3:
        checks.append(ProposedFlow(f'Use {send} with a wrong password', CHECK_IMPORTANCE,
                                   [*[step(f, WRONG_PASSWORD if f in passwords else '') for f in fillable], step(button)], SHOWS_MESSAGE, 'negative', outcome=ERROR))
    return checks
