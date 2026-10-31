// What happens at the limits? Odd numbers, very long text, special characters and repeated submits.
// A form that already fails with valid data is skipped here, since that is a bug of its own, not an edge.
import { test, Browser } from '@playwright/test';
import { Field, Form, bodyText, go, record, resetTrail, state, submit, validValue } from './helpers';

const config = JSON.parse(process.env.QA_CONFIG || '{}');
const PROBE = '<b id="qa-probe">x</b>';
const forms: Form[] = config.negative_forms || [];
const isText = (f: Field) => !['number', 'password'].includes(f.type) && !/mail/i.test(`${f.label} ${f.type}`);

async function session(browser: Browser) {
  resetTrail('Start a new session');
  return (await browser.newContext()).newPage();
}

test.describe.configure({ timeout: 240000 });

for (const form of forms) {
  test(`Limits of ${form.name}`, async ({ browser }) => {
    const first = await session(browser);
    const baseline = await submit(first, form, null);
    await first.context().close();
    test.skip(baseline.crashed, 'The form already fails with valid data');

    for (const field of form.fields) {
      if (field.type === 'number') {
        for (const [value, wording] of [['-2', 'Negative'], ['0', 'Zero']]) {
          const page = await session(browser);
          const answer = await submit(page, form, { label: field.label, value });
          const passed = !answer.crashed && !answer.accepted;
          await record('Numeric limits', `${form.name}: ${wording.toLowerCase()} "${field.label}"`, passed, `${value} is rejected`,
            passed ? 'Rejected' : `${wording} ${field.label.toLowerCase()} ${value} was accepted by ${form.name}: status ${answer.statuses}`, form.path);
          await page.context().close();
        }
        for (const value of ['1000000', '1.5']) {
          const page = await session(browser);
          const answer = await submit(page, form, { label: field.label, value });
          await record('Numeric limits', `${form.name}: ${value} in "${field.label}" causes no server error`, !answer.crashed, 'No server error',
            answer.crashed ? `${value} in "${field.label}" caused a server error in ${form.name}: status ${answer.statuses}` : 'No server error', form.path);
          await page.context().close();
        }
      }
      if (!isText(field)) continue;

      const long = await session(browser);
      const longAnswer = await submit(long, form, { label: field.label, value: 'a'.repeat(5000) });
      await record('Length limits', `${form.name}: very long "${field.label}"`, !longAnswer.crashed, 'Rejected or stored, with no server error',
        longAnswer.crashed ? `Very long text in "${field.label}" caused a server error in ${form.name}: status ${longAnswer.statuses}` : 'No server error', form.path);
      await long.context().close();

      const quote = await session(browser);
      const quoteAnswer = await submit(quote, form, { label: field.label, value: `o'clock "quoted" é 日本 🙂` });
      await record('Special characters', `${form.name}: quotes and Unicode in "${field.label}"`, !quoteAnswer.crashed, 'No server error',
        quoteAnswer.crashed ? `A quote in "${field.label}" caused a server error in ${form.name}: status ${quoteAnswer.statuses}` : 'No server error', form.path);
      await quote.context().close();

      const markup = await session(browser);
      await submit(markup, form, { label: field.label, value: PROBE });
      const unescaped = (await markup.locator('#qa-probe').count()) > 0;
      await record('Special characters', `${form.name}: markup in "${field.label}" is shown as text`, !unescaped, 'Shown as plain text',
        unescaped ? `Markup in "${field.label}" is rendered as HTML, so script can be reflected unescaped, in ${form.name}` : 'Shown as text', form.path);
      await markup.context().close();
    }

    // Repeating a submit should not store the data twice, as far as the page can show it
    const text = form.fields.find(isText);
    if (text && form.kind !== 'search') {
      const token = `qa-repeat-${Date.now()}-${form.name}`;
      const page = await session(browser);
      await submit(page, form, { label: text.label, value: token });
      await submit(page, form, { label: text.label, value: token });
      await go(page, form.path);
      const copies = (await bodyText(page)).split(token).length - 1;
      await record('Repeated submit', `${form.name}: submitting twice stores once`, copies <= 1, 'At most one copy is shown',
        copies > 1 ? `Submitting ${form.name} twice stored ${copies} copies: duplicate data` : `${copies} shown`, form.path);
      state.current = null;
      await page.context().close();
    }
  });
}
