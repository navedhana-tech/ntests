"""The plan must put what matters first, and only rely on what the model knows. No browser needed."""

from __future__ import annotations

import asyncio
import sqlite3

import pytest

from browser_use.agents.planning.planner import (
    build_test_plan,
    plan_to_markdown,
    read_requirements,
    refine_page_purposes,
    traceability_csv,
)
from browser_use.agents.understanding.model import SCHEMA
from browser_use.exploration.tests.bug_site import REQUIREMENTS


class Model:
    def __init__(self):
        self.db = sqlite3.connect(':memory:')
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        pages = [
            ('/', 'content', 0), ('/catalog', 'listing', 0), ('/product/{id}', 'product', 0), ('/cart', 'cart', 0),
            ('/checkout', 'checkout', 0), ('/login', 'login', 0), ('/contact', 'form', 0), ('/account', 'account', 1),
            ('/terms', 'content', 0),
        ]
        for template, kind, protected in pages:
            self.db.execute('INSERT INTO page_types (template, kind, name, requires_login) VALUES (?, ?, ?, ?)', (template, kind, template, protected))
        self._form('/contact', 'contact-form', [('Your name', 'input', 1), ('Email', 'text', 1)])
        self._form('/login', 'login-form', [('Username', 'input', 1), ('Password', 'password', 1)])
        self._form('/product/{id}', 'add-form', [('Quantity', 'number', 0)])
        self.db.execute("INSERT INTO statements VALUES ('/', 'Free shipping on orders over $50.')")
        self.db.execute("INSERT INTO leads VALUES ('slow_page', '/terms', 'Took 3000 ms')")

    def _form(self, template, name, fields):
        form_id = self.db.execute('INSERT INTO forms (template, form_name) VALUES (?, ?)', (template, name)).lastrowid
        for label, ftype, required in fields:
            self.db.execute('INSERT INTO fields VALUES (?, ?, ?, ?, ?)', (form_id, label, label, ftype, required))

    def query(self, sql, *params):
        return [dict(row) for row in self.db.execute(sql, params)]


@pytest.fixture
def requirements(tmp_path):
    path = tmp_path / 'requirements.md'
    path.write_text(REQUIREMENTS, encoding='utf-8')
    return read_requirements(path)


def test_requirements_are_read_with_ids(tmp_path, requirements):
    assert len(requirements) == 12 and requirements[0].id == 'REQ-1'
    plain = tmp_path / 'r.md'
    plain.write_text('# Title\nSome prose.\n- Users can log in\n1. Users can log out\nAC-7: Totals add up\n', encoding='utf-8')
    assert [(r.id, r.text) for r in read_requirements(plain)] == [
        ('REQ-1', 'Users can log in'), ('REQ-2', 'Users can log out'), ('AC-7', 'Totals add up'),
    ]


def test_main_flows_come_first_and_lesser_pages_rank_low(requirements):
    plan = build_test_plan(Model(), 'http://x', 'test', requirements)
    flows = [t for t in plan.tests if t.phase == 'flow']
    assert flows[0].priority == 'P0'
    p0 = {t.title for t in flows if t.priority == 'P0'}
    assert {'Purchase journey up to payment', 'Log in with valid details', 'Home page opens with its main navigation'} <= p0
    terms = next(t for t in flows if t.target == '/terms')
    assert terms.priority in ('P2', 'P3')
    assert [t.phase for t in plan.tests] == sorted((t.phase for t in plan.tests), key=['flow', 'negative', 'edge', 'other'].index)


def test_plan_covers_negative_edge_and_other_techniques():
    titles = ' | '.join(t.title for t in build_test_plan(Model(), 'http://x', 'test').tests)
    for expected in (
        "leave 'Your name' empty", "invalid email in 'Email'", 'Wrong login shows one general message',
        'Open /account without logging in', 'Missing record: /product/99999', "negative value in 'Quantity'",
        "special characters in 'Email'", 'submit twice', 'Page past the end: /catalog', 'Every product page matches the listing',
        'Site statement holds: Free shipping', 'Every link and asset works', 'Check lead: slow_page',
    ):
        assert expected in titles, expected


def test_requirements_trace_to_tests_and_gaps_are_named(requirements):
    plan = build_test_plan(Model(), 'http://x', 'test', requirements)
    traced = {r for t in plan.tests for r in t.requirements}
    assert {'REQ-2', 'REQ-7'} <= traced
    assert {r.id for r in plan.uncovered_requirements} == {r.id for r in requirements} - traced
    assert traceability_csv(plan).startswith('Requirement,')
    report = plan_to_markdown(plan)
    assert '## Priority flows' in report and '## Edge cases' in report


def test_no_requirements_is_stated_and_production_skips_tests_that_change_data():
    plan = build_test_plan(Model(), 'http://x', 'production')
    assert 'conformance to requirements is not checked' in plan_to_markdown(plan)
    for test in plan.tests:
        expected = test.phase in ('negative', 'edge') and test.changes_data
        assert (test.status == 'skipped on production') == expected, test.title
    assert any(t.phase == 'flow' and t.status == 'planned' for t in plan.tests)
    read_only = next(t for t in plan.tests if t.title.startswith('Missing record'))
    assert read_only.status == 'planned', 'opening a URL changes nothing, so production can run it'


def test_nothing_planned_pays_or_deletes():
    for test in build_test_plan(Model(), 'http://x', 'test').tests:
        assert not any(word in test.title.lower() for word in ('pay for', 'delete', 'purchase now'))


def test_model_can_correct_purposes_and_no_answer_changes_nothing():
    class Answers:
        def __init__(self, kind):
            self.kind = kind

        async def ask(self, prompt, schema):
            if not self.kind:
                return None
            return schema(kind=self.kind) if 'kind' in schema.model_fields else schema(site='A shop')

    model = Model()
    kind = lambda: model.query("SELECT kind FROM page_types WHERE template = '/terms'")[0]['kind']
    assert asyncio.run(refine_page_purposes(model, Answers(None))) == ''
    assert kind() == 'content'
    assert asyncio.run(refine_page_purposes(model, Answers('form'))) == 'A shop'
    assert kind() == 'form'
    assert model.query("SELECT kind FROM page_types WHERE template = '/cart'")[0]['kind'] == 'cart', 'the model must not override evidence'
