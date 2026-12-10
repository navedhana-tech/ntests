"""The qa command: projects, their login and settings, and reading what is known, without a browser."""

from __future__ import annotations

import argparse
import json

import pytest

from qa_agents import cli as qa_cli


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(qa_cli, 'HOME', tmp_path)
    return tmp_path


def test_a_project_is_added_shown_changed_given_a_login_and_archived_never_deleted(home, monkeypatch, capsys):
    assert qa_cli.main(['project', 'add', 'shop', 'https://shop.example.com/', '--allow-forms']) == 0
    with pytest.raises(SystemExit):
        qa_cli.main(['project', 'add', 'shop', 'https://shop.example.com/'])
    config = json.loads((home / 'shop' / 'project.json').read_text())
    assert config['host'] == 'shop.example.com' and config['allow_forms'] is True and config['visits'] == 2

    qa_cli.main(['project', 'edit', 'shop', '--no-forms', '--field', 'phone=5550100', '--visits', '3'])
    config = json.loads((home / 'shop' / 'project.json').read_text())
    assert config['allow_forms'] is False and config['field_values'] == {'phone': '5550100'} and config['visits'] == 3

    monkeypatch.setattr(qa_cli, 'getpass', lambda prompt: 's3cret!')
    qa_cli.main(['project', 'login', 'shop', '--username', 'tester@example.com'])
    profile = qa_cli.Project('shop').profile()
    assert profile.value_for('Password password') == 's3cret!', 'the password field gets the password'
    assert profile.value_for('Email email') == 'tester@example.com' and profile.value_for('Phone') == '5550100'
    assert profile.value_for('user-password') == 's3cret!', 'a field named for both gets the password'

    qa_cli.main(['project', 'list'])
    assert 'shop' in capsys.readouterr().out
    qa_cli.main(['project', 'remove', 'shop'])
    assert not (home / 'shop').exists() and len(list((home / 'archived').glob('shop-*/project.json'))) == 1


def test_an_unknown_project_names_the_known_ones(home):
    qa_cli.main(['project', 'add', 'shop', 'https://shop.example.com/'])
    with pytest.raises(SystemExit, match='Projects: shop'):
        qa_cli.main(['learn', 'bank'])


def test_a_site_folder_learned_before_is_imported_as_a_copy(home, tmp_path_factory):
    old = tmp_path_factory.mktemp('old') / 'practicesoftwaretesting.com'
    old.mkdir()
    (old / 'site_memory.db').write_bytes(b'')
    (old / 'test_runs' / 'r1').mkdir(parents=True)
    qa_cli.main(['project', 'import', str(old), '--allow-forms'])
    project = qa_cli.Project('practicesoftwaretesting')
    assert project.exists and project.load()['url'] == 'https://practicesoftwaretesting.com/' and project.load()['host'] == old.name
    assert (old / 'site_memory.db').exists(), 'the original is left as it was'
    assert not (project.dir / 'test_runs').exists(), 'old runs stay behind'


def test_runs_and_bugs_are_read_from_each_runs_results(home, capsys):
    qa_cli.main(['project', 'add', 'shop', 'https://shop.example.com/'])
    run = home / 'shop' / 'test_runs' / '20261108-100000-search'
    run.mkdir(parents=True)
    (run / 'results.json').write_text(json.dumps({'feature': 'search', 'results': [{'status': 'passed'}, {'status': 'failed'}],
                                                  'bugs': [{'id': 'BUG-001', 'severity': 'high', 'status': 'confirmed', 'title': 'Search answers 500'}]}))
    qa_cli.main(['runs', 'shop'])
    assert '1 passed, 1 failed; 1 bug' in capsys.readouterr().out
    assert qa_cli.main(['bugs', 'shop']) == qa_cli.BUGS
    assert qa_cli._run_dir(qa_cli.Project('shop'), '20261108') == run


