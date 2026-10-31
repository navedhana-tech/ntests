// Does the site fail properly? Bad input must be rejected, protected pages must stay protected, and
// missing records must not crash the server. QA_READ_ONLY limits this to requests that change nothing.
import { test } from '@playwright/test';
import { Form, bodyText, go, record, resetTrail, state, submit } from './helpers';

const config = JSON.parse(process.env.QA_CONFIG || '{}');
const readOnly = process.env.QA_READ_ONLY === '1';
test.describe.configure({ timeout: 240000 });

for (const path of (config.protected || []) as string[]) {
  test(`Open ${path} without logging in`, async ({ browser }) => {
    resetTrail('Start a new session, without logging in');
    const page = await (await browser.newContext()).newPage();
    const response = await go(page, path);
    const status = response?.status() || 0;
    const blocked = status === 401 || status === 403 || status === 404 || (await page.locator('input[type=password]').count()) > 0;
    await record('Logged out access', `${path} needs a login`, blocked, 'Sent to login, with no data shown',
      blocked ? 'Sent to login' : `${path} opens without login, HTTP ${status}`, path);
    await page.context().close();
  });
}

for (const path of (config.missing_records || []) as string[]) {
  test(`Open missing record ${path}`, async ({ browser }) => {
    resetTrail('Start a new session');
    const page = await (await browser.newContext()).newPage();
    const status = (await go(page, path))?.status() || 0;
    await record('Missing records', `${path} fails cleanly`, status < 500 && status > 0, 'A not found page, with no server error',
      status >= 500 ? `Missing record ${path} returned HTTP ${status}` : `HTTP ${status}`, path);
    await page.context().close();
  });
}

for (const form of ((readOnly ? [] : config.negative_forms) || []) as Form[]) {
  for (const field of form.fields) {
    if (field.required) {
      test(`${form.name}: "${field.label}" left empty`, async ({ browser }) => {
        resetTrail('Start a new session');
        const page = await (await browser.newContext()).newPage();
        const answer = await submit(page, form, { label: field.label, value: '' });
        const passed = !answer.crashed && !answer.accepted;
        await record('Empty required fields', `${form.name}: "${field.label}" is required`, passed, 'Not submitted, and the field is reported',
          passed ? 'Rejected' : `${form.name} with empty "${field.label}": status ${answer.statuses}`, form.path);
        await page.context().close();
      });
    }
    if (/mail/i.test(`${field.label} ${field.type}`)) {
      test(`${form.name}: invalid email`, async ({ browser }) => {
        resetTrail('Start a new session');
        const page = await (await browser.newContext()).newPage();
        const answer = await submit(page, form, { label: field.label, value: 'not-an-email' });
        const passed = answer.rejected && !answer.crashed && !answer.accepted;
        await record('Invalid input', `${form.name}: email format is enforced`, passed, 'The invalid email is rejected with a message',
          passed ? 'Rejected' : `Invalid email not-an-email was not rejected by ${form.name}: status ${answer.statuses}`, form.path);
        await page.context().close();
      });
    }
    if (field.type === 'password' && form.kind === 'register') {
      test(`${form.name}: short password`, async ({ browser }) => {
        resetTrail('Start a new session');
        const page = await (await browser.newContext()).newPage();
        const answer = await submit(page, form, { label: field.label, value: 'abc' });
        const passed = answer.rejected && !answer.crashed && !answer.accepted;
        await record('Invalid input', `${form.name}: short passwords are rejected`, passed, 'A 3 character password is rejected',
          passed ? 'Rejected' : `${form.name} accepted a password of 3 characters: status ${answer.statuses}`, form.path);
        await page.context().close();
      });
    }
  }
}

test('Wrong login shows one general message', async ({ browser }) => {
  test.skip(readOnly || !config.login, 'No login page, or a read-only run');
  test.skip(!process.env.TEST_USERNAME, 'Needs a known username to compare with');
  const attempt = async (username: string) => {
    resetTrail('Start a new session');
    const page = await (await browser.newContext()).newPage();
    await go(page, config.login);
    await page.locator('input:not([type=hidden]):not([type=password])').first().fill(username);
    await page.locator('input[type=password]').first().fill('Wrong-pass-12345');
    state.trail.push(`Log in as "${username}" with a wrong password`);
    await page.locator('form:has(input[type=password]) button, form:has(input[type=password]) input[type=submit]').first().click();
    await page.waitForLoadState('domcontentloaded');
    return { page, text: (await bodyText(page)).replace(username, '') };
  };
  const known = await attempt(process.env.TEST_USERNAME!);
  const unknown = await attempt('qa-no-such-user-12345');
  const same = known.text === unknown.text;
  await record('Wrong login', 'Wrong login does not reveal whether the user exists', same, 'The same message for both',
    same ? 'Same message' : 'Wrong login reveals whether the user exists: known and unknown users get different messages', config.login);
  await known.page.context().close();
  await unknown.page.context().close();
});
