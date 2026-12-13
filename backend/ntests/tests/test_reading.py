"""Reading what agents did: their printed lines as events, the knowledge package, findings and the report (ported from the
Rust tests of events.rs, knowledge.rs and findings.rs)."""

import json

from ntests import findings, report
from ntests.events import Event, ending, is_hello, parse, parse_all
from ntests.findings import Finding, of_quality, page_errors, stable_id, write_corrections
from ntests.knowledge import changes_from, number, quality_of, strings, text
from ntests.models import ProjectInput, Run
from ntests.store import Store, new_id, now


def test_version_2_envelopes_are_read_and_plain_lines_after_a_hello_are_only_output():
    lines = [
        '=== Run 1: https://shop.test/ (up to 5 actions) ===',
        '{"v": 2, "seq": 1, "type": "hello", "data": {"agent": "qa learn", "protocol": {"min": 1, "max": 2}}}',
        '{"v": 2, "seq": 2, "type": "flow_started", "at": "2026-12-07T10:00:05+00:00", "data": {"text": "Sign in", "importance": 4, "replay": true}}',
        '  Trying [3] Looks like a flow but is only output now',
        '{"v": 2, "seq": 3, "type": "heartbeat", "data": {}}',
        '{"v": 2, "seq": 4, "type": "welcome", "data": {"run": "r1"}}',
        '{"v": 2, "seq": 5, "type": "finding", "data": {"text": "No alt", "severity": "low", "nextStep": "Look"}}',
        '{"v": 2, "seq": 6, "type": "brand_new", "data": {"text": "Something new"}}',
        'Traceback (most recent call last):',
    ]
    events = parse_all(lines)
    assert [e.kind for e in events] == ['visit', 'flow_started', 'output', 'finding', 'note', 'error']
    assert (events[1].importance, events[1].replay) == (4, True)
    assert events[1].at == '2026-12-07T10:00:05+00:00' and events[0].at is None, 'v2 messages keep when they were sent'
    assert events[3].next_step == 'Look' and events[4].text == 'Something new'
    assert is_hello(lines[1]) and not is_hello(lines[2])


def test_the_agents_lines_become_events():
    visit = parse('=== Run 2: https://shop.test/ (up to 40 actions) ===')
    assert (visit.kind, visit.number) == ('visit', 2)
    flow = parse('  Checking [5] Sign in with the test account')
    assert (flow.kind, flow.importance, flow.replay) == ('flow_started', 5, True)
    result = parse('    goes to /account: My account | site said (success): My account [worked]')
    assert (result.kind, result.verdict) == ('flow_result', 'worked') and result.text.endswith('My account')
    assert (parse('    nothing visible').kind, parse('    nothing visible').verdict) == ('flow_result', None)
    assert parse('    Understood: Registering made an account | rule: An email registers once').rule == 'An email registers once'
    assert parse('    Understood: Registering made an account').rule is None
    assert parse('    Safety gate refused Delete account: CONSEQUENTIAL_DATA_DESTRUCTION').kind == 'refused'
    assert parse('  LLM on /basket: Review the items').text == '/basket: Review the items'
    assert parse('  Journey did not work: Sign in').verdict == 'did_not_work'
    assert parse('Stopped before opening the browser: The local model does not answer').kind == 'fatal'
    assert parse('\x1b[32m  Opening a page not seen yet: https://x/a\x1b[0m').kind == 'page_opened'
    assert parse('   1 |      40 |        12 |').kind == 'summary'
    assert parse('   ') is None
    assert parse('Something new the agent prints').kind == 'output'


def test_an_agent_can_print_json_lines():
    finding = parse('{"type":"finding","text":"Images without alt text","severity":"low","page":"/","evidence":"3 of 12",'
                    '"nextStep":"Add alt text","extra":1}')
    assert (finding.kind, finding.severity, finding.next_step) == ('finding', 'low', 'Add alt text')
    assert parse('  {"type":"flow_result","text":"Signed in","verdict":"worked"}').verdict == 'worked'
    assert parse('{"type":"flow_result","text":"?","verdict":"great"}').verdict is None
    unknown = parse('{"type":"progress_bar"}')
    assert (unknown.kind, unknown.text) == ('note', 'progress_bar')
    assert parse('{"no":"type"}').kind == 'output', "JSON that isn't an event is kept as printed"
    assert parse('{ not json').kind == 'output'
    assert parse('{"type":"note","importance":"high"}').kind == 'output', 'a field of the wrong type is not an event, as in Rust'