def test_a_driving_program_makes_or_updates_the_project_with_url_and_hears_json_lines(home, monkeypatch, capsys):
    """The desktop app owns its projects: it passes --url, --allow-forms and --field, and reads --json lines."""
    seen = []
    monkeypatch.setenv(qa_cli.events.ENV, '')  # restored after, so JSON is off again for the tests that follow
    monkeypatch.setattr(qa_cli.events, '_started', False)

    async def learn(project, args):
        qa_cli.events.emit('done', 'Learned')
        seen.append(project.load())
        return qa_cli.DONE
    monkeypatch.setattr(qa_cli, 'learn', learn)
    assert qa_cli.main(['learn', 'p1a2', '--url', 'http://127.0.0.1:5000/', '--allow-forms', '--field', 'phone=555', '--json']) == 0
    assert seen[-1]['url'] == 'http://127.0.0.1:5000/' and seen[-1]['allow_forms'] is True and seen[-1]['field_values'] == {'phone': '555'}
    hello, done = (json.loads(line) for line in capsys.readouterr().out.splitlines()[:2])
    assert hello['type'] == 'hello' and hello['data']['agent'] == 'qa learn', 'the agent introduces itself first (docs/AGENT_PROTOCOL_V2.md)'
    assert (done['v'], done['type'], done['data']) == (2, 'done', {'text': 'Learned'})

    qa_cli.main(['learn', 'p1a2', '--url', 'https://shop.example.com/'])
    assert seen[-1]['host'] == 'shop.example.com' and seen[-1]['allow_forms'] is False and seen[-1]['field_values'] == {'phone': '555'}, \
        'kept what was not given again'


def test_a_login_given_in_the_environment_is_used_and_never_written(home, monkeypatch):
    qa_cli.main(['project', 'add', 'shop', 'https://shop.example.com/'])
    monkeypatch.setattr(qa_cli, 'GIVEN_LOGIN', True)
    monkeypatch.setenv('QA_LOGIN_USERNAME', 'tester@example.com')
    monkeypatch.setenv('QA_LOGIN_PASSWORD', 's3cret!')
    profile = qa_cli.Project('shop').profile()
    assert profile.value_for('Password') == 's3cret!' and profile.value_for('Email') == 'tester@example.com'
    assert not qa_cli.Project('shop').login_file.exists()


