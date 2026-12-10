"""The release gate: Go, Go with risks or No-go on a build from the agents' results, regressions against the last passing build,
flaky cases, and the CLI's exit codes, JUnit XML and Markdown report."""

import json
from xml.etree import ElementTree as ET

import pytest

from ntests import cli, gate, paths
from ntests.models import ProjectInput
from ntests.store import Store


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv('NTESTS_HOME', str(tmp_path))
    store = Store(paths.app_db())
    project = store.create_project(ProjectInput(name='Admin', url='https://admin.test/', environment='staging'))
    yield store, project
    store.close()


def _case(title, status, weight='confirmable', kind='api', case_id=''):
    return {'case_id': case_id or title, 'title': title, 'kind': kind, 'weight': weight, 'status': status, 'actual': f'{title} {status}'}


def _results(project, build, results, bugs=(), name='20261209-100000-api'):
    folder = paths.projects_dir() / project.id / 'test_runs' / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'results.json').write_text(json.dumps({'project': project.id, 'feature': 'API', 'build': build, 'results': results,
                                                     'bugs': list(bugs)}), encoding='utf-8')


CLEAN = [_case('Contract: GET /api/staff', 'passed'), _case('Contract: PATCH /api/staff/{id} then read back', 'passed'),
         _case('Contract: POST /api/reset', 'inconclusive'), _case('Types: POST /api/staff with name of the wrong type', 'passed')]


def test_a_clean_build_is_go_and_lists_what_was_not_covered(home):
    store, project = home
    _results(project, 'b1', CLEAN)
    verdict = gate.judge(store, project, 'b1')
    assert verdict.verdict == gate.GO and not verdict.reasons
    assert verdict.not_covered == ['Contract: POST /api/reset (inconclusive)'], 'what could not be judged is always listed'
    assert store.gates(project.id)[0].build == 'b1', 'the verdict is kept'


def test_a_confirmed_high_bug_is_no_go_naming_it_and_a_regression_since_the_last_pass(home):
    store, project = home
    _results(project, 'b1', CLEAN, name='a')
    gate.judge(store, project, 'b1')
    broken = [*CLEAN[:1], _case('Contract: PATCH /api/staff/{id} then read back', 'failed'), *CLEAN[2:]]
    bug = {'id': 'BUG-001', 'title': 'Contract: PATCH /api/staff/{id} then read back: does not show the change', 'severity': 'high',
           'status': 'confirmed', 'cases': ['Contract: PATCH /api/staff/{id} then read back'], 'kind': 'api'}
    _results(project, 'b2', broken, [bug], name='b')
    verdict = gate.judge(store, project, 'b2')
    assert verdict.verdict == gate.NO_GO and verdict.compared_with == 'b1'
    assert any('BUG-001' in r and 'does not show the change' in r for r in verdict.reasons)
    assert any(r.startswith('New regression: Contract: PATCH') for r in verdict.reasons)


def test_a_failure_that_passed_on_its_re_run_is_flaky_and_a_flaky_p0_is_not_passed(home):
    store, project = home
    many = [_case(f'Contract: GET /api/thing{n}', 'passed') for n in range(30)]
    flaky = {'id': 'BUG-001', 'title': 'Server error 500 from /api/staff', 'severity': 'critical', 'status': 'intermittent', 'cases': ['wobbly']}
    _results(project, 'b3', [*many, _case('Required: POST /api/staff without email', 'failed', case_id='wobbly')], [flaky])
    verdict = gate.judge(store, project, 'b3')
    assert [i.status for i in verdict.items].count('flaky') == 1
    assert verdict.verdict == gate.NO_GO and any(r.startswith('P0 case flaky') for r in verdict.reasons)
    assert not any('Flaky rate' in r for r in verdict.reasons), '1 in 31 is under 5%'
    # A P1 flaky case alone is a risk under 5%, and stops the release at 5% or more
    flaky_p1 = [*many, _case('Required: POST /api/staff without email', 'failed', weight='review', case_id='wobbly')]
    assert gate.decide('p', 'x', gate.from_results({'results': flaky_p1, 'bugs': [flaky]}, 'r')[0], []).verdict == gate.RISKS
    assert gate.decide('p', 'x', gate.from_results({'results': flaky_p1[-5:], 'bugs': [flaky]}, 'r')[0], []).verdict == gate.NO_GO


