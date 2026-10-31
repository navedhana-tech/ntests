// Opens each page in a clean session and records its errors, in the same wording exploration stores.
import { test } from '@playwright/test';
import * as fs from 'fs';

const routes: string[] = JSON.parse(process.env.QA_ROUTES || '[]');

test('Revisit pages', async ({ browser }) => {
  test.setTimeout(240000);
  const errors = new Set<string>();
  for (const route of routes) {
    const context = await browser.newContext();
    const page = await context.newPage();
    page.on('console', message => { if (message.type() === 'error') errors.add(`console.error: ${message.text()}`); });
    page.on('pageerror', error => errors.add(`Uncaught error: ${error.message}`));
    page.on('response', response => { if (response.status() >= 400) errors.add(`HTTP ${response.status()} ${response.url().split('?')[0]}`); });
    await page.goto(new URL(route, process.env.BASE_URL).toString()).catch(() => {});
    await page.waitForTimeout(1000);
    await context.close();
  }
  fs.writeFileSync(process.env.QA_RESULTS!, JSON.stringify([...errors]));
});
