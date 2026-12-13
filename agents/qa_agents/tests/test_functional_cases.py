"""The functional testing agent's cases come from what the learning agent knows, each with what it depends on and an oracle."""

from __future__ import annotations

from qa_agents.functional.cases import ACCESS, API, COMPONENT, CONFIRMABLE, FEATURE, REVIEW, VALIDATION, WORKFLOW, build_cases
from qa_agents.learning_agent.knowledge import KnowledgePackage, export
from qa_agents.learning_agent.learning_memory import LearningMemory
from qa_agents.learning_agent.understanding.experiments import REPEAT


def _flow(memory, goal, steps, intent='normal', verdict='worked', importance=4, source='llm'):
    memory.add_flow('http://x/', goal, importance, [{'component': c, 'name': n, 'value': ''} for c, n in steps], source, '', intent)
    flow = next(f for f in memory.flows() if f.goal == goal)
    if verdict:
        memory.finish_flow(flow, 'done', 'ok', verdict=verdict)
    return next(f for f in memory.flows() if f.goal == goal)


def _ran(memory, flow, typed, calls, verdict='worked', reply=()):
    observation_id = memory.observations.record(flow, typed, set(), set(), '/', list(reply), '', calls, verdict, None)
    memory.dependencies.learn(memory.observations.get(observation_id))


def _site(tmp_path):
    """A workshop site's knowledge: sign up, sign in with that account, book a seat (needs the session), and more."""
    memory = LearningMemory(tmp_path, 'site')
    memory.see_page('http://x/workshops', 'Workshops', [{'tag_name': 'a', 'ax_name': '2', 'attributes': {'href': '/workshops/2'}}])
    memory.widgets.see('http://x/workshops', [{'kind': 'pagination', 'name': 'pages', 'members': ['1', '2'], 'current': '1'}], [])
    register = _flow(memory, 'Create an account', [('reg_email', 'Email'), ('component:button:register', 'Create account')])
    sign_in = _flow(memory, 'Sign in', [('email', 'Email'), ('component:button:sign in', 'Sign in')], importance=5)
    book = _flow(memory, 'Book a seat', [('note', 'Note'), ('component:button:book', 'Book seat')], importance=5)
    _flow(memory, 'Use Book seat with nothing filled in', [('component:button:book', 'Book seat')], intent='negative', source='structure')
    accepted = _flow(memory, 'Leave Email empty and use Create account', [('reg_name', 'Name'), ('component:button:register', 'Create account')],
                     intent='negative', verdict='did_not_work', source='structure')
    page_two = _flow(memory, 'Go to page 2 of the list', [('component:a:2:/workshops/{id}', '2')], verdict='', source='structure')
    page_one = _flow(memory, 'See what 1 does', [('component:a:1:/workshops', '1')], verdict='', source='structure')
    memory.db.execute('UPDATE learned_flows SET page = ? WHERE id IN (?, ?)', ('/workshops', page_two.id, page_one.id))
    memory.db.commit()
    for _ in range(2):
        _ran(memory, register, {'reg_email': 'me@example.com'}, ['POST /api/register 201'])
        _ran(memory, sign_in, {'email': 'me@example.com'}, ['POST /api/login 200'])
        _ran(memory, book, {'note': 'Hello'}, ['POST /api/bookings 201'], reply=['Seat booked'])
        memory.api.record('POST', '/api/login', {'email': 'x'}, {'message': 'ok', 'user': {'id': 1}}, 200, 'component:button:sign in')
    memory.state.learn(sign_in.id, 'worked', set(), {'cookie:session', 'signed_in'})
    for before in (set(), {'cookie:session', 'signed_in'}):  # failed without the session, worked with it, twice
        memory.state.learn(book.id, 'did_not_work', set(), set())
        memory.state.learn(book.id, 'worked', before | {'cookie:session', 'signed_in'}, before | {'cookie:session', 'signed_in', 'accepted:POST /api/bookings'})
    memory.add_flow('http://x/', 'Go back to the list', 4, [{'component': None, 'name': 'go_back', 'action': 'go_back'}], 'llm')
    back = next(f for f in memory.flows() if f.goal == 'Go back to the list')
    for _ in range(2):  # only ever done signed in: the browser's own Back asks the site nothing, so nothing can refuse it
        memory.state.learn(back.id, 'did_not_work', set(), set())
        memory.state.learn(back.id, 'worked', {'cookie:session', 'signed_in'}, {'cookie:session', 'signed_in'})
    memory.data_checks.record(accepted.id, 'refuses', False, 'accepted what it should refuse: Leave Email empty')
    memory.experiments.record(REPEAT, book, 'worked')
    _ran(memory, book, {'note': 'Hello'}, ['POST /api/bookings 201'], reply=['You already have that seat'])
    memory.journeys.build()
    package = KnowledgePackage(export(memory, tmp_path / 'knowledge'))
    goals = {f.id: f.goal for f in memory.flows()}
    memory.close()
    return package, goals