def test_medium_tickets_and_quality_problems_are_risks(home):
    items = [gate.Item('a', 'Pages meet WCAG AA', 'failed', kind='accessibility'), gate.Item('b', 'Sign in works', 'passed')]
    tickets = [gate.Ticket('BUG-002', 'Page 2 repeats page 1', 'medium', 'confirmed')]
    verdict = gate.decide('p', 'b', items, tickets)
    assert verdict.verdict == gate.RISKS and len(verdict.risks) == 2


def test_the_cli_exits_by_verdict_and_writes_junit_and_markdown(home, tmp_path, capsys):
    store, project = home
    _results(project, 'good', CLEAN, name='a')
    bug = {'id': 'BUG-001', 'title': 'Server error 500 from /api/staff', 'severity': 'critical', 'status': 'confirmed', 'cases': ['x']}
    _results(project, 'bad', [*CLEAN, _case('Types: POST /api/staff with email of the wrong type', 'failed', case_id='x')], [bug], name='b')
    medium = {'id': 'BUG-001', 'title': 'Page 2 repeats page 1', 'severity': 'medium', 'status': 'confirmed', 'cases': []}
    _results(project, 'risky', CLEAN, [medium], name='c')
    store.close()
    junit, report = tmp_path / 'out.xml', tmp_path / 'out.md'
    assert cli.main(['gate', 'Admin', '--build', 'good', '--junit', str(junit), '--report', str(report)]) == 0
    assert report.read_text(encoding='utf-8').startswith('# Go: build good')
    suite = ET.parse(junit).getroot().find('testsuite')
    assert suite.get('tests') == str(len(CLEAN) + 1) and suite.get('failures') == '0' and suite.get('skipped') == '1'
    assert cli.main(['gate', 'Admin', '--build', 'bad', '--junit', str(junit), '--report', str(report)]) == 3
    assert 'Server error 500 from /api/staff' in report.read_text(encoding='utf-8').split('## Risks')[0]
    failed = [c for c in ET.parse(junit).getroot().iter('testcase') if c.find('failure') is not None]
    assert {c.get('name') for c in failed} == {'Verdict: No-go', '[P0] Types: POST /api/staff with email of the wrong type'}
    assert cli.main(['gate', 'Admin', '--build', 'risky']) == 0
    assert cli.main(['gate', 'Admin', '--build', 'risky', '--fail-on', 'risks']) == 3
    assert cli.main(['gate', 'Admin', '--build', 'nothing']) == 1, 'no results for a build is an error, not a verdict'
    assert 'Go with risks' in capsys.readouterr().out


def test_the_verdict_shows_on_the_job_and_leads_the_client_report(home):
    from ntests import report
    from ntests.models import Requirement, Run, TestPlan
    store, project = home
    store.insert_run(Run(id='r1', project_id=project.id, status='completed', visits=0, actions=0, headless=True, allow_forms=True, vision=False,
                         started_at='2026-12-09T10:00:00+00:00', ended_at='2026-12-09T10:05:00+00:00', log_path='', agent_id='api', group_id='job1'))
    store.save_test_plan(TestPlan(project.id, 'The staff API answers', [Requirement('R1', 'The staff API answers', 'api', 'api', status='passed')],
                                  id='tp1', group_id='job1', status='signed_off', created_at='2026-12-09T09:00:00+00:00'))
    verdict = gate.judge(store, project, 'b9', job_id='job1')
    assert verdict.verdict == gate.GO and [i.title for i in verdict.items] == ['The staff API answers']
    assert store.test_plan('tp1').gate == 'Go: build b9' and store.run('r1').build == 'b9'
    assert '## Release gate: Go on build b9' in report.markdown(store, project)


