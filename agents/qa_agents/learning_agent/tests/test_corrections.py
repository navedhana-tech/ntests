"""What a person said about a finding changes what the agent believes about the flow behind it."""

import json

from qa_agents.learning_agent.flow_verdict import DID_NOT_WORK, UNCLEAR, WORKED
from qa_agents.learning_agent.knowledge import export
from qa_agents.learning_agent.learning_memory import DONE, DROPPED, LearningMemory


def _flow(memory, goal, intent='normal'):
    memory.add_flow('http://x/form', goal, 3, [{'component': f'component:button:{goal}', 'name': goal, 'value': ''}], 'llm', 'shows_message', intent, 'success')
    flow = next(f for f in memory.flows() if f.goal == goal)
    memory.finish_flow(flow, DONE, 'it failed', verdict=DID_NOT_WORK)
    return next(f for f in memory.flows() if f.goal == goal)


def _write(folder, *corrections):
    (folder / 'corrections.json').write_text(json.dumps(list(corrections)), encoding='utf-8')


def _correction(flow, kind, status, finding='f1'):
    return {'finding': finding, 'flow': flow.id, 'kind': kind, 'status': status, 'note': 'checked by hand'}


def test_a_failure_a_person_did_by_hand_is_the_agents_and_the_flow_runs_again(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    save = _flow(memory, 'Save')
    _write(tmp_path, _correction(save, 'broken_flow', 'not_a_bug'))
    assert memory.corrections.read_file(tmp_path) == 1
    save = memory.flows()[0]
    assert (save.status, save.verdict, save.failures) == (DONE, UNCLEAR, 0)
    assert memory.corrections.due(memory.flows()) == [save], 'it runs again first on this visit'
    verdict, result = memory.corrections.judge(save, DID_NOT_WORK, 'nothing happened')
    assert verdict == UNCLEAR and 'the agent, not the site, failed' in result
    assert memory.corrections.judge(save, WORKED, 'ok') == (WORKED, 'ok')
    assert memory.corrections.read_file(tmp_path) == 0, 'the same file again changes nothing'
    memory.close()


def test_bad_input_the_site_accepts_on_purpose_counts_as_worked(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    empty = _flow(memory, 'Save with Email empty', intent='negative')
    _write(tmp_path, _correction(empty, 'accepted_bad_input', 'not_a_bug'))
    memory.corrections.read_file(tmp_path)
    assert memory.flows()[0].verdict == WORKED
    verdict, result = memory.corrections.judge(memory.flows()[0], DID_NOT_WORK, 'saved')
    assert verdict == WORKED and 'accepted on purpose' in result
    memory.close()


def test_a_flow_broken_on_purpose_is_not_run_again(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    export_csv = _flow(memory, 'Export CSV')
    _write(tmp_path, _correction(export_csv, 'regression', 'not_a_bug'))
    memory.corrections.read_file(tmp_path)
    assert memory.flows()[0].status == DROPPED
    assert memory.corrections.due(memory.flows()) == []
    memory.close()


def test_a_fix_runs_first_next_visit_and_a_fix_that_did_not_hold_still_fails(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    save = _flow(memory, 'Save')
    _write(tmp_path, _correction(save, 'broken_flow', 'fixed'))
    memory.corrections.read_file(tmp_path)
    save = memory.flows()[0]
    assert (save.status, save.importance) == (DONE, 5)
    assert memory.corrections.due(memory.flows()) == [save]
    assert memory.corrections.judge(save, DID_NOT_WORK, 'still broken') == (DID_NOT_WORK, 'still broken')
    memory.close()


def test_putting_a_finding_back_to_open_drops_the_correction(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    save = _flow(memory, 'Save')
    _write(tmp_path, _correction(save, 'broken_flow', 'not_a_bug'))
    memory.corrections.read_file(tmp_path)
    _write(tmp_path)  # the app writes only what is still triaged
    memory.corrections.read_file(tmp_path)
    assert memory.corrections.of_flow(save.id) is None
    assert memory.corrections.judge(save, DID_NOT_WORK, 'failed') == (DID_NOT_WORK, 'failed')
    memory.close()


def test_findings_not_about_a_flow_and_a_broken_file_change_nothing(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    save = _flow(memory, 'Save')
    _write(tmp_path, {'finding': 'f2', 'flow': save.id, 'kind': 'page_error', 'status': 'not_a_bug'},
           {'finding': 'f3', 'flow': '', 'kind': 'data_check', 'status': 'not_a_bug'})
    assert memory.corrections.read_file(tmp_path) == 0
    (tmp_path / 'corrections.json').write_text('{not json', encoding='utf-8')
    assert memory.corrections.read_file(tmp_path) == 0
    assert memory.flows()[0].verdict == DID_NOT_WORK
    memory.close()


def test_a_visit_after_the_correction_judges_the_flow_by_it(tmp_path, monkeypatch):
    """Through the agent: the button does nothing for the agent, a person says it works by hand, so the next visit's failure is the agent's."""
    from qa_agents.learning_agent.learning_agent import LearningAgent
    from qa_agents.learning_agent.tests.test_learning_agent import ExpectingLlm, FakeBrowser, button, run

    monkeypatch.setattr(LearningAgent, 'SETTLE_SECONDS', 0)
    run(tmp_path, FakeBrowser([button('Dead button', 'dead')]), ExpectingLlm())
    memory = LearningMemory(tmp_path, 'site', read_only=True)
    dead = memory.flows()[0]
    assert dead.verdict == DID_NOT_WORK
    _write(tmp_path, _correction(dead, 'broken_flow', 'not_a_bug'))
    assert memory.corrections.read_file(tmp_path) == 1
    memory.close()
    run(tmp_path, FakeBrowser([button('Dead button', 'dead')]), ExpectingLlm())
    memory = LearningMemory(tmp_path, 'site', read_only=True)
    dead = memory.flows()[0]
    assert dead.times_done == 2, 'it ran again'
    assert dead.verdict == UNCLEAR and 'the agent, not the site, failed' in dead.last_result
    memory.close()


def test_corrections_are_in_the_knowledge_package(tmp_path):
    memory = LearningMemory(tmp_path, 'site')
    save = _flow(memory, 'Save')
    _write(tmp_path, _correction(save, 'broken_flow', 'not_a_bug'))
    memory.corrections.read_file(tmp_path)
    out = export(memory, tmp_path / 'website_knowledge')
    saved = json.loads((out / 'intelligence' / 'corrections.json').read_text(encoding='utf-8'))
    assert saved[0]['flow'] == save.id and saved[0]['status'] == 'not_a_bug'
    memory.close()