def test_events_go_to_the_screens_without_empty_fields():
    assert Event('flow_started', 'Go', importance=3).wire() == {'kind': 'flow_started', 'text': 'Go', 'importance': 3}
    assert Event('flow_started', 'Go', replay=True, next_step='x').wire()['nextStep'] == 'x'


def test_a_run_ends_with_a_sentence():
    events = [e for e in map(parse, ['=== Run 1: https://x/ (up to 5 actions) ===', '  Trying [3] Save',
                                     '    nothing visible [did_not_work]']) if e]
    assert ending(events, 0, False) == '1 visit, 1 flow run, 1 did not work'
    assert 'no model' in ending([Event('fatal', 'no model')], 1, False)
    # A repair's learner visit says its own done first; the repair's result is the last word
    repair = [*events, Event('done', 'Learned over 1 visit'), Event('finding', 'Playwright test fails: Register'), Event('done', '2 Playwright test(s) failed: 1 repaired, 1 likely bugs')]
    assert ending(repair, 0, True) == '2 Playwright test(s) failed: 1 repaired, 1 likely bugs, 1 finding reported'
    assert ending([Event('done', 'Checked')], 3, False) == 'Ended with an error (exit code 3)'


def test_a_flow_that_worked_then_failed_broke_and_unclear_says_nothing():
    rows = [('login', 1, 'worked'), ('login', 2, 'worked'), ('login', 3, 'did_not_work'),
            ('search', 1, 'did_not_work'), ('search', 2, 'unclear'), ('search', 3, 'worked'),
            ('basket', 1, 'worked'), ('basket', 2, 'unclear'),
            ('retry', 2, 'did_not_work'), ('retry', 2, 'worked'), ('retry', 3, 'worked')]
    assert changes_from(rows) == [('login', 'broke', 2, 3), ('search', 'fixed', 1, 3)], \
        'a visit counts by its last result, so a retry that worked within visit 2 is no change'


def test_missing_or_odd_fields_read_as_empty():
    v = {'a': 'x', 'n': 2.0, 'b': True, 'l': '["p", "q"]', 'm': ['r'], 'o': {'z': 1, 'a': [1.5]}}
    assert (text(v, 'a'), text(v, 'none'), number(v, 'n'), number(v, 'b')) == ('x', '', 2, 1)
    assert (strings(v, 'l'), strings(v, 'm'), strings(v, 'a')) == (['p', 'q'], ['r'], [])
    assert text(v, 'o') == '{"a":[1.5],"z":1}', 'as serde_json writes it'


def test_ids_are_stable_and_page_errors_are_read():
    assert stable_id('a', 'b') == stable_id('a', 'b') != stable_id('ab', '')
    assert stable_id('a') == 'faf63dc4c8601ec8c', 'FNV-1a, as the Rust app hashed it: its published value for "a"'
    assert page_errors('goes to /x | page errors: HTTP 500 /api | site said (error): no') == 'HTTP 500 /api'
    assert page_errors('goes to /x') is None


def test_only_triaged_findings_about_a_flow_reach_the_agent(tmp_path):
    def finding(id, kind, flow, status):
        return Finding(id, kind, 'medium', '', '', '', '', last_seen_visit=4, flow=flow, status=status, note='by hand')

    write_corrections(tmp_path, [finding('f1', 'broken_flow', 'flow:a', 'not_a_bug'), finding('f2', 'accepted_bad_input', 'flow:b', 'open'),
                                 finding('f3', 'data_check', '', 'fixed'), finding('f4', 'regression', 'flow:c', 'fixed')])
    written = json.loads((tmp_path / 'corrections.json').read_text(encoding='utf-8'))
    assert [c['finding'] for c in written] == ['f1', 'f4']
    assert (written[0]['flow'], written[0]['status'], written[1]['visit']) == ('flow:a', 'not_a_bug', 4)


