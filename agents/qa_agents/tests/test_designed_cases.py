"""Cases designed from the operation model, so a bug the site had from the first visit still fails: the server's own checks
reached past the browser's, a form sent with values that fit, an answer's nested fields, a write tried signed out, and a
read-back only where records are listed."""

from __future__ import annotations

from qa_agents.functional.cases import TestCase, build_cases, key_paths, missing_paths
from qa_agents.functional.runner import BLOCKED, FAILED, INCONCLUSIVE, PASSED, _against_oracle, emptied
from qa_agents.knowledge.memory_graph import component_id
from qa_agents.learning_agent.knowledge import KnowledgePackage, export
from qa_agents.learning_agent.learning_memory import LearningMemory

REGISTER = [{'tag_name': 'input', 'ax_name': 'Full name', 'attributes': {'id': 'name', 'type': 'text'}, 'scope': 'create account'},
            {'tag_name': 'input', 'ax_name': 'Email', 'attributes': {'id': 'email', 'type': 'email'}, 'scope': 'create account'},
            {'tag_name': 'input', 'ax_name': 'Password', 'attributes': {'id': 'password', 'type': 'password'}, 'scope': 'create account'},
            {'tag_name': 'button', 'ax_name': 'Create account', 'attributes': {'id': 'create', 'type': 'submit'}}]
SIGN_IN = [{'tag_name': 'input', 'ax_name': 'Email', 'attributes': {'id': 'email', 'type': 'email'}, 'scope': 'sign in'},
           {'tag_name': 'input', 'ax_name': 'Password', 'attributes': {'id': 'password', 'type': 'password'}, 'scope': 'sign in'},
           {'tag_name': 'button', 'ax_name': 'Sign in', 'attributes': {'id': 'signin', 'type': 'submit'}}]
NAME, EMAIL, PASSWORD, CREATE = (component_id(c) for c in REGISTER)
SIGN_EMAIL, SIGN_PASSWORD, SIGN = (component_id(c) for c in SIGN_IN)


def _flow(memory, url, goal, ids, intent='normal'):
    memory.add_flow(url, goal, 4, [{'component': c, 'name': c.split(':')[-1], 'value': ''} for c in ids], 'llm', '', intent)
    return next(f for f in memory.flows() if f.goal == goal)


def _ran(memory, flow, typed, calls, verdict='worked'):
    memory.finish_flow(flow, 'done', 'ok', verdict=verdict)
    memory.observations.record(flow, typed, set(), set(), flow.page, [], '', calls, verdict, None)


BOOK = [{'tag_name': 'input', 'ax_name': 'Note', 'attributes': {'id': 'note', 'type': 'text'}, 'scope': 'book seat'},
        {'tag_name': 'button', 'ax_name': 'Book seat', 'attributes': {'id': 'book', 'type': 'submit'}}]