def test_every_kind_of_knowledge_gives_its_cases(tmp_path):
    package, goals = _site(tmp_path)
    cases = build_cases(package)
    by_title = {c.title: c for c in cases}
    assert {c.kind for c in cases} >= {WORKFLOW, FEATURE, VALIDATION, ACCESS, API, COMPONENT}
    book = by_title['Works: Book a seat']
    assert [goals[f] for f in book.flows] == ['Create an account', 'Sign in', 'Book a seat'], 'what it depends on runs first'
    assert book.oracle == {'last_worked': True} and book.weight == CONFIRMABLE
    access = [c for c in cases if c.kind == ACCESS]
    assert [goals[c.flows[-1]] for c in access] == ['Book a seat'] and access[0].fresh_session, 'sign-in never "needs" the session it makes'
    assert {c.title for c in cases if c.kind == VALIDATION} == {'Refuses: Use Book seat with nothing filled in',
                                                              'Refuses: Leave Email empty and use Create account'}, 'an accepted check is run again to confirm it'
    api = next(c for c in cases if c.kind == API)
    assert api.oracle == {'endpoint': 'POST /api/login', 'statuses': ['200'], 'keys': ['message', 'user', 'user.id']}
    assert sorted(c.title for c in cases if c.kind == COMPONENT) == [
        'Changes the list: Go to page 2 of the list',
        'Changes the list: See what 1 does',
    ], 'which page is shown is checked when the case runs'
    paging = next(c for c in cases if c.kind == COMPONENT)
    assert paging.oracle == {'list_changes': True} and paging.weight == CONFIRMABLE, 'holds on any site, so it can confirm a bug'
    twice = by_title['Twice in a row: Book a seat']
    assert twice.oracle == {'repeat_answers': 'You already have that seat'}


def test_a_feature_gets_only_its_cases_with_their_setup(tmp_path):
    package, goals = _site(tmp_path)
    booking = build_cases(package, 'booking a seat')
    assert booking and all('seat' in (c.title + goals[c.flows[-1]]).lower() for c in booking)
    assert all(goals[c.flows[-1]] != 'Sign in' for c in booking), 'signing in is set up for booking, not tested as booking'
    assert build_cases(package, 'checkout') == [], 'nothing known about it, so nothing to test'
    assert next(c for c in booking if c.kind == FEATURE).flows[0] in goals, 'cases name flows the package holds'
    assert all(c.weight in (CONFIRMABLE, REVIEW) for c in booking)


def test_the_cases_are_drafted_as_a_specification_and_results_fill_it_in(tmp_path):
    from qa_agents.functional.report import write_report
    from qa_agents.functional.runner import CaseResult

    package, _goals = _site(tmp_path)
    cases = build_cases(package)
    draft = write_report(cases, package, tmp_path / 'test_cases.html', 'http://x/').read_text(encoding='utf-8')
    assert 'Test case specification' in draft and draft.count('class="case"') == len(cases) and 'not run yet' in draft
    book = next(c for c in cases if c.title == 'Works: Book a seat')
    assert 'Done first: Create an account' in draft and 'Click &#34;Book seat&#34;' in draft, 'preconditions and steps a person can follow'
    failed = CaseResult(
        case_id=book.id,
        title=book.title,
        kind=book.kind,
        weight=book.weight,
        status='failed',
        expected=book.expected,
        actual='the site broke: HTTP 500 http://x/api/bookings',
        steps=['Book a seat (typed Note = Hello)'],
    )
    report = write_report(cases, package, tmp_path / 'report.html', 'http://x/', [failed]).read_text(encoding='utf-8')
    assert 'Test report' in report and 'Severity: <b>Critical</b>' in report and 'HTTP 500 http://x/api/bookings' in report


def test_a_page_whose_address_carries_what_a_form_was_given_runs_that_form_first():
    """A confirm page at ?email=the address just signed up with: the old address leads to an account already confirmed."""
    from typing import ClassVar

    from qa_agents.functional.cases import _Knowledge

    flows = [
        {'id': 'signup', 'page': '/signup', 'intent': 'normal', 'steps': [{'component': 'email@create'}, {'component': 'create'}]},
        {'id': 'confirm', 'page': '/signup/confirm', 'intent': 'normal', 'steps': [{'component': 'confirm'}]},
        {'id': 'search', 'page': '/results', 'intent': 'normal', 'steps': [{'component': 'go'}]},
    ]
    files = {
        'behaviour/flows.json': flows, 'behaviour/workflows.json': [], 'behaviour/operations.json': [],
        'evidence/observations.json': [{'flow': 'signup', 'verdict': 'worked', 'reply': [], 'typed': {}}],
        'structure/routes.json': [{'route': '/signup/confirm', 'url': 'http://x/signup/confirm?email=a%40example.com'},
                                  {'route': '/results', 'url': 'http://x/results'}],
        'application_data/data_flow.json': [{'field': 'email@create', 'from_page': '/signup', 'to_page': '/signup/confirm', 'seen': 3},
                                            {'field': 'email@create', 'from_page': '/signup', 'to_page': '/results', 'seen': 1}],
    }

    class Package:
        manifest: ClassVar = {'files': list(files)}

        def read(self, name):
            return files[name]

        def claims(self):
            return []

        def pages(self):
            return []

    k = _Knowledge(Package())
    assert k.setup_for('confirm') == ['signup']
    assert k.setup_for('search') == [], 'an address with no query carries nothing a form was given'
    # the page first opened bare
    files['structure/routes.json'][0]['url'] = 'http://x/signup/confirm'
    assert _Knowledge(Package()).setup_for('confirm') == [], 'nothing typed here needs what was just sent'
    # the flow learned at ?email=
    flows[1]['query'] = True
    assert _Knowledge(Package()).setup_for('confirm') == ['signup']
    flows[1]['query'] = False
    flows[1]['steps'] = [{'component': 'component:input:confirmation code:@confirm', 'name': 'Confirmation code'}, {'component': 'confirm'}]
    assert _Knowledge(Package()).setup_for('confirm') == ['signup'], 'a one-time code is typed once: the form sending it runs first, query or not'
