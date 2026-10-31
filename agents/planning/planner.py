"""
Turns the site model and any requirements into a ranked test plan, before anything is tested.
Priority is business impact times likelihood of failure, as read from the model.
"""

from __future__ import annotations

import csv
import io
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

Phase = Literal['flow', 'negative', 'edge', 'other']
PHASE_ORDER = {'flow': 0, 'negative': 1, 'edge': 2, 'other': 3}
# How much a failure on this kind of page hurts
IMPACT = {'checkout': 3, 'cart': 3, 'product': 3, 'login': 3, 'home': 3, 'register': 2, 'form': 2, 'search': 2, 'listing': 2, 'account': 2, 'content': 1}
# How likely each kind of test is to find something, before any signal from the data
BASE_LIKELIHOOD: dict[str, float] = {'flow': 3, 'negative': 2, 'edge': 1.5, 'other': 1}
_STOP_WORDS = {
    'the', 'and', 'for', 'with', 'that', 'this', 'are', 'from', 'not', 'only', 'every', 'each', 'all', 'has', 'have', 'its',
    'show', 'shows', 'shown', 'same', 'page', 'pages', 'other', 'must', 'does', 'into', 'puts', 'over',
}


class Requirement(BaseModel):
    id: str
    text: str


class PlannedTest(BaseModel):
    id: str = ''
    title: str
    phase: Phase
    target: str
    steps: list[str]
    expected: str
    why: str
    priority: str = 'P3'
    score: float = 0.0
    requirements: list[str] = Field(default_factory=list)
    changes_data: bool = False
    status: str = 'planned'  # 'planned' | 'skipped on production'


class TestPlan(BaseModel):
    __test__ = False

    site: str
    environment: str
    tests: list[PlannedTest]
    requirements: list[Requirement] = Field(default_factory=list)
    uncovered_requirements: list[Requirement] = Field(default_factory=list)


def read_requirements(path: str | Path) -> list[Requirement]:
    """Every list item or 'REQ-1:' line is a requirement. Ones without an ID get one."""
    requirements = []
    for raw in Path(path).read_text(encoding='utf-8').splitlines():
        line = re.sub(r'^\s*(?:[-*]|\d+[.)])\s+', '', raw).strip()
        if line == raw.strip() and not re.match(r'^[A-Za-z]+-?\d+\s*:', line):
            continue  # headings and prose
        labelled = re.match(r'^([A-Za-z]+-?\d+)\s*:\s*(.+)$', line)
        if labelled:
            requirements.append(Requirement(id=labelled.group(1), text=labelled.group(2)))
        elif line:
            requirements.append(Requirement(id=f'REQ-{len(requirements) + 1}', text=line))
    return requirements


def _words(text: str) -> set[str]:
    return {w.rstrip('s') for w in re.findall(r'[a-z]{3,}', text.lower()) if w not in _STOP_WORDS}


def _matches(requirement: Requirement, test: PlannedTest) -> bool:
    wanted = _words(requirement.text)
    found = _words(f'{test.title} {test.expected} {test.target}')
    return len(wanted & found) >= 2


def _form_rows(model: Any) -> list[dict[str, Any]]:
    forms = model.query('SELECT f.id, f.template, f.form_name, t.kind FROM forms f JOIN page_types t ON t.template = f.template')
    for form in forms:
        form['fields'] = model.query('SELECT name, type, required FROM fields WHERE form_id = ?', form['id'])
    return [f for f in forms if f['fields']]


