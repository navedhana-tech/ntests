"""
The API tester on the bench's admin and chain servers, with the catalog the learner would have made: clean, every case passes
or can't be judged; with each API-only bug planted, a confirmed bug names it. The driver's gate is checked on its own.
"""

from __future__ import annotations

import asyncio
import json
import urllib.request
from http.cookiejar import CookieJar

import pytest

from qa_agents.drivers.api import ApiDriver
from qa_agents.exploration.safety import DomainPolicyConfig, ExplorationSafetyGate
from qa_agents.functional.api_tests import Sessions, draft, endpoints_from, leaks, run_all
from qa_agents.functional.triage import CONFIRMED
from qa_agents.learning_agent.tests.sector_sites import AdminSite, ChainSite, RunningSite

FORM = 'application/x-www-form-urlencoded'
STAFF = {'id': 'number', 'name': 'string', 'email': 'string', 'role': 'string', 'created_by': 'number'}
ADMIN_CATALOG = [
    {'method': 'POST', 'route': '/api/login', 'request': {'email': 'string', 'password': 'string'}, 'sent_as': FORM, 'sessions': {'out': 1},
     'response': {'message': 'string', 'user': {'id': 'number', 'email': 'string', 'role': 'string'}}, 'statuses': {'200': 1, '401': 1}},
    {'method': 'GET', 'route': '/api/staff', 'response': {'total': 'number', 'staff': [STAFF]}, 'statuses': {'200': 3}, 'sessions': {'in': 2, 'out': 1}},
    {'method': 'POST', 'route': '/api/staff', 'request': {'name': 'string', 'role': 'string', 'email': 'string'}, 'sent_as': FORM,
     'response': {'message': 'string', 'staff': STAFF}, 'statuses': {'201': 1, '422': 1}, 'sessions': {'in': 1}},
    {'method': 'PATCH', 'route': '/api/staff/{id}', 'request': {'name': 'string', 'role': 'string'}, 'sent_as': FORM,
     'response': {'message': 'string', 'staff': STAFF}, 'statuses': {'200': 1}, 'sessions': {'in': 1}},
]
ADMIN_OPERATIONS = [
    {'kind': 'sign-in', 'submit': {'request': 'POST /api/login'}, 'fields': []},
    {'kind': 'create', 'submit': {'request': 'POST /api/staff'}, 'fields': [
        {'component': 'component:input:name', 'name': 'Full name', 'required': True, 'maxlength': 40},
        {'component': 'component:input:email', 'name': 'Email', 'required': True}]},
]
BOOKING = {'id': 'number', 'workshop': 'string', 'note': 'string', 'user_id': 'number'}
CHAIN_CATALOG = [
    {'method': 'POST', 'route': '/api/register', 'request': {'email': 'string', 'password': 'string', 'name': 'string'}, 'sent_as': FORM,
     'response': {'message': 'string', 'user': {'id': 'number', 'email': 'string', 'name': 'string'}}, 'statuses': {'201': 1, '422': 1}, 'sessions': {'out': 1}},
    {'method': 'POST', 'route': '/api/login', 'request': {'email': 'string', 'password': 'string'}, 'sent_as': FORM, 'sessions': {'out': 1},
     'response': {'message': 'string', 'user': {'id': 'number', 'email': 'string', 'name': 'string'}}, 'statuses': {'200': 1}},
    {'method': 'POST', 'route': '/api/bookings', 'request': {'workshop': 'string', 'note': 'string'}, 'sent_as': FORM, 'sessions': {'in': 2},
     'response': {'message': 'string', 'bookings': [BOOKING]}, 'statuses': {'201': 2}},
    {'method': 'GET', 'route': '/api/bookings', 'response': {'message': 'string', 'bookings': [BOOKING]}, 'statuses': {'200': 2}, 'sessions': {'in': 2}},
    {'method': 'POST', 'route': '/api/reset', 'request': {'email': 'string'}, 'sent_as': FORM, 'response': {'message': 'string'},
     'statuses': {'200': 1}, 'sessions': {'out': 1}},
]
CHAIN_OPERATIONS = [
    {'kind': 'create', 'submit': {'request': 'POST /api/register'}, 'fields': [{'component': 'component:input:email', 'name': 'Email', 'required': True}]},
    {'kind': 'sign-in', 'submit': {'request': 'POST /api/login'}, 'fields': []},
]


def _gate() -> ExplorationSafetyGate:
    return ExplorationSafetyGate(DomainPolicyConfig(authorized_hostnames=['127.0.0.1'], allow_custom_ports=True, defer_ambiguous_submissions=False,
                                                    allow_credentials=True))


def _api_sign_in(url: str, login: tuple[str, str]):
    """Signing in through the API, as a test can: the browser's way needs a learned site."""
    async def sign_in():
        jar = CookieJar()
        body = f'email={login[0]}&password={login[1]}'.encode()
        urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar)).open(urllib.request.Request(url + 'api/login', data=body, method='POST'))
        return {'cookies': [{'name': c.name, 'value': c.value, 'domain': c.domain, 'path': c.path} for c in jar]}
    return sign_in


def _test(site, catalog, operations, login, bugs=()):
    site.bugs = set(bugs)
    running = RunningSite(site)
    url = running.start()
    try:
        endpoints = endpoints_from(catalog)
        cases = draft(endpoints, operations)
        sessions = Sessions(url, endpoints, _gate(), _api_sign_in(url, login), allow_writes=True)
        results, found = asyncio.run(run_all(cases, sessions))
    finally:
        running.stop()
    return cases, results, found


