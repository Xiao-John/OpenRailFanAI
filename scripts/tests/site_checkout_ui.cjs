// Offline only. Run with Playwright and Chromium: node --test scripts/tests/site_checkout_ui.cjs
const assert = require('node:assert/strict');
const { before, after, test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

const site = path.resolve(__dirname, '../../site');
const origin = 'https://railfanai.test';
const order = 'DemoABC1234';
const password = '  测试口令1234  ';
const expires_at = Math.floor(Date.now() / 1000) + 12 * 3600;
const code = 'DEMO-ONLY-NOT-A-LICENSE';
const payUrl = 'https://qr.alipay.com/EXAMPLE';
const square = '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="120"><rect width="120" height="120" fill="#ddd"/></svg>';
const qr = 'data:image/svg+xml;base64,' + Buffer.from(square).toString('base64');
const pending = { state: 'pending', order, seconds: 240, expires_at, qr, pay_url: payUrl };
const delivered = { state: 'delivered', order, code, expires_at };
let browser;
before(async () => { browser = await chromium.launch({ executablePath: process.env.CHROME_PATH }); });
after(async () => { await browser?.close(); });

async function setup(t) {
  const context = await browser.newContext({
    reducedMotion: 'reduce', serviceWorkers: 'block', permissions: ['clipboard-read', 'clipboard-write']
  });
  const page = await context.newPage();
  const api = { current: { state: 'empty' }, calls: [], password };
  const errors = [];
  t.after(async () => { await context.close(); assert.deepEqual(errors, []); });
  page.setDefaultTimeout(3500);
  page.on('pageerror', e => errors.push(e.message));
  await context.route('**/*', route => route.abort());
  await page.route('**/*', route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.origin !== origin) return route.abort();
    const name = url.pathname;
    if (name.startsWith('/api/checkout/')) {
      const op = name.slice('/api/checkout/'.length);
      api.calls.push(op);
      try {
        assert.ok(['order', 'create', 'refresh', 'lookup'].includes(op), name);
        assert.equal(url.search, '');
        assert.equal(req.method(), op === 'order' ? 'GET' : 'POST');
        if (op === 'order') assert.equal(req.postData(), null);
        else assert.equal(req.headers().prefer, 'respond-async');
        if (op === 'refresh') assert.deepEqual(req.postDataJSON(), {});
        if (op === 'create') assert.deepEqual(req.postDataJSON(), { password: api.password });
        if (op === 'lookup') assert.deepEqual(req.postDataJSON(), { order, password: api.password });
      } catch (e) { errors.push(e.message); return route.abort(); }
      if (api.drop === op) return route.abort('connectionreset');
      return route.fulfill({ status: api.status || 200, json: { amount: '8.90', ...api.current } });
    }
    if (name === '/delays/summary.json') return route.fulfill({ json: { trains: {} } });
    if (name.startsWith('/releases/')) return route.fulfill({ json: name.endsWith('latest.json') ? { assets: [] } : [] });
    const file = path.join(site, name === '/' ? 'index.html' : name === '/buy' ? 'buy.html' : name);
    return fs.existsSync(file) && fs.statSync(file).isFile() ? route.fulfill({ path: file }) : route.fulfill({ status: 404 });
  });
  async function restore(state, extra = {}) {
    api.current = { state, order, ...extra };
    await page.goto(origin + '/buy');
    await page.locator('#order').filter({ hasText: order }).waitFor();
  }
  return { page, api, restore };
}

async function enterPassword(page, value = password) {
  await page.fill('#password', value);
  await page.click('#pay');
}

async function beginLookup(page) {
  await page.click('#show-lookup');
  await page.locator('#lookup-form').waitFor();
  await page.fill('#lookup-order', '  ' + order + '  ');
  await page.fill('#lookup-password', password);
}

async function checkCleared(page, field) {
  assert.equal(await page.inputValue(field), '');
  const state = await page.evaluate(() => JSON.stringify([localStorage, sessionStorage, document.cookie, location.href]));
  assert.ok(!decodeURIComponent(state).includes(password.trim()), 'password persisted');
}