def test_page_quality_becomes_findings():
    found = of_quality(quality_of([
        {'page': '/a', 'run': 3, 'issues': [{'rule': 'image_without_alt', 'severity': 'medium', 'example': '/logo.png', 'count': 2}],
         'slow': ['lcp_ms 5000'], 'looks_changed': 0.4},
        {'page': '/b', 'run': 3, 'issues': [], 'slow': [], 'looks_changed': 0.1}]))
    assert [f.kind for f in found] == ['accessibility', 'slow_page', 'looks_different']
    assert found[0].title == 'image without alt on /a'
    assert '/logo.png' in found[0].evidence and '40%' in found[2].evidence
    assert found[0].id != of_quality(quality_of([{'page': '/c', 'issues': [{'rule': 'image_without_alt'}]}]))[0].id


def _package(root, files):
    for name, value in files.items():
        path = root / 'website_knowledge' / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding='utf-8')


def test_a_project_s_findings_come_from_its_package_and_its_agents_reports_and_keep_their_triage(tmp_path, monkeypatch):
    monkeypatch.setenv('NTESTS_HOME', str(tmp_path))
    store = Store(tmp_path / 'app.db')
    shop = store.create_project(ProjectInput(name='Shop', url='https://x.test/', environment='staging'))
    _package(tmp_path / 'projects' / shop.id, {
        'manifest.json': {},
        'behaviour/flows.json': [
            {'id': 'f:login', 'page': '/login', 'goal': 'Sign in', 'importance': 5, 'verdict': 'did_not_work', 'times_done': 2,
             'last_visit': 2, 'last_result': 'stays on /login | page errors: HTTP 500 /api/login'},
            {'id': 'f:bad', 'page': '/register', 'goal': 'Register with a bad email', 'intent': 'negative', 'importance': 2,
             'verdict': 'did_not_work', 'times_done': 1, 'last_visit': 2, 'last_result': 'account made'}],
        'evidence/observations.json': [{'flow': 'f:login', 'run': 1, 'verdict': 'worked'}, {'flow': 'f:login', 'run': 2, 'verdict': 'did_not_work'}],
        'history/visits.json': [{'run': 1, 'ended': '2026-12-01T10:00'}, {'run': 2, 'ended': '2026-12-02T10:00', 'llm_seconds': 12.0}],
    })
    log = tmp_path / 'a11y.log'
    log.write_text('{"type":"finding","text":"No alt text","severity":"low","page":"/"}\n', encoding='utf-8')
    store.insert_run(Run(id=new_id('r'), project_id=shop.id, agent_id='a11y', status='completed', visits=1, actions=1, headless=True,
                         allow_forms=False, vision=False, started_at=now(), log_path=str(log)))
    found = findings.of_project(store, shop)
    # A regression is told once: not again as the page error of the same flow
    assert [f.kind for f in found] == ['regression', 'accepted_bad_input', 'reported']
    assert found[0].title == 'Worked before, broken now: Sign in' and found[2].agent == 'a11y'

    findings.triage(store, shop, found[1].id, 'not_a_bug', 'by design')
    after = findings.of_project(store, shop)
    assert (after[-1].id, after[-1].status) == (found[1].id, 'not_a_bug'), 'triaged findings go last'
    corrections = json.loads((tmp_path / 'projects' / shop.id / 'corrections.json').read_text(encoding='utf-8'))
    assert [c['flow'] for c in corrections] == ['f:bad']

    text = report.markdown(store, shop)
    assert '## Findings (2 open, 1 triaged)' in text and '| 2 | 0 | 0 | 12 |' in text and 'Worked before, broken now: Sign in' in text


def test_a_site_not_visited_yet_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv('NTESTS_HOME', str(tmp_path))
    store = Store(tmp_path / 'app.db')
    shop = store.create_project(ProjectInput(name='Shop', url='https://x.test/', environment='local'))
    assert report.markdown(store, shop).endswith('The agents have not visited this site yet.\n')
    assert findings.of_project(store, shop) == []


def test_a_page_visited_keeps_its_page_and_whether_it_was_known():
    lines = ['{"v": 2, "seq": 1, "type": "hello", "data": {"agent": "qa learn", "protocol": {"min": 1, "max": 2}}}',
             '{"v": 2, "seq": 2, "type": "page_visited", "data": {"text": "/orders/{id}", "page": "/orders/{id}", "known": true}}']
    [event] = parse_all(lines)
    assert (event.kind, event.page, event.known) == ('page_visited', '/orders/{id}', True)
    assert event.wire()['known'] is True