def test_the_driver_keeps_to_the_site_and_its_leave():
    site = RunningSite(AdminSite())
    url = site.start()
    try:
        reads_only = ApiDriver(url, _gate(), [])
        assert asyncio.run(reads_only.request('GET', 'https://elsewhere.test/api/x'))['status'] is None
        assert asyncio.run(reads_only.request('POST', '/api/staff', {'name': 'x'}))['refused'] == 'FORMS_NOT_ALLOWED'
        assert asyncio.run(reads_only.request('QUERY', '/api/staff', {'q': 'x'})).get('refused') is None, 'a safe read with a body'
        assert asyncio.run(reads_only.request('TRACE', '/api/staff'))['refused'] == 'ACTION_NOT_REVIEWED'
        assert asyncio.run(ApiDriver(url, _gate(), [], allow_writes=True).request('DELETE', '/api/staff/1'))['refused'] == 'DELETE_NOT_ALLOWED'
        listed = asyncio.run(reads_only.request('GET', '/api/staff'))
        assert listed['status'] == 200 and listed['json']['total'] == 3 and reads_only.signals()['network'][-1] is listed
    finally:
        site.stop()


def test_leaks_are_told_from_ordinary_answers():
    assert leaks('Traceback (most recent call last):\n  File "/srv/app.py", line 3') == ['a stack trace']
    assert leaks('{"detail": "SQLSTATE[23000]: Integrity constraint violation"}') == ['SQL text']
    assert leaks('{"message": "Select a role from the list where it applies"}') == []


def test_drafts_each_technique_and_nothing_for_delete():
    cases = draft(endpoints_from([*ADMIN_CATALOG, {'method': 'DELETE', 'route': '/api/staff/{id}', 'statuses': {'204': 1}}]), ADMIN_OPERATIONS)
    techniques = {c.technique for c in cases}
    assert techniques == {'contract', 'auth', 'required', 'types', 'boundary'}
    assert not any('DELETE' in c.title for c in cases)
    assert any(c.title == 'Contract: POST /api/staff then read back' for c in cases)
    assert {c.title for c in cases if c.technique == 'required'} == {'Required: POST /api/staff without name', 'Required: POST /api/staff without email'}
    assert draft(endpoints_from(ADMIN_CATALOG), ADMIN_OPERATIONS, allow_writes=False)[-1].oracle['api']['method'] not in ('POST', 'PATCH')


def test_an_openapi_file_adds_what_the_pages_never_showed():
    spec = {'openapi': '3.0.0', 'paths': {'/api/staff/{staffId}': {'patch': {
        'requestBody': {'content': {'application/json': {'schema': {'$ref': '#/components/schemas/Change'}}}},
        'responses': {'200': {'content': {'application/json': {'schema': {'type': 'object', 'properties': {'staff': {'type': 'object'}}}}}}}}}},
        'components': {'schemas': {'Change': {'type': 'object', 'required': ['name'], 'properties': {'name': {'type': 'string', 'maxLength': 40}}}}}}
    endpoint = next(e for e in endpoints_from(ADMIN_CATALOG, spec) if e['route'] == '/api/staff/{id}' and e['method'] == 'PATCH')
    assert endpoint['required'] == ['name'] and endpoint['limits'] == {'name': {'maxLength': 40}} and endpoint['declared']
    titles = {c.title for c in draft([endpoint, *endpoints_from(ADMIN_CATALOG)[:3]], ADMIN_OPERATIONS)}
    assert 'Boundary: PATCH /api/staff/{id} with name of 41 characters' in titles


@pytest.mark.parametrize('site,catalog,operations', [(AdminSite, ADMIN_CATALOG, ADMIN_OPERATIONS), (ChainSite, CHAIN_CATALOG, CHAIN_OPERATIONS)])
def test_a_clean_server_shows_no_bug(site, catalog, operations):
    cases, results, found = _test(site(), catalog, operations, site.DEMO)
    assert not found, [(b.title, b.actual) for b in found]
    assert sum(r.status == 'passed' for r in results) >= len(cases) - 2, [(r.title, r.status, r.actual) for r in results]


ADMIN_FOUND_BY = {
    'staff_wrong_type_500': lambda b: 'Server error 500' in b.title and '/api/staff' in b.title,
    'edit_not_persisted': lambda b: 'PATCH' in b.title and 'does not show' in b.actual,
    'staff_list_drops_role': lambda b: 'GET /api/staff' in b.title and 'role' in b.actual,
    'refusal_shows_sql': lambda b: 'SQL text' in b.title,
}
CHAIN_FOUND_BY = {
    'booking_wrong_type_500': lambda b: 'Server error 500' in b.title and '/api/bookings' in b.title,
    'register_error_trace': lambda b: 'stack trace' in b.title and '/api/register' in b.title,
    'bookings_read_without_sign_in': lambda b: b.kind == 'access' and 'GET /api/bookings' in b.title,
    'bookings_drop_workshop': lambda b: 'GET /api/bookings' in b.title and 'workshop' in b.actual,
}


@pytest.mark.parametrize('site,catalog,operations,found_by', [(AdminSite, ADMIN_CATALOG, ADMIN_OPERATIONS, ADMIN_FOUND_BY),
                                                              (ChainSite, CHAIN_CATALOG, CHAIN_OPERATIONS, CHAIN_FOUND_BY)])
def test_each_planted_api_bug_is_found_and_confirmed(site, catalog, operations, found_by):
    for bug, shows in found_by.items():
        _, _, found = _test(site(), catalog, operations, site.DEMO, [bug])
        assert any(shows(b) and b.status == CONFIRMED for b in found), (bug, json.dumps([(b.title, b.kind, b.status, b.actual) for b in found]))
        assert len(found) == 1, (bug, [b.title for b in found])
