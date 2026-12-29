// node --test scripts/tests/site_worker.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

// Pages bundles _worker.js as an ES module even when this repo has no Node package.json.
const source = await readFile(new URL('../../site/_worker.js', import.meta.url));
const { default: worker } = await import('data:text/javascript;base64,' + source.toString('base64'));
const root = 'https://railfanai.pages.dev/releases/railfanai-data/';
const cdn = 'https://d3ozxrdoeaixxv.cloudfront.net/releases/railfanai-data/';
const version = '20261229083000';
const dataFiles = ['schedule.db', 'train_paths.bin', 'dict.db', 'atlas.json'];

test('desktop data bypasses R2 and caches, keeps version, streams updates and supports HEAD', async t => {
  const r2 = t.mock.fn();
  const env = { RELEASES_BUCKET: { get:r2, head:r2, put:r2 } };
  const upstream = t.mock.method(globalThis, 'fetch', async (url, init) => new Response(
    init.method === 'HEAD' ? null : 'data', {
      headers: { 'Cache-Control':'public, immutable', 'Content-Type':'application/octet-stream', 'Content-Length':'4' }
    }));
  for (const suffix of ['latest.json', ...dataFiles.map(name => name+'?v='+version)]) {
    for (const method of ['GET', 'HEAD']) {
      const result = await worker.fetch(new Request(root+suffix, { method }), env, {});
      assert.equal(result.status, 200);
      assert.equal(result.headers.get('cache-control'), 'no-store');
      assert.equal(result.headers.get('content-length'), '4');
      assert.equal(result.headers.get('access-control-allow-origin'), '*');
      assert.equal(await result.text(), method === 'HEAD' ? '' : 'data');
      const [url, init] = upstream.mock.calls.at(-1).arguments;
      assert.equal(url, cdn+suffix);
      assert.equal(init.method, method);
      assert.equal(init.cache, 'no-store');
    }
  }
  assert.equal(r2.mock.callCount(), 0);
  assert.equal(upstream.mock.callCount(), 10);
});

test('desktop mirror serves only its data manifest and versioned update file requests', async t => {
  const upstream = t.mock.method(globalThis, 'fetch', async () => new Response(null,{status:404}));
  for(const [path,status] of [
    ['releases.json',404], ['other.db?v='+version,404], ['schedule.db',400],
    ['train_paths.bin?v=20261229',400], ['dict.db?v=202612290830xx',400]
  ]) {
    assert.equal((await worker.fetch(new Request(root+path), {}, {})).status, status);
  }
  assert.equal((await worker.fetch(new Request(root+'latest.json', {method:'POST'}), {}, {})).status, 405);
  assert.equal(upstream.mock.callCount(),0);
  const missing = await worker.fetch(new Request(root+'schedule.db?v='+version), {}, {});
  assert.equal(missing.status,404);
  assert.equal(missing.headers.get('cache-control'),'no-store');
  assert.equal(upstream.mock.callCount(),1);
});

test('versioned setup and checksum files still use R2', async t => {
  const get = t.mock.fn(async () => ({
    writeHttpMetadata() {}, size:4, httpEtag:'"123"', body:'file'
  }));
  for (const suffix of ['.dmg','.zip.sha256','-Setup.exe']) {
    const key = 'releases/railfanai/v0.2.3/RailFanAI'+suffix;
    const result = await worker.fetch(new Request('https://railfanai.pages.dev/'+key), {RELEASES_BUCKET:{get}}, {});
    assert.equal(get.mock.calls.at(-1).arguments[0],key);
    assert.equal(await result.text(),'file');
    assert.equal(result.headers.get('x-mirror-source'),'cloudflare-r2');
  }
});

test('GTFS reads only the current CloudFront snapshot and never fills R2 from GitHub', async t => {
  const base = '/releases/chinese-railway-gtfs/';
  const origin = 'https://d3ozxrdoeaixxv.cloudfront.net'+base;
  const latest = {tag_name:'gtfs-20261228-061841', assets:[{name:'output_gtfs.zip'}, {name:'lines.json'}]};
  const r2 = t.mock.fn();
  const env = {RELEASES_BUCKET:{get:r2, head:r2, put:r2}};
  const upstream = t.mock.method(globalThis, 'fetch', async (url, init) => {
    assert.equal(init.cache, 'no-store');
    assert.ok(url.startsWith(origin));
    if(url===origin+'latest.json') return Response.json(latest);
    assert.equal(url, origin+latest.tag_name+'/output_gtfs.zip');
    return new Response('zip');
  });
  const get = path => worker.fetch(new Request('https://railfanai.pages.dev'+base+path),env,{});
  assert.deepEqual(await (await get('latest.json')).json(), latest);
  assert.deepEqual(await (await get('releases.json')).json(), [latest]);
  assert.equal((await get('gtfs-20261227-063846/output_gtfs.zip')).status,404);
  assert.equal((await get(latest.tag_name+'/other.zip')).status,404);
  assert.equal(await (await get(latest.tag_name+'/output_gtfs.zip')).text(),'zip');
  assert.equal(upstream.mock.callCount(),6);
  assert.equal(r2.mock.callCount(),0);
});
