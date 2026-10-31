// Complete user journeys that check results, not just that pages open. What to visit comes from the
// site model in QA_CONFIG. Each check is written to QA_RESULTS, and a journey carries on after a failed
// check so one fault doesn't hide the next. Nothing here pays, deletes or places an order.
import { test, Browser, Page } from '@playwright/test';
import * as fs from 'fs';

const config = JSON.parse(process.env.QA_CONFIG || '{}');
const BASE = process.env.BASE_URL || '';
const ADD = /add to (cart|basket|bag)/i;
const MONEY = /[$₹£€]\s?(-?\d[\d,]*(?:\.\d+)?)/;
const SUCCESS = /\b(thanks|thank you|success|sent|saved)\b/i;

let trail: string[] = [];
let problems: string[] = [];
let current: Page | null = null;
let failures = 0;
const watched = new WeakSet<Page>();

async function record(journey: string, check: string, passed: boolean, expected: string, actual: string, route: string) {
  let screenshot = '';
  if (!passed && current && !current.isClosed()) {
    screenshot = `${process.env.QA_RESULTS}.${process.pid}.${++failures}.png`;
    await current.screenshot({ path: screenshot, fullPage: true }).catch(() => { screenshot = ''; });
  }
  fs.appendFileSync(process.env.QA_RESULTS!, JSON.stringify({
    journey, check, passed, expected, actual, route, steps: passed ? [] : [...trail], screenshot, network: passed ? [] : problems.slice(-10),
  }) + '\n');
}

// Opening a page through here keeps what a bug report needs: how the page was reached and what went wrong
async function go(page: Page, path: string) {
  current = page;
  if (!watched.has(page)) {
    watched.add(page);
    page.on('console', m => { if (m.type() === 'error') problems.push(`console: ${m.text().slice(0, 200)}`); });
    page.on('pageerror', e => problems.push(`script error: ${e.message.slice(0, 200)}`));
    page.on('response', r => { if (r.status() >= 400) problems.push(`${r.request().method()} ${new URL(r.url()).pathname} returned ${r.status()}`); });
  }
  if (trail[trail.length - 1] !== `Open ${path}`) trail.push(`Open ${path}`);
  return page.goto(url(path));
}

const money = (text: string | null): number | null => {
  const found = (text || '').match(MONEY);
  return found ? parseFloat(found[1].replace(/,/g, '')) : null;
};
const url = (path: string) => new URL(path, BASE).toString();
const route = (page: Page) => new URL(page.url()).pathname;
const bodyText = (page: Page) => page.locator('body').innerText();

// The money on the line naming this, such as "Items total: $20"
async function moneyOnLine(page: Page, label: RegExp): Promise<number | null> {
  const line = (await bodyText(page)).split('\n').find(l => label.test(l) && MONEY.test(l));
  return line ? money(line) : null;
}
const cartCount = async (page: Page) => {
  const found = (await bodyText(page)).match(/\b(?:cart|basket|bag)\W{0,3}(\d+)\b/i);
  return found ? parseInt(found[1], 10) : null;
};

type Product = { name: string; path: string; price: number | null };

async function allProducts(page: Page): Promise<{ products: Product[]; pages: number; stated: number | null }> {
  const products = new Map<string, Product>();
  const pattern = new RegExp(config.product_pattern);
  let next: string | null = config.listing;
  let pages = 0;
  let stated: number | null = null;
  // Limits keep the load on a real site reasonable
  while (next && pages < (config.max_listing_pages || 5)) {
    await go(page, next);
    pages++;
    const text = await bodyText(page);
    const count = text.match(/\b(\d+)\s+(?:products?|items?|results?)\b/i);
    if (count && stated === null) stated = parseInt(count[1], 10);
    for (const link of await page.locator('a[href]').all()) {
      const href = await link.getAttribute('href');
      const path = href ? new URL(href, page.url()).pathname : '';
      if (pattern.test(path) && !products.has(path)) {
        const row = (await link.locator('xpath=ancestor::*[self::li or self::tr or self::article][1]').count())
          ? await link.locator('xpath=ancestor::*[self::li or self::tr or self::article][1]').innerText() : '';
        products.set(path, { name: (await link.innerText()).trim(), path, price: money(row) });
      }
    }
    const nextLink = page.locator('a[rel="next"]').or(page.getByRole('link', { name: /^next( page)?$/i })).first();
    next = (await nextLink.count()) ? new URL((await nextLink.getAttribute('href'))!, page.url()).pathname + new URL((await nextLink.getAttribute('href'))!, page.url()).search : null;
  }
  // Without seeing the end of the list, a count can't be compared with what the site states
  return { products: [...products.values()].slice(0, config.max_products || 25), pages, stated: next ? null : stated };
}

// Each product gets a fresh session, so its cart holds only what this test added
async function freshPage(browser: Browser): Promise<Page> {
  trail = ['Start a new browser session'];
  problems = [];
  return (await browser.newContext()).newPage();
}

