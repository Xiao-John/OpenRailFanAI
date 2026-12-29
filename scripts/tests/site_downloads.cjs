// Run with Playwright and Chromium installed: node --test scripts/tests/site_downloads.cjs
// CHROME_PATH can point to an existing Chromium executable.
const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const path = require('node:path');
const { after, before, test } = require('node:test');
const { chromium } = require('playwright');

const site = path.resolve(__dirname, '../../site');
const origin = 'https://railfanai.test';
const cdn = 'https://d3ozxrdoeaixxv.cloudfront.net';
const hash = name => createHash('sha256').update(name).digest('hex');
const asset = name => ({ name, size: 123456, digest: 'sha256:' + hash(name) });
const checked = name => [asset(name), asset(name + '.sha256')];
const windows = version => `RailFanAI-${version}-Pro-Windows-x64`;
const mac = version => `RailFanAI-${version}-Pro-macOS-arm64`;
const apk = version => `OpenRailFanAI-${version}-arm64-release.apk`;

function desktop(version, zipOnly = false) {
  const assets = [
    asset('RailFanAI.exe'), asset('RailFanAI.dmg'),
    asset(`RailFanAI-${version}-Pro-Windows-arm64-Setup.exe`),
    ...checked(mac(version) + '.zip'), ...checked(windows(version) + '.zip')
  ];
  if (!zipOnly) assets.push(...checked(windows(version) + '-Setup.exe'), ...checked(mac(version) + '.dmg'));
  return { tag_name: 'v' + version, assets };
}

function feeds(zipOnly) {
  const android = version => ({ tag_name: 'v' + version, assets: checked(apk(version)) });
  const data = tag_name => ({ tag_name, assets: [...checked('dict.db.gz'), asset('manifest.json')] });
  const gtfs = tag_name => ({ tag_name, assets: [asset('lines.json'), asset('output_gtfs.zip')] });
  const latestGTFS = gtfs('gtfs-20261228-061841');
  return {
    '/releases/railfanai/releases.json': [
      { ...desktop('0.2.5'), draft: true }, desktop('0.2.0'), desktop('0.2.2'),
      { ...desktop('0.2.4'), prerelease: true }, desktop('0.2.3', zipOnly)
    ],
    '/releases/openrailfanai/releases.json': [
      data('data-20261222-2'), android('2.2.7'), { ...android('2.2.11'), draft: true },
      android('2.2.9'), { ...data('data-20261224'), prerelease: true },
      data('data-20261222-10'), { ...android('2.2.12'), prerelease: true }, android('2.2.10')
    ],
    '/releases/chinese-railway-gtfs/latest.json': latestGTFS,
    '/releases/chinese-railway-gtfs/releases.json': [gtfs('gtfs-20261227-063846'), latestGTFS],
    '/delays/summary.json': { trains: {} }
  };
}

// Account for every row, including sidecars provided only for some types of assets.
async function checkFiles(page, id, slug, expected) {
  const panel = page.locator(id);
  const summary = panel.locator('details > summary').or(page.locator('details:has(> ' + id + ') > summary'));
  await summary.click();
  const files = await panel.locator('.file').evaluateAll(rows => rows.map(row => ({
    name: row.querySelector('strong').textContent,
    text: row.innerText,
    links: [...row.querySelectorAll('a')].map(a => a.href)
  })));
  assert.equal(files.length, expected.length, id + ' file count');
  for (const [tag, name, sidecar = true] of expected) {
    const row = files.find(file => file.name === name);
    assert.ok(row, 'Missing ' + name);
    assert.ok(row.text.includes(tag) && row.text.includes(hash(name)), 'Version and SHA-256 for ' + name);
    const url = '/releases/' + slug + '/' + tag + '/' + name;
    for (const base of [origin, cdn]) {
      assert.ok(row.links.includes(base + url), 'Missing mirror ' + base + url);
      assert.equal(row.links.includes(base + url + '.sha256'), sidecar, 'Checksum mirror ' + base + url);
    }
  }
}