def _flows(types: dict[str, dict[str, Any]], forms: list[dict[str, Any]]) -> list[tuple[PlannedTest, str]]:
    by_kind: dict[str, list[str]] = {}
    for template, row in types.items():
        by_kind.setdefault(row['kind'], []).append(template)
    out: list[tuple[PlannedTest, str]] = []

    def flow(title: str, kind: str, target: str, steps: list[str], expected: str, why: str, changes: bool = False) -> None:
        out.append((PlannedTest(title=title, phase='flow', target=target, steps=steps, expected=expected, why=why, changes_data=changes), kind))

    home = '/' if '/' in types else next(iter(types), '/')
    flow('Home page opens with its main navigation', 'home', home, [f'Open {home}'], 'The page loads without errors and its links are present.', 'Every visit starts here.')
    for login in by_kind.get('login', []):
        flow('Log in with valid details', 'login', login, [f'Open {login}', 'Enter a valid username and password', 'Submit'],
             'The user reaches the signed-in area.', 'Everything behind login depends on this.', True)
        flow('Log out ends the session', 'login', login, ['Log in', 'Log out', 'Open an account page again'],
             'The account page asks for login again.', 'A session that survives logout exposes the account.', True)

    products, carts = by_kind.get('product', []), by_kind.get('cart', [])
    listings = by_kind.get('listing', [])
    checkouts = by_kind.get('checkout', [])
    if products and carts:
        route = ' -> '.join([*listings[:1], products[0], carts[0], *checkouts[:1]])
        flow('Purchase journey up to payment', 'checkout' if checkouts else 'cart', route, [
            *([f'Open {listings[0]}'] if listings else []), 'Open a product', 'Add it to the cart', 'Open the cart and check product, quantity and total',
            *(['Open checkout and check the totals match the cart', 'Stop before paying'] if checkouts else []),
        ], 'The chosen product and correct totals carry through every step. Payment is not attempted.', "The site's main business flow.", True)
        flow('Every product adds itself to the cart', 'cart', products[0], ['For each product, add it to the cart', 'Check the cart holds that product'],
             'The cart holds the product that was added.', 'A fault on one product is invisible when testing another.', True)
        flow('Cart total follows quantity', 'cart', carts[0], ['Add a product with quantity 2', 'Check the cart total'],
             'The cart total is the sum of price times quantity.', 'Totals are where money goes wrong.', True)
        flow('Remove from cart updates items, count and total', 'cart', carts[0], ['Add a product', 'Remove it', 'Check the cart, its count and total'],
             'The line is gone, and the cart count and total are updated.', 'Removal must undo adding.', True)
    if checkouts:
        flow('Checkout shipping follows the stated rule', 'checkout', checkouts[0], ['Build carts below and above any stated limit', 'Compare shipping with the statement'],
             "Shipping matches the site's own rule, such as free shipping over a limit.", 'A stated rule is a promise to the customer.', True)
    for search in by_kind.get('search', []):
        flow('Search finds a product by its exact name', 'search', search, [f'Open {search}', 'Search for a known name', 'Check results'],
             'The product is in the results.', 'Search is a main way to reach products.')
    for listing in listings:
        flow(f'Listing is complete across its pages: {listing}', 'listing', listing, ['Open every page of the list', 'Count the items', 'Compare with any stated total'],
             'Items and stated product counts agree.', 'Pagination commonly loses or miscounts items.')
    for form in forms:
        if form['kind'] in ('form', 'register') or (form['kind'] == 'product' and 'review' in str(form['form_name']).lower()):
            flow(f"Submit {form['form_name'] or 'form'} with valid data", form['kind'], form['template'], [f"Open {form['template']}", 'Fill every field with valid data', 'Submit', 'Check the page and the API response agree'],
                 'The data is saved, and success is shown only if the server accepted it.', 'Forms are how the site takes in data.', True)
    for account in by_kind.get('account', []):
        flow(f'Signed-in page works: {account}', 'account', account, ['Log in', f'Open {account}'], 'The page shows the user their own data.', 'Part of the signed-in area.')
    for content in by_kind.get('content', []):
        if content != home:
            flow(f'Page opens: {content}', 'content', content, [f'Open {content}'], 'The page loads without errors.', 'Basic availability.')
    return out


