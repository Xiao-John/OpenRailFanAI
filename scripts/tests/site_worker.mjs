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

// Each case begins with a fresh Worker isolate and an independent catalog cache.
async function freshWorker(id) {
  return (await import('data:text/javascript;base64,'+source.toString('base64')+'#'+id)).default;
}

const mirror = 'https://d3ozxrdoeaixxv.cloudfront.net/releases/';
const request = (path, method='GET') => new Request('https://railfanai.pages.dev/releases/'+path,{method});
const app = (tag_name, ...names) => ({tag_name, assets:names.map(name=>({name}))});

function bucket(t) {
  const read = t.mock.fn(async () => ({
    writeHttpMetadata() {}, size:4, httpEtag:'"123"', body:'file'
  }));
  return {get:read, head:read, put:t.mock.fn()};
}

test('stable desktop tags gate R2, CloudFront and the JSON endpoints for GET and HEAD', async t => {
  const instance = await freshWorker('desktop');
  const names = ['macOS-arm64.dmg','macOS-arm64.zip.sha256','Windows-x64-Setup.exe','Windows-x64.zip'];
  const file = (tag, name) => 'RailFanAI-'+tag.slice(1)+'-Pro-'+name;
  const build = tag => app(tag,...names.map(name => file(tag,name)));
  const rows = [build('v0.2.0'), build('v0.2.2'), build('v0.2.3'),
    {...build('v0.2.5'),draft:true}, {...build('v0.2.4'),prerelease:true}, build('v0.3.0-rc1')];
  const cf = t.mock.method(globalThis,'fetch',async url=>{
    assert.equal(url,mirror+'railfanai/releases.json');
    return Response.json(rows);
  });
  const r2 = bucket(t);
  const call = (path,method) => instance.fetch(request('railfanai/'+path,method),{RELEASES_BUCKET:r2},{});
  const index = await (await call('releases.json')).json();
  assert.deepEqual(index.map(r=>r.tag_name),['v0.2.3','v0.2.2']);
  assert.equal((await (await call('latest.json')).json()).tag_name,'v0.2.3');
  assert.equal(await (await call('releases.json','HEAD')).text(),'');
  for(const method of ['GET','HEAD']) {
    assert.equal((await call('v0.2.0/'+file('v0.2.0',names[0]),method)).status,404);
    assert.equal((await call('v0.2.3/unlisted.exe',method)).status,404);
    assert.equal((await call('v0.2.4-rc1/preview.exe',method)).status,404);
    for(const tag of ['v0.2.3','v0.2.2']) {
      for (const name of names) {
        const result = await call(tag+'/'+file(tag,name),method);
        assert.equal(result.status,200);
        assert.equal(result.headers.get('x-mirror-source'),'cloudflare-r2');
        assert.equal(await result.text(),method==='HEAD'?'':'file');
      }
    }
  }
  assert.equal(r2.get.mock.callCount(),16);
  assert.equal(cf.mock.callCount(),1);
});

test('Android app and dictionary rotate independently before any R2 or GitHub access', async t => {
  const instance = await freshWorker('android');
  const rows = [app('data-20261222-2','dict.db.gz'), app('v2.2.8','old.apk'),
    app('v2.2.9','previous.apk'), app('data-20261222-10','dict.db.gz','dict.db.gz.sha256','manifest.json'),
    app('v2.2.10','latest.apk'), {...app('v2.2.11','next.apk'),prerelease:true}];
  const cf = t.mock.method(globalThis,'fetch',async url=>{
    assert.equal(url,mirror+'openrailfanai/releases.json');
    return Response.json(rows);
  });
  const r2=bucket(t);
  const call = (path,method) => instance.fetch(request('openrailfanai/'+path,method),{RELEASES_BUCKET:r2},{});
  const index = await (await call('releases.json')).json();
  assert.deepEqual(index.map(r=>r.tag_name),['v2.2.10','v2.2.9','data-20261222-10']);
  assert.equal((await (await call('latest.json')).json()).tag_name,'v2.2.10');
  for(const method of ['GET','HEAD']) {
    for(const path of ['v2.2.8/old.apk','data-20261222-2/dict.db.gz']) {
      assert.equal((await call(path,method)).status,404);
    }
    for(const path of ['v2.2.10/latest.apk','v2.2.9/previous.apk','data-20261222-10/dict.db.gz',
      'data-20261222-10/dict.db.gz.sha256','data-20261222-10/manifest.json']) {
      assert.equal((await call(path,method)).status,200);
    }
  }
  assert.equal(cf.mock.callCount(),1);
  assert.equal(r2.get.mock.callCount(),10);
});