def _accounts_site(tmp_path, email_refused=True, booking=None, met_itself=False, bookings_shown=''):
    """Sign up and sign in. Only the server says what sign-up needs: no field is marked required in the HTML. With booking,
    a seat booked signed in (facts before it), its answer as given."""
    memory = LearningMemory(tmp_path, 'site')
    if booking is not None:
        memory.see_page('http://x/book', 'Book a seat', BOOK)
        book = _flow(memory, 'http://x/book', 'Book a seat', [component_id(c) for c in BOOK])
        memory.finish_flow(book, 'done', 'ok', verdict='worked')
        memory.observations.record(book, {component_id(BOOK[0]): 'Window seat'}, {'cookie:session', 'signed_in'}, set(), '/book', ['Seat booked'],
                                   'success', ['POST /api/bookings 201'], 'worked', None)
        memory.api.record('POST', '/api/bookings', {'note': 'x'}, booking, 201, component_id(BOOK[1]))
        if bookings_shown:  # 'on load' or 'on demand', in reply to the page's own button
            show = {'tag_name': 'button', 'ax_name': 'Show my bookings', 'attributes': {'id': 'show'}}
            memory.see_page('http://x/bookings', 'My bookings', [show])
            if bookings_shown == 'on demand':
                memory.finish_flow(_flow(memory, 'http://x/bookings', 'Show my bookings', [component_id(show)]), 'done', 'ok', verdict='worked')
                memory.observations.record(next(f for f in memory.flows() if f.goal == 'Show my bookings'), {}, set(), set(), '/bookings',
                                           ['Your bookings: Window seat'], 'success', [], 'worked', None)
            memory.observations.follow_values('/bookings', 'Your bookings: Window seat')
    memory.see_page('http://x/register', 'Create an account', REGISTER)
    memory.see_page('http://x/signin', 'Sign in', SIGN_IN)
    memory.test_data.mark_creating(CREATE)
    register = _flow(memory, 'http://x/register', 'Register a new account', [NAME, EMAIL, PASSWORD, CREATE])
    _ran(memory, register, {NAME: 'Asha Rao', EMAIL: 'asha@example.com', PASSWORD: 'secret-pass'}, ['POST /api/register 201'])
    if met_itself:  # sent the same email again later: 409, so its last verdict is a failure
        _ran(memory, register, {NAME: 'Asha Rao', EMAIL: 'asha@example.com', PASSWORD: 'secret-pass'}, ['POST /api/register 409'], 'did_not_work')
    no_email = _flow(memory, 'http://x/register', 'Register without the email', [NAME, PASSWORD, CREATE], 'negative')
    _ran(memory, no_email, {NAME: 'Asha Rao', PASSWORD: 'secret-pass'}, ['POST /api/register 422' if email_refused else 'POST /api/register 201'], 'unclear')
    no_name = _flow(memory, 'http://x/register', 'Register without the name', [EMAIL, PASSWORD, CREATE], 'negative')
    _ran(memory, no_name, {EMAIL: 'bo@example.com', PASSWORD: 'secret-pass'}, ['POST /api/register 201'], 'unclear')
    sign_in = _flow(memory, 'http://x/signin', 'Sign in', [SIGN_EMAIL, SIGN_PASSWORD, SIGN])
    _ran(memory, sign_in, {SIGN_EMAIL: 'asha@example.com', SIGN_PASSWORD: 'secret-pass'}, ['POST /api/login 200'])
    memory.observations.follow_values('/signin', 'Signed in as asha@example.com')  # the email typed there, said back
    package = KnowledgePackage(export(memory, tmp_path / 'knowledge'))
    memory.close()
    return package


def test_a_field_the_server_refused_the_form_without_is_required(tmp_path):
    register = next(op for op in _accounts_site(tmp_path).read('behaviour/operations.json') if op['name'] == 'Create account')
    fields = {f['name']: f for f in register['fields']}
    assert fields['Email']['required'] and fields['Email']['from']['refused'] == ['required'], 'left out alone, answered 422'
    assert fields['Password']['required'] and 'sign_in' in fields['Password']['from'], 'the sign-in form asks for it'
    assert not fields['Full name']['required'], 'left out alone, and the account was still made'


def test_what_sign_in_asks_for_is_required_even_when_the_site_took_it_empty(tmp_path):
    """Learned with the bug already there: the site made an account with no email. Signing in still asks for one."""
    register = next(op for op in _accounts_site(tmp_path, email_refused=False).read('behaviour/operations.json') if op['name'] == 'Create account')
    email = next(f for f in register['fields'] if f['name'] == 'Email')
    assert email['required'] and email['from'].get('sign_in') == ['required'] and 'refused' not in email['from']


def test_a_required_field_gets_a_case_that_sends_the_request_itself(tmp_path):
    cases = {c.title: c for c in build_cases(_accounts_site(tmp_path))}
    server = cases['Required on the server: Create account sent with Email empty']
    assert server.kind == 'validation' and server.oracle == {'resend_without': {'request': 'POST /api/register', 'field': EMAIL}}
    assert 'refusing the form without it' in server.expected
    assert 'Required on the server: Create account sent with Full name empty' not in cases, 'the site took it without a name'
    assert 'Required: Leave Email empty and use Create account' in cases, 'and through the form, as a person would'


def test_a_form_that_worked_once_keeps_its_cases_after_meeting_what_it_made(tmp_path):
    titles = [c.title for c in build_cases(_accounts_site(tmp_path, met_itself=True))]
    assert 'Required on the server: Create account sent with Email empty' in titles
    assert not [t for t in titles if t.startswith('Answers: Create account')], 'it worked, so it has its Works case'


