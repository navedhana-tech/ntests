"""The Playwright export: flows that worked become tests whose steps and checks come from their evidence, secrets never land
in the files, and flows with nothing to check are left out with a reason."""

import json

from qa_agents.functional import playwright_export
from qa_agents.learning_agent.knowledge import KnowledgePackage


def _package(tmp_path, flows, observations, inventory):
    files = {
        'behaviour/flows.json': flows,
        'evidence/observations.json': observations,
        'components/component_inventory.json': inventory,
        'structure/routes.json': [{'route': '/register', 'url': 'https://shop.test/register?ref=x'}],
    }
    for name, data in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(json.dumps(data), encoding='utf-8')
    (tmp_path / 'manifest.json').write_text(json.dumps({'files': list(files)}), encoding='utf-8')
    return KnowledgePackage(tmp_path)


def flow(id, page, goal, verdict='worked', intent='normal'):
    return {'id': id, 'page': page, 'goal': goal, 'verdict': verdict, 'intent': intent, 'steps': []}


def seen(id, run, controls, typed, went_to='', calls=(), verdict='worked'):
    return {'flow': id, 'run': run, 'controls': controls, 'typed': typed, 'went_to': went_to, 'calls': list(calls), 'verdict': verdict}


def test_flows_that_worked_become_playwright_tests(tmp_path):
    inventory = [
        {'id': 'component:input:#email@register', 'type': 'email'},
        {'id': 'component:input:#password@register', 'type': 'password'},
        {'id': 'component:select:#country@register'},
        {'id': 'component:input:#name@register', 'type': 'text'},
        {'id': 'component:button:#register-submit', 'type': 'submit'},
        {'id': 'component:input:user:@login', 'name': 'User', 'locators': ['stable_hash=1', 'input[name="user"]']},
        {'id': 'component:input:#pw@login', 'type': 'password'},
        {'id': 'component:button:sign in:', 'name': 'Sign in', 'locators': ['a:text("Home")', 'role=button[name="Sign in"]']},
        {'id': 'component:li:add:', 'name': 'Add', 'locators': ['role=listitem[name="Add"]']},
    ]
    register = ['component:input:#name@register', 'component:select:#country@register', 'component:button:#register-submit']
    package = _package(tmp_path, [
        flow('reg', '/register', 'Register'),
        flow('login', '/login', 'Sign in', verdict=''),  # no verdict yet: goes by its evidence
        flow('add', '/list', 'Open the add form'),
        flow('edit', '/item/{id}', 'Edit an item'),
        flow('look', '/list', 'Look around'),
        flow('bad', '/register', 'Register with no email', intent='negative'),
        flow('broke', '/list', 'Delete', verdict='did_not_work'),
    ], [
        seen('reg', 1, register, {'component:input:#name@register': 'Ann', 'component:input:#email@register': 'agent+r1@shop.test',
                                  'component:input:#password@register': '***'},
             went_to='/welcome', calls=['POST /api/users 201', 'POST /cdn-cgi/rum 204', 'GET /api/me 200']),
        seen('reg', 2, register, {}, went_to='/'),  # a later run cut short, still judged worked: not the one to export
        seen('login', 1, ['component:input:user:@login', 'component:input:#pw@login', 'component:button:sign in:'], {}, went_to='/home',
             calls=['POST /session 302']),
        seen('add', 1, ['component:li:add:'], {}, went_to='/list/new'),
        seen('edit', 1, ['component:li:add:'], {}, went_to='/item/{id}/saved'),
        seen('look', 1, ['component:li:add:'], {}, went_to='/list'),
        seen('bad', 1, register, {}, went_to='/register'),
        seen('broke', 1, ['component:li:add:'], {}, went_to='/x'),
    ], inventory)

    done = playwright_export.write(package, 'https://shop.test/start', tmp_path / 'out')

    assert done['tests'] == ['Register', 'Open the add form'] and done['sign_in'] == 'Sign in'
    assert [why.split(':')[0] for why in done['skipped']] == ['Edit an item', 'Look around', 'Register with no email']
    spec = (tmp_path / 'out/tests/learned.spec.ts').read_text(encoding='utf-8')
    assert 'await page.goto("/register?ref=x")' in spec
    assert '.fill("Ann")' in spec and 'selectOption({ index: 1 })' in spec
    assert 'uniqueEmail("agent@shop.test")' in spec and 'newPassword()' in spec and '***' not in spec
    # Fields the run filled beyond the flow's own steps go before the button that sends the form
    assert spec.index('uniqueEmail("agent') < spec.index('register-submit')
    assert '/\\/api\\/users\\/?(\\?|#|$)/' in spec and 'toBe(201)' in spec and 'cdn-cgi' not in spec and '/api/me' not in spec
    assert 'toHaveURL(/\\/welcome\\/?(\\?|#|$)/)' in spec
    assert 'page.locator("li", { hasText: "Add" })' in spec, 'a list item has no accessible name to find it by'

    setup = (tmp_path / 'out/tests/auth.setup.ts').read_text(encoding='utf-8')
    assert 'page.locator("input[name=\\"user\\"]").fill(secret(\'QA_LOGIN_USERNAME\'))' in setup
    assert "fill(secret('QA_LOGIN_PASSWORD'))" in setup and '/session' not in setup
    assert 'getByRole("button", { name: "Sign in", exact: true })' in setup, "a neighbour's saved locator is not trusted"
    config = (tmp_path / 'out/playwright.config.ts').read_text(encoding='utf-8')
    assert '"https://shop.test"' in config and "dependencies: ['setup']" in config

    # Exporting again keeps a person's package.json, and drops a sign-in step that is no longer known
    (tmp_path / 'out/package.json').write_text('{"name": "mine"}', encoding='utf-8')
    package = _package(tmp_path, [flow('add', '/list', 'Open the add form')], [seen('add', 1, ['component:li:add:'], {}, went_to='/list/new')], inventory)
    playwright_export.write(package, 'https://shop.test/', tmp_path / 'out')
    assert json.loads((tmp_path / 'out/package.json').read_text(encoding='utf-8')) == {'name': 'mine'}
    assert not (tmp_path / 'out/tests/auth.setup.ts').exists()
    assert "[{ name: 'learned' }]" in (tmp_path / 'out/playwright.config.ts').read_text(encoding='utf-8')


def test_a_locator_the_learner_healed_is_used_and_one_for_another_control_is_not():
    button = 'component:button:#register-submit'
    healed = playwright_export.locator(button, {'name': 'Register', 'locators': ['stable_hash=9', '#signup', '#register-submit']})
    assert healed == 'page.locator("#signup")'
    polluted = playwright_export.locator(button, {'name': 'Register', 'locators': ['div.card', 'role=listitem[name="Register"]', 'role=button[name="Cancel"]']})
    assert 'register-submit' in polluted, 'a locator for another tag, role or name falls back to the id'



def test_a_flow_with_a_browser_step_is_left_out_with_why(tmp_path):
    back = {**flow('back', '/welcome', 'Go back to the form'), 'steps': [{'component': None, 'name': 'go_back'}]}
    package = _package(tmp_path, [back], [seen('back', 1, [None], {}, went_to='/register')], [])
    done = playwright_export.write(package, 'https://shop.test/', tmp_path / 'out')
    assert done['tests'] == [] and done['skipped'] == ['Go back to the form: a step uses the browser, not a control (go_back)']