test('a newly published version refreshes a warm cache and retires the old download', async t => {
  const instance = await freshWorker('rollover');
  const rows=[app('v0.2.2','current.zip'),app('v0.2.0','old.zip')];
  const cf=t.mock.method(globalThis,'fetch',async()=>Response.json(rows));
  const r2=bucket(t);
  const get = path => instance.fetch(request('railfanai/'+path),{RELEASES_BUCKET:r2},{});
  assert.equal((await get('v0.2.0/old.zip')).status,200);
  rows.unshift(app('v0.2.3','new.dmg'));
  assert.equal((await get('v0.2.3/new.dmg')).status,200);
  assert.equal((await get('v0.2.0/old.zip')).status,404);
  assert.equal((await get('v0.2.2/current.zip')).status,200);
  assert.equal(cf.mock.callCount(),2);
});

test('manifest failure uses latest.json and a prior good window, never unrestricted historical R2', async t => {
  const instance = await freshWorker('fallback');
  const r2=bucket(t);
  let outage=false;
  const cf=t.mock.method(globalThis,'fetch',async url=>{
    if(url===mirror+'railfanai/releases.json') {
      if(outage) throw new Error('unavailable');
      return Response.json([app('v0.2.2','current.zip'),app('v0.2.0','old.zip')]);
    }
    assert.equal(url,mirror+'railfanai/latest.json');
    return Response.json(app('v0.2.3','new.dmg'));
  });
  const get = path => instance.fetch(request('railfanai/'+path),{RELEASES_BUCKET:r2},{});
  assert.equal((await get('v0.2.2/current.zip')).status,200);
  outage=true;
  assert.equal((await get('v0.2.3/new.dmg')).status,200);
  assert.equal((await get('v0.2.2/current.zip')).status,200);
  assert.equal((await get('v0.2.0/old.zip')).status,404);
  assert.equal(cf.mock.callCount(),3);
  cf.mock.mockImplementation(async()=>new Response(null,{status:502}));
  const cold=await freshWorker('cold');
  const result=await cold.fetch(request('railfanai/v0.2.0/old.zip'),{RELEASES_BUCKET:r2},{});
  assert.equal(result.status,503);
  assert.equal(result.headers.get('cache-control'),'no-store');
  assert.equal(r2.get.mock.callCount(),3);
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

test('cold full-feed failure falls back to the latest CloudFront download without R2', async t => {
  const instance = await freshWorker('latest-only');
  const path = 'railfanai/v0.2.3/new.dmg';
  const cf = t.mock.method(globalThis,'fetch',async (url, options) => {
    if(url === mirror+'railfanai/releases.json') return new Response('unavailable',{status:503});
    if(url === mirror+'railfanai/latest.json') return Response.json(app('v0.2.3','new.dmg'));
    assert.equal(url,mirror+path);
    return new Response(options.method==='HEAD'?null:'package');
  });
  const head = await instance.fetch(request(path,'HEAD'),{},{});
  assert.equal(head.status,200);
  assert.equal(head.headers.get('x-mirror-source'),'cloudfront');
  assert.equal(await head.text(),'');
  const download = await instance.fetch(request(path),{},{});
  assert.equal(await download.text(),'package');
  assert.equal((await instance.fetch(request('railfanai/v0.2.0/old.zip'),{},{})).status,404);
  assert.equal(cf.mock.callCount(),4);
});

const gtfsSlug = 'chinese-railway-gtfs';
const dictSlug = 'openrailfanai';
const digest = 'a'.repeat(64);

function dataFeed(slug, tag_name) {
  const files = slug === gtfsSlug ? ['lines.json','output_gtfs.zip'] : ['dict.db.gz','dict.db.gz.sha256','manifest.json'];
  const current = {tag_name, assets:files.map(name => ({name, size:1234, digest:'sha256:'+digest}))};
  return slug === gtfsSlug ? current : [app('v2.2.4','app.apk'),current];
}

function maintenance(t, slug, feed, pages, head={}) {
  const jobs = [];
  const ctx = {waitUntil(job) { jobs.push(job); }};
  const list = t.mock.fn(async ({cursor}) => {
    const index = Number(cursor || 0);
    return { objects:pages[index].map(key=>({key})), truncated:index+1<pages.length, cursor:String(index+1) };
  });
  const bucket = {list, delete:t.mock.fn(async () => {})};
  const path = slug+'/'+(slug===gtfsSlug?'latest.json':'releases.json');
  const reads = t.mock.method(globalThis,'fetch',async (url,init) => {
    if (url===mirror+path) return Response.json(feed);
    if (url===mirror+slug+'/latest.json') return Response.json(app('v2.2.4','app.apk'));
    assert.ok(url.startsWith(mirror+slug+'/'));
    assert.equal(init.method,'HEAD');
    return new Response(null,{status:head.status || 200, headers:{
      'Content-Length':String(head.size ?? 1234),'x-amz-meta-sha256':head.hash ?? digest
    }});
  });
  return {
    jobs, list, reads, remove:bucket.delete,
    async run(instance) {
      const response = await instance.fetch(request(path),{RELEASES_BUCKET:bucket},ctx);
      assert.equal(response.status,200);
      await Promise.all(jobs);
    }
  };
}

test('GTFS cleanup paginates and limits deletion to older, known data files', async t => {
  const feed = dataFeed(gtfsSlug,'gtfs-20261228-061841');
  const base = 'releases/'+gtfsSlug+'/';
  const first = base+'gtfs-20261227-235959/lines.json';
  const second = base+'gtfs-20261228-061840/output_gtfs.zip';
  const check = maintenance(t,gtfsSlug,feed,[
    [first, base+'gtfs-20261228-061841/lines.json',base+'gtfs-20261229-000000/lines.json',
      base+'gtfs-20261032-000000/lines.json',base+'gtfs-20261227-250000/lines.json'],
    [second,base+'gtfs-20261227-000000/unknown.db',base+'gtfs-20261227-000000/other/lines.json',
      'releases/railfanai/v0.2.2/setup.exe','releases/openrailfanai/data-20261221/dict.db.gz']
  ]);
  const instance=await freshWorker('gtfs-retention');
  await check.run(instance);
  await check.run(instance);
  assert.equal(check.jobs.length,1);
  assert.deepEqual(check.remove.mock.calls.map(c=>c.arguments[0]),[[first],[second]]);
  assert.deepEqual(check.list.mock.calls.map(c=>c.arguments[0].prefix),[base+'gtfs-',base+'gtfs-']);
  assert.equal(check.reads.mock.callCount(),4); // two manifest GETs and two replacement HEADs
});

test('Android data cleanup compares numeric revisions and shares an edge cooldown across isolates', async t => {
  const feed = dataFeed(dictSlug,'data-20261222-10');
  const base = 'releases/'+dictSlug+'/';
  const obsolete = ['data-20261222-2/dict.db.gz','data-20261222-9/dict.db.gz.sha256','data-20261221/manifest.json']
    .map(key=>base+key);
  const check = maintenance(t,dictSlug,feed,[[...obsolete,base+'data-20261222-10/dict.db.gz',
    base+'data-20261222-11/dict.db.gz',base+'data-20261223/dict.db.gz',base+'data-20261220/unrelated.apk',
    base+'data-20260230/dict.db.gz',base+'v2.2.1/app.apk','releases/railfanai/v0.2.1/file.zip']]);
  const original = globalThis.caches;
  t.after(()=>{ if(original)globalThis.caches=original; else delete globalThis.caches; });
  const markers = new Map();
  globalThis.caches = {default:{
    match:async key => markers.get(key.url),
    put:async (key,value) => markers.set(key.url,value)
  }};
  await check.run(await freshWorker('dict-retention'));
  await check.run(await freshWorker('dict-retention-cold'));
  assert.equal(markers.size,1);
  assert.equal(check.list.mock.callCount(),1);
  assert.equal(check.list.mock.calls[0].arguments[0].prefix,base+'data-');
  assert.deepEqual(check.remove.mock.calls.map(c=>c.arguments[0]),[obsolete]);
});

for(const [reason,head] of [['missing replacement',{status:404}],['wrong length',{size:123}],['missing digest',{hash:''}],['wrong digest',{hash:'c'.repeat(64)}]]) {
  test('cleanup skips all objects on '+reason, async t=>{
    const check=maintenance(t,gtfsSlug,dataFeed(gtfsSlug,'gtfs-20261228-061841'),[[]],head);
    await check.run(await freshWorker('decline-'+reason.replaceAll(' ','-')));
    assert.equal(check.list.mock.callCount(),0);
    assert.equal(check.remove.mock.callCount(),0);
  });
}

test('fallback and invalid-date data never trigger background deletion', async t=>{
  const candidates = dataFeed(dictSlug,'data-20261222').slice(1);
  const check=maintenance(t,dictSlug,candidates,[[]]);
  await check.run(await freshWorker('fallback-retention'));
  candidates.splice(0,1,...dataFeed(dictSlug,'data-20261301'));
  await check.run(await freshWorker('invalid-retention'));
  assert.equal(check.jobs.length,0);
  assert.equal(check.list.mock.callCount(),0);
  assert.equal(check.remove.mock.callCount(),0);
});

test('checkout routes use the private binding only on production, with original IP and request intact', async t => {
  const origin='https://railfanai.pages.dev';
  const api='/api/checkout/create';
  const request=new Request(origin+api,{method:"POST",headers:{"cf-connecting-ip":"192.0.2.2",origin},body:"{}"});
  const service=t.mock.fn(r=>{
    assert.equal(r,request);
    assert.equal(r.headers.get("cf-connecting-ip"),"192.0.2.2");
    return Response.json({state:"empty"},{headers:{"cache-control":"no-store"}});
  });
  const env={CHECKOUT:{fetch:service}};
  const response=await worker.fetch(request,env,{});
  assert.equal((await response.json()).state,"empty");
  const preview=await worker.fetch(new Request('https://preview.railfanai.pages.dev'+api),env,{});
  assert.equal(preview.status,503);
  assert.equal(service.mock.callCount(),1);
  const missing=await worker.fetch(request,{},{});
  assert.equal(missing.status,503);
  assert.match(missing.headers.get('cache-control'),/no-store/);
});

test('checkout pages have a self-only content policy, no-referrer and no-store', async () => {
  const response=await worker.fetch(new Request("https://railfanai.pages.dev/buy"),
    {ASSETS:{fetch:()=>new Response("shop")}}, {});
  assert.match(response.headers.get('content-security-policy'),/frame-ancestors 'none'/);
  assert.equal(response.headers.get('referrer-policy'),'no-referrer');
  assert.equal(response.headers.get('cache-control'),'no-store');
  assert.equal(await response.text(),"shop");
});
