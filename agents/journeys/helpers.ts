// What journeys share: opening pages while keeping what a bug report needs, and recording each check.
import { Page } from '@playwright/test';
import * as fs from 'fs';

export const state = { trail: [] as string[], problems: [] as string[], current: null as Page | null, failures: 0 };
const watched = new WeakSet<Page>();

export const url = (path: string) => new URL(path, process.env.BASE_URL || '').toString();
export const bodyText = (page: Page) => page.locator('body').innerText();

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
  return page.goto(url(path));
}

const ACCEPTED = /\b(thanks|thank you|success|sent|saved|created|welcome)\b/i;

export type Field = { label: string; type: string; required: boolean };
export type Form = { path: string; selector: string; name: string; kind: string; fields: Field[] };

export const validValue = (field: Field) => {
  const about = `${field.label} ${field.type}`;
  if (/password/i.test(about)) return 'Valid-pass-12345';
  if (/mail/i.test(about)) return 'qa.test@example.com';
  return field.type === 'number' ? '1' : 'QA test';
};

// Submits with one field changed, or none, and reads how the site answered
export async function submit(page: Page, form: Form, override: { label: string; value: string } | null) {
  const answers: number[] = [];
  let pageFailed = 0;
  const listener = (r: import('@playwright/test').Response) => {
    if (r.request().method() !== 'GET') answers.push(r.status());
    else if (r.request().isNavigationRequest() && r.status() >= 500) pageFailed = r.status();
  };
  page.on('response', listener);
  await go(page, form.path);
  for (const field of form.fields) {
    const value = field.label === override?.label ? override.value : validValue(field);
    await page.locator(form.selector).getByLabel(field.label, { exact: true }).first().fill(value);
  }
  const shown = override ? (override.value.length > 40 ? `${override.value.length} characters` : `"${override.value}"`) : 'valid values';
  state.trail.push(override ? `In ${form.name}, enter ${shown} in "${override.label}", with valid values elsewhere, and submit` : `Fill ${form.name} with valid values and submit`);
  await page.locator(form.selector).locator('button, input[type=submit]').first().click();
  await page.waitForTimeout(800);
  const text = await bodyText(page);
  page.off('response', listener);
  const statuses = pageFailed ? [...answers, pageFailed] : answers;
  return {
    crashed: statuses.some(status => status >= 500),
    rejected: answers.some(status => status >= 400 && status < 500) || !answers.length,
    accepted: (answers.some(status => status < 400) && !answers.some(status => status >= 400)) || ACCEPTED.test(text),
    statuses: statuses.join(', ') || 'none, the browser blocked it',
  };
}
