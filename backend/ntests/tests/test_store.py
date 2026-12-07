"""The data layer: app.db read and written as the Rust app did, paths, and logins in the OS keychain."""

import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from ntests import Error, paths, secrets
from ntests.models import Plan, ProjectInput, Run, RunOptions, Settings, from_wire, wire
from ntests.store import Store, new_id, now


def _input(name, url):
    return ProjectInput(name=name, url=url, environment='staging')


def test_host_is_read_from_an_absolute_url():
    assert paths.host_of('https://Shop.Example.com:8443/a?b') == 'shop.example.com'
    assert paths.host_of('http://user:pw@127.0.0.1:5000/') == '127.0.0.1'
    assert paths.host_of('http://[::1]:80/') == '::1'
    assert paths.host_of('example.com') is None


def test_the_data_folder_is_ntests_home_when_set(monkeypatch, tmp_path):
    monkeypatch.setenv('NTESTS_HOME', str(tmp_path))
    assert paths.app_db() == tmp_path / 'app.db' and paths.knowledge_dir('p1') == tmp_path / 'projects' / 'p1' / 'website_knowledge'


def test_an_app_db_from_before_agents_keeps_its_runs_as_the_learners(tmp_path):
    path = tmp_path / 'app.db'
    db = sqlite3.connect(path)
    db.executescript("""CREATE TABLE runs (id TEXT PRIMARY KEY, project_id TEXT NOT NULL, status TEXT NOT NULL, visits INTEGER, actions INTEGER,
        headless INTEGER, allow_forms INTEGER, vision INTEGER, started_at TEXT, ended_at TEXT, exit_code INTEGER, pid INTEGER, log_path TEXT,
        summary TEXT DEFAULT '');
        INSERT INTO runs VALUES ('r1', 'p1', 'completed', 2, 40, 0, 0, 0, '2026-11-01', NULL, 0, NULL, 'r1.log', 'done');""")
    db.close()
    run = Store(path).run('r1')
    assert (run.agent_id, run.summary) == ('learning', 'done')
    Store(path)  # opening it again doesn't add the columns twice


def test_projects_runs_plans_triage_and_settings_round_trip(tmp_path):
    store = Store(tmp_path / 'app.db')
    with pytest.raises(Error, match='name'):
        store.create_project(_input('', 'https://x.test/'))
    with pytest.raises(Error, match='absolute'):
        store.create_project(_input('Shop', 'x.test'))
    shop = store.create_project(_input('Shop', 'https://x.test/'))
    assert store.find_project('shop').id == shop.id
    with pytest.raises(Error) as missing:
        store.project('nope')
    assert missing.value.code == 'not_found'

    run = Run(id=new_id('r'), project_id=shop.id, group_id='g', status='running', visits=2, actions=40, headless=True,
              allow_forms=False, vision=False, started_at=now(), log_path='x.log')
    store.insert_run(run)
    store.finish_run(run.id, 'stopped', None, 'Stopped by you')
    store.finish_run(run.id, 'failed', 1, 'ignored')
    assert store.run(run.id).status == 'stopped', 'an ended run keeps how it ended'
    assert [r.id for r in store.group('g')] == [run.id]

    plan = Plan(id=new_id('pl'), project_id=shop.id, name='Nightly', steps=[RunOptions(visits=1, agent='functional')],
                schedule='daily 02:00', created_at=now())
    store.save_plan(plan)
    store.set_plan_started(plan.id, '2026-12-01T02:00:00+05:30')
    plan.name = 'Every night'
    store.save_plan(plan)
    saved = store.plan(plan.id)
    assert (saved.name, saved.steps[0].agent, saved.last_started_at) == ('Every night', 'functional', '2026-12-01T02:00:00+05:30')

    store.set_triage(shop.id, 'f1', 'not_a_bug', 'by design', 3)
    assert store.triage(shop.id)['f1'] == ('not_a_bug', 'by design', 3)
    with pytest.raises(Error):
        store.set_triage(shop.id, 'f1', 'maybe', '', 0)

    settings = store.settings()
    settings.default_visits = 3
    store.save_settings(settings)
    assert store.settings().default_visits == 3

    first = store.notify('pass', 'Run ended', '', shop.id, run.id)
    store.mark_notifications_read()
    assert store.notifications(5)[0].id == first.id and store.notifications(5)[0].read

    store.delete_project(shop.id)
    assert not store.projects() and not store.runs(None, 10) and not store.plans(None)


def test_settings_saved_before_a_field_existed_keep_its_default(tmp_path):
    store = Store(tmp_path / 'app.db')
    store.db.execute("""INSERT INTO settings VALUES ('settings', '{"python":"py","theme":"dark"}')""")
    assert (store.settings().python, store.settings().theme, store.settings().default_actions) == ('py', 'dark', 40)


def test_the_wire_is_camel_case_both_ways():
    assert wire(RunOptions(group_id='g'))['groupId'] == 'g'
    assert from_wire(Settings, {'defaultVisits': 5, 'unknown': 1}).default_visits == 5


def test_the_rust_apps_own_app_db_opens(tmp_path):
    real = Path(os.environ.get('APPDATA', '')) / 'ntests' / 'app.db'
    if not real.is_file():
        pytest.skip('no app.db from the Rust app on this machine')
    for suffix in ('', '-wal', '-shm'):  # a copy, so the real one is never changed
        if Path(f'{real}{suffix}').is_file():
            shutil.copy(f'{real}{suffix}', tmp_path / f'app.db{suffix}')
    store = Store(tmp_path / 'app.db')
    for project in store.projects():
        store.plans(project.id), store.triage(project.id)
    store.runs(None, 1000), store.notifications(300), store.settings()


@pytest.mark.skipif(sys.platform != 'win32', reason='the Rust app kept Windows logins as generic credentials named <user>.ntests')
def test_a_login_saved_by_the_rust_app_is_read_and_one_saved_here_is_where_it_looks():
    project = new_id('ptest')
    # cmdkey writes a generic credential as the Rust keyring crate did: named "<user>.ntests", the value in UTF-16
    subprocess.run(['cmdkey', f'/generic:{project}:password.ntests', f'/user:{project}:password', '/pass:s3cret'], check=True,
                   capture_output=True)
    try:
        assert secrets.read(project, 'Password') == 's3cret'
        secrets.save(project, 'password', 'changed')
        assert secrets.read(project, 'password') == 'changed'
    finally:
        secrets.delete(project, 'password')
    assert secrets.read(project, 'password') is None
    secrets.delete(project, 'password')  # deleting what is gone is fine
    with pytest.raises(Error):
        secrets.save(project, ' ', 'x')