def test_a_test_run_cut_short_carries_on_from_the_cases_it_had_not_finished(home, monkeypatch):
    import argparse
    import asyncio
    from types import SimpleNamespace

    from qa_agents.functional.cases import TestCase
    from qa_agents.functional.runner import CaseResult

    qa_cli.main(['project', 'add', 'shop', 'http://localhost:9/'])
    project = qa_cli.Project('shop')
    (project.dir / 'site_memory.db').write_bytes(b'')
    cases = [TestCase(id=f'c{n}', kind='workflow', title=f'Case {n}', flows=[], pages=['/'], oracle={}, expected='works') for n in range(3)]
    ran = []

    async def run_case(case, *_, **__):
        ran.append(case.id)
        return CaseResult(case_id=case.id, title=case.title, kind=case.kind, status='passed', actual='ok', weight='confirmable', expected='works')

    monkeypatch.setattr(qa_cli, 'ensure_llm_ready', lambda *a, **k: None)
    monkeypatch.setattr(qa_cli, 'build_cases', lambda *a: list(cases))
    monkeypatch.setattr(qa_cli, 'run_case', run_case)
    monkeypatch.setattr(qa_cli, 'browser_factory', lambda *a, **k: None)
    monkeypatch.setattr(qa_cli, 'KnowledgePackage', lambda path: SimpleNamespace(path=path))
    monkeypatch.setattr(qa_cli, 'LearningMemory', lambda *a, **k: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(qa_cli, 'write_report', lambda *a, **k: project.dir / 'report.html')
    monkeypatch.setattr(qa_cli, 'triage', lambda results, cases: [])
    # A run killed after its first case: its knowledge and checkpoint are there, its results never written
    cut = project.runs_dir / '20261210-010203'
    (cut / 'knowledge').mkdir(parents=True)
    done = CaseResult(case_id='c0', title='Case 0', kind='workflow', status='passed', actual='ok', weight='confirmable', expected='works')
    (cut / qa_cli.CHECKPOINT).write_text(done.model_dump_json() + '\n{"case_id": "c1", "tit', encoding='utf-8')
    assert qa_cli.unfinished_run(project, '') == cut and qa_cli.unfinished_run(project, 'sign-in') is None

    args = argparse.Namespace(feature='', learn_first=False, no_learning=True, no_confirm=True, watch=False, resume=True, build='',
                              username=None, password=None)
    assert asyncio.run(qa_cli.test(project, args)) == qa_cli.DONE
    assert ran == ['c1', 'c2'], 'the finished case is not run again; the half-written one is'
    saved = json.loads((cut / 'results.json').read_text(encoding='utf-8'))
    assert [r['case_id'] for r in saved['results']] == ['c0', 'c1', 'c2']
    assert qa_cli.unfinished_run(project, '') is None, 'a finished run is not resumed again'


def test_the_smoke_suite_is_the_main_journeys_seen_working_and_full_is_everything():
    from qa_agents.functional.cases import TestCase

    def case(n, kind, weight='confirmable'):
        return TestCase(id=f'c{n}', kind=kind, title=f'Case {n}', flows=[], oracle={}, expected='works', weight=weight)

    cases = [case(0, 'validation'), case(1, 'workflow'), case(2, 'feature', 'review'), case(3, 'access'), *[case(n, 'feature') for n in range(4, 24)]]
    smoke = qa_cli.suite_of(cases, 'smoke')
    assert [c.id for c in smoke[:2]] == ['c1', 'c3'] and len(smoke) == qa_cli.SMOKE_MOST
    assert all(c.kind != 'validation' and c.weight == 'confirmable' for c in smoke)
    assert qa_cli.suite_of(cases, 'full') == cases and qa_cli.suite_of(cases[:1], 'smoke') == cases[:1], 'no journey known: every case'
    # One sure case leaves room: the features seen working once fill it, after the sure ones
    few = [case(1, 'access'), case(2, 'feature', 'review'), case(3, 'validation')]
    assert [c.id for c in qa_cli.suite_of(few, 'smoke')] == ['c1', 'c2']


def test_forms_without_accounts_types_no_password_unless_the_owner_saved_a_login(home, monkeypatch):
    from qa_agents.learning_agent.run import build_safety_gate

    qa_cli.main(['project', 'add', 'shop', 'https://shop.example.com/', '--allow-forms', '--no-accounts'])
    project = qa_cli.Project('shop')
    options = qa_cli._learn_options(project, argparse.Namespace(actions=None, watch=False))
    assert options.allow_forms and not options.allow_test_passwords
    gate = build_safety_gate(options.url, project.profile(), options.allow_forms, options.allow_test_passwords)
    typed = gate.evaluate_action('input', {'text': 'x'}, {'attributes': {'type': 'password', 'name': 'password'}}, current_url=options.url)
    assert typed.decision.value != 'allowed', 'no password is typed, so no account is made'

    monkeypatch.setattr(qa_cli, 'getpass', lambda prompt: 's3cret!')
    qa_cli.main(['project', 'login', 'shop', '--username', 'tester@example.com'])
    gate = build_safety_gate(options.url, project.profile(), options.allow_forms, options.allow_test_passwords)
    typed = gate.evaluate_action('input', {'text': 'x'}, {'attributes': {'type': 'password', 'name': 'password'}}, current_url=options.url)
    assert typed.decision.value == 'allowed', "the owner's own saved login is typed"

    qa_cli.main(['project', 'edit', 'shop', '--accounts'])
    assert qa_cli._passwords(project.load())
