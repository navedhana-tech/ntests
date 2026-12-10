"""
Flows the learner saw work, written out as Playwright tests (TypeScript, @playwright/test), so they rerun in CI in seconds,
the same way each time, with no model. Read from the knowledge package only, like every other consumer of the agents:
each flow's latest working observation says what was typed, where the browser went and which API call answered, and those
become the steps and the assertions.

A flow is exported only when its evidence gives something to assert (it went to another page, or a write call answered);
one on a page that needs an id from an earlier step, like /employee/{id}, is left out, as there is no URL to open.
Passwords are never written: they come from QA_LOGIN_PASSWORD (and an unseen username from QA_LOGIN_USERNAME), the same
variables the agents read.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from qa_agents.learning_agent.knowledge import KnowledgePackage
from qa_agents.learning_agent.understanding.site_state import SIGNED_IN

MASKED = '***'
ARIA_ROLES = {'button', 'link', 'textbox', 'checkbox', 'radio', 'combobox', 'listbox', 'option', 'tab', 'menuitem', 'switch',
              'searchbox', 'spinbutton', 'slider', 'row', 'cell', 'heading', 'img', 'dialog'}  # roles named by their text
STATE_FILE = '.auth/state.json'
FLOW_TAG = '@flow-'  # each test is tagged with its flow's id, so a failing test leads back to the flow to repair


def _js(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _route_regex(route: str) -> str:
    """A route as the end of a URL's path; a {placeholder} segment matches any one segment."""
    parts = [re.escape(part) for part in re.split(r'\{[^}]*\}', route)]
    return '[^/]+'.join(parts).replace('/', r'\/') + r'\/?(\?|#|$)'


def _trusted(saved: str, tag: str, name: str) -> str | None:
    """A saved locator as Playwright code, if it is a form that can only be this control: an id or test id, CSS on the
    control's own tag, or a role whose accessible name is the control's. A saved list can hold a neighbour's text or link
    after a wrong match, which these rule out."""
    if re.fullmatch(r'#[\w-]+|\[data-test(id)?="[^"]+"\]', saved) or (tag and saved.startswith(f'{tag}[') and '/' not in saved):
        return f'page.locator({_js(saved)})'
    found = re.fullmatch(r'role=(\w+)\[name="(.*)"\]', saved)
    if found and found[1].lower() in ARIA_ROLES and name and found[2].lower() == name.lower():
        return f'page.getByRole({_js(found[1].lower())}, {{ name: {_js(found[2])}, exact: true }})'
    return None


def locator(component: str, info: dict[str, Any]) -> str:
    """The Playwright locator for a learned control. The learner's saved locators come best first, and one that found the
    control after it moved goes to the top, so the first trusted one is what a repaired test uses. Without one, the id or
    test id the component is named by, then its tag and text."""
    tag = component.split(':')[1] if component.count(':') > 1 else ''
    key = component.split(':', 2)[2].split('@', 1)[0] if component.count(':') > 1 else ''
    name = str(info.get('name') or '')
    for saved in info.get('locators') or []:
        if code := _trusted(str(saved), tag, name):
            return code
    if key.startswith('#'):
        # The learner names a control by its id or data-test(id) attribute; a CSS list matches whichever it was
        stable = json.dumps(key[1:])  # a quoted CSS attribute value
        return f'page.locator({_js(", ".join(f"[{attr}={stable}]" for attr in ("id", "data-test", "data-testid")))})'
    if tag and name:
        return f'page.locator({_js(tag)}, {{ hasText: {_js(name)} }})'
    return f'page.getByText({_js(name)}, {{ exact: true }})'


def _value(text: str, kind: str, env_user: bool, sign_in: bool) -> str:
    if env_user:
        return "secret('QA_LOGIN_USERNAME')"
    if kind == 'password' or text == MASKED:
        # Signing in needs the test login; any other password field (a sign-up) gets a new one, never a saved secret
        return "secret('QA_LOGIN_PASSWORD')" if sign_in else 'newPassword()'
    if re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', text):
        local, domain = text.split('@', 1)
        return f'uniqueEmail({_js(local.split("+", 1)[0] + "@" + domain)})'  # an account made twice must not clash
    return _js(text)


def _action(target: str, kind: str, tag: str, typed: str | None, value: str) -> str:
    if tag == 'select':
        return f'await {target}.selectOption({value})' if typed else f'await {target}.selectOption({{ index: 1 }}) // the learner chose an option it did not record'
    if kind in ('checkbox', 'radio'):
        return f'await {target}.check()'
    if typed is not None:
        return f'await {target}.fill({value})'
    return f'await {target}.click()'


def _calls(observation: dict[str, Any]) -> list[tuple[str, str, int]]:
    """Write calls the flow's last action caused that answered without an error."""
    found = []
    for call in observation.get('calls') or []:
        parts = str(call).split()
        # ponytail: Cloudflare's beacons and challenges (/cdn-cgi/) are the only noise seen so far; add others as sites show them
        if len(parts) != 3 or parts[0] == 'GET' or not parts[2].isdigit() or int(parts[2]) >= 400 or '/cdn-cgi/' in parts[1]:
            continue
        found.append((parts[0], parts[1], int(parts[2])))
    return found


