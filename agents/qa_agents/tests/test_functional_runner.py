"""judge() decides each case from what its flows left behind; no browser needed to check it."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from qa_agents.functional.cases import TestCase
from qa_agents.functional.runner import BLOCKED, FAILED, INCONCLUSIVE, NOT_RUN, PASSED, judge, run_case


def _case(oracle, flows=('a',)):
    return TestCase(kind='feature', title='t', flows=list(flows), oracle=oracle, expected='e')


def _run(flow='a', verdict='worked', reply=('Done',), tone='', calls=(), page='/p', went_to='/p', typed=None, goal='Do it'):
    return {'flow': flow, 'verdict': verdict, 'reply': list(reply), 'tone': tone, 'calls': list(calls), 'page': page, 'went_to': went_to,
            'typed': typed or {}, 'goal': goal}


PAGE = SimpleNamespace(items=['B 2', 'A 1', 'C 3'], text='Hello')


def test_a_flow_that_works_passes_and_a_failed_setup_blocks_instead_of_failing():
    assert judge(_case({'last_worked': True}), [_run()], PAGE, PAGE, {})[0] == PASSED
    assert judge(_case({'last_worked': True}), [_run(verdict='did_not_work', reply=['Error'])], PAGE, PAGE, {}) == (FAILED, 'did not work: Error')
    blocked = judge(_case({'last_worked': True}, ('s', 'a')), [_run('s', 'did_not_work', goal='Sign in'), _run()], PAGE, PAGE, {})
    assert blocked[0] == BLOCKED and 'Sign in' in blocked[1], 'the feature is not to blame for its setup'
    assert judge(_case({'last_worked': True}, ('s', 'a')), [_run('s')], PAGE, PAGE, {})[0] == NOT_RUN


def test_refused_means_an_error_reply_or_nothing_taken_and_no_move():
    case = _case({'refused': True})
    assert judge(case, [_run(tone='error', reply=['Email is required'])], PAGE, PAGE, {}) == (PASSED, 'refused: Email is required')
    assert judge(case, [_run(tone='', calls=['POST /api/register 201'])], PAGE, PAGE, {})[0] == FAILED, 'the server took it'
    assert judge(case, [_run(tone='', went_to='/account')], PAGE, PAGE, {})[0] == FAILED, 'it moved on as if accepted'
    assert judge(case, [_run(tone='', reply=[])], PAGE, PAGE, {})[0] == INCONCLUSIVE, 'the site showed nothing either way: no evidence'
    assert judge(case, [_run(tone='', reply=['Please check the form'])], PAGE, PAGE, {})[0] == PASSED, 'it said something and took nothing'


def test_what_a_page_must_show_and_what_an_endpoint_must_answer():
    shows = _case({'shows_values_of': 'm'}, ('m', 'a'))
    made = _run('m', typed={'note': 'Bringing my apron', 'pw': '***'})
    assert judge(shows, [made, _run()], PAGE, SimpleNamespace(items=[], text='Your bookings: Bringing my apron'), {})[0] == PASSED
    assert judge(shows, [made, _run()], PAGE, SimpleNamespace(items=[], text='No bookings yet'), {})[0] == FAILED
    api = _case({'endpoint': 'POST /api/login', 'statuses': ['200', '401'], 'keys': ['message', 'user']})
    assert judge(api, [_run()], PAGE, PAGE, {'endpoint_calls': [(200, ['message', 'user'])]})[0] == PASSED
    assert judge(api, [_run()], PAGE, PAGE, {'endpoint_calls': [(500, ['error'])]}) == (FAILED, 'answered 500, where it answered 200, 401 before')
    assert judge(api, [_run()], PAGE, PAGE, {'endpoint_calls': [(200, ['message'])]}) == (FAILED, 'answered 200 without user')
    assert judge(api, [_run()], PAGE, PAGE, {'endpoint_calls': []})[0] == FAILED


def test_lists_sorts_tabs_reloads_and_repeats():
    changed = SimpleNamespace(items=['D 4'], text='Other')
    assert judge(_case({'list_changes': True}), [_run()], PAGE, changed, {})[0] == PASSED
    assert judge(_case({'list_changes': True}), [_run()], PAGE, PAGE, {}) == (FAILED, 'the list did not change')
    assert judge(_case({'content_changes': True}), [_run()], PAGE, changed, {})[0] == PASSED
    ordered = SimpleNamespace(items=['A 1', 'B 2', 'C 3'], text='')
    assert judge(_case({'list_ordered': True}), [_run()], PAGE, ordered, {})[0] == PASSED
    assert judge(_case({'list_ordered': True}), [_run()], PAGE, PAGE, {})[0] == INCONCLUSIVE, 'kept its order: may already be sorted that way'
    rows = SimpleNamespace(items=['Mon 18:00 Woodworking 6', 'Tue 10:00 Pottery 2', 'Wed 19:00 Joinery 4'], text='')
    by_seats = SimpleNamespace(items=['Mon 18:00 Woodworking 6', 'Wed 19:00 Joinery 4', 'Tue 10:00 Pottery 2'], text='')
    assert judge(_case({'list_ordered': True}), [_run()], rows, by_seats, {}) == (PASSED, 'reordered, in order by number 3 of each item'),         'sorted by seats left, the last number, not the time'
    assert judge(_case({'list_ordered': True}), [_run()], PAGE, SimpleNamespace(items=['C 3', 'A 1', 'B 2'], text=''), {})[0] == FAILED
    assert judge(_case({'reload_keeps': True}), [_run()], PAGE, PAGE, {'reload_lost': set()})[0] == PASSED
    assert judge(_case({'reload_keeps': True}), [_run()], PAGE, PAGE, {'reload_lost': {'local:basket'}}) == (FAILED, 'a reload lost local:basket')
    twice = _case({'repeat_answers': 'You already have that seat'}, ('a', 'a'))
    assert judge(twice, [_run(), _run(reply=['You already have that seat'])], PAGE, PAGE, {})[0] == PASSED
    assert judge(twice, [_run(), _run(reply=['Seat booked'])], PAGE, PAGE, {})[0] == FAILED
    still = SimpleNamespace(items=[], text='You already have that seat')
    assert judge(twice, [_run(), _run(reply=[])], PAGE, still, {})[0] == INCONCLUSIVE, 'the first answer still shown hides the second'
    assert judge(twice, [_run(), _run(reply=[])], PAGE, PAGE, {})[0] == FAILED, 'gone, and nothing said: the answer changed'


def test_too_little_evidence_is_inconclusive_never_a_bug():
    review = TestCase(kind='feature', title='t', flows=['a'], oracle={'last_worked': True}, expected='e', weight='review')
    assert judge(review, [_run(verdict='did_not_work')], PAGE, PAGE, {})[0] == INCONCLUSIVE, 'expected only from the LLM or one sighting'
    tiny = SimpleNamespace(items=['One'], text='x')
    assert judge(_case({'list_changes': True}), [_run()], tiny, tiny, {})[0] == INCONCLUSIVE, 'no list to judge'
    shows = _case({'shows_values_of': 'm'}, ('m', 'a'))
    assert judge(shows, [_run('m', typed={'n': 'Hi'}), _run()], PAGE, PAGE, {})[0] == INCONCLUSIVE, 'nothing distinctive was typed'


def test_the_environment_blocks_a_case_and_a_slow_one_is_not_run():
    case = _case({'last_worked': True})

    async def no_browser():
        raise RuntimeError('Failed to establish CDP connection to browser')

    blocked = asyncio.run(run_case(case, None, 'http://x/', no_browser))
    assert blocked.status == BLOCKED and 'CDP' in blocked.actual, 'a browser that will not start is not the fault of the site'
    closed = []

    class Stuck:
        async def run_flows(self, *args, **kwargs):
            await asyncio.sleep(10)

    async def slow_browser():
        async def close():
            closed.append(True)
        return Stuck(), None, close

    memory = SimpleNamespace(db=SimpleNamespace(execute=lambda *a: SimpleNamespace(fetchone=lambda: (0,))), website='site', flows=list)
    slow = asyncio.run(run_case(case, memory, 'http://x/', slow_browser, seconds=0.2))
    assert slow.status == NOT_RUN and closed == [True], 'stopped in time, and its browser closed'


def test_a_check_the_runner_could_not_judge_and_a_click_on_what_was_shown_are_inconclusive():
    refused = _case({'refused': True})
    assert judge(refused, [_run(verdict='unclear', tone='success', calls=['POST /api/register 201'])], PAGE, PAGE, {})[0] == INCONCLUSIVE
    tab = _case({'content_changes': True})
    assert judge(tab, [_run()], PAGE, PAGE, {'already_shown': 'Woodworking'}) == (INCONCLUSIVE, 'Woodworking was already shown, so nothing should change')
    api = _case({'endpoint': 'POST /api/register', 'statuses': ['201', '422'], 'keys': ['message', 'user']})
    assert judge(api, [_run()], PAGE, PAGE, {'endpoint_calls': [(422, ['message'])]})[0] == PASSED, 'an error answer is about the error'
    assert judge(api, [_run()], PAGE, PAGE, {'endpoint_calls': [(None, None)]})[0] == INCONCLUSIVE, 'called, but no answer yet: not a bug'


def test_what_breaks_on_the_site_itself_is_found_and_other_hosts_are_left_out():
    from qa_agents.functional.runner import site_errors
    page = SimpleNamespace(errors=['HTTP 500 http://127.0.0.1:5000/api/bookings', 'HTTP 404 http://cdn.example.net/ad.js', 'Uncaught error: x is undefined',
                                   'HTTP 401 http://127.0.0.1:5000/api/login', 'console.error: noisy', 'HTTP 404 http://127.0.0.1:5000/help'])
    assert site_errors([page], '127.0.0.1') == ['HTTP 500 http://127.0.0.1:5000/api/bookings', 'Uncaught error: x is undefined']
    assert 'HTTP 404 http://127.0.0.1:5000/help' in site_errors([page], '127.0.0.1', everything=True, page_url='http://127.0.0.1:5000/help'), 'a page check counts a missing page'
    assert 'HTTP 404 http://cdn.example.net/ad.js' not in site_errors([page], '127.0.0.1', everything=True), 'another host\'s file'


def test_a_page_case_opens_the_page_and_a_browser_that_failed_once_is_started_again():
    from qa_agents.functional.cases import TestCase as Case
    case = Case(kind='page', title='Page loads: /help', flows=[], oracle={'page_ok': True}, expected='e', url='http://127.0.0.1:5000/help')
    starts = []

    class Browser:
        async def open_url(self, url):
            self.url = url

        async def read_page(self):
            return SimpleNamespace(errors=['HTTP 404 http://127.0.0.1:5000/help'], items=[], text='Not found')

        async def current_url(self):
            return self.url

        async def settle(self):
            pass

    async def flaky():
        starts.append(True)
        if len(starts) == 1:
            raise RuntimeError('Failed to establish CDP connection to browser')

        async def close():
            pass
        return None, Browser(), close

    result = asyncio.run(run_case(case, None, 'http://127.0.0.1:5000/', flaky))
    assert len(starts) == 2 and result.status == FAILED and '404' in result.actual, 'started on the 2nd try, then found the missing page'


def test_a_check_refused_before_and_accepted_now_is_a_regression_and_a_missing_icon_breaks_no_page():
    from qa_agents.functional.runner import site_errors
    before = _case({'refused': True, 'refused_before': True})
    accepted_now = _run(verdict='unclear', tone='success', calls=['POST /api/register 201'])
    assert judge(before, [accepted_now], PAGE, PAGE, {})[0] == FAILED, 'refused when learned, taken now'
    assert judge(_case({'refused': True, 'refused_before': False}), [accepted_now], PAGE, PAGE, {})[0] == INCONCLUSIVE, 'accepted then too'
    page = SimpleNamespace(errors=['HTTP 404 http://127.0.0.1:5000/favicon.ico', 'HTTP 404 http://127.0.0.1:5000/help'])
    assert site_errors([page], '127.0.0.1', everything=True, page_url='http://127.0.0.1:5000/') == []
    assert site_errors([page], '127.0.0.1', everything=True, page_url='http://127.0.0.1:5000/help') == ['HTTP 404 http://127.0.0.1:5000/help']


def test_a_server_sorted_new_page_is_judged_by_its_order_and_a_list_that_only_loaded_is_not_a_change():
    sort = _case({'list_ordered': True})
    first = SimpleNamespace(items=['Hammer 12', 'Saw 30', 'Drill 55'], text='')
    z_to_a = SimpleNamespace(items=['Wrench 8', 'Vise 21', 'Tape 4'], text='')
    assert judge(sort, [_run()], first, z_to_a, {}) == (PASSED, 'a new set of items, in order by their text')
    mixed = SimpleNamespace(items=['Vise 21', 'Tape 4', 'Wrench 8'], text='')
    assert judge(sort, [_run()], first, mixed, {})[0] == INCONCLUSIVE, 'a new set in no readable order is no proof of a bug'
    loading = SimpleNamespace(items=[], text='')
    assert judge(_case({'list_changes': True}), [_run()], loading, first, {})[0] == INCONCLUSIVE, 'the page loading, not the next page'


def test_a_price_after_a_name_with_a_number_is_still_read_as_the_order_and_a_switched_off_pager_is_no_bug():
    sort = _case({'list_ordered': True})
    first = SimpleNamespace(items=['Sander $40.5', 'Drill 20V $90.1', 'Saw $12'], text='')
    high_to_low = SimpleNamespace(items=['Drill 20V $90.1', 'Sander $40.5', 'Saw $12'], text='')
    assert judge(sort, [_run()], first, high_to_low, {}) == (PASSED, 'reordered, in order by the last number of each item')
    pages = _case({'list_changes': True})
    assert judge(pages, [_run()], first, first, {'switched_off': 'Previous'})[0] == INCONCLUSIVE
    assert judge(pages, [_run()], first, first, {})[0] == FAILED


def test_a_page_behind_a_login_is_opened_after_signing_in_the_learned_way_and_one_that_still_sends_away_is_not_passed():
    from qa_agents.functional.cases import TestCase as Case
    sign_in = SimpleNamespace(id='in', page='/login', url='http://h/login', intent='normal', verdict='worked', status='done', times_done=1, steps=[{'component': 'pw'}])
    memory = SimpleNamespace(flows=lambda: [sign_in], node=lambda c: {'props': {'type': 'password'}} if c == 'pw' else {})

    class Browser:
        signed_in = False

        async def open_url(self, url):
            self.url = url if self.signed_in or url.endswith('/login') else 'http://h/login'

        async def current_url(self):
            return self.url

        async def settle(self):
            pass

        async def read_page(self):
            return SimpleNamespace(errors=[], items=[], text='')

    def factory(browser, agent):
        async def start():
            async def close():
                pass
            return agent, browser, close
        return start

    browser = Browser()

    class Agent:
        async def run_flows(self, ids, open_start=True):
            browser.signed_in = ids == ['in']

    case = Case(kind='page', title='Page loads: /staff', flows=[], oracle={'page_ok': True}, expected='e', url='http://h/staff')
    assert asyncio.run(run_case(case, memory, 'http://h/login', factory(browser, Agent()))).status == PASSED

    class NoSignIn:
        async def run_flows(self, ids, open_start=True):
            pass

    stuck = asyncio.run(run_case(case, memory, 'http://h/login', factory(Browser(), NoSignIn())))
    assert stuck.status == BLOCKED and '/login' in stuck.actual, 'never seen, so neither passed nor a bug'


def test_a_case_the_tool_breaks_on_is_not_run_and_does_not_stop_the_run():
    from qa_agents.functional.cases import TestCase as Case
    case = Case(kind='page', title='Page loads: /x', flows=[], oracle={'page_ok': True}, expected='e', url='http://h/x')

    class Browser:
        async def open_url(self, url):
            raise RuntimeError('JavaScript evaluation failed')

    async def start():
        async def close():
            pass
        return None, Browser(), close

    done = asyncio.run(run_case(case, None, 'http://h/', start))
    assert done.status == NOT_RUN and 'test tool failed' in done.actual


def test_the_sign_in_is_a_flow_that_sends_the_form_the_learning_agent_saw_sign_in_even_with_no_password_step():
    from qa_agents.learning_agent.learning_memory import sign_in_flow as _sign_in_flow
    flow = lambda id, steps, **extra: SimpleNamespace(**{'id': id, 'page': '/login', 'intent': 'normal', 'verdict': '', 'status': 'done', 'times_done': 1, 'steps': steps, **extra})
    other = flow('other', [{'component': 'help'}])
    user_only = flow('user', [{'component': 'user'}, {'component': 'go'}])
    not_run = flow('todo', [{'component': 'user'}, {'component': 'go'}], status='todo', times_done=0)
    memory = SimpleNamespace(flows=lambda: [other, not_run, user_only], node=lambda c: {'props': {'type': 'text'}},
                             test_data=SimpleNamespace(signs_in=lambda form: form == 'go'))
    assert _sign_in_flow(memory, '/login') is user_only
    assert _sign_in_flow(memory, '/elsewhere') is None
    # One replay that ended on a page asking for the password again doesn't stop it being the way to sign in
    user_only.verdict = 'did_not_work'
    assert _sign_in_flow(memory, '/login') is user_only
    worked = flow('worked', [{'component': 'user'}, {'component': 'go'}], verdict='worked')
    memory.flows = lambda: [user_only, worked]
    assert _sign_in_flow(memory, '/login') is worked, 'one that worked comes first'


def test_a_page_whose_address_was_learned_to_show_another_page_passes_when_it_shows_that_page():
    from qa_agents.functional.cases import TestCase as Case

    class Browser:
        async def open_url(self, url):
            self.url = 'http://h/admin/users' if url.endswith('/admin/module') else url

        async def current_url(self):
            return self.url

        async def settle(self):
            pass

        async def read_page(self):
            return SimpleNamespace(errors=[], items=[], text='')

    async def start():
        async def close():
            pass
        return None, Browser(), close

    memory = SimpleNamespace(flows=list, node=lambda c: {'props': {'redirects_to': '/admin/users'}} if c == 'page:/admin/module' else None)
    case = Case(kind='page', title='Page loads: /admin/module', flows=[], oracle={'page_ok': True}, expected='e', url='http://h/admin/module')
    assert asyncio.run(run_case(case, memory, 'http://h/', start)).status == PASSED
    memory.node = lambda c: None  # with nothing learned about it, being sent elsewhere is not passing
    assert asyncio.run(run_case(case, memory, 'http://h/', start)).status == BLOCKED


def test_an_address_that_answers_405_to_opening_it_takes_only_a_forms_data_and_is_no_broken_page():
    from qa_agents.functional.cases import TestCase as Case

    class Browser:
        async def open_url(self, url):
            self.url = url

        async def current_url(self):
            return self.url

        async def settle(self):
            pass

        async def read_page(self):
            return SimpleNamespace(errors=['HTTP 405 http://h/auth/verify'], items=[], text='Method Not Allowed')

    async def start():
        async def close():
            pass
        return None, Browser(), close

    case = Case(kind='page', title='Page loads: /auth/verify', flows=[], oracle={'page_ok': True}, expected='e', url='http://h/auth/verify')
    assert asyncio.run(run_case(case, None, 'http://h/', start)).status == INCONCLUSIVE


def test_a_flow_said_to_work_that_changed_nothing_is_no_pass():
    page = SimpleNamespace(url='http://x/p', items=['A 1'], text='Hello')
    moved = SimpleNamespace(url='http://x/p', items=['A 1', 'B 2'], text='Hello')
    assert judge(_case({'last_worked': True}), [_run(reply=())], page, page, {})[0] == INCONCLUSIVE
    assert judge(_case({'last_worked': True}), [_run(reply=())], page, moved, {})[0] == PASSED
    assert judge(_case({'last_worked': True}), [_run(reply=(), calls=['GET /api/x 200'])], page, page, {})[0] == PASSED
    assert judge(_case({'last_worked': True}), [_run(reply=())], page, page, {'already_shown': 'Tab 1'})[0] == PASSED
