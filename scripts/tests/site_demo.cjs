// Offline Chromium checks for the interactive homepage. Run with node --test scripts/tests/site_demo.cjs.
const assert = require('node:assert/strict');
const {before, after, test} = require('node:test');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const {chromium} = require('playwright');

const site = path.resolve(__dirname, '../../site');
const origin = 'https://railfanai.test';
let browser;
before(async () => { browser = await chromium.launch({executablePath: process.env.CHROME_PATH}); });
after(async () => { await browser?.close(); });

test('a local homepage opens all five demos without reaching the network', async t => {
  const page = await browser.newPage({offline: true, reducedMotion: 'reduce'});
  const errors = [];
  t.after(() => page.close());
  page.setDefaultTimeout(4000);
  page.on('pageerror', e => errors.push(e.message));
  page.on('request', r => { if (!r.url().startsWith('file:')) errors.push(r.url()); });
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
  await page.goto(pathToFileURL(path.join(site, 'index.html')).href);
  for (const id of ['atlas', 'transfer', 'fares', 'copilot', 'shortcuts']) {
    await page.click('#features button[aria-controls="' + id + '"]');
    await page.locator('#' + id + ' img').evaluate(img => img.decode());
    assert.ok(await page.isVisible('#' + id));
  }
  assert.equal(await page.getAttribute('.checkout', 'href'), 'https://railfanai.pages.dev/buy');
  assert.deepEqual(errors, []);
});

async function home(t, width = 1280, height = 720) {
  const page = await browser.newPage({
    viewport: {width, height}, reducedMotion: 'reduce', hasTouch: true, serviceWorkers: 'block'
  });
  const errors = [];
  page.setDefaultTimeout(4000);
  page.on('pageerror', error => errors.push(error.message));
  t.after(async () => {
    await page.close();
    assert.deepEqual(errors, []);
  });
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.origin !== origin || route.request().method() !== 'GET') {
      errors.push('Unexpected request to ' + url.pathname);
      return route.abort();
    }
    if (url.pathname.startsWith('/releases/') || url.pathname.startsWith('/delays/')) {
      return route.fulfill({status: 503});
    }
    return route.fulfill({path: path.join(site, url.pathname === '/' ? 'index.html' : url.pathname)});
  });
  await page.goto(origin);
  return page;
}

test('the five demos and first screenshot are visible above the fold across breakpoints', async t => {
  const page = await home(t);
  for (const [width, height] of [[320,568], [390,844], [768,1024], [841,650], [1280,720], [1440,900]]) {
    await page.setViewportSize({width,height});
    const tabs = page.locator('#features .choices button');
    assert.equal(await tabs.count(), 5);
    for (const tab of await tabs.all()) {
      const box = await tab.boundingBox();
      assert.ok(box.width >= 44 && box.height >= 44 && box.y + box.height <= height, 'tab at ' + width);
    }
    const image = await page.locator('#atlas img').boundingBox();
    assert.ok(image.y + image.height / 2 <= height, 'show at least half of the product view at ' + width);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), 0);
  }
});

test('atlas follows four stops, including both endpoints, and the image link tracks every feature', async t => {
  const page = await home(t, 390, 844);
  const map = new Set(), chart = new Set();
  for (const stop of await page.locator('.stops button').all()) {
    await stop.tap();
    assert.equal(await stop.getAttribute('aria-pressed'), 'true');
    map.add(await page.locator('.map-stop').getAttribute('style'));
    chart.add(await page.locator('.chart-stop').getAttribute('style'));
  }
  assert.equal(map.size, 4);
  assert.equal(chart.size, 4);
  for (const tab of await page.locator('#features .choices button').all()) {
    await tab.tap();
    const id = await tab.getAttribute('aria-controls');
    assert.equal(await page.locator('.screens figure:visible').count(), 1);
    await page.locator('#' + id + ' img').evaluate(img => img.decode());
    assert.equal(await page.locator('#original').evaluate(a => a.href), origin + '/pro/' + id + '.webp');
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), 0);
  }
});

test('transfer and budget sliders include exact limits and preserve inputs after switching features', async t => {
  const page = await home(t);
  async function set(id, n) {
    await page.locator(id).evaluate((input, value) => {
      input.value = value;
      input.dispatchEvent(new Event('input'));
    }, n);
  }
  await page.click('button[aria-controls="transfer"]');
  for (const [time, expected] of [[15,/多 15 分钟/], [30,/刚好/], [31,/还差 1 分钟/]]) {
    await set('#buffer', time);
    assert.match(await page.innerText('#connection'), expected);
  }
  await page.keyboard.press('ArrowRight');
  await page.locator('#budget').waitFor();
  for (const [budget, expected] of [[120,/超出预算/], [122,/G7569/], [128,/G7569/],
    [129,/G7511/], [136,/G3059/], [153,/G35 次/]]) {
    await set('#budget', budget);
    assert.match(await page.innerText('#fastest'), expected);
    assert.equal(await page.isVisible('.fare-point'), budget >= 122);
  }
  await page.click('button[aria-controls="transfer"]');
  assert.equal(await page.inputValue('#buffer'), '31');
});

test('sample Copilot answers and all five shortcut highlights switch locally', async t => {
  const page = await home(t);
  await page.click('button[aria-controls="copilot"]');
  assert.match(await page.innerText('.answer'), /K871/);
  await page.click('button[aria-controls="arrival"]');
  assert.match(await page.innerText('.answer'), /10:42/);
  assert.equal(await page.isVisible('#lowest'), false);
  await page.click('button[aria-controls="shortcuts"]');
  const positions = new Set();
  for (const step of await page.locator('.steps button').all()) {
    await step.click();
    assert.equal(await page.locator('.steps button[aria-pressed=true]').count(), 1);
    positions.add(await page.locator('.step-mark').getAttribute('style'));
  }
  assert.equal(positions.size, 5);
});