def test_a_critical_accessibility_fault_stops_the_release_only_on_a_p0_screen():
    from_audit = lambda priority: gate.from_results({'results': [_case('/pay: A form field has no label', 'failed', kind='accessibility')], 'bugs': [
        {'id': 'ACC-1', 'title': 'A form field has no label on /pay', 'severity': 'critical', 'status': 'confirmed', 'kind': 'accessibility', 'priority': priority}]}, 'audit')
    verdict = gate.decide('p', 'b', *from_audit('P0'))
    assert verdict.verdict == gate.NO_GO and any('Critical accessibility failure on a P0 screen, ACC-1' in r for r in verdict.reasons)
    assert gate.decide('p', 'b', *from_audit('P1')).verdict == gate.RISKS, 'elsewhere it is a risk'
    assert gate.decide('p', 'b', *from_audit('P0'), rules=gate.Rules(no_critical_a11y_on_p0=False)).verdict == gate.RISKS


def test_a_speed_breach_is_a_risk_unless_the_project_stops_on_one_on_a_p0_screen():
    data = {'results': [_case('/: Largest contentful paint over budget', 'failed', kind='speed')], 'bugs': [
        {'id': 'SPE-1', 'title': 'Largest contentful paint over budget on /', 'severity': 'high', 'status': 'confirmed', 'kind': 'speed', 'priority': 'P0'}]}
    assert gate.decide('p', 'b', *gate.from_results(data, 'audit')).verdict == gate.RISKS
    assert gate.decide('p', 'b', *gate.from_results(data, 'audit'), rules=gate.Rules(speed_breach_on_p0_stops=True)).verdict == gate.NO_GO


def _audit(project, kind, bugs, name, results=None):
    folder = paths.projects_dir() / project.id / 'test_runs' / name
    folder.mkdir(parents=True, exist_ok=True)
    cases = results or [{'case_id': f'{kind}:/:{b["rule"]}', 'title': f'/: {b["title"]}', 'kind': kind, 'weight': 'confirmable', 'status': 'failed'} for b in bugs]
    (folder / 'results.json').write_text(json.dumps({'project': project.name, 'feature': kind.capitalize(), 'kind': kind, 'build': 'b7', 'results': cases,
                                                     'bugs': bugs, 'gaps': ['active probes: not run']}), encoding='utf-8')


def test_the_specialists_verdicts_reach_the_gate_and_the_client_report(home):
    from ntests import report
    store, project = home
    bug = lambda kind, sev, prio, rule, title: {'id': f'{kind[:3].upper()}-1', 'title': title, 'severity': sev, 'status': 'confirmed', 'kind': kind,
                                               'priority': prio, 'rule': rule, 'standard': 'WCAG 2.2 1.1.1 A' if kind == 'accessibility' else 'OWASP'}
    _audit(project, 'accessibility', [bug('accessibility', 'critical', 'P0', 'image-alt', 'An image has no text alternative on /')], '20261210-100000-accessibility')
    _audit(project, 'visual', [bug('visual', 'medium', 'P1', 'changed', 'The screen changed on /plans')], '20261210-100100-visual')
    verdict = gate.judge(store, project, 'b7')
    assert verdict.verdict == gate.NO_GO and any('Critical accessibility' in r for r in verdict.reasons)
    assert any('changed' in r for r in verdict.risks), 'a visual change is a risk, not a stop'
    _audit(project, 'accessibility', [], '20261210-110000-accessibility', [{'case_id': 'accessibility:/:image-alt', 'title': '/: image-alt', 'kind': 'accessibility',
                                                                          'weight': 'confirmable', 'status': 'passed'}])
    _audit(project, 'security', [bug('security', 'high', 'P1', 'secret-in-page', 'A AWS access key is shipped to every visitor on /')], '20261210-110100-security')
    verdict = gate.judge(store, project, 'b7')
    assert verdict.verdict == gate.NO_GO and any('AWS access key' in r for r in verdict.reasons), 'a confirmed high security finding stops it'
    text = report.markdown(store, project)
    assert '## Specialists' in text and '| Accessibility auditor | 1 | 1 | No problems found |' in text
    assert 'Security reviewer: high A AWS access key' in text and '[OWASP]' in text and 'Visual reviewer: medium The screen changed' in text