def test_a_form_that_never_worked_still_must_not_break_the_server(tmp_path):
    """A reset only works for an account that exists: no run worked, so no "Works:" case. Sent anyway, a 500 is a bug."""
    memory = LearningMemory(tmp_path, 'site')
    reset_form = [{'tag_name': 'input', 'ax_name': 'Email', 'attributes': {'id': 'email', 'type': 'email'}, 'scope': 'reset password'},
                  {'tag_name': 'button', 'ax_name': 'Reset password', 'attributes': {'id': 'reset', 'type': 'submit'}}]
    memory.see_page('http://x/reset', 'Forgot your password?', reset_form)
    reset = _flow(memory, 'http://x/reset', 'Submit a valid email to reset the password', [component_id(c) for c in reset_form])
    _ran(memory, reset, {component_id(reset_form[0]): 'nobody@example.com'}, ['POST /api/reset 404'], 'did_not_work')
    cases = build_cases(KnowledgePackage(export(memory, tmp_path / 'knowledge')))
    memory.close()
    answers = next(c for c in cases if c.title == 'Answers: Reset password with values that fit')
    assert answers.oracle == {'answers': True} and answers.flows == [reset.id] and answers.weight == 'confirmable'
    assert not any(c.title.startswith('Works:') for c in cases)
    last = {'flow': reset.id, 'verdict': 'did_not_work', 'reply': ['No account'], 'tone': 'error', 'typed': {}, 'went_to': '', 'page': ''}
    judged = lambda calls: _against_oracle(answers, [{**last, 'calls': calls}], {**last, 'calls': calls}, None, None, {})
    assert judged(['POST /api/reset 404'])[0] == PASSED, 'refused, but answered: no server error'
    assert judged(['POST /api/reset 500'])[0] == FAILED
    assert judged([])[0] == INCONCLUSIVE, "the browser's own check may have stopped it"


def test_an_answer_is_compared_field_by_field_inside_it_too():
    learned = key_paths({'message': 'string', 'user': {'id': 'number', 'email': 'string'}, 'bookings': [{'id': 'number', 'note': 'string'}]})
    assert learned == ['bookings', 'bookings[].id', 'bookings[].note', 'message', 'user', 'user.email', 'user.id']
    assert missing_paths(learned, key_paths({'message': 'Signed in', 'bookings': [{'id': 1, 'note': 'x'}]})) == ['user', 'user.email', 'user.id']
    assert missing_paths(learned, key_paths({'message': 'ok', 'user': {'id': 1, 'email': 'a@b.c'}, 'bookings': []})) == [], 'an empty list hides nothing'
    assert missing_paths(key_paths({'bookings': []}), key_paths({'bookings': [{'id': 1}]})) == [], 'learned empty, so nothing inside was known'
    case = TestCase(kind='api', title='t', flows=['a'], oracle={'endpoint': 'POST /api/login', 'statuses': ['200'], 'keys': key_paths({'message': 's', 'user': {'id': 'n'}})}, expected='')
    run = {'flow': 'a', 'verdict': 'worked', 'reply': [], 'tone': '', 'typed': {}, 'calls': [], 'went_to': '', 'page': ''}
    status, actual = _against_oracle(case, [run], run, None, None, {'endpoint_calls': [(200, key_paths({'message': 'Signed in', 'token': 'x'}))]})
    assert status == FAILED and actual == 'answered 200 without user, user.id', 'the user it signed in is gone from the answer'


def test_a_write_whose_records_name_their_owner_is_tried_signed_out(tmp_path):
    cases = build_cases(_accounts_site(tmp_path, booking={'message': 'Seat booked', 'bookings': [{'id': 1, 'note': 'x', 'user_id': 1}]}))
    signed_out = [c for c in cases if c.title.startswith('Signed out:')]
    assert [c.title for c in signed_out] == ['Signed out: Book seat without signing in'], 'signing up is for visitors: it has a password field'
    assert signed_out[0].oracle == {'resend_signed_out': {'request': 'POST /api/bookings'}} and signed_out[0].weight == 'confirmable'
    assert 'bookings[].user_id' in signed_out[0].expected and len(signed_out[0].flows) >= 1


def test_a_write_only_ever_done_signed_in_asks_for_review_when_nothing_names_an_owner(tmp_path):
    case = next(c for c in build_cases(_accounts_site(tmp_path, booking={'message': 'Seat booked'})) if c.title.startswith('Signed out:'))
    assert case.weight == 'review' and 'only ever done signed in' in case.expected


