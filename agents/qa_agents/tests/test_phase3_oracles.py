"""What a person checks after using a widget: the answer repeats what they entered, a list doesn't repeat itself, an order they
saved survives a reload, and a control they can't press is a failure."""

from types import SimpleNamespace

from qa_agents.functional.cases import TestCase, echoed
from qa_agents.functional.runner import FAILED, PASSED, judge, repeated_items


def _run(typed, reply, verdict='worked'):
    return {'flow': 'f', 'goal': 'Ship', 'typed': typed, 'reply': reply, 'verdict': verdict, 'tone': 'success', 'calls': [], 'went_to': '', 'page': '/combo'}


def _case(**oracle):
    return TestCase(kind='feature', title='Works: Ship', flows=['f'], oracle={'last_worked': True, **oracle}, expected='')


def test_an_answer_that_repeated_what_was_entered_must_still_repeat_it():
    learned = _run({'city': 'Amsterdam'}, ['The server answered 200 to POST /api/ship', 'Shipping to Amsterdam'])
    assert echoed(learned) == ['Amsterdam']
    assert echoed(_run({'city': 'Amsterdam'}, ['The server answered 200 to POST /api/ship'])) == [], 'the status line is not the answer'
    page = SimpleNamespace(items=[], text='', url='http://x/combo')
    assert judge(_case(echoes=True), [learned], page, page, {})[0] == PASSED
    status, actual = judge(_case(echoes=True), [_run({'city': 'Paris'}, ['The server answered 200 to POST /api/ship', 'Shipping to'])], page, page, {})
    assert status == FAILED and 'Paris' in actual
    assert judge(_case(), [_run({'city': 'Paris'}, ['Shipping to'])], page, page, {})[0] == PASSED, 'only where it repeated it before'


def test_numbered_rows_shown_twice_are_a_list_loaded_twice():
    feed = [f'Post {n}' for n in range(1, 41)] + [f'Post {n}' for n in range(21, 41)]
    assert repeated_items(feed)[:1] == ['post 21']
    assert repeated_items(['Reply', 'Reply', 'Reply', 'Share']) == [], 'rows with no number repeat by design'
    assert repeated_items(['Post 1', 'Post 1']) == [], 'too short to be a list'


def test_a_saved_order_must_survive_a_reload():
    after = SimpleNamespace(items=['Book the room', 'Write the report', 'Call the client'], text='', url='http://x/reorder')
    run = _run({}, ['Saved order'])
    case = _case(order_kept=True)
    assert judge(case, [run], after, after, {'reloaded_items': list(after.items)})[0] == PASSED
    status, actual = judge(case, [run], after, after, {'reloaded_items': ['Write the report', 'Call the client', 'Book the room']})
    assert status == FAILED and 'reload' in actual


def test_a_link_to_a_file_is_no_page_to_open():
    from qa_agents.knowledge.memory_graph import is_file_link
    assert is_file_link({'attributes': {'href': '/files/report.csv'}})
    assert is_file_link({'attributes': {'href': '/export', 'download': ''}})
    assert not is_file_link({'attributes': {'href': '/reports'}})


def test_a_length_rule_with_no_number_makes_no_one_letter_check():
    from qa_agents.learning_agent.form_checks import _wrong_value
    assert _wrong_value({}, [('min_length', ''), ('required', '')]) is None, '"write something first" is required, not a length'
    assert _wrong_value({}, [('min_length', '3')]) == 'x'


def test_right_clicking_or_dragging_is_another_check_than_clicking():
    from qa_agents.learning_agent.next_step_decider import _check_of
    row = {'component': 'component:tr:#file', 'value': ''}
    click, menu = SimpleNamespace(intent='normal', steps=[row]), SimpleNamespace(intent='normal', steps=[{**row, 'action': 'right_click'}])
    assert _check_of(click) != _check_of(menu)


def test_a_file_box_is_one_of_its_forms_fields():
    from qa_agents.learning_agent.task_groups import fields_for
    photo = {'tag_name': 'input', 'attributes': {'type': 'file'}, 'form_id': 'f'}
    assert fields_for({'tag_name': 'button', 'form_id': 'f'}, [photo]) == [photo]


def test_one_button_id_on_two_pages_is_two_forms():
    from qa_agents.learning_agent.next_step_decider import _negative_may_run, normal_ran_first
    flow = lambda page, intent, done, run=0: SimpleNamespace(page=page, intent=intent, status='done' if done else 'todo', last_run=run, times_done=int(done),
                                                              steps=[{'component': 'field:' + page}, {'component': 'component:button:#save'}])
    settings = [flow('/settings', 'normal', True, run=5) for _ in range(3)]
    phone = flow('/phone', 'normal', False)
    assert _negative_may_run(phone, [*settings, phone], 5), "the settings page's saves don't use up the phone form's"
    wrong = flow('/phone', 'negative', False)
    assert not normal_ran_first(wrong, [*settings, phone, wrong]), 'breaking the phone form waits for the phone form'