async function addToCart(page: Page, product: Product, quantity?: number): Promise<boolean> {
  await go(page, product.path);
  const add = page.getByRole('button', { name: ADD });
  if (!(await add.count())) return false;
  if (quantity) {
    await page.locator('input[type=number]').first().fill(String(quantity));
    trail.push(`Set quantity to ${quantity}`);
  }
  await add.first().click();
  trail.push(`Click "Add to cart" for ${product.name}`);
  await page.waitForLoadState('domcontentloaded');
  return true;
}

test.describe.configure({ timeout: 300000 });

test('Every product page and cart addition', async ({ page, browser }) => {
  test.skip(!config.listing || !config.product_pattern, 'No listing or product pages seen');
  const journey = 'Every product';
  const { products, stated } = await allProducts(page);
  await record(journey, 'Listing has products', products.length > 0, 'At least one product', `${products.length}`, config.listing);
  if (stated !== null) {
    await record(journey, 'Stated product count matches the listing', stated === products.length,
      `Stated ${stated} products`, `Stated ${stated} products, but the list has ${products.length}`, config.listing);
  }
  for (const product of products) {
    const check = await freshPage(browser);
    const response = await go(check, product.path);
    const name = product.name;
    await record(journey, `${name} page opens`, (response?.status() || 500) < 400, 'Page opens', `HTTP ${response?.status()}`, product.path);
    const shown = money(await bodyText(check));
    await record(journey, `${name} shows a price`, shown !== null, 'A price on the page', shown === null ? `${name} has no price at ${product.path}` : `$${shown}`, product.path);
    if (shown !== null && product.price !== null) {
      await record(journey, `${name} price matches the listing`, shown === product.price, `${product.price} as listed`, `${name}: listed ${product.price}, its page shows $${shown}`, product.path);
    }
    const broken = await check.evaluate(async () => {
      await Promise.all(Array.from(document.images).map(i => i.complete ? null : new Promise(r => { i.onload = i.onerror = r; })));
      return Array.from(document.images).filter(i => !i.naturalWidth).map(i => new URL(i.src).pathname);
    });
    await record(journey, `${name} images load`, !broken.length, 'Every image loads', broken.length ? `Broken image ${broken.join(', ')} on ${product.path}` : 'All loaded', product.path);
    if (config.cart && (await addToCart(check, product))) {
      await go(check, config.cart);
      const cart = await bodyText(check);
      const wrong = products.find(p => p.path !== product.path && cart.includes(p.name));
      await record(journey, `Adding ${name} puts it in the cart`, cart.includes(name), `${name} in the cart`,
        cart.includes(name) ? 'In the cart' : `Adding ${name} put ${wrong ? wrong.name : 'something else'} in the cart: wrong product`, config.cart);
    }
    await check.context().close();
  }
});

test('Cart totals through to checkout', async ({ page, browser }) => {
  test.skip(!config.listing || !config.product_pattern || !config.cart, 'No cart seen');
  const journey = 'Cart and checkout';
  const { products } = await allProducts(page);
  const priced = products.filter(p => p.price !== null);
  test.skip(!priced.length, 'No priced products');

  const cheapest = [...priced].sort((a, b) => a.price! - b.price!)[0];
  const shop = await freshPage(browser);
  const quantity = (await (await go(shop, cheapest.path), shop.locator('input[type=number]').count())) ? 2 : 1;
  await addToCart(shop, cheapest, quantity);
  await go(shop, config.cart);
  const cartTotal = await moneyOnLine(shop, /total/i);
  const wanted = cheapest.price! * quantity;
  await record(journey, 'Cart total follows quantity', cartTotal === wanted, `${quantity} x ${cheapest.price} = ${wanted}`,
    `Cart total for quantity ${quantity} is ${cartTotal}`, config.cart);

  if (config.checkout) {
    await go(shop, config.checkout);
    const checkoutItems = await moneyOnLine(shop, /items|subtotal/i);
    await record(journey, 'Checkout total matches the cart', checkoutItems === cartTotal, `${cartTotal} as in the cart`,
      `Checkout total ${checkoutItems} differs from cart total ${cartTotal}`, config.checkout);
  }
  await shop.context().close();

  const free = (config.statements as string[]).map(s => s.match(/free (?:shipping|delivery)[^.]*?\bover\s*[$₹£€]\s?(\d+)/i)).find(Boolean);
  if (free && config.checkout) {
    const limit = parseFloat(free[1]);
    const dear = priced.find(p => p.price! > limit);
    if (dear) {
      const big = await freshPage(browser);
      await addToCart(big, dear);
      await go(big, config.checkout);
      const shipping = await moneyOnLine(big, /shipping|delivery/i);
      await record(journey, 'Free shipping rule holds', shipping === 0, `Free shipping over ${limit}`,
        `Free shipping is stated over ${limit}, but an order of ${dear.price} pays shipping ${shipping}`, config.checkout);
      await big.context().close();
    }
  }
});

