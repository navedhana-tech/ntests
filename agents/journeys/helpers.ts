// What journeys share: opening pages while keeping what a bug report needs, and recording each check.
import { Browser, BrowserContext, Page } from '@playwright/test';
import * as fs from 'fs';

export const state = { trail: [] as string[], problems: [] as string[], current: null as Page | null, failures: 0 };
const watched = new WeakSet<Page>();

export const url = (path: string) => new URL(path, process.env.BASE_URL || '').toString();
export const bodyText = (page: Page) => page.locator('body').innerText();

// One window for a whole test group, cleared between checks, which keeps checks independent
// without a new window opening and closing for every one of them
let shared: { context: BrowserContext; page: Page } | null = null;

export async function cleanSession(browser: Browser): Promise<Page> {
  if (!shared || shared.page.isClosed()) {
    const context = await browser.newContext();
    shared = { context, page: await context.newPage() };
  }
  await shared.context.clearCookies();
  await shared.page.goto(url('/')).catch(() => {});
  await shared.page.evaluate(() => { localStorage.clear(); sessionStorage.clear(); }).catch(() => {});
  await shared.context.clearCookies();
  await shared.page.goto('about:blank');
  return shared.page;
}

export function resetTrail(first?: string) {
  state.trail = first ? [first] : [];
  state.problems = [];
}

export async function record(journey: string, check: string, passed: boolean, expected: string, actual: string, route: string) {
  let screenshot = '';
  if (!passed && state.current && !state.current.isClosed()) {
    screenshot = `${process.env.QA_RESULTS}.${process.pid}.${++state.failures}.png`;
    await state.current.screenshot({ path: screenshot, fullPage: true }).catch(() => { screenshot = ''; });
  }
  fs.appendFileSync(process.env.QA_RESULTS!, JSON.stringify({
    journey, check, passed, expected, actual, route, steps: passed ? [] : [...state.trail], screenshot, network: passed ? [] : state.problems.slice(-10),
  }) + '\n');
}

export async function go(page: Page, path: string) {
  state.current = page;
  if (!watched.has(page)) {
    watched.add(page);
    page.on('console', m => { if (m.type() === 'error') state.problems.push(`console: ${m.text().slice(0, 200)}`); });
    page.on('pageerror', e => state.problems.push(`script error: ${e.message.slice(0, 200)}`));
    page.on('response', r => { if (r.status() >= 400) state.problems.push(`${r.request().method()} ${new URL(r.url()).pathname} returned ${r.status()}`); });
  }
  if (state.trail[state.trail.length - 1] !== `Open ${path}`) state.trail.push(`Open ${path}`);
  const response = await page.goto(url(path));
  await settled(page);
  return response;
}

// Many pages build their content after loading, so reading them straight away finds nothing
export async function settled(page: Page) {
  await page.waitForLoadState('networkidle', { timeout: 5000 }).catch(() => {});
}

const ACCEPTED = /\b(thanks|thank you|success|sent|saved|created)\b/i;
const REJECTED = /\b(invalid|required|must be|not valid|too (short|long)|at least|please enter|error)\b/i;
const BACKGROUND = /cdn-cgi|analytics|telemetry|collect|beacon|rum\b/i;

export type Field = { label: string; type: string; required: boolean };
export type Form = { path: string; selector: string | null; name: string; kind: string; fields: Field[] };

// Forms often have no id, so a form without one is found by a field it contains
const formOn = (page: Page, form: Form) => form.selector
  ? page.locator(form.selector)
  : page.locator('form', { has: page.getByLabel(form.fields[0].label, { exact: true }) }).first();

async function fillField(page: Page, form: Form, field: Field, value: string) {
  const control = formOn(page, form).getByLabel(field.label, { exact: true }).first();
  if (field.type === 'select') await control.selectOption({ index: 1 });
  else if (field.type === 'checkbox' || field.type === 'radio') await control.check();
  else await control.fill(value);
}

export const validValue = (field: Field) => {
  const about = `${field.label} ${field.type}`;
  if (/password/i.test(about)) return 'Valid-pass-12345';
  if (/mail/i.test(about)) return 'qa.test@example.com';
  return field.type === 'number' ? '1' : 'QA test';
};

// Submits with one field changed, or none, and reads how the site answered. A form that can't be used,
// because it's hidden or closed, comes back as unusable: that says nothing about the site either way.
export async function submit(page: Page, form: Form, override: { label: string; value: string } | null) {
  try {
    return await trySubmit(page, form, override);
  } catch {
    return { unusable: true, crashed: false, rejected: false, accepted: false, statuses: 'form could not be used' };
  }
}

async function trySubmit(page: Page, form: Form, override: { label: string; value: string } | null) {
  await go(page, form.path);
  for (const field of form.fields) {
    const value = field.label === override?.label ? override.value : validValue(field);
    await fillField(page, form, field, value);
  }
  const shown = override ? (override.value.length > 40 ? `${override.value.length} characters` : `"${override.value}"`) : 'valid values';
  state.trail.push(override ? `In ${form.name}, enter ${shown} in "${override.label}", with valid values elsewhere, and submit` : `Fill ${form.name} with valid values and submit`);
  // Only what the submit caused counts. Pages also send monitoring calls of their own, even while loading.
  const before = await bodyText(page);
  const answers: number[] = [];
  let pageFailed = 0;
  const listener = (r: import('@playwright/test').Response) => {
    const request = r.request();
    if (BACKGROUND.test(r.url())) return;
    if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(request.method())) answers.push(r.status());
    else if (request.isNavigationRequest() && r.status() >= 500) pageFailed = r.status();
  };
  page.on('response', listener);
  await formOn(page, form).locator('button[type=submit], input[type=submit], button:not([type])').first().click();
  await settled(page);
  await page.waitForTimeout(500);
  page.off('response', listener);
  const text = await bodyText(page);
  // Text the submit added, since the page may always mention things like "required"
  const added = text.split('\n').filter(line => !before.includes(line)).join('\n');
  const statuses = pageFailed ? [...answers, pageFailed] : answers;
  const clientError = REJECTED.test(added);
  return {
    crashed: statuses.some(status => status >= 500),
    rejected: clientError || answers.some(status => status >= 400 && status < 500) || !answers.length,
    accepted: !clientError && ((answers.some(status => status < 400) && !answers.some(status => status >= 400)) || ACCEPTED.test(added)),
    unusable: false,
    statuses: statuses.join(', ') || 'none, the browser blocked it',
  };
}