def test_a_flow_broken_in_a_browser_stops_only_a_p0_and_the_report_shows_the_matrix(home):
    from ntests import report
    store, project = home
    folder = paths.projects_dir() / project.id / 'test_runs' / '20261210-120000-compatibility'
    folder.mkdir(parents=True)
    bug = lambda sev, prio, flow: {'id': 'COM-1', 'title': f'"{flow}" does not work in Firefox on /order', 'severity': sev, 'status': 'confirmed',
                                   'kind': 'compatibility', 'priority': prio, 'rule': 'broken-in-browser', 'standard': 'browser:firefox'}
    data = {'project': project.name, 'feature': 'Compatibility', 'kind': 'compatibility', 'build': 'b8', 'bugs': [bug('medium', 'P1', 'Save details')],
            'results': [{'case_id': 'compatibility:/order:broken-in-browser', 'title': '/order: broken', 'kind': 'compatibility', 'weight': '', 'status': 'failed'}],
            'matrix': {'chrome': {'Save details': True}, 'firefox': {'Save details': False}}, 'browsers': ['chrome', 'firefox']}
    (folder / 'results.json').write_text(json.dumps(data), encoding='utf-8')
    assert gate.judge(store, project, 'b8').verdict != gate.NO_GO, 'a P1 flow broken in one browser is a risk'
    data['bugs'] = [bug('high', 'P0', 'Save details')]
    (folder / 'results.json').write_text(json.dumps(data), encoding='utf-8')
    assert gate.judge(store, project, 'b8').verdict == gate.NO_GO, 'a P0 flow broken in a supported browser stops it'
    mobile = paths.projects_dir() / project.id / 'test_runs' / '20261210-120100-mobile'
    mobile.mkdir()
    (mobile / 'results.json').write_text(json.dumps({**data, 'kind': 'mobile', 'feature': 'Mobile', 'matrix': {}, 'bugs': [
        {**bug('high', 'P0', 'x'), 'kind': 'mobile', 'title': 'The page scrolls sideways on a phone', 'rule': 'horizontal-overflow', 'id': 'MOB-1'}]}), encoding='utf-8')
    assert any('scrolls sideways' in r for r in gate.judge(store, project, 'b8').risks), 'mobile problems are risks'
    text = report.markdown(store, project)
    assert '### Browsers' in text and '| Save details | works | **broken** |' in text and '| Compatibility tester |' in text


def test_a_flaky_case_waits_for_the_owner_and_once_quarantined_is_a_risk_not_a_no_go(home):
    store, project = home
    flaky = {'id': 'BUG-001', 'title': 'Server error 500', 'severity': 'high', 'status': 'intermittent', 'cases': ['wobbly']}
    _results(project, 'b4', [*CLEAN, _case('Required: POST /api/staff without email', 'failed', case_id='wobbly')], [flaky])
    assert gate.judge(store, project, 'b4').verdict == gate.NO_GO
    listed = store.quarantine(project.id)
    (item_id, entry), = listed.items()
    assert entry['decision'] == gate.PENDING and entry['title'] == 'Required: POST /api/staff without email', 'listed for the owner'

    gate.decide_quarantine(store, project.id, item_id, gate.QUARANTINED, 'the staging mail server drops requests')
    verdict = gate.judge(store, project, 'b4')
    assert verdict.verdict == gate.RISKS and any(r.startswith('Quarantined as flaky') for r in verdict.risks)
    gate.decide_quarantine(store, project.id, item_id, gate.KEPT)
    assert gate.judge(store, project, 'b4').verdict == gate.NO_GO, 'kept, it counts again'
    with pytest.raises(gate.Error):
        gate.decide_quarantine(store, project.id, item_id, 'ignore')
    assert [v.build for v in store.gates(project.id)] == ['b4'] * 3, 'every verdict is in the build history'


def test_a_nightly_line_keeps_its_gate_and_its_testers_suite(home):
    from ntests import health, runner
    from ntests.models import Plan, RunOptions
    store, project = home
    plan = Plan(project_id=project.id, name='Nightly', steps=[RunOptions(agent='functional', values={'suite': 'smoke'})],
                schedule='daily 02:00', gate=True, id='p1', created_at='2026-12-10T00:00:00')
    store.save_plan(plan)
    assert store.plan('p1').gate and store.plan('p1').steps[0].values == {'suite': 'smoke'}
    agent = next(a for a in runner.agents.list_agents(store.settings(), False) if a.id == 'functional')
    command, _ = runner.builtin_command(agent, store.settings(), project, store.plan('p1').steps[0], health.python_for(store.settings()))
    assert command[command.index('--suite') + 1] == 'smoke'