async function checkLayout(page, state) {
  for (const [width, height] of [[320, 568], [390, 844], [768, 1024], [1280, 720]]) {
    await page.setViewportSize({ width, height });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), 0, 'overflow at ' + width);
    if (state && process.env.CHECKOUT_SHOTS && [390, 1280].includes(width)) {
      const file = path.join(process.env.CHECKOUT_SHOTS, state + '-' + width + '.png');
      if (state === 'home') await page.locator('#buy').screenshot({ path: file });
      else await page.screenshot({ path: file, fullPage: true });
    }
  }
}

async function checkExposure(page, state) {
  assert.equal(await page.isVisible('#qr'), state === 'pending', state + ' QR visibility');
  assert.equal(await page.isVisible('#copy'), state === 'delivered', state + ' copy visibility');
  assert.equal(await page.isVisible('#code'), state === 'delivered', state + ' code visibility');
  if (state !== 'delivered') assert.ok(!(await page.textContent('#code')).includes(code), state + ' exposed a code');
  if (state !== 'pending') assert.equal(await page.isVisible('#open-alipay'), false, state + ' payment link');
}

test('explicit creation, same-browser recovery, refresh and code copy', async t => {
  const { page, api } = await setup(t);
  await page.goto(origin);
  const entry = page.locator('#buy a[href="/buy"]');
  assert.equal(await entry.count(), 1);
  await checkLayout(page, 'home');
  await entry.click();
  await page.locator('#password').waitFor();
  assert.deepEqual(api.calls, ['order']);
  assert.match(await page.innerText('.amount'), /8\.90/);
  await checkExposure(page, 'empty');
  await checkLayout(page, 'empty');
  api.current = pending;
  await enterPassword(page);
  await page.locator('#qr').waitFor();
  await checkCleared(page, '#password');
  assert.deepEqual(api.calls, ['order', 'create']);
  await page.reload();
  await page.locator('#qr').waitFor();
  assert.deepEqual(api.calls, ['order', 'create', 'order']);
  await checkExposure(page, 'pending');
  await page.locator('#qr').evaluate(img => img.decode());
  assert.equal(await page.getAttribute('#qr', 'src'), qr);
  assert.ok((await page.innerText('#order')).includes(order));
  assert.match(await page.innerText('#retention'), /12\s*小时/);
  await page.click('#copy-order');
  await page.waitForFunction(async expected => (await navigator.clipboard.readText()) === expected, order);
  assert.match(await page.innerText('#timer'), /\d/);
  assert.equal(await page.getAttribute('#open-alipay', 'href'), payUrl);
  assert.ok(await page.isVisible('#open-alipay'));
  await checkLayout(page, 'pending');
  api.current = delivered;
  await page.click('#check');
  await page.locator('#copy').waitFor();
  assert.equal(api.calls.at(-1), 'refresh');
  await checkExposure(page, 'delivered');
  assert.equal(await page.innerText('#code'), code);
  await page.click('#copy');
  await page.waitForFunction(async expected => (await navigator.clipboard.readText()) === expected, code);
  await checkLayout(page, 'delivered');
  await page.reload();
  await page.locator('#copy').waitFor();
  assert.equal(api.calls.filter(op => op === 'create').length, 1);
});

test('intermediate and failure states retain the order without showing a QR or code', async t => {
  const { page, api, restore } = await setup(t);
  for (const state of ['opening', 'checking', 'settled', 'review', 'busy', 'blocked', 'unavailable', 'declined']) {
    // Simulate a response carrying obsolete fields from a previous state.
    await restore(state, { qr, pay_url: payUrl, code, detail: '请稍后重试', retry_after: 30 });
    await checkExposure(page, state);
    assert.ok((await page.innerText('#heading')).trim(), state);
    if (state === 'review') {
      assert.ok(await page.isVisible('#pay'));
      assert.match(await page.innerText('#pay'), /重新下单/);
      assert.ok(await page.isVisible('#check'));
    }
    if (['busy', 'blocked', 'unavailable'].includes(state)) {
      assert.ok(await page.isVisible('#message') && (await page.innerText('#message')).trim(), state);
    }
    await checkLayout(page);
  }
  assert.ok(!api.calls.includes('create'));
});