async function checkLayout(page, width, height) {
  await page.setViewportSize({ width, height });
  await page.evaluate(() => scrollTo(0, 0));
  const free = page.locator('.hero a[href="#free"]');
  assert.match(await free.innerText(), /免费版/);
  const box = await free.boundingBox();
  assert.ok(box && box.y >= 0 && box.y + box.height <= height, 'Free edition above fold at ' + width);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth), 0, 'Overflow at ' + width);
}

let browser;
before(async () => { browser = await chromium.launch({ executablePath: process.env.CHROME_PATH }); });
after(async () => { await browser?.close(); });

for (const zipOnly of [false, true]) {
  test(zipOnly ? 'latest ZIP beats older installers' : 'latest installers plus previous version and checksums', async t => {
    const page = await browser.newPage({ reducedMotion: 'reduce', serviceWorkers: 'block' });
    t.after(() => page.close());
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const catalog = feeds(zipOnly);
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin) return route.abort();
      if (Object.hasOwn(catalog, url.pathname)) return route.fulfill({ json: catalog[url.pathname] });
      return route.fulfill({ path: path.join(site, url.pathname === '/' ? 'index.html' : url.pathname) });
    });
    await page.goto(origin);
    for (const id of ['#macos', '#windows', '#android', '#dict', '#gtfs']) {
      await page.locator(id + ' .file').first().waitFor({ state: 'attached' });
    }
    await checkLayout(page, 320, 568);
    const targets = [
      ['#macos', 'railfanai/v0.2.3/' + mac('0.2.3') + (zipOnly ? '.zip' : '.dmg')],
      ['#windows', 'railfanai/v0.2.3/' + windows('0.2.3') + (zipOnly ? '.zip' : '-Setup.exe')],
      ['#android', 'openrailfanai/v2.2.10/' + apk('2.2.10')]
    ];
    for (const [id, target] of targets) {
      const primary = page.locator(id + ' a[download]').first();
      assert.equal(await primary.getAttribute('href'), '/releases/' + target);
      assert.equal(await primary.getAttribute('download'), target.split('/').pop());
    }
    assert.match(await page.innerText('#macos'), zipOnly ? /解压 ZIP/ : /打开 DMG/);
    const help = page.locator('#macos .mac-help');
    assert.ok(await help.isVisible());
    assert.match(await help.innerText(), /macOS 15 及以上.*隐私与安全性.*仍要打开/);
    assert.match(await help.innerText(), /macOS 14.*Control.*打开/);
    assert.equal(await page.locator('#windows .mac-help').count(), 0);
    assert.match(await page.innerText('#windows'), zipOnly ? /解压 ZIP/ : /Setup\.exe/);
    for (const [id, filename, installer] of [['#macos', mac, '.dmg'], ['#windows', windows, '-Setup.exe']]) {
      const rows = ['0.2.3', '0.2.2'].flatMap(version => {
        const suffixes = zipOnly && version === '0.2.3' ? ['.zip'] : [installer, '.zip'];
        return suffixes.map(suffix => ['v' + version, filename(version) + suffix]);
      });
      await checkFiles(page, id, 'railfanai', rows);
    }
    await checkFiles(page, '#android', 'openrailfanai', [['v2.2.10', apk('2.2.10')], ['v2.2.9', apk('2.2.9')]]);
    await checkFiles(page, '#dict', 'openrailfanai', [
      ['data-20261222-10', 'dict.db.gz'], ['data-20261222-10', 'manifest.json', false]
    ]);
    await checkFiles(page, '#gtfs', 'chinese-railway-gtfs', [
      ['gtfs-20261228-061841', 'output_gtfs.zip', false], ['gtfs-20261228-061841', 'lines.json', false]
    ]);
    for (const [w, h] of [[320, 568], [390, 844], [768, 1024], [1440, 900]]) await checkLayout(page, w, h);
    assert.deepEqual(errors, []);
  });
}