test('Remove from the cart', async ({ page, browser }) => {
  test.skip(!config.listing || !config.product_pattern || !config.cart, 'No cart seen');
  const journey = 'Remove from cart';
  const { products } = await allProducts(page);
  test.skip(!products.length, 'No products');
  const shop = await freshPage(browser);
  const product = products[0];
  await addToCart(shop, product);
  await go(shop, config.cart);
  const before = await cartCount(shop);
  const remove = shop.getByRole('button', { name: /remove|delete/i }).or(shop.getByRole('link', { name: /^remove/i })).first();
  test.skip(!(await remove.count()), 'No remove control');
  await remove.click();
  trail.push('Click the remove control');
  await shop.waitForLoadState('domcontentloaded');
  await go(shop, config.cart);
  const text = await bodyText(shop);
  await record(journey, 'Removed item leaves the cart', !text.includes(product.name), `${product.name} gone`,
    text.includes(product.name) ? `After removing, ${product.name} is still in the cart` : 'Gone', config.cart);
  const after = await cartCount(shop);
  if (before !== null) {
    await record(journey, 'Cart count updates after removal', after !== null && after < before, `Below ${before}`, `Cart count was ${before}, and is ${after} after removing`, config.cart);
  }
  await shop.context().close();
});

test('Search finds products by name', async ({ page }) => {
  test.skip(!config.search || !config.listing || !config.product_pattern, 'No search seen');
  const { products } = await allProducts(page);
  for (const product of products) {
    trail = [];
    await go(page, config.search);
    const box = page.getByRole('searchbox').or(page.getByRole('textbox')).first();
    await box.fill(product.name);
    await box.press('Enter');
    trail.push(`Search for "${product.name}"`);
    await page.waitForLoadState('domcontentloaded');
    const found = await page.getByRole('link', { name: product.name, exact: true }).count();
    await record('Search', `Search finds ${product.name}`, found > 0, `${product.name} in the results`,
      found ? 'Found' : `Search for ${product.name}: not found, no result`, config.search);
  }
});

for (const form of (config.forms || []) as { template: string; name: string; fields: { label: string; type: string }[] }[]) {
  test(`Submit ${form.name}`, async ({ page }) => {
    const failed: string[] = [];
    page.on('response', r => {
      if (r.request().method() !== 'GET' && r.status() >= 400) failed.push(`${r.request().method()} ${new URL(r.url()).pathname} returned ${r.status()}`);
    });
    await go(page, form.template);
    for (const field of form.fields) {
      const value = /mail/i.test(`${field.label} ${field.type}`) ? 'qa.test@example.com' : 'QA test';
      await page.getByLabel(field.label, { exact: true }).first().fill(value);
    }
    const submit = page.locator(`form:has(input,textarea) button, form:has(input,textarea) input[type=submit]`).first();
    await submit.click();
    trail.push(`Fill ${form.fields.map(f => `"${f.label}"`).join(', ')} with valid data and submit`);
    await page.waitForTimeout(800);
    const text = await bodyText(page);
    const says = SUCCESS.test(text);
    await record(`Submit ${form.name}`, 'Success is shown only if the server accepted', !(says && failed.length), 'Success only after the server accepted',
      failed.length ? `${failed.join('; ')} while the page shows success wording` : (says ? 'Accepted and shown' : 'No success wording'), form.template);
  });
}

test('Log in and log out', async ({ page }) => {
  test.skip(!config.login || !process.env.TEST_USERNAME || !process.env.TEST_PASSWORD, 'No login details provided');
  const journey = 'Login';
  await go(page, config.login);
  await page.locator('input:not([type=hidden]):not([type=password])').first().fill(process.env.TEST_USERNAME!);
  await page.locator('input[type=password]').first().fill(process.env.TEST_PASSWORD!);
  await page.locator('form:has(input[type=password]) button, form:has(input[type=password]) input[type=submit]').first().click();
  trail.push('Log in with valid details');
  await page.waitForLoadState('domcontentloaded');
  const inside = route(page) !== config.login && !(await page.locator('input[type=password]').count());
  await record(journey, 'Valid login reaches the signed-in area', inside, 'Past the login page', route(page), config.login);
  const signedIn = route(page);

  const out = page.getByRole('link', { name: /(log|sign) ?out/i }).or(page.getByRole('button', { name: /(log|sign) ?out/i })).first();
  test.skip(!inside || !(await out.count()), 'No logout control');
  await out.click();
  trail.push('Log out');
  await page.waitForLoadState('domcontentloaded');
  await go(page, signedIn);
  const stillIn = !(await page.locator('input[type=password]').count());
  await record(journey, 'Logout ends the session', !stillIn, 'Sent to login after logout',
    stillIn ? `${signedIn} still opens after logout: session not ended` : 'Sent to login', signedIn);
});
