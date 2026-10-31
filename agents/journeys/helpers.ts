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