class Exporter:
    def __init__(self, package: KnowledgePackage):
        self.package = package
        files = set(package.manifest.get('files', []))
        read = lambda name, default: package.read(name) if name in files else default
        self.flows = read('behaviour/flows.json', [])
        self.inventory = {c['id']: c for c in read('components/component_inventory.json', [])}
        self.routes = {r['route']: r.get('url') or '' for r in read('structure/routes.json', [])}
        # The working run that typed the most, then the latest: a run cut short (by a bot check, say) can still be judged worked
        self.seen: dict[str, dict[str, Any]] = {}
        for observation in read('evidence/observations.json', []):
            rank = lambda o: (len(o.get('typed') or {}), o.get('run', 0))
            last = self.seen.get(observation['flow'])
            if observation.get('verdict') == 'worked' and (last is None or rank(observation) >= rank(last)):
                self.seen[observation['flow']] = observation

    def kind(self, component: str) -> str:
        return str(self.inventory.get(component, {}).get('type') or '')

    def is_sign_in(self, flow: dict[str, Any], observation: dict[str, Any]) -> bool:
        if flow.get('produces'):
            return SIGNED_IN in flow['produces']
        fields = set(observation.get('controls') or []) | set(observation.get('typed') or {})
        inputs = [c for c in fields if c.split(':')[1:2] == ['input'] and self.kind(c) not in ('checkbox', 'radio', 'submit')]
        # ponytail: an older package has no `produces`; a password among at most two typed fields is a sign-in, not a sign-up
        return any(self.kind(c) == 'password' for c in fields) and len(inputs) <= 2

    def exportable(self) -> tuple[list[tuple[dict, dict]], tuple[dict, dict] | None, list[str]]:
        """(tests, the sign-in flow if any, why each other working flow was left out)."""
        tests, sign_in, skipped = [], None, []
        for flow in self.flows:
            observation = self.seen.get(flow['id'])
            # A flow judged on its last run as not working is left out; one with no verdict yet goes by its evidence
            if flow.get('verdict') not in ('worked', '', None) or observation is None:
                continue
            # A browser action, like going back, is saved as a step with no control: a test opening the page fresh can't repeat it
            browser_only = [str(step.get('name') or 'a browser action') for step in flow.get('steps', []) if not step.get('component')]
            if browser_only or None in (observation.get('controls') or []):
                skipped.append(f"{flow['goal']}: a step uses the browser, not a control ({', '.join(browser_only) or 'unknown'})")
                continue
            fields = [c for c in observation.get('controls') or [] if c.split(':')[1:2] == ['input'] and self.kind(c) not in ('checkbox', 'radio', 'submit')]
            if flow.get('intent', 'normal') != 'normal':
                skipped.append(f"{flow['goal']}: tests bad input, not exported yet")
            elif '{' in flow['page']:
                skipped.append(f"{flow['goal']}: its page needs an id from an earlier step ({flow['page']})")
            elif sign_in is None and self.is_sign_in(flow, observation):
                sign_in = (flow, observation)
            elif fields and not observation.get('typed'):
                skipped.append(f"{flow['goal']}: the run that worked typed nothing into its fields")
            elif not (self.assertions(flow, observation) or _calls(observation)):
                skipped.append(f"{flow['goal']}: the evidence gives nothing to check")
            else:
                tests.append((flow, observation))
        return tests, sign_in, skipped

    def assertions(self, flow: dict[str, Any], observation: dict[str, Any]) -> list[str]:
        out = []
        went = str(observation.get('went_to') or '')
        if went and went != flow['page']:
            out.append(f'await expect(page).toHaveURL(/{_route_regex(went)}/)')
        return out

    def body(self, flow: dict[str, Any], observation: dict[str, Any], sign_in: bool = False) -> list[str]:
        url = urlsplit(self.routes.get(flow['page']) or flow['page'])
        path = url.path + (f'?{url.query}' if url.query else '')  # relative to baseURL
        typed: dict[str, str] = dict(observation.get('typed') or {})
        controls = list(observation.get('controls') or [s['component'] for s in flow.get('steps', [])])
        extra = [c for c in typed if c not in controls]
        last = controls[-1] if controls else ''
        ends_on_button = last.split(':')[1:2] in (['button'], ['a']) or self.kind(last) == 'submit'
        order = controls[:-1] + extra + [last] if ends_on_button else controls + extra
        lines = [f'await page.goto({_js(path)})']
        calls = [] if sign_in else _calls(observation)  # signing in is checked by where it lands; its side calls would make every test flaky
        for n, component in enumerate(order):
            info = self.inventory.get(component, {})
            tag = component.split(':')[1] if component.count(':') > 1 else ''
            text = typed.get(component)
            env_user = sign_in and text in (None, '') and tag == 'input' and self.kind(component) != 'password'
            if env_user or self.kind(component) == 'password':
                text = text or MASKED  # filled from the environment, or made up, even when the run did not record it
            value = _value(text or '', self.kind(component), env_user, sign_in)
            if n == len(order) - 1:
                for i, (method, route, _) in enumerate(calls):
                    lines.append(f'const answer{i} = page.waitForResponse((r) => r.request().method() === {_js(method)} '
                                 f'&& /{_route_regex(route)}/.test(new URL(r.url()).pathname), {{ timeout: 0 }})')  # bounded by the test; a missing button reports itself
            lines.append(_action(locator(component, info), self.kind(component), tag, text, value))
        for i, (_, _, status) in enumerate(calls):
            lines.append(f'expect((await answer{i}).status()).toBe({status})' if status < 300
                         else f'expect((await answer{i}).status()).toBeLessThan(400)')
        return lines + self.assertions(flow, observation)


