"""
The site's operations, as a tester names them: "sign in", "create employee", "search leave". Built by code from what the agent
saw, with no LLM. An operation is a form and what it does: its fields and what each must hold (from the field's HTML and from
what the site refused), the request it sends, what success looked like, where the result can be read back, and what must run
first. Test cases are designed from these (functional/cases.py), so the tester checks what a form must do, not only what it did.

    for op in operations(memory): print(op['kind'], op['name'], [f['name'] for f in op['fields']])
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from qa_agents.learning_agent.browser_actions_kinds import action_kind
from qa_agents.learning_agent.understanding.api_catalog import resource_of

SIGN_IN, CREATE, UPDATE, DELETE, SEARCH, SUBMIT = 'sign-in', 'create', 'update', 'delete', 'search', 'submit'
WRITE_KIND = {'POST': CREATE, 'PUT': UPDATE, 'PATCH': UPDATE, 'DELETE': DELETE}
CONSTRAINTS = ('required', 'maxlength', 'minlength', 'min', 'max', 'pattern')


def _as_control(props: dict[str, Any]) -> dict[str, Any]:
    return {'tag_name': props.get('tag'), 'role': props.get('role'), 'attributes': {'type': props.get('type')}}


def _ok(call: str) -> bool:
    return call.rsplit(' ', 1)[-1].startswith('2')


def operations(memory: Any) -> list[dict[str, Any]]:
    """One operation per control that sends fields, from every flow ending on it."""
    by_target: dict[str, list[Any]] = {}
    for flow in memory.flows():
        if flow.steps and flow.steps[-1].get('component'):
            by_target.setdefault(flow.steps[-1]['component'], []).append(flow)
    runs_of: dict[str, list[dict[str, Any]]] = {}
    for observation in memory.observations._rows():
        runs_of.setdefault(observation['flow'], []).append(observation)
    data_flow = memory.observations.data_flow()
    found = []
    for button, flows in by_target.items():
        fields = _fields(memory, button, flows)
        if not fields:
            continue
        normal = [f for f in flows if f.intent == 'normal']
        worked = [o for f in normal for o in runs_of.get(f.id, []) if o['verdict'] == 'worked']
        writes = Counter(c.rsplit(' ', 1)[0] for o in worked for c in o['calls'] if _ok(c))
        request = writes.most_common(1)[0][0] if writes else ''
        method, route = request.split(' ', 1) if request else ('', '')
        has_password = any(f['type'] == 'password' for f in fields)
        if has_password and not memory.test_data.creates_accounts(button):
            kind = SIGN_IN
        elif method:
            kind = WRITE_KIND.get(method.upper(), SUBMIT)
        elif has_password:
            kind = CREATE  # a sign-up whose request wasn't seen
        else:
            kind = SEARCH if worked else SUBMIT
        entity = resource_of(route) if route else ''
        best = max(normal, key=lambda f: (f.verdict == 'worked', f.times_done), default=None)
        needs = sorted(memory.state.of(best.id).requires) if best else []
        goal_of = {f.id: f.goal for f in memory.flows()}
        found.append({
            'id': button,
            'name': memory.node(button)['name'] if memory.node(button) else button,
            'page': flows[0].page,
            'url': flows[0].url,
            'kind': kind,
            'entity': entity,
            'fields': fields,
            'submit': {'control': button, 'request': request},
            'success': {
                'statuses': sorted({c.rsplit(' ', 1)[-1] for o in worked for c in o['calls'] if _ok(c)}),
                'replies': [r for r, _ in Counter(r for o in worked for r in o['reply'][:1]).most_common(2)],
                'went_to': Counter(o['went_to'] for o in worked).most_common(1)[0][0] if worked else '',
            },
            'shows_in': _shows_in(memory, entity, [f['component'] for f in fields], data_flow),
            'needs': needs + [goal_of.get(n, n) for n in (memory.needs_of(best.id) if best else [])],
            'flows': {'normal': [f.id for f in normal], 'checks': [f.id for f in flows if f.intent == 'negative']},
            'times_worked': len(worked),
        })
    return found


def _fields(memory: Any, button: str, flows: list[Any]) -> list[dict[str, Any]]:
    """Every field any flow on this control filled, in the order the flows use them, with what its HTML and the site said."""
    seen: dict[str, dict[str, Any]] = {}
    for flow in sorted(flows, key=lambda f: -len(f.steps)):
        for step in flow.steps[:-1]:
            component = step.get('component')
            node = memory.node(component) if component else None
            if node is None or component in seen or action_kind(_as_control(node['props'])) == 'click':
                continue
            props = node['props']
            rules = memory.field_rules.of(component, button)
            html = {k: props[k] for k in CONSTRAINTS if props.get(k) is not None}
            seen[component] = {
                'component': component, 'name': node['name'], 'type': props.get('type') or props.get('tag') or '',
                **{k: props.get(k) for k in CONSTRAINTS},
                'required': bool(props.get('required')) or any(rule == 'required' for rule, _ in rules),
                'rules': [list(r) for r in rules],
                # where each fact came from, so a test's expected result names its source
                'from': {'html': sorted(html), 'site': sorted({rule for rule, _ in rules})},
            }
    return list(seen.values())


def _shows_in(memory: Any, entity: str, fields: list[str], data_flow: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Where the result can be read back: pages that load the same entity from the API, and pages seen showing what was typed."""
    places = []
    if entity:
        for endpoint in memory.api.endpoints():
            if endpoint['method'] == 'GET' and resource_of(endpoint['route']) == entity:
                pages = [c.removeprefix('page load: ') for c in endpoint['called_by'] if c.startswith('page load: ')]
                places.append({'endpoint': f"GET {endpoint['route']}", 'pages': pages})
    shown = sorted({row['to_page'] for row in data_flow if row['field'] in fields})
    if shown:
        places.append({'endpoint': '', 'pages': shown})
    return places
