"""Failed cases become one bug per cause."""

from __future__ import annotations

from qa_agents.functional.cases import TestCase
from qa_agents.functional.runner import CaseResult
from qa_agents.functional.triage import triage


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


def test_a_bug_shown_again_on_a_rerun_is_confirmed_and_one_that_passes_is_intermittent():
    import asyncio

    from qa_agents.functional.triage import CONFIRMED, INTERMITTENT, NOT_RERUN, confirm
    paging = _case('component', 'Changes the list: Go to page 2', '/workshops', 'c1')
    help_page = _case('page', 'Page loads: /help', '/help', 'c2')
    tabs = _case('component', 'Shows another tab: Pottery', '/workshops', 'c3')
    first = [_failed(paging, 'the list did not change'), _failed(help_page, 'it did not load cleanly: HTTP 404 http://x/help', errors=['HTTP 404 http://x/help']),
             _failed(tabs, 'the page shows the same as before')]
    bugs = triage(first, [paging, help_page, tabs])
    again = {'c1': _failed(paging, 'the list did not change'), 'c2': _failed(help_page, 'it loads cleanly', check_status='passed').model_copy(update={'status': 'passed'}),
             'c3': _failed(tabs, 'stopped after 300 seconds').model_copy(update={'status': 'not run'})}

    async def run_again(case):
        return again[case.id]

    asyncio.run(confirm(bugs, [paging, help_page, tabs], run_again))
    status = {b.cases[0]: (b.status, b.reproduced) for b in bugs}
    assert status['c1'] == (CONFIRMED, '2 of 2') and status['c2'] == (INTERMITTENT, '1 of 2') and status['c3'][0] == NOT_RERUN


def test_checks_one_endpoint_wrongly_takes_are_one_bug_and_a_duplicate_on_the_rerun_confirms_it():
    import asyncio

    from qa_agents.functional.triage import CONFIRMED, confirm
    note = _case('validation', 'Refuses: Book with an invalid note', '/book', 'c1')
    empty = _case('validation', 'Refuses: Book with no class', '/book', 'c2')
    register = _case('validation', 'Refuses: Register with no email', '/register', 'c3')
    first = [_failed(note, 'the site accepted what it refused before: Seat booked').model_copy(update={'network': ['POST /api/bookings 201']}),
             _failed(empty, 'the site accepted it: Seat booked').model_copy(update={'network': ['POST /api/bookings 201']}),
             _failed(register, 'the site accepted what it refused before: Account created').model_copy(update={'network': ['POST /api/register 201']})]
    bugs = triage(first, [note, empty, register])
    assert sorted((b.title, tuple(b.cases)) for b in bugs) == [('POST /api/bookings accepts what it should refuse', ('c1', 'c2')),
                                                              ('POST /api/register accepts what it should refuse', ('c3',))]
    duplicate = _failed(register, 'refused: That email is already registered', check_status='passed').model_copy(
        update={'status': 'passed', 'network': ['POST /api/register 409']})

    async def run_again(case):
        return duplicate if case.id == 'c3' else first[0]

    asyncio.run(confirm(bugs, [note, empty, register], run_again))
    register_bug = next(b for b in bugs if 'register' in b.title)
    assert register_bug.status == CONFIRMED and 'duplicate' in register_bug.reproduced, 'what the first run made is still there'


def test_an_answer_leaving_out_what_was_chosen_is_one_bug_whichever_day_was_chosen():
    days = [_case('feature', f'Works: See what {d} does', '/date', f'd{d}') for d in (6, 15, 30)]
    other = _case('feature', 'Works: Save a phone number', '/phone', 'p')
    left_out = "it said it worked, but its answer (Booked for) leaves out what was entered: 2026-12-{}"
    results = [_failed(c, left_out.format(c.id[1:])).model_copy(update={'network': ['GET /date 200', 'POST /api/book 200']}) for c in days]
    results.append(_failed(other, 'did not work: Could not save').model_copy(update={'network': ['POST /api/phone 400']}))
    bugs = triage(results, [*days, other])
    assert [(b.title, b.cases) for b in bugs] == [('POST /api/book answers without what was entered', ['d6', 'd15', 'd30']),
                                                  ('Works: Save a phone number: did not work: Could not save', ['p'])]