HELPERS = '''function secret(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`Set ${name}: the test login, as for the ntests agents`);
  return value;
}

function newPassword(): string {
  return `Ntests-${Date.now()}-aA1!`;
}

function uniqueEmail(address: string): string {
  const [local, domain] = address.split('@');
  return `${local}+${Date.now()}${Math.floor(Math.random() * 1000)}@${domain}`;
}
'''


def _indent(lines: list[str]) -> str:
    return '\n'.join(f'  {line}' for line in lines)


def write(package: KnowledgePackage, base_url: str, out: Path) -> dict[str, Any]:
    """Writes a Playwright project into `out` (config, package.json, tests/). Gives what was exported and what was left out."""
    exporter = Exporter(package)
    tests, sign_in, skipped = exporter.exportable()
    tests_dir = out / 'tests'
    tests_dir.mkdir(parents=True, exist_ok=True)
    origin = '{0.scheme}://{0.netloc}'.format(urlsplit(base_url))
    spec = ["import { test, expect } from '@playwright/test';", '', HELPERS,
            '// Written by `qa export-tests` from what the ntests learner saw work. Rewrite freely; exporting again replaces this file.', '']
    for flow, observation in tests:
        spec += [f"test({_js(flow['goal'])}, {{ tag: {_js(FLOW_TAG + flow['id'])} }}, async ({{ page }}) => {{", _indent(exporter.body(flow, observation)), '});', '']
    (tests_dir / 'learned.spec.ts').write_text('\n'.join(spec), encoding='utf-8')
    setup = tests_dir / 'auth.setup.ts'
    if sign_in:
        flow, observation = sign_in
        setup.write_text('\n'.join([
            "import { test as setup, expect } from '@playwright/test';", '', HELPERS,
            f"setup({_js('sign in: ' + flow['goal'])}, {{ tag: {_js(FLOW_TAG + flow['id'])} }}, async ({{ page }}) => {{",
            _indent([*exporter.body(flow, observation, sign_in=True), f"await page.context().storageState({{ path: {_js(STATE_FILE)} }})"]),
            '});', '']), encoding='utf-8')
    elif setup.exists():
        setup.unlink()
    projects = ("[\n    { name: 'setup', testMatch: /auth\\.setup\\.ts/ },\n"
                f"    {{ name: 'learned', dependencies: ['setup'], use: {{ storageState: {_js(STATE_FILE)} }} }},\n  ]") if sign_in else "[{ name: 'learned' }]"
    (out / 'playwright.config.ts').write_text(f'''import {{ defineConfig }} from '@playwright/test';

// Chrome as installed, as the ntests agents use it; PLAYWRIGHT_CHANNEL=chromium uses Playwright's own
export default defineConfig({{
  testDir: './tests',
  retries: process.env.CI ? 1 : 0,
  reporter: [['list'], ['html', {{ open: 'never' }}]],
  use: {{
    baseURL: process.env.BASE_URL ?? {_js(origin)},
    channel: process.env.PLAYWRIGHT_CHANNEL ?? 'chrome',
    trace: 'retain-on-failure',
    actionTimeout: 10_000,  // a control that moved fails in seconds, so qa repair-tests can tell it apart
  }},
  projects: {projects},
}});
''', encoding='utf-8')
    package_json = out / 'package.json'
    if not package_json.exists():  # a person's own dependencies and scripts are kept
        package_json.write_text(json.dumps({'name': 'ntests-learned-tests', 'private': True, 'scripts': {'test': 'playwright test'},
                                            'devDependencies': {'@playwright/test': '^1.50.0'}}, indent=2) + '\n', encoding='utf-8')
    (out / '.gitignore').write_text('node_modules/\n.auth/\ntest-results/\nplaywright-report/\n', encoding='utf-8')
    return {'tests': [f['goal'] for f, _ in tests], 'sign_in': sign_in[0]['goal'] if sign_in else None, 'skipped': skipped, 'out': str(out),
            'flows': [f['id'] for f, _ in tests] + ([sign_in[0]['id']] if sign_in else [])}