async function freeze(page) {
  await page.clock.install({ time: new Date('2026-01-02T10:00:00Z') });
  await page.clock.pauseAt(new Date('2026-01-02T10:01:00Z'));
}

test('busy honors retry_after and automatically rechecks without creating an order', async t => {
  const { page, api } = await setup(t);
  await freeze(page);
  api.status = 429;
  api.current = { state: 'busy', retry_after: 12 };
  await page.goto(origin + '/buy');
  await page.locator('#heading').filter({ hasText: '繁忙' }).waitFor();
  api.status = 200;
  api.current = { state: 'empty' };
  await page.clock.runFor(11000);
  assert.deepEqual(api.calls, ['order']);
  await page.clock.runFor(1000);
  await page.locator('#password').waitFor();
  assert.deepEqual(api.calls, ['order', 'order']);
  api.current = pending;
  await enterPassword(page);
  await page.locator('#qr').waitFor();
  assert.deepEqual(api.calls, ['order', 'order', 'create']);
});

test('expired payment controls disappear before the server replies', async t => {
  const { page, api, restore } = await setup(t);
  await freeze(page);
  await restore('pending', { ...pending, seconds: 2 });
  await page.clock.runFor(1000);
  assert.ok(await page.isVisible('#qr'));
  await page.clock.runFor(1000);
  await checkExposure(page, 'checking');
  assert.equal(await page.getAttribute('#qr', 'src'), null);
  assert.equal(await page.getAttribute('#open-alipay', 'href'), null);
  assert.equal(await page.isVisible('#pay'), false);
  assert.deepEqual(api.calls, ['order']);
});

test('a receipt appears before a slow payment channel responds and refreshes without resubmitting',async t=>{
  const {page,api}=await setup(t);
  await freeze(page);
  await page.goto(origin+'/buy');
  await page.locator('#pay').waitFor();
  api.current={state:'opening',order,expires_at,retry_after:1};
  await enterPassword(page);
  await page.locator('#receipt').waitFor();
  assert.equal(await page.textContent('#order'),order);
  assert.match(await page.textContent('#heading'),/订单已创建/);
  assert.match(await page.textContent('#message'),/保存订单号/);
  assert.equal(await page.isVisible('#copy-order'),true);
  assert.equal(await page.isVisible('#pay'),false);
  assert.equal(await page.isVisible('#qr'),false);
  assert.equal(await page.isVisible('#check'),false);
  api.current=pending;
  await page.clock.runFor(1000);
  await page.locator('#qr').waitFor();
  assert.equal(await page.textContent('#order'),order);
  assert.deepEqual(api.calls,['order','create','refresh']);
});

test('a queued buyer keeps a receipt and automatically receives the QR on their own order',async t=>{
  const { page, api }=await setup(t);
  await freeze(page);
  api.current={state:'queued',order,expires_at,ahead:1,reserved_for:315,retry_after:5};
  await page.goto(origin+'/buy');
  await page.locator('#timer').filter({hasText:'5:15'}).waitFor();
  assert.equal(await page.isVisible('#pay'),false);
  assert.equal(await page.isVisible('#show-lookup'),true);
  assert.equal(await page.textContent('#order'),order);
  assert.match(await page.textContent('#message'),/前面还有 1 笔/);
  assert.equal(await page.getAttribute('#qr','src'),null);
  assert.equal(await page.isVisible('#copy-order'),true);
  await page.clock.runFor(4000);
  assert.match(await page.textContent('#timer'),/5:11/);
  api.current=pending;
  await page.clock.runFor(1000);
  await page.locator('#qr').waitFor();
  assert.match(await page.textContent('#feedback'),/轮到你/);
  assert.equal(await page.textContent('#order'),order);
  assert.match(await page.textContent('#timer'),/付款码剩余/);
  assert.deepEqual(api.calls,['order','refresh']);
});