def test_a_flow_seen_working_once_that_fails_twice_now_is_a_failure(monkeypatch):
    import asyncio

    from qa_agents.functional import runner
    from qa_agents.functional.cases import REVIEW
    from qa_agents.functional.runner import INCONCLUSIVE, REVIEW_NOTE, CaseResult
    results = iter([INCONCLUSIVE, INCONCLUSIVE])

    async def once(case, *args):
        return CaseResult(case_id='c', title='t', kind='feature', weight=REVIEW, status=next(results), expected='', actual='did not work' + REVIEW_NOTE)
    monkeypatch.setattr(runner, '_run_case_once', once)
    case = TestCase(kind='feature', title='Works: Save phone', flows=['f'], oracle={'last_worked': True}, expected='', weight=REVIEW)
    done = asyncio.run(runner.run_case(case, None, '', None))
    assert done.status == FAILED and 'twice' in done.actual
    inferred = TestCase(kind='access', title='Needs sign-in', flows=['f'], oracle={'refused': True}, expected='', weight=REVIEW)
    results = iter([INCONCLUSIVE])
    assert asyncio.run(runner.run_case(inferred, None, '', None)).status == INCONCLUSIVE, 'an inferred expectation stays for review'


def test_a_server_taking_what_it_refused_before_fails_however_the_page_reads():
    page = SimpleNamespace(items=[], text='', url='http://x/upload')
    case = TestCase(kind='validation', title='Refuses: wrong file', flows=['f'], oracle={'refused': True, 'refused_before': True}, expected='')
    run = {**_run({}, ['Uploaded not-allowed.exe (64 bytes)']), 'tone': 'error', 'calls': ['POST /upload 200'], 'page': '/upload', 'went_to': '/upload'}
    assert judge(case, [run], page, page, {})[0] == FAILED
    refused = {**run, 'calls': ['POST /upload 422'], 'reply': ['That file type is not allowed']}
    assert judge(case, [refused], page, page, {})[0] == PASSED


def test_what_the_keyboard_could_not_do_stands_after_a_later_visit(tmp_path):
    from qa_agents.learning_agent.learning_memory import LearningMemory
    memory = LearningMemory(tmp_path, 'site')
    memory.run = 1
    memory.quality.add_issue('http://x/reorder', {'rule': 'keyboard-drag-only', 'example': 'Book the room can only be moved by dragging'})
    memory.run = 2
    memory.quality.add_issue('http://x/reorder', {'rule': 'missing-label', 'example': 'a field with no label'})
    rules = {i['rule'] for q in memory.quality.latest() for i in q['issues']}
    assert rules == {'keyboard-drag-only', 'missing-label'}
    memory.close()


def test_a_visit_sent_to_one_page_runs_no_journey_that_misses_it(tmp_path):
    from qa_agents.learning_agent.learning_agent import LearningAgent
    from qa_agents.learning_agent.learning_memory import LearningMemory
    from qa_agents.learning_agent.llm_advisor import LlmAdvisor
    from qa_agents.learning_agent.understanding.journeys import Journey

    memory = LearningMemory(tmp_path, 'site')
    memory.add_flow('http://x/combo', 'Ship to a city', 5, [{'component': 'ship'}], 'llm')
    memory.add_flow('http://x/canvas', 'Start the game', 5, [{'component': 'start'}], 'llm')
    ship, _start = (next(f for f in memory.flows() if f.goal == g) for g in ('Ship to a city', 'Start the game'))
    for page, through in (('http://x/canvas', None), ('http://x/combo', ship.id)):
        memory.journeys.next_to_run = lambda: Journey('j', 'Ship somewhere', [ship.id])
        agent = LearningAgent(None, memory, LlmAdvisor(None, memory), page)
        agent.facts = set()
        agent._plan_experiments()
        assert (agent.journey.steps[0] if agent.journey else None) == through
    memory.close()


def test_a_visit_sent_to_one_page_runs_only_that_pages_checks(tmp_path):
    """A visit sent to the calendar spent its budget repeating a check of the order page, and never booked a day."""
    from qa_agents.learning_agent.learning_agent import LearningAgent
    from qa_agents.learning_agent.learning_memory import LearningMemory
    from qa_agents.learning_agent.llm_advisor import LlmAdvisor

    memory = LearningMemory(tmp_path, 'site')
    memory.add_flow('http://x/date', 'Book a day', 5, [{'component': 'book'}], 'llm')
    memory.add_flow('http://x/popup', 'Confirm the order', 5, [{'component': 'confirm'}], 'llm')
    book, confirm = (next(f for f in memory.flows() if f.goal == g) for g in ('Book a day', 'Confirm the order'))
    memory.experiments.plan = lambda facts: [('repeat', confirm), ('repeat', book)]
    for start, planned in (('http://x/date', [book.id]), ('http://x/', [confirm.id, book.id])):
        agent = LearningAgent(None, memory, LlmAdvisor(None, memory), start)
        agent.facts = set()
        assert [f.id for _, f in agent._plan_experiments()] == planned, start
    memory.close()