def test_a_write_sent_again_with_no_session_must_be_refused():
    case = TestCase(kind='access', title='t', flows=['a'], oracle={'resend_signed_out': {'request': 'POST /api/bookings'}}, expected='')
    run = {'flow': 'a', 'verdict': 'worked', 'reply': [], 'tone': '', 'typed': {}, 'calls': [], 'went_to': '', 'page': ''}
    verdict = lambda status: _against_oracle(case, [run], run, None, None, {'resent': {'status': status, 'answer': ''}})[0]
    assert [verdict(s) for s in (401, 403, 0, 201, 500, None)] == [PASSED, PASSED, PASSED, FAILED, FAILED, INCONCLUSIVE]
    assert _against_oracle(case, [run], {**run, 'verdict': 'did not work'}, None, None, {})[0] == BLOCKED


def test_a_sign_in_page_saying_the_email_back_is_no_place_to_read_an_account_back(tmp_path):
    package = _accounts_site(tmp_path)
    register = next(op for op in package.read('behaviour/operations.json') if op['name'] == 'Create account')
    assert '/signin' not in [p for place in register['shows_in'] for p in place['pages']], 'seen there only as typed into its own form'
    assert not [c for c in build_cases(package) if c.title.startswith('Saved and shown')], 'and no other place lists accounts'


def test_a_requirement_says_what_an_answer_must_hold_when_the_site_never_sent_it(tmp_path):
    """Learned with the bug already there: sign-in never answered with the user, so "as before" can't miss it. A person can say it must."""
    memory = LearningMemory(tmp_path, 'site')
    memory.see_page('http://x/signin', 'Sign in', SIGN_IN)
    sign_in = _flow(memory, 'http://x/signin', 'Sign in', [SIGN_EMAIL, SIGN_PASSWORD, SIGN])
    for _ in range(2):
        _ran(memory, sign_in, {SIGN_EMAIL: 'asha@example.com', SIGN_PASSWORD: 'secret-pass'}, ['POST /api/login 200'])
        memory.api.record('POST', '/api/login', {'email': 'x'}, {'message': 'Signed in'}, 200, SIGN)
    package = KnowledgePackage(export(memory, tmp_path / 'knowledge'))
    memory.close()
    plain = next(c for c in build_cases(package) if c.kind == 'api')
    assert plain.oracle['keys'] == ['message']
    stated = next(c for c in build_cases(package, requirements={'api': {'POST /api/login': {'has': ['user.id', 'user.email']}}}) if c.kind == 'api')
    assert stated.oracle['keys'] == ['message', 'user.email', 'user.id'] and 'by the requirements' in stated.expected
    run = {'flow': sign_in.id, 'verdict': 'worked', 'reply': [], 'tone': '', 'typed': {}, 'calls': [], 'went_to': '', 'page': ''}
    status, actual = _against_oracle(stated, [run], run, None, None, {'endpoint_calls': [(200, key_paths({'message': 'Signed in'}))]})
    assert status == FAILED and actual == 'answered 200 without user.email, user.id'


def test_a_request_body_is_sent_again_with_one_field_empty_and_other_emails_new():
    body, key = emptied('name=Asha&email=asha%2Bt1%40example.com&password=secret-pass', 'application/x-www-form-urlencoded', 'secret-pass', 'ab12')
    assert key == 'password' and body == 'name=Asha&email=asha%2Bab12%40example.com&password=', 'a taken email would be refused for that'
    body, key = emptied('{"email": "asha@example.com", "age": 30}', 'application/json', 'asha@example.com', 'ab12')
    assert key == 'email' and body == '{"email": "", "age": 30}'
    assert emptied('email=a%40b.c', '', 'nobody', 'ab12') is None, 'no field held what was typed'


def test_the_server_must_refuse_the_request_with_the_field_empty():
    case = TestCase(kind='validation', title='t', flows=['a'], oracle={'resend_without': {'request': 'POST /api/register', 'field': EMAIL}}, expected='')
    last = {'flow': 'a', 'verdict': 'worked', 'reply': ['Account created'], 'tone': 'success', 'typed': {}, 'calls': [], 'went_to': '', 'page': ''}
    judged = lambda resent, run=last: _against_oracle(case, [run], run, None, None, {'resent': resent})
    assert judged({'status': 422, 'key': 'email'})[0] == PASSED
    status, actual = judged({'status': 201, 'key': 'email'})
    assert status == FAILED and 'accepted it: 201' in actual and 'email empty' in actual
    assert judged({'status': 500, 'key': 'email'})[0] == FAILED
    taken = judged({'status': 409, 'key': 'email', 'answer': '{"message": "That email is already registered"}'})
    assert taken[0] == FAILED and 'took email empty before' in taken[1], 'an empty email is taken: an account was made with none'
    assert judged({'status': 409, 'key': 'email', 'answer': '{"message": "That username is taken"}'})[0] == INCONCLUSIVE
    assert judged({'why': 'the form did not send it'})[0] == INCONCLUSIVE
    assert judged({'status': 0, 'key': 'email'})[0] == INCONCLUSIVE, 'a redirect may lead to success or back to the form'
    assert judged({'status': 201, 'key': 'email'}, {**last, 'verdict': 'did_not_work'})[0] == BLOCKED, 'no request to send again'