test('automatic refresh waits ten seconds, respects retry_after and stops on delivery', async t => {
  const { page, api, restore } = await setup(t);
  await freeze(page);
  await restore('pending', pending);
  api.current = { state: 'checking', order, retry_after: 15 };
  await page.clock.runFor(9000);
  assert.deepEqual(api.calls, ['order']);
  await page.clock.runFor(1000);
  await page.locator('#heading').filter({ hasText: /核对/ }).waitFor();
  assert.deepEqual(api.calls, ['order', 'refresh']);
  await checkExposure(page, 'checking');
  api.current = delivered;
  await page.clock.runFor(14000);
  assert.deepEqual(api.calls, ['order', 'refresh']);
  assert.ok(await page.isDisabled('#check'));
  await page.clock.runFor(1000);
  await page.locator('#copy').waitFor();
  await checkExposure(page, 'delivered');
  await page.clock.runFor(30000);
  assert.deepEqual(api.calls, ['order', 'refresh', 'refresh']);
});

test('an expired QR in the grace period stays hidden and a late payment is retrieved automatically', async t => {
  const { page, api, restore } = await setup(t);
  await freeze(page);
  await restore('review', { create_after: 6, retain_seconds: 43000, expires_at });
  await checkExposure(page, 'review');
  assert.equal(await page.isVisible('#pay'), false);
  assert.match(await page.innerText('#message'), /等待最后的付款通知/);
  api.current = delivered;
  await page.clock.runFor(6000);
  await page.locator('#copy').waitFor();
  assert.deepEqual(api.calls, ['order', 'refresh']);
  assert.equal(await page.textContent('#code'), code);
});

test('server retention removes an open receipt even when the browser clock is wrong', async t => {
  const { page, api, restore } = await setup(t);
  await freeze(page);
  const apparentPast = await page.evaluate(() => (Date.now() / 1000) - 86400);
  await restore('delivered', { ...delivered, expires_at: apparentPast, retain_seconds: 5 });
  await page.clock.runFor(4999);
  assert.equal(await page.textContent('#code'), code);
  await page.clock.runFor(1);
  await checkExposure(page, 'empty');
  assert.equal(await page.textContent('#order'), '');
  assert.equal(await page.textContent('#code'), '');
  assert.deepEqual(api.calls, ['order']);
});

test('a lost refresh response keeps the order visible for recovery', async t => {
  const { page, api, restore } = await setup(t);
  await restore('pending', pending);
  api.drop = 'refresh';
  await page.click('#check');
  await page.locator('#heading').filter({ hasText: /暂时无法|失败/ }).waitFor();
  assert.ok((await page.innerText('#order')).includes(order));
  await checkExposure(page, 'unavailable');
  api.drop = null;
  api.current = delivered;
  await page.click('#check');
  await page.locator('#copy').waitFor();
  assert.deepEqual(api.calls, ['order', 'refresh', 'refresh']);
});

test('only the HTTPS Alipay QR origin is linked', async t => {
  const { page, restore } = await setup(t);
  for (const pay_url of ['http://qr.alipay.com/EXAMPLE', 'https://qr.alipay.com.example.test/EXAMPLE']) {
    await restore('pending', { ...pending, pay_url });
    assert.equal(await page.isVisible('#open-alipay'), false);
    assert.notEqual(await page.getAttribute('#open-alipay', 'href'), pay_url);
  }
});

test('password length boundaries and blank values', async t => {
  for (const length of [8, 64]) {
    const { page, api } = await setup(t);
    await page.goto(origin + '/buy');
    const input = page.locator('#password');
    await input.waitFor();
    assert.equal(await input.getAttribute('type'), 'password');
    if (length === 8) {
      for (const value of ['1234567', ' '.repeat(12), 'a'.repeat(65)]) {
        await input.fill(value);
        if (value.length > 64 && (await input.inputValue()).length === 64) continue;
        if (await page.isEnabled('#pay')) await page.click('#pay');
        assert.deepEqual(api.calls, ['order']);
      }
    }
    api.password = 'a'.repeat(length);
    api.current = pending;
    await enterPassword(page, api.password);
    await page.locator('#qr').waitFor();
    assert.deepEqual(api.calls, ['order', 'create']);
  }
});