def _negative_and_edge(types: dict[str, dict[str, Any]], forms: list[dict[str, Any]]) -> list[tuple[PlannedTest, str]]:
    out: list[tuple[PlannedTest, str]] = []

    def add(phase: Phase, title: str, kind: str, target: str, steps: list[str], expected: str, why: str, changes: bool = True) -> None:
        out.append((PlannedTest(title=title, phase=phase, target=target, steps=steps, expected=expected, why=why, changes_data=changes), kind))

    for form in forms:
        where, name, kind = form['template'], form['form_name'] or 'form', form['kind']
        for field in form['fields']:
            label, ftype = field['name'], str(field['type'] or '')
            if field['required']:
                add('negative', f"{name}: leave '{label}' empty", kind, where, [f'Open {where}', f"Fill everything except '{label}'", 'Submit'],
                    f"The form isn't submitted and '{label}' is reported.", 'Required fields must be enforced.')
            if 'email' in f'{label} {ftype}'.lower():
                add('negative', f"{name}: invalid email in '{label}'", kind, where, [f"Enter 'not-an-email' in '{label}'", 'Submit'],
                    'The value is rejected by the page and the server.', 'Format rules must hold on the server too.')
            if ftype == 'password' and kind == 'login':
                add('negative', 'Wrong login shows one general message', kind, where, ['Try an unknown user', 'Try a known user with the wrong password', 'Compare messages'],
                    "Both show the same message, which doesn't reveal whether the user exists.", 'Different messages let attackers list accounts.')
            if ftype == 'password' and kind == 'register':
                add('negative', 'Registration rejects a short password', kind, where, ["Enter a 3 character password", 'Submit'],
                    "It's rejected, in line with any stated minimum length.", 'Stated password rules must be enforced.')
            if ftype == 'number':
                for value, label_text in (('0', 'zero'), ('-2', 'negative'), ('1000000', 'huge'), ('1.5', 'decimal')):
                    add('edge', f"{name}: {label_text} value in '{label}'", kind, where, [f"Enter {value} in '{label}'", 'Submit', 'Check any totals'],
                        'Only a whole number in the allowed range is accepted, and no line or total is wrong.', 'Numeric limits are where totals break.')
            elif ftype != 'password':
                add('edge', f"{name}: very long text in '{label}'", kind, where, [f"Enter 5000 characters in '{label}'", 'Submit'],
                    "It's rejected or stored safely, with no server error.", 'Length limits often fail on the server.')
                add('edge', f"{name}: special characters in '{label}'", kind, where, [f"Enter quotes, Unicode and <script>x</script> in '{label}'", 'Submit', 'Check how it is shown'],
                    'No server error, and the text is shown as plain text.', 'Unescaped input breaks pages and allows script injection.')
        if kind != 'login':
            add('edge', f'{name}: submit twice quickly', kind, where, ['Fill the form', 'Submit twice'], 'The data is stored once.', 'Double clicks are common and create duplicates.')

    for template, row in types.items():
        if row['kind'] == 'account' or row['requires_login']:
            add('negative', f'Open {template} without logging in', 'account', template, [f'In a new session, open {template}'], 'The user is sent to login, and no data is shown.', 'Account pages must be protected.', changes=False)
        if '{id}' in template:
            bad = template.replace('{id}', '99999')
            add('negative', f'Missing record: {bad}', row['kind'], template, [f'Open {bad}'], 'A proper not found page, with no server error.', 'Bad IDs reach servers from old links.', changes=False)
        if row['kind'] == 'listing':
            add('edge', f'Page past the end: {template}', 'listing', template, [f'Open {template}?page=99'], 'A proper empty page or not found, with no server error.', 'Paging limits are often unchecked.', changes=False)
        if row['kind'] in ('cart', 'checkout'):
            add('edge', f'Back and refresh during {template}', row['kind'], template, ['Reach the page', 'Press back, forward and refresh', 'Check data'], 'Nothing is lost or repeated.', 'Users navigate mid-flow.')
    return out


def _other(types: dict[str, dict[str, Any]], model: Any) -> list[tuple[PlannedTest, str]]:
    out: list[tuple[PlannedTest, str]] = []

    def add(title: str, kind: str, target: str, steps: list[str], expected: str, why: str) -> None:
        out.append((PlannedTest(title=title, phase='other', target=target, steps=steps, expected=expected, why=why), kind))

    for template, row in types.items():
        if '{id}' in template and row['kind'] == 'product':
            add(f'Every product page matches the listing: {template}', 'product', template, ['Open every product, not just a sample', 'Compare name and price with the listing', 'Check each has a price and image'],
                'Each product shows the same price as the listing, and has a price and a working image.', 'Exploration only samples these pages, so one bad page can hide.')
    for statement in model.query('SELECT template, text FROM statements'):
        add(f"Site statement holds: {statement['text'][:70]}", types.get(statement['template'], {}).get('kind', 'content'), statement['template'], ['Find behaviour the statement describes', 'Check it'],
            f"The site does what it says: {statement['text'][:150]}", "A site's own text is a requirement.")
    site_wide = [
        ('Every link and asset works', 'content', 'site', ['Request every same-site link and image found'], 'None returns an error.', 'Broken links are cheap to find and damage trust.'),
        ('Pages load within 2 seconds', 'content', 'site', ['Time every page'], 'Each loads in under 2 seconds.', 'Slow pages lose users.'),
        ('Controls have accessible names', 'content', 'site', ['Check every link, button and field'], 'Each has a name a screen reader can announce.', 'Basic accessibility.'),
    ]
    for title, kind, target, steps, expected, why in site_wide:
        add(title, kind, target, steps, expected, why)
    for lead in model.query('SELECT kind, target, detail FROM leads'):
        add(f"Check lead: {lead['kind']} on {lead['target'][:50]}", types.get(lead['target'], {}).get('kind', 'content'), lead['target'], ['Reproduce what analysis saw', 'Decide whether it is a bug'],
            'The suspicion is confirmed or dismissed with evidence.', str(lead['detail'])[:200])
    return out