def test_a_case_whose_flow_was_refused_for_want_of_a_session_signs_in_first(tmp_path):
    """An app whose pages open for anyone but whose API answers 401 until signed in: no page sends the browser to sign in."""
    from qa_agents.functional.runner import _sign_in_first
    _accounts_site(tmp_path, booking={'message': 'Seat booked'})
    memory = LearningMemory(tmp_path, 'site')
    flow = {f.goal: f.id for f in memory.flows()}
    case = lambda *flows, fresh=False: TestCase(kind='feature', title='t', flows=list(flows), oracle={}, expected='', fresh_session=fresh)
    memory.state.learn(flow['Book a seat'], 'did_not_work', set(), set(), refused_unauthorised=True)
    assert _sign_in_first(case(flow['Book a seat']), memory) == flow['Sign in'], 'sign-up makes accounts: it is no way in'
    assert _sign_in_first(case(flow['Book a seat'], fresh=True), memory) == '', 'meant to start signed out'
    assert _sign_in_first(case(flow['Sign in'], flow['Book a seat']), memory) == '', 'it signs in itself'
    memory.state.learn(flow['Book a seat'], 'did_not_work', {'signed_in'}, set())  # failed signed in, for another reason, more than once
    memory.state.learn(flow['Book a seat'], 'did_not_work', {'signed_in'}, set())
    assert memory.state.of(flow['Book a seat']).requires == [], 'the learned need is gone'
    book = next(f for f in memory.flows() if f.id == flow['Book a seat'])
    memory.observations.record(book, {}, set(), set(), '/book', ['Please sign in first'], 'error', ['POST /api/bookings 401'], 'did_not_work', None)
    assert _sign_in_first(case(flow['Book a seat']), memory) == flow['Sign in'], 'the 401 it got stays seen'
    check = _flow(memory, 'http://x/book', 'Use Book seat with nothing filled in', [component_id(BOOK[1])], 'negative')
    assert _sign_in_first(case(check.id), memory) == flow['Sign in'], 'a designed check of the same button needs it too'
    memory.close()


def test_a_page_showing_a_record_only_in_reply_to_its_own_button_is_no_place_to_read_it_back_on_load(tmp_path):
    shown = lambda how: [c.title for c in build_cases(_accounts_site(tmp_path / how.replace(' ', '_'), booking={'message': 'Seat booked'}, bookings_shown=how))]
    assert 'Saved and shown: Book seat reads back on /bookings' in shown('on load')
    assert not [t for t in shown('on demand') if t.startswith('Saved and shown: Book seat')], 'the page shows it after its button only'


def test_a_flow_only_ever_done_signed_in_signs_in_first_though_never_refused(tmp_path):
    """The agent signed in before it first booked, so no 401 was ever seen: a case runs it as it was seen to work."""
    from qa_agents.functional.runner import _sign_in_first
    _accounts_site(tmp_path, booking={'message': 'Seat booked'})  # booked with the session's facts before it
    memory = LearningMemory(tmp_path, 'site')
    book = next(f.id for f in memory.flows() if f.goal == 'Book a seat')
    sign_in = next(f.id for f in memory.flows() if f.goal == 'Sign in')
    assert _sign_in_first(TestCase(kind='feature', title='t', flows=[book], oracle={}, expected=''), memory) == sign_in
    memory.close()


def test_following_a_link_is_no_refusal_check(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    link = 'component:a:sign in:/signin'
    memory.add_flow('http://x/', 'Attempt to log in', 2, [{'component': link, 'name': 'Sign in', 'value': ''}], 'llm', '', 'negative')
    memory.finish_flow(memory.flows()[0], 'done', 'stayed', verdict='worked')
    package = KnowledgePackage(export(memory, tmp_path / 'knowledge'))
    memory.close()
    assert not [c for c in build_cases(package) if c.title.startswith('Refuses:')]