test('another browser can look up an order after a missing match and a throttled attempt', async t => {
  const first = await setup(t);
  await first.page.goto(origin + '/buy');
  await first.page.locator('#password').waitFor();
  first.api.current = pending;
  await enterPassword(first.page);
  await first.page.locator('#qr').waitFor();
  const { page, api } = await setup(t);
  await freeze(page);
  await page.goto(origin + '/buy');
  await page.locator('#password').waitFor();
  assert.notEqual(page.context(), first.page.context());
  await checkExposure(page, 'empty');
  await beginLookup(page);
  assert.equal(await page.getAttribute('#lookup-password', 'type'), 'password');
  assert.match(await page.innerText('#lookup-form'), /12\s*小时/);
  await checkLayout(page);
  api.status = 404;
  api.current = { state: 'missing', detail: '示例后台诊断' };
  await page.click('#lookup-submit');
  await page.locator('#lookup-message').filter({ hasText: /订单号.*密码/ }).waitFor();
  assert.doesNotMatch(await page.innerText('#lookup-message'), /示例后台诊断/);
  await checkExposure(page, 'missing');
  api.status = 429;
  api.current = { state: 'limited', detail: '尝试过于频繁，请稍后再试。', retry_after: 8 };
  await page.fill('#lookup-password', password);
  await page.click('#lookup-submit');
  await page.locator('#lookup-message').filter({ hasText: /尝试过于频繁/ }).waitFor();
  await page.clock.runFor(7000);
  assert.ok(await page.isDisabled('#lookup-submit'));
  await page.clock.runFor(1000);
  api.status = 200;
  api.current = delivered;
  await page.fill('#lookup-password', password);
  await page.click('#lookup-submit');
  await page.locator('#copy').waitFor();
  await checkCleared(page, '#lookup-password');
  assert.equal(await page.innerText('#code'), code);
  assert.deepEqual(api.calls, ['order', 'lookup', 'lookup', 'lookup']);
});

test('failed creation and create throttling leave password lookup available', async t => {
  const { page, api } = await setup(t);
  await freeze(page);
  await page.goto(origin + '/buy');
  await page.locator('#password').waitFor();
  api.status = 400;
  api.current = { state: 'invalid', detail: '请重新设置查询密码。' };
  await enterPassword(page);
  await page.getByText(/请重新设置查询密码/).waitFor();
  api.status = 429;
  api.current = { state: 'limited', detail: '下单次数过多，请稍后再试。', retry_after: 60 };
  await enterPassword(page);
  await page.getByText(/下单次数过多/).waitFor();
  assert.ok(await page.isDisabled('#pay'));
  api.status = 200;
  api.current = delivered;
  await beginLookup(page);
  await page.click('#lookup-submit');
  await page.locator('#copy').waitFor();
  await checkCleared(page, '#lookup-password');
  assert.deepEqual(api.calls, ['order', 'create', 'create', 'lookup']);
});

test('hidden pages suspend polling, then recheck when visible and clear the receipt at expiry', async t => {
  const { page, api, restore } = await setup(t);
  await freeze(page);
  await restore('pending', pending);
  const visibility = hidden => page.evaluate(value => {
    Object.defineProperty(document, 'hidden', { configurable: true, value });
    document.dispatchEvent(new Event('visibilitychange'));
  }, hidden);
  await visibility(true);
  await page.clock.runFor(11000);
  assert.deepEqual(api.calls, ['order']);
  api.current = { ...delivered, expires_at: await page.evaluate(() => Date.now() / 1000 + 20) };
  await visibility(false);
  await page.locator('#copy').waitFor();
  assert.deepEqual(api.calls, ['order', 'refresh']);
  await page.clock.runFor(20000);
  await checkExposure(page, 'empty');
  assert.equal(await page.textContent('#order'), '');
  assert.deepEqual(api.calls, ['order', 'refresh']);
});
