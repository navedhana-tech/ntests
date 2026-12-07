"""Repairing exported Playwright tests: a control that moved is drift and is replayed by the learner, a changed result is a likely
bug and is never repaired."""

import asyncio
import json

from qa_agents.functional import playwright_repair as repair_mod
from qa_agents.functional.playwright_repair import CHANGED, DRIFT, NEEDS_LOGIN, NO_RUN, classify, failures
from qa_agents.learning_agent.learning_memory import DONE, LearningMemory
from qa_agents.learning_agent.next_step_decider import decide_next_step
from qa_agents.learning_agent.run import read_repairs


def test_errors_are_sorted_into_drift_changed_results_and_missing_logins():
    assert classify("TimeoutError: locator.click: Timeout 10000ms exceeded.\n  - waiting for locator('#register-submit')") == DRIFT
    assert classify("Error: strict mode violation: getByText('Add') resolved to 2 elements") == DRIFT
    assert classify('Error: \x1b[2mexpect(\x1b[22mpage\x1b[2m).\x1b[22mtoHaveURL\x1b[2m(\x1b[22mexpected\x1b[2m)') == CHANGED
    assert classify('Error: Set QA_LOGIN_USERNAME and QA_LOGIN_PASSWORD') == NEEDS_LOGIN
    assert classify('Test timeout of 30000ms exceeded while setting up "page".') == NO_RUN, 'a browser that never opened is not a bug'
    assert classify("browserType.launch: Executable doesn't exist at C:/chrome.exe") == NO_RUN
    assert classify('something nobody expected') == CHANGED, 'an unknown failure is never repaired away'


def _spec(title, tag, status, *messages):
    errors = [{'message': m} for m in messages]
    return {'title': title, 'tags': [tag], 'tests': [{'status': status, 'results': [{'error': errors[0] if errors else None, 'errors': errors}]}]}


def test_failures_read_the_flow_from_the_tag_and_a_lost_control_explains_what_timed_out_with_it():
    report = {'suites': [{'specs': [_spec('Sign in', 'flow-login', 'expected')], 'suites': [{'specs': [
        _spec('Register', 'flow-reg', 'unexpected', 'Error: page.waitForResponse: Test ended.', "waiting for locator('#register-submit')"),
        _spec('Add', 'flow-add', 'unexpected', 'Error: expect(page).toHaveURL(expected)'),
    ]}]}]}
    assert [(f['title'], f['flow'], f['kind']) for f in failures(report)] == [('Register', 'reg', DRIFT), ('Add', 'add', CHANGED)]
    assert 'register-submit' in failures(report)[0]['error']


def _fail(flow, kind):
    return {'title': f'Test {flow}', 'flow': flow, 'kind': kind, 'error': 'e'}


def _repair(tmp_path, monkeypatch, first, again=(), exported=('a', 'b'), learner_code=0):
    monkeypatch.setattr(repair_mod.playwright_export, 'write', lambda *a: {'flows': list(exported)})
    runs, asked = [], {}

    def run(out, grep=''):
        runs.append(grep)
        return first if not grep else [f for f in first if f['flow'] in again]

    async def learn_once():
        asked['flows'] = read_repairs(tmp_path)
        return learner_code

    result = asyncio.run(repair_mod.repair(tmp_path, tmp_path, 'http://x/', lambda: None, learn_once, run=run))
    assert not (tmp_path / 'repairs.json').exists(), 'the request to the learner is gone once it ran'
    return result, runs, asked


def test_drifted_tests_are_replayed_and_rerun_and_a_changed_result_is_a_likely_bug(tmp_path, monkeypatch):
    first = [_fail('a', DRIFT), _fail('b', DRIFT), _fail('c', CHANGED)]
    result, runs, asked = _repair(tmp_path, monkeypatch, first, again={'b'})
    assert asked['flows'] == {'a', 'b'}
    assert runs == ['', r'@flow\-a|@flow\-b']
    assert [f['flow'] for f in result['repaired']] == ['a']
    assert [f['flow'] for f in result['still_failing']] == ['b']
    assert [f['flow'] for f in result['likely_bugs']] == ['c']


def test_a_drifted_flow_the_learner_no_longer_exports_is_a_likely_bug(tmp_path, monkeypatch):
    result, runs, _ = _repair(tmp_path, monkeypatch, [_fail('a', DRIFT)], exported=())
    assert runs == [''] and not result['repaired']
    assert [f['flow'] for f in result['likely_bugs']] == ['a']


def test_a_learner_that_could_not_run_leaves_the_drift_failing(tmp_path, monkeypatch):
    result, runs, _ = _repair(tmp_path, monkeypatch, [_fail('a', DRIFT)], learner_code=2)
    assert not result['learner_ran'] and runs == ['']
    assert [f['flow'] for f in result['still_failing']] == ['a']


def test_a_missing_login_stops_before_the_learner(tmp_path, monkeypatch):
    result, runs, asked = _repair(tmp_path, monkeypatch, [_fail('a', DRIFT), _fail('login', NEEDS_LOGIN)])
    assert not asked and runs == [''] and result['needs_login']


def test_read_repairs_ignores_a_broken_file(tmp_path):
    assert read_repairs(tmp_path) == set()
    (tmp_path / 'repairs.json').write_text('not json', encoding='utf-8')
    assert read_repairs(tmp_path) == set()
    (tmp_path / 'repairs.json').write_text(json.dumps([{'flow': 'f1'}, {'test': 'no flow'}, 'x']), encoding='utf-8')
    assert read_repairs(tmp_path) == {'f1'}


def test_a_flow_whose_test_broke_is_replayed_next_visit_though_it_is_done(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    memory.remember_page_meaning('http://x/', 'A form')
    memory.add_flow('http://x/', 'Register', 1, [{'component': 'component:button:#go', 'name': 'Go', 'value': ''}], 'llm')
    memory.finish_flow(memory.flows()[0], DONE, 'registered', verdict='worked')
    memory.add_flow('http://x/', 'Search', 5, [{'component': 'component:button:#find', 'name': 'Find', 'value': ''}], 'llm')
    memory.close()
    memory = LearningMemory(tmp_path, 'site')  # the next visit
    assert decide_next_step(memory, 'http://x/', [], set(), set()).flow.goal == 'Search'
    memory.repair_first = {f.id for f in memory.flows() if f.goal == 'Register'}
    assert decide_next_step(memory, 'http://x/', [], set(), set()).flow.goal == 'Register'
    memory.close()


def test_a_test_whose_browser_never_opened_is_neither_repaired_nor_a_bug(tmp_path, monkeypatch):
    result, runs, asked = _repair(tmp_path, monkeypatch, [_fail('a', NO_RUN)])
    assert not asked and runs == [''] and not result['likely_bugs']
    assert [f['flow'] for f in result['still_failing']] == ['a']
