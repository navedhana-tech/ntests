"""The site model must describe the buggy shop correctly, from each perspective, after a real run."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from browser_use.agents.understanding.model import SiteModel, build_site_model, classify_page, render_understanding, template_of
from browser_use.exploration.tests.bug_site import PASSWORD
from browser_use.knowledge import WebsiteKnowledgeStore
from run_bug_benchmark import run_site


def test_urls_group_into_page_types():
    assert template_of('/product/12') == '/product/{id}'
    assert template_of('/catalogue/sophies-world_966/index.html') == '/catalogue/{id}/index.html'
    assert template_of('/account/orders') == '/account/orders'
    assert template_of('/') == '/'
    assert template_of('/product/01M697KKYW9C8HY4GAQA0HDN73') == '/product/{id}'
    assert template_of('/hand-tools') == '/hand-tools'


def test_page_purposes_read_evidence_rather_than_words():
    password = [{'type': 'password'}]
    assert classify_page('/auth/login', 'Login', '', ['Register your account', 'Login'], password, 0) == 'login'
    assert classify_page('/register', 'Register', '', ['Create'], password, 0) == 'register'
    assert classify_page('/category/tools', 'Tools', '', [], [{'type': 'checkbox'}], 9) == 'listing'
    assert classify_page('/contact', 'Contact', '', [], [{'type': 'text', 'required': True}], 0) == 'form'


@pytest.fixture(scope='module')
def model(tmp_path_factory):
    run = run_site(None, 100, 'fast')
    assert 'report' in run, run.get('error')
    store = WebsiteKnowledgeStore(storage_dir=Path(run['report']).parents[1] / 'knowledge', enable_vector=True)
    built = build_site_model(store, '127.0.0.1', tmp_path_factory.mktemp('model'))
    yield built
    built.close()


def test_page_types_and_purposes(model: SiteModel):
    kinds = {row['template']: row['kind'] for row in model.query('SELECT template, kind FROM page_types')}
    assert kinds['/product/{id}'] == 'product'
    assert kinds['/login'] == 'login'
    assert kinds['/cart'] == 'cart'
    assert kinds['/contact'] == 'form'
    assert model.query("SELECT pages FROM page_types WHERE template = '/product/{id}'")[0]['pages'] >= 2


def test_graph_answers_relationship_questions(model: SiteModel):
    assert 'page:/login' in model.neighbours('/')['to'], 'the site links to login from every page'
    assert not any(row['name'].startswith('127.0.0.1') for row in model.query('SELECT name FROM page_types'))
    assert {row['name'] for row in model.query("SELECT name FROM page_types WHERE template IN ('/', '/account')")} == {'Welcome - Shop', 'Account - Shop'}
    assert not model.query("SELECT 1 FROM leads WHERE target LIKE '%/checkout/pay%'")
    node_types = {data['type'] for _, data in model.graph.nodes(data=True)}
    assert {'page', 'control', 'form', 'field', 'api'} <= node_types
    assert any(data['relation'] == 'CALLS' for _, _, data in model.graph.edges(data=True))
    assert (model.folder / 'site_graph.graphml').exists()


def test_database_holds_forms_values_statements_and_apis(model: SiteModel):
    contact = model.query("SELECT fi.name, fi.required FROM fields fi JOIN forms f ON f.id = fi.form_id WHERE f.template = '/contact'")
    assert {'Your name', 'Email', 'Message'} <= {row['name'] for row in contact}
    assert model.query("SELECT 1 FROM page_values WHERE kind = 'money' AND value = '$10'")
    assert any('Free shipping' in row['text'] for row in model.query('SELECT text FROM statements'))
    assert model.query("SELECT 1 FROM api_calls WHERE endpoint = '/api/contact' AND status = 500")


def test_search_uses_keywords_and_meaning(model: SiteModel):
    assert any('/contact' in url for url in model.search('Send message'))
    assert model.search('Product Alpha')
    assert model.search('zzzzqqq') == []
    pytest.importorskip('sentence_transformers')
    assert any('/settings' in url or '/account' in url or '/login' in url for url in model.search('log in to my account'))


def test_analysis_produces_leads_for_planted_bugs(model: SiteModel):
    leads = model.query('SELECT kind, target, detail FROM leads')
    kinds = {lead['kind'] for lead in leads}
    assert 'success_after_api_failure' in kinds  # the contact form says thanks after a 500
    assert 'slow_page' in kinds or 'no_accessible_name' in kinds


def test_inconsistent_value_lead_compares_one_product_only():
    run = run_site(set(), 100, 'fast')
    assert 'report' in run, run.get('error')
    kinds = {lead['kind'] for lead in run['leads']}
    assert 'inconsistent_value' not in kinds and 'success_after_api_failure' not in kinds, run['leads']


def test_understanding_report_is_readable_and_holds_no_secret(model: SiteModel):
    report = render_understanding(model)
    for section in ('## Pages by importance', '```mermaid', '## Forms', '## APIs seen', '## Leads to test'):
        assert section in report
    assert PASSWORD not in report
    assert PASSWORD.encode() not in (model.folder / 'site_model.db').read_bytes()
    assert PASSWORD.encode() not in (model.folder / 'site_graph.json').read_bytes()