def build_test_plan(model: Any, site: str, environment: str, requirements: list[Requirement] | None = None) -> TestPlan:
    types = {row['template']: row for row in model.query('SELECT * FROM page_types')}
    if '/' in types and types['/']['kind'] == 'content':
        types['/'] = {**types['/'], 'kind': 'home'}
    forms = _form_rows(model)
    requirements = requirements or []
    leads = model.query('SELECT target FROM leads')
    planned = [*_flows(types, forms), *_negative_and_edge(types, forms), *_other(types, model)]

    tests = []
    seen = set()
    for test, kind in planned:
        if test.title in seen:
            continue
        seen.add(test.title)
        test.requirements = [r.id for r in requirements if _matches(r, test)]
        likelihood = BASE_LIKELIHOOD[test.phase]
        if test.requirements:
            likelihood += 1  # someone stated this matters
        if any(lead['target'] in test.target for lead in leads):
            likelihood += 1  # the data already looks suspicious here
        test.score = IMPACT.get(kind, 1) * likelihood
        test.priority = 'P0' if test.score >= 9 else 'P1' if test.score >= 6 else 'P2' if test.score >= 3 else 'P3'
        if test.changes_data and test.phase in ('negative', 'edge') and environment == 'production':
            test.status = 'skipped on production'
        tests.append(test)

    tests.sort(key=lambda t: (PHASE_ORDER[t.phase], -t.score, t.title))
    counters: dict[str, int] = {}
    for test in tests:
        prefix = {'flow': 'F', 'negative': 'N', 'edge': 'E', 'other': 'O'}[test.phase]
        counters[prefix] = counters.get(prefix, 0) + 1
        test.id = f'{prefix}-{counters[prefix]:03d}'
    covered = {req for test in tests for req in test.requirements}
    return TestPlan(site=site, environment=environment, tests=tests, requirements=requirements, uncovered_requirements=[r for r in requirements if r.id not in covered])


def plan_to_markdown(plan: TestPlan) -> str:
    counts: dict[str, int] = {}
    for test in plan.tests:
        counts[test.priority] = counts.get(test.priority, 0) + 1
    lines = [
        f'# Test plan: {plan.site}', '',
        f'Environment: {plan.environment}. {len(plan.tests)} tests: ' + ', '.join(f'{p} {counts.get(p, 0)}' for p in ('P0', 'P1', 'P2', 'P3')) + '.', '',
        'Priority is business impact times likelihood of failure. Requirements and analysis leads raise it.', '',
    ]
    if not plan.requirements:
        lines += ['No requirements were provided, so conformance to requirements is not checked.', '']
    if plan.uncovered_requirements:
        lines += ['## Requirements with no planned test', *[f'- {r.id}: {r.text}' for r in plan.uncovered_requirements], '']
    titles = {'flow': 'Priority flows', 'negative': 'Negative flows', 'edge': 'Edge cases', 'other': 'Other techniques'}
    for phase, title in titles.items():
        lines += [f'## {title}', '| ID | Priority | Test | Target | Requirements | Status | Why |', '| :--- | :--- | :--- | :--- | :--- | :--- | :--- |']
        for t in (t for t in plan.tests if t.phase == phase):
            cells = [t.id, t.priority, t.title, f'`{t.target}`', ', '.join(t.requirements), t.status, t.why]
            lines.append('| ' + ' | '.join(str(c).replace('|', '/') for c in cells) + ' |')
        lines.append('')
    return '\n'.join(lines)


def traceability_csv(plan: TestPlan) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(['Requirement', 'Text', 'Tests', 'Status'])
    for requirement in plan.requirements:
        tests = [t.id for t in plan.tests if requirement.id in t.requirements]
        writer.writerow([requirement.id, requirement.text, ' '.join(tests), 'planned' if tests else 'not covered'])
    return out.getvalue()


class _SitePurpose(BaseModel):
    site: str


class _PageKind(BaseModel):
    kind: Literal['home', 'listing', 'product', 'cart', 'checkout', 'login', 'register', 'search', 'form', 'account', 'content']


async def refine_page_purposes(model: Any, inference: Any) -> str:
    """
    Asks the model about pages the rules could only call 'content'. Rules read evidence such as forms and
    prices, and in testing the model made those readings worse, so it doesn't override them.
    """
    pages = model.query('SELECT t.template, t.name, t.kind, (SELECT p.text FROM pages p WHERE p.template = t.template AND p.text != \'\' LIMIT 1) AS text FROM page_types t')
    for page in pages:
        if page['kind'] != 'content':
            continue
        answer = await inference.ask(f"What kind of web page is this? Title: {page['name']}\nPage text:\n{(page['text'] or '')[:1500]}", _PageKind)
        if answer:
            model.db.execute('UPDATE page_types SET kind = ? WHERE template = ?', (answer.kind, page['template']))
    model.db.commit()
    names = ', '.join(f"{page['template']} ({page['name']})" for page in pages)[:2000]
    purpose = await inference.ask(f'In one sentence, what is this website for? Its pages: {names}', _SitePurpose)
    return purpose.site if purpose else ''
