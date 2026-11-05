"""Failed cases become one bug per cause."""

from __future__ import annotations

from browser_use.agents.functional.cases import TestCase
from browser_use.agents.functional.runner import CaseResult
from browser_use.agents.functional.triage import triage


def _case(kind, title, page, case_id):
    return TestCase(id=case_id, kind=kind, title=title, flows=['f'], oracle={}, expected='e', pages=[page])


def _failed(case, actual, check_status='failed', errors=(), steps=('Do it',)):
    return CaseResult(case_id=case.id, title=case.title, kind=case.kind, weight='confirmable', status='failed', expected='e', actual=actual,
                      check_status=check_status, site_errors=list(errors), steps=list(steps))


def test_one_cause_is_one_bug_however_many_cases_it_broke():
    script = 'Uncaught error: Uncaught ReferenceError: showOpeningHours is not defined'
    sort = _case('component', 'Sorts: Seats left', '/workshops', 'c1')
    paging = _case('component', 'Changes the list: Go to page 2', '/workshops', 'c2')
    reset = _case('feature', 'Works: Reset password', '/reset', 'c3')
    reset_flow = _case('workflow', 'Workflow: Register -> Reset', '/register', 'c4')
    results = [
        _failed(sort, f'the site broke: {script} | reordered', check_status='passed', errors=[script]),
        _failed(paging, f'the site broke: {script} | the list did not change', errors=[script]),
        _failed(reset, 'the site broke: HTTP 500 http://127.0.0.1:5001/api/reset | did not work', errors=['HTTP 500 http://127.0.0.1:5001/api/reset'], steps=['Reset']),
        _failed(reset_flow, 'the site broke: HTTP 500 http://127.0.0.1:5002/api/reset | did not work', errors=['HTTP 500 http://127.0.0.1:5002/api/reset'],
                steps=['Register', 'Reset']),
    ]
    bugs = triage(results, [sort, paging, reset, reset_flow])
    assert [(b.title, b.severity, b.cases) for b in bugs] == [
        ('Server error 500 from /api/reset', 'critical', ['c3', 'c4']),  # a different port each run is the same fault
        ('JavaScript error: ReferenceError: showOpeningHours is not defined', 'high', ['c1', 'c2']),
        ('Changes the list: Go to page 2: the list did not change', 'medium', ['c2']),  # a script error explains no list
    ]
    assert bugs[0].steps == ['Reset'] and [b.id for b in bugs] == ['BUG-001', 'BUG-002', 'BUG-003'], 'the shortest way to show it'
