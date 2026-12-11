"""
The API tester: cases drafted per endpoint, by technique, from the learned API catalog (and an OpenAPI file, when given), run
straight against the server through the API driver, so what the pages hide or check for the server is tried on the server:

    contract   the answer's status is one seen before, and it keeps every field seen before, nested ones included
    auth       an endpoint only ever used signed in, sent with no session: refused (401, 403, a redirect), or, for a read,
               the same answer a visitor gets anyway, as a public list gives
    required   a write without a field the site requires: refused with a 4xx, never taken, never a 5xx
    types      a write with a field of the wrong type (an object where text goes): refused with a 4xx, never a 5xx
    boundary   a value at its declared limit is taken; one past a limit the API itself declares is refused
    read-back  a write that was taken shows in the read of the same records (POST, then the GET that lists them)
    hygiene    on every answer: no 5xx, no stack trace or SQL text

Results are CaseResults and the cases TestCases, so the functional tester's triage and confirm apply unchanged.
"""

from __future__ import annotations

import json
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from qa_agents.functional.cases import ACCESS, CONFIRMABLE, REVIEW, VALIDATION, TestCase, Weight, key_paths, missing_paths
from qa_agents.functional.runner import BLOCKED, FAILED, INCONCLUSIVE, PASSED, CaseResult
from qa_agents.knowledge.memory_graph import page_type_of
from qa_agents.learning_agent.understanding.api_catalog import resource_of

API = 'api'
WRITES = ('POST', 'PUT', 'PATCH')
LEAKS = [
    ('a stack trace', re.compile(r'Traceback \(most recent call last\)|File "[^"]+", line \d+|\bat [\w.$<>]+\([\w$]+\.(java|kt|cs|scala):\d+\)'
                                 r'|\bat .+ \(.+\.[cm]?[jt]s:\d+:\d+\)|Exception in thread|System\.\w+Exception:|Fatal error: .+ on line \d+')),
    ('SQL text', re.compile(r'SQLSTATE|syntax error at or near|error in your SQL syntax|ORA-\d{5}|sqlite3\.\w*Error|SQLException|near "[^"]*": syntax error'
                            r'|(?-i:\bSELECT\b[^"]{1,80}\bFROM\b[^"]{1,80}\bWHERE\b)', re.IGNORECASE)),
]
UNIQUE = '{unique}'  # in a drafted value: replaced, when the case runs, by a token of that run, so a re-run makes no duplicate


def leaks(text: str) -> list[str]:
    """What an answer shows that only the server's insides should: a stack trace, SQL."""
    return [what for what, pattern in LEAKS if pattern.search(text or '')]


# ------------------------------------------------------------------------------------------------------------- endpoints

def endpoints_from(catalog: list[dict[str, Any]], openapi: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """The endpoints to test: the learned ones, and an OpenAPI file's, merged by method and route. The file adds what the
    pages never showed: fields it requires, limits, the answer it declares."""
    found = {(e['method'].upper(), _route(e['route'])): {**e, 'route': _route(e['route']), 'required': [], 'limits': {}, 'declared': False}
             for e in catalog}
    for endpoint in _openapi_endpoints(openapi or {}):
        key = (endpoint['method'], endpoint['route'])
        known = found.get(key)
        if known is None:
            found[key] = endpoint
            continue
        known['required'], known['limits'], known['declared'] = endpoint['required'], endpoint['limits'], True
        if endpoint['response'] is not None:
            known['response'] = endpoint['response']  # what the API says it answers is the contract, beyond what was seen
        known['request'] = known.get('request') or endpoint['request']
    return list(found.values())


def _route(path: str) -> str:
    return re.sub(r'\{[^}]+\}', '{id}', path)


def _openapi_endpoints(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """OpenAPI 3 (or Swagger 2) paths as endpoints, local $refs resolved."""
    def resolve(schema: Any, depth: int = 0) -> Any:
        if isinstance(schema, dict) and '$ref' in schema and depth < 10:
            target: Any = spec
            for part in str(schema['$ref']).lstrip('#/').split('/'):
                target = (target or {}).get(part) if isinstance(target, dict) else None
            return resolve(target or {}, depth + 1)
        return schema or {}

    def as_shape(schema: Any, depth: int = 0) -> Any:
        schema = resolve(schema)
        kind = schema.get('type') or ('object' if 'properties' in schema else 'array' if 'items' in schema else '')
        if depth > 8:
            return 'string'
        if kind == 'object':
            return {name: as_shape(inner, depth + 1) for name, inner in (schema.get('properties') or {}).items()}
        if kind == 'array':
            return [as_shape(schema.get('items') or {}, depth + 1)]
        return {'integer': 'number', 'number': 'number', 'boolean': 'boolean'}.get(kind, 'string')

    base = urlsplit(str(((spec.get('servers') or [{}])[0] or {}).get('url') or spec.get('basePath') or '')).path.rstrip('/')
    found = []
    for path, operations in (spec.get('paths') or {}).items():
        for method, operation in (operations or {}).items():
            if method.upper() not in ('GET', 'POST', 'PUT', 'PATCH', 'DELETE') or not isinstance(operation, dict):
                continue
            content = ((resolve(operation.get('requestBody')) or {}).get('content') or {})
            sent_as, body = next(iter(content.items()), ('application/json', {}))
            if not body:  # Swagger 2: the body is a parameter
                body = next(({'schema': p.get('schema')} for p in operation.get('parameters') or [] if p.get('in') == 'body'), {})
            schema = resolve(body.get('schema'))
            answers = operation.get('responses') or {}
            ok = next((resolve(answers[s]) for s in sorted(answers) if str(s).startswith('2')), None)
            answer = (next(iter((ok or {}).get('content', {}).values()), {}) or {}).get('schema') if ok else None
            answer = answer or (ok or {}).get('schema')
            found.append({
                'method': method.upper(), 'route': _route(base + path), 'request': as_shape(schema) if schema else None,
                'response': as_shape(answer) if answer else None, 'statuses': {str(s): 1 for s in answers if str(s)[:1] in '2345'},
                'called_by': [], 'sessions': {}, 'sent_as': sent_as, 'required': list(schema.get('required') or []),
                'limits': {name: {k: v for k, v in resolve(inner).items() if k in ('maxLength', 'minLength', 'maximum', 'minimum')}
                           for name, inner in (schema.get('properties') or {}).items()
                           if any(k in resolve(inner) for k in ('maxLength', 'minLength', 'maximum', 'minimum'))},
                'declared': True, 'secured': bool(operation.get('security', spec.get('security'))),
            })
    return found


def read_openapi(path: str | Path) -> dict[str, Any]:
    text = Path(path).read_text(encoding='utf-8')
    if str(path).lower().endswith(('.yaml', '.yml')):
        import yaml  # only for a YAML file
        return yaml.safe_load(text) or {}
    return json.loads(text)


# ---------------------------------------------------------------------------------------------------------------- values

def value_for(name: str, kind: Any, unique: str = UNIQUE) -> Any:
    """A value a person could type for this field, made up: an email of example.com, a password the usual rules take, text
    carrying the run's token so the read-back can find it."""
    lower = name.lower()
    if isinstance(kind, dict):
        return {k: value_for(k, v, unique) for k, v in kind.items()}
    if isinstance(kind, list):
        return [value_for(name, kind[0], unique)] if kind else []
    if 'number' in str(kind):
        return 1
    if 'boolean' in str(kind):
        return True
    if 'mail' in lower:
        return f'api.check.{unique}@example.com'
    if 'password' in lower or lower in ('pass', 'pwd'):
        return 'Api-check-pass-1'
    if lower.endswith(('_id', 'id')):
        return '1'
    return f'API check {unique}'


def _wrong(kind: Any) -> Any:
    """A value of the wrong type for a field: an object where text or a number goes, text where an object or a list goes."""
    if isinstance(kind, (dict, list)):
        return 'not-an-object'
    return 'not-a-number' if 'number' in str(kind) else {'unexpected': ['object']}


def _fill(value: Any, unique: str) -> Any:
    if isinstance(value, str):
        return value.replace(UNIQUE, unique)
    if isinstance(value, dict):
        return {k: _fill(v, unique) for k, v in value.items()}
    if isinstance(value, list):
        return [_fill(v, unique) for v in value]
    return value


# ---------------------------------------------------------------------------------------------------------------- drafting

def _fields_of(endpoint: dict[str, Any], operations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The fields the form sending this request declares, matched to the request's field names: required, limits."""
    request = endpoint.get('request')
    request = request if isinstance(request, dict) else {}
    found = []
    for op in operations:
        if op.get('submit', {}).get('request') != f"{endpoint['method']} {endpoint['route']}":
            continue
        for field in op.get('fields') or []:
            words = f"{field.get('component', '')} {field.get('name', '')}".lower()
            name = next((k for k in request if re.search(rf'(^|[^a-z]){re.escape(k.lower())}($|[^a-z])', words)), None)
            if name and all(f['key'] != name for f in found):
                found.append({**field, 'key': name})
    return found


def draft(endpoints: list[dict[str, Any]], operations: list[dict[str, Any]] | None = None, allow_writes: bool = True) -> list[TestCase]:
    """The cases for every endpoint, by technique. Writes only where forms may be sent; none for DELETE."""
    operations = operations or []
    signs_in = any(op.get('kind') == 'sign-in' for op in operations) or any((e.get('sessions') or {}).get('in') for e in endpoints)
    reads = {resource_of(e['route']): e for e in endpoints if e['method'] == 'GET' and '{id}' not in e['route']}
    creates = {resource_of(e['route']): e for e in endpoints if e['method'] == 'POST' and '{id}' not in e['route']}
    password_routes = {e['route'] for e in endpoints if isinstance(e.get('request'), dict) and any('password' in k.lower() for k in e['request'])}
    cases: list[TestCase] = []
    make = lambda create: {'method': 'POST', 'route': create['route'], 'sent_as': create.get('sent_as') or 'application/json',
                           'body': {k: value_for(k, v) for k, v in (create.get('request') or {}).items()}}

    def add(kind: str, title: str, spec: dict[str, Any], expected: str, endpoint: dict[str, Any], weight: Weight = CONFIRMABLE) -> None:
        cases.append(TestCase(kind=kind, title=title, flows=[], oracle={API: spec}, expected=expected, evidence=[f"api:{endpoint['method']} {endpoint['route']}"],
                              weight=weight, pages=[endpoint['route']], technique=spec['technique']))

    for e in endpoints:
        method, route, request = e['method'], e['route'], e.get('request') or {}
        name = f'{method} {route}'
        if method == 'DELETE' or (method in WRITES and not allow_writes):
            continue
        sessions = e.get('sessions') or {}
        signed_in = bool(sessions.get('in')) or bool(e.get('secured'))
        resource = resource_of(route)
        body = {k: value_for(k, v) for k, v in request.items()}
        base = {'method': method, 'route': route, 'body': body, 'sent_as': e.get('sent_as') or 'application/json', 'signed_in': signed_in}
        if '{id}' in route:
            base['ids_from'] = f"GET {reads[resource]['route']}" if resource in reads else ''
            if resource in creates and allow_writes and method != 'GET':
                base['setup'] = make(creates[resource])  # a record of the test's own to change, never one already there
        if '{id}' in route and not base.get('ids_from') and not base.get('setup'):
            continue  # no way to know an id
        paths = [p for p in key_paths(e.get('response')) if not p.endswith('[]')]
        seen = sorted(s for s in (e.get('statuses') or {}) if s.startswith('2'))
        takes_password = route in password_routes
        # contract (and, for a write, its read-back): a write that needs a password the agent can't make up only has to stay up
        spec = {**base, 'technique': 'contract', 'expect': 'seen' if method in ('GET', 'QUERY') else 'taken', 'statuses': seen, 'paths': paths}
        if method in WRITES and resource in reads and not takes_password:
            spec['read_back'] = f"GET {reads[resource]['route']}"
        if takes_password:
            spec['expect'] = 'up'
        if method == 'GET' and resource in creates and allow_writes and signed_in:
            spec['setup'] = make(creates[resource])  # a list of one's own records comes back empty without one, and shows no fields
        add(API, f"Contract: {name}" + (' then read back' if 'read_back' in spec else ''), spec,
            f"{name} answers {', '.join(seen) or 'with success'} and keeps its fields ({', '.join(paths[:6]) or 'none seen'})"
            + (f", and {spec['read_back']} shows what was sent" if 'read_back' in spec else ''), e)
        # auth: only ever seen signed in, on a site with sign-in
        if signs_in and sessions.get('in') and not sessions.get('out') and not takes_password:
            auth = {**base, 'technique': 'auth', 'expect': 'refused_signed_out'}
            if method == 'GET' and resource in creates and allow_writes:
                auth['setup'] = make(creates[resource])  # something of this session's own to read, so a leak shows
            add(ACCESS, f'No session: {name} sent signed out', auth,
                f'{name} with no session is refused (401, 403 or a redirect to sign in){", or answers what anyone may see" if method == "GET" else ""}',
                e, REVIEW if not e.get('secured') and method == 'GET' else CONFIRMABLE)
        if method not in WRITES or not request:
            continue
        fields = _fields_of(e, operations)
        required = list(dict.fromkeys([*e.get('required', []), *(f['key'] for f in fields if f.get('required'))]))
        for key in required:
            if key in request:
                add(VALIDATION, f'Required: {name} without {key}', {**base, 'technique': 'required', 'expect': 'refused',
                    'body': {k: v for k, v in body.items() if k != key}}, f'{name} without {key} is refused with a 4xx, never taken or a 5xx', e)
        for key, kind in request.items():
            add(VALIDATION, f'Types: {name} with {key} of the wrong type', {**base, 'technique': 'types', 'expect': 'refused',
                'body': {**body, key: _wrong(kind)}, 'sent_as': 'application/json'},
                f'{name} with {key} of the wrong type is refused with a 4xx, never a 5xx', e)
        limits = {f['key']: {'maxLength': f['maxlength']} for f in fields if str(f.get('maxlength') or '').isdigit()}
        for key, limit in {**limits, **(e.get('limits') or {})}.items():
            longest = int(limit.get('maxLength') or 0)
            if key not in request or not longest or takes_password:
                continue
            add(VALIDATION, f'Boundary: {name} with {key} of {longest} characters', {**base, 'technique': 'boundary', 'expect': 'taken',
                'body': {**body, key: _padded(longest)}}, f'{name} takes {key} at its limit of {longest} characters', e)
            if e.get('declared') and key in (e.get('limits') or {}):
                add(VALIDATION, f'Boundary: {name} with {key} of {longest + 1} characters', {**base, 'technique': 'boundary', 'expect': 'refused',
                    'body': {**body, key: _padded(longest + 1)}}, f'{name} refuses {key} one past its declared limit of {longest}', e)
    for number, case in enumerate(cases, 1):
        case.id = f'API-{number:03d}'
    return cases


def _padded(length: int) -> str:
    """Text of exactly this length once the run's 12-character token is in, carrying the token where it fits."""
    return f'API {UNIQUE} ' + 'x' * (length - 17) if length >= 17 else 'x' * length


# ---------------------------------------------------------------------------------------------------------------- running

Session = Callable[[bool], Awaitable[Any]]  # signed_in -> an ApiDriver with or without the session


async def run_api_case(case: TestCase, session: Session, attempt: int = 1, number: int = 0) -> CaseResult:
    """One case on a driver of its own: what it sends, what came back, and the verdict, with every answer's hygiene checked."""
    began = time.monotonic()
    spec = case.oracle[API]
    unique = secrets.token_hex(6)
    steps: list[str] = []
    network: list[str] = []
    errors: list[str] = []
    walls: list[str] = []

    def result(status: str, actual: str, check: str = '') -> CaseResult:
        broke = list(errors)
        if walls and status in (FAILED, INCONCLUSIVE):
            # Turned away before the site saw it: a gap to close with the client (allow the test's address), not a verdict
            actual, status = f'not tested: {walls[0]}; the site needs to let the tests through (an allowed address or a test key) | {actual}', BLOCKED
        if broke and status in (PASSED, FAILED):
            actual, status = f"the site broke: {'; '.join(broke)} | {actual}", FAILED
        return CaseResult(case_id=case.id, title=case.title, kind=case.kind, weight=case.weight, status=status, expected=case.expected,
                          expected_from=case.evidence, actual=actual[:600], steps=steps, network=network, seconds=round(time.monotonic() - began, 2),
                          session=number, attempt=attempt, check_status=check, site_errors=broke)

    driver = await session(bool(spec.get('signed_in')))
    if driver is None:
        return result(BLOCKED, 'could not sign in for this case: no learned sign-in worked')

    async def send(method: str, path: str, body: Any = None, sent_as: str = 'application/json', signed_out: bool = False, token: str = unique) -> dict[str, Any]:
        body = _fill(body, token) if body is not None else None
        call = await driver.request(method, path, body, sent_as, signed_out)
        status = call.get('status')
        steps.append(f"{method} {path}{' with no session' if signed_out else ''}" + (f' sending {json.dumps(body)[:200]}' if body else '')
                     + f' -> {status if status is not None else call.get("refused") or "no answer"}')
        if call.get('walled'):
            walls.append(call['walled'])
        if status is not None:
            network.append(f"{method} {urlsplit(call['url']).path} {status}")
            if status >= 500 and not call.get('walled'):
                errors.append(f"HTTP {status} {call['url']}")
            for what in leaks(call.get('answer', '')):
                errors.append(f"Leak: {what} in the answer to {method} {page_type_of(urlsplit(call['url']).path)}")
        return call

    method, route = spec['method'], spec['route']
    path = route
    if spec.get('setup'):
        # its own token: a change must show its own values, not the ones the record was made with
        made = await send(spec['setup']['method'], spec['setup']['route'], spec['setup']['body'], spec['setup']['sent_as'], token=secrets.token_hex(6))
        if made.get('status') is None:
            return result(BLOCKED, f"could not make a record first: {made.get('refused') or made.get('answer')}")
        made_id = _an_id(made.get('json'))
        if '{id}' in path and made_id is not None:
            path = path.replace('{id}', str(made_id))
    if '{id}' in path and spec.get('ids_from'):
        listed = await send('GET', spec['ids_from'].split(' ', 1)[1])
        found = _an_id(listed.get('json'))
        if found is None:
            return result(INCONCLUSIVE, f"no record to try it on: {spec['ids_from']} listed none")
        path = path.replace('{id}', str(found))
    if '{id}' in path:
        return result(INCONCLUSIVE, 'no record to try it on')

    body = spec.get('body') if method in WRITES else None
    if spec['technique'] == 'auth':
        inside = await send('GET', path) if method == 'GET' else None
        outside = await send(method, path, body, spec['sent_as'], signed_out=True)
        if outside.get('status') is None:
            return result(BLOCKED, f"not sent: {outside.get('refused') or outside.get('answer')}")
        status = outside['status']
        if not 200 <= status < 300:
            return result(PASSED, f'refused with no session: {status}', 'passed')
        if inside is not None and inside.get('status') == status and inside.get('answer') == outside.get('answer'):
            return result(PASSED, f'answered {status} with no session, the same as signed in: it shows what anyone may see', 'passed')
        return result(FAILED, f"answered {status} with no session{', with other data than signed in' if inside is not None else ''}: "
                      f"{outside.get('answer', '')[:200]}", 'failed')

    call = await send(method, path, body, spec['sent_as'])
    status = call.get('status')
    if status is None:
        return result(BLOCKED, f"not sent: {call.get('refused') or call.get('answer')}")
    answer = call.get('answer', '')[:200]
    expect = spec['expect']
    if expect == 'refused':
        if 400 <= status < 500:
            return result(PASSED, f'refused: {status} {answer}', 'passed')
        if status < 300:
            return result(FAILED, f'accepted: {status} {answer}', 'failed')
        return result(FAILED if status >= 500 else INCONCLUSIVE, f'answered {status}: {answer}', 'failed' if status >= 500 else '')
    if status >= 500:
        return result(FAILED, f'answered {status}: {answer}', 'failed')
    if expect == 'up':
        return result(PASSED, f'answered {status}', 'passed')
    if not 200 <= status < 300:
        if spec.get('signed_in') and status in (401, 403):
            return result(INCONCLUSIVE, f'answered {status} though signed in: the session may have ended')
        if expect == 'seen' and spec.get('statuses') and str(status) not in spec['statuses']:
            return result(FAILED, f"answered {status}, where it answered {', '.join(spec['statuses'])} before: {answer}", 'failed')
        why = 'refused the made-up values' if method in WRITES else 'answered'
        return result(INCONCLUSIVE, f'{why}: {status} {answer}')
    lacking = missing_paths(spec.get('paths') or [], key_paths(call.get('json')))
    if lacking:
        return result(FAILED, f"answered {status} without {', '.join(lacking[:6])}", 'failed')
    if spec.get('read_back'):
        sent = [v for v in _strings(_fill(body, unique)) if unique in v]
        back = await send('GET', spec['read_back'].split(' ', 1)[1])
        if back.get('status') is None or not 200 <= back['status'] < 300:
            return result(INCONCLUSIVE, f"took it ({status}), but {spec['read_back']} answered {back.get('status')}")
        missing = [v for v in sent if v not in back.get('answer', '') and json.dumps(v)[1:-1] not in back.get('answer', '')]
        if sent and missing:
            return result(FAILED, f"took it ({status}), but {spec['read_back']} does not show {missing[0]!r}", 'failed')
        return result(PASSED, f"took it ({status}) and {spec['read_back']} shows it", 'passed')
    return result(PASSED, f"answered {status}" + (f" with {len(spec.get('paths') or [])} fields as before" if spec.get('paths') else ''), 'passed')


def _an_id(value: Any) -> Any:
    """The id of the first record in an answer: its own, a nested object's, or a list's first item's."""
    if isinstance(value, dict):
        for key in ('id', '_id', 'uuid'):
            if isinstance(value.get(key), (int, str)):
                return value[key]
        for inner in value.values():
            if (found := _an_id(inner)) is not None:
                return found
    if isinstance(value, list):
        for inner in value:
            if (found := _an_id(inner)) is not None:
                return found
    return None


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []



class Sessions:
    """Gives each case a driver of its own: signed out, or with the session one sign-in made, shared by the run's cases.
    sign_in() makes that session, once, as {'cookies': [...]}, or None when no sign-in worked; fresh() is a run that signs
    in anew, for re-running a case in a clean session."""

    def __init__(self, url: str, endpoints: list[dict[str, Any]], gate: Any, sign_in: Callable[[], Awaitable[dict[str, Any] | None]] | None,
                 allow_writes: bool = False, allow_delete: bool = False, headers: dict[str, str] | None = None):
        self.url, self.endpoints, self.gate, self.sign_in = url, endpoints, gate, sign_in
        self.allow_writes, self.allow_delete, self.headers = allow_writes, allow_delete, dict(headers or {})
        self.state: dict[str, Any] | None = None
        self.signed = False

    async def __call__(self, signed_in: bool) -> Any:
        from qa_agents.drivers.api import ApiDriver
        driver = ApiDriver(self.url, self.gate, self.endpoints, self.allow_writes, self.allow_delete, self.headers)
        if not signed_in:
            return driver
        if not self.signed:
            self.signed = True
            self.state = await self.sign_in() if self.sign_in else None
        if self.state is None and not any(k.lower() in ('authorization', 'cookie') for k in self.headers):
            return None
        driver.load_state(self.state)
        return driver

    def fresh(self) -> Sessions:
        return Sessions(self.url, self.endpoints, self.gate, self.sign_in, self.allow_writes, self.allow_delete, self.headers)


def browser_sign_in(package: Any, factory: Any) -> Callable[[], Awaitable[dict[str, Any] | None]]:
    """Signing in as the learning agent learned to: its sign-in flow, after what that flow needs (an account made first), run in a
    browser of the functional runner's; the browser's cookies are the session."""
    from qa_agents.functional.cases import _best_normal, _Knowledge

    async def sign_in() -> dict[str, Any] | None:
        k = _Knowledge(package)
        op = next((o for o in k.operations if o.get('kind') == 'sign-in' and _best_normal(k, o)), None)
        if op is None:
            return None
        flow = _best_normal(k, op)
        agent, browser, close = await factory()
        try:
            await agent.run_flows([*k.setup_for(flow), flow])
            state = await browser.storage_state()
        finally:
            await close()
        return state if state and state.get('cookies') else None
    return sign_in


async def run_all(cases: list[TestCase], sessions: Sessions, confirm_bugs: bool = True, on_result: Any = None) -> tuple[list[CaseResult], list[Any]]:
    """Every case, then the bugs they show, each one's shortest case re-run in a clean session to confirm it."""
    from qa_agents.functional.triage import confirm, triage
    results = []
    for number, case in enumerate(cases, 1):
        result = await run_api_case(case, sessions, number=number)
        results.append(result)
        if on_result:
            on_result(case, result)
    bugs = triage(results, cases)
    if bugs and confirm_bugs:
        clean = sessions.fresh()
        await confirm(bugs, cases, lambda case: run_api_case(case, clean, attempt=2, number=len(results) + 1))
    return results, bugs
