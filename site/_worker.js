const CF_ORIGIN = "https://d3ozxrdoeaixxv.cloudfront.net";
const REPO_MAP = {
  openrailfanai: "Xiao-John/OpenRailFanAI",
  railfanai: "Xiao-John/RailFanAI",
};

// Only known data objects in these two prefixes can expire. Neither application
// releases nor the separately managed desktop data files share these namespaces.
const dataPolicies = {
  "chinese-railway-gtfs": {
    prefix: "gtfs-",
    tag: /^gtfs-(\d{8})-((?:[01]\d|2[0-3])[0-5]\d[0-5]\d)$/,
    files: ["lines.json", "output_gtfs.zip"],
  },
  openrailfanai: {
    prefix: "data-",
    tag: /^data-(\d{8})(?:-(\d{1,6}))?$/,
    files: ["dict.db.gz", "dict.db.gz.sha256", "manifest.json"],
  },
};

function dataVersion(policy, tag) {
  const match = policy.tag.exec(tag);
  if (!match) return null;
  const [, day, revision] = match;
  const date = new Date(day.slice(0, 4) + "-" + day.slice(4, 6) + "-" + day.slice(6) + "T00:00:00Z");
  if (!Number.isFinite(+date) || date.toISOString().slice(0, 10).replaceAll("-", "") !== day) return null;
  return Number(day) * 1000000 + Number(revision || 0);
}

async function removeExpiredData(bucket, slug, latest, current) {
  const policy = dataPolicies[slug];
  const root = "releases/" + slug + "/";
  const prefix = root + policy.prefix;
  // Check that the replacement is actually live before listing any old objects.
  for (const file of policy.files) {
    const asset = latest.assets.find(a => a?.name === file);
    if (!Number.isSafeInteger(asset?.size) || asset.size <= 0 || !/^sha256:[a-f0-9]{64}$/i.test(asset.digest)) return false;
    const check = await fetch(CF_ORIGIN + "/" + root + latest.tag_name + "/" + file, {
      method:"HEAD", cache:"no-store", signal:AbortSignal.timeout(5000),
      headers:{"Accept-Encoding":"identity"},
    });
    const digest = check.headers.get("x-amz-meta-sha256");
    if (check.status !== 200 || Number(check.headers.get("content-length")) !== asset.size ||
        "sha256:" + digest !== asset.digest) return false;
  }
  let cursor;
  do {
    const page = await bucket.list({ prefix, cursor, limit:500 });
    const keys = [];
    for (const {key} of page.objects) {
      if (!key.startsWith(prefix)) continue;
      const parts = key.slice(root.length).split("/");
      if (parts.length !== 2 || !policy.files.includes(parts[1])) continue;
      const version = dataVersion(policy, parts[0]);
      if (version !== null && version < current) keys.push(key);
    }
    if (keys.length) await bucket.delete(keys);
    if (page.truncated && (!page.cursor || page.cursor === cursor)) return false;
    cursor = page.truncated ? page.cursor : undefined;
  } while (cursor);
  return true;
}

// The isolate throttles attempts. A short-lived edge marker also covers cold
// starts in the same location. A new release gets its own maintenance window.
const cleanupChecks = new Map();
const cleanupSeconds = 6 * 60 * 60;
function scheduleDataCleanup(env, ctx, slug, latest) {
  const bucket = env?.RELEASES_BUCKET;
  if (!bucket?.list || !bucket.delete || !ctx?.waitUntil || !latest) return;
  const current = dataVersion(dataPolicies[slug], latest.tag_name);
  if (current === null) return;
  const previous = cleanupChecks.get(slug);
  if (previous && previous.version >= current && previous.until > Date.now()) return;
  const attempt = { version:current, until:Date.now() + 5 * 60 * 1000 };
  cleanupChecks.set(slug, attempt);
  ctx.waitUntil((async () => {
    const cache = globalThis.caches?.default;
    const marker = new Request("https://railfanai.pages.dev/.retention/" + slug + "/" + latest.tag_name);
    if (!await cache?.match(marker)) {
      if (!await removeExpiredData(bucket, slug, latest, current)) return;
      await cache?.put(marker, new Response("done", { headers:{ "Cache-Control":"public, max-age=" + cleanupSeconds } }));
    }
    attempt.until = Date.now() + cleanupSeconds * 1000;
  })().catch(() => console.warn("Data cleanup deferred", slug)));
}

// GTFS rotates daily. Only the current CloudFront manifest can authorize its files.
// This route intentionally does not populate the permanent application bucket.
async function handleGtfs(request, url, env, ctx) {
  if (!["GET", "HEAD"].includes(request.method)) {
    return new Response("Method Not Allowed", { status: 405 });
  }
  const root = "/releases/chinese-railway-gtfs/";
  const path = url.pathname.slice(root.length);
  const headers = { "Access-Control-Allow-Origin": "*", "Cache-Control": "no-store" };
  try {
    const index = await fetch(CF_ORIGIN + root + "latest.json", { cache: "no-store" });
    if (!index.ok) return new Response(null, { status: index.status, headers });
    const latest = await index.json();
    if (!latest?.tag_name || latest.draft || latest.prerelease || !Array.isArray(latest.assets)) {
      return new Response(null, { status: 502, headers });
    }
    if (path === "latest.json" || path === "releases.json") {
      scheduleDataCleanup(env, ctx, "chinese-railway-gtfs", latest);
      headers["Content-Type"] = "application/json";
      headers["X-Mirror-Source"] = "cloudfront";
      const body = JSON.stringify(path === "latest.json" ? latest : [latest]);
      return new Response(request.method === "HEAD" ? null : body, { headers });
    }
    if (!latest.assets.some(a => path === latest.tag_name + "/" + a.name)) {
      return new Response(null, { status: 404, headers });
    }
    return await streamData(request, CF_ORIGIN + url.pathname);
  } catch {
    return new Response("GTFS mirror unavailable", { status: 502, headers });
  }
}

// Unlike versioned installers, the desktop data files are replaced in place.
// Keep the updater's version query and bypass both the immutable R2 path and edge cache.
async function handleDesktopData(request, url) {
  if (!["GET", "HEAD"].includes(request.method)) {
    return new Response("Method Not Allowed", { status: 405 });
  }
  const file = url.pathname.slice("/releases/railfanai-data/".length);
  const manifest = file === "latest.json";
  if (!manifest && !["schedule.db", "train_paths.bin", "atlas.json", "dict.db"].includes(file)) {
    return new Response("Not Found", { status: 404 });
  }
  const version = url.searchParams.get("v");
  if (!manifest && !/^\d{14}$/.test(version || "")) {
    return new Response("Expected a 14-digit data version", { status: 400 });
  }
  return streamData(request, CF_ORIGIN + url.pathname + (manifest ? "" : "?v=" + version));
}

async function streamData(request, origin) {
  const headers = new Headers({ "Cache-Control": "no-store", "Access-Control-Allow-Origin": "*" });
  try {
    const source = await fetch(origin, {
      method: request.method,
      cache: "no-store",
      headers: { "Cache-Control": "no-cache" },
    });
    for (const name of ["Content-Type", "Content-Length", "ETag", "Last-Modified"]) {
      if (source.headers.has(name)) headers.set(name, source.headers.get(name));
    }
    headers.set("X-Mirror-Source", "cloudfront");
    return new Response(request.method === "HEAD" ? null : source.body, { status: source.status, headers });
  } catch {
    return new Response("Data mirror unavailable", { status: 502, headers });
  }
}

// Cache plain JSON per isolate. Index responses and package requests use the same
// release window; no request, response stream or R2 handle crosses requests.
const catalogs = new Map();
const appTag = /^v\d+\.\d+\.\d+$/;
const dictTag = /^data-\d{8}(?:-\d{1,6})?$/;
const byVersion = (a, b) => b.tag_name.localeCompare(a.tag_name, "en", { numeric: true });

function releaseWindow(slug, rows) {
  const tags = new Map();
  for (const row of rows) {
    if (!row || row.draft || row.prerelease || !Array.isArray(row.assets) || !row.assets.length) continue;
    if (!tags.has(row.tag_name)) tags.set(row.tag_name, row);
  }
  const stable = [...tags.values()].filter(row => appTag.test(row.tag_name)).sort(byVersion).slice(0, 2);
  if (slug === "openrailfanai") {
    const dictionaries = [...tags.values()].filter(row =>
      dictTag.test(row.tag_name) && row.assets.some(a => a?.name === "dict.db.gz")
    );
    stable.push(...dictionaries.sort(byVersion).slice(0, 1));
  }
  return stable;
}

async function readIndex(slug, file) {
  try {
    const response = await fetch(CF_ORIGIN + "/releases/" + slug + "/" + file, {
      cache: "no-store", signal: AbortSignal.timeout(5000),
    });
    if (response.ok) return await response.json();
  } catch {}
  return null;
}

async function releaseCatalog(slug, tag, env, ctx) {
  const cached = catalogs.get(slug);
  const pattern = dictTag.test(tag) ? dictTag : appTag;
  const current = cached?.rows.find(row => pattern.test(row.tag_name));
  // A freshly published version must not wait for the previous window to expire.
  const newer = tag && (!current || byVersion({tag_name:tag}, current) < 0);
  if (cached && cached.expires > Date.now() && !newer) return cached.rows;
  const feed = await readIndex(slug, "releases.json");
  let rows = Array.isArray(feed) ? releaseWindow(slug, feed) : [];
  if (!rows.some(row => appTag.test(row.tag_name))) {
    // A short outage of the full feed should still allow the current release.
    const latest = await readIndex(slug, "latest.json");
    rows = releaseWindow(slug, [latest, ...rows, ...(cached?.rows || [])]);
    if (!rows.length) return null;
    catalogs.set(slug, { rows, expires:Date.now() + 5000 });
  } else {
    if (slug === "openrailfanai") {
      scheduleDataCleanup(env, ctx, slug, rows.find(row => dictTag.test(row.tag_name)));
    }
    catalogs.set(slug, { rows, expires:Date.now() + 60000 });
  }
  return rows;
}

async function handleReleases(request, env, ctx, pathname) {
  if (request.method !== "GET" && request.method !== "HEAD") {
    return new Response("Method Not Allowed", { status: 405 });
  }
  const parts = pathname.slice("/releases/".length).split("/");
  const [slug, tag, name] = parts;
  const missing = () => new Response("Release artifact not available", {
    status:404, headers:{"Cache-Control":"no-store"},
  });
  if (!Object.hasOwn(REPO_MAP, slug)) return missing();
  const isIndex = parts.length === 2 && (tag === "releases.json" || tag === "latest.json");
  if (!isIndex && (parts.length !== 3 || !name ||
    !(appTag.test(tag) || (slug === "openrailfanai" && dictTag.test(tag))))) return missing();

  const rows = await releaseCatalog(slug, isIndex ? null : tag, env, ctx);
  if (!rows) return new Response("Release list unavailable", {
    status:503, headers:{"Cache-Control":"no-store", "Retry-After":"5"},
  });
  if (isIndex) {
    const payload = tag === "releases.json" ? rows : rows.find(row => appTag.test(row.tag_name));
    if (!payload) return missing();
    return new Response(request.method === "HEAD" ? null : JSON.stringify(payload), {headers:{
      "Content-Type":"application/json", "Access-Control-Allow-Origin":"*",
      "X-Mirror-Source":"cloudfront", "Cache-Control":"public, max-age=60",
    }});
  }
  const release = rows.find(row => row.tag_name === tag);
  if (!release?.assets.some(a => a?.name && encodeURIComponent(a.name) === name)) return missing();
  const joined = parts.join("/");
  const r2Key = "releases/" + joined;

  // 0. Primary zero-egress store: Cloudflare R2 binding (APAC) for immutable release assets
  if (env && env.RELEASES_BUCKET) {
    try {
      const obj = request.method === "HEAD"
        ? await env.RELEASES_BUCKET.head(r2Key)
        : await env.RELEASES_BUCKET.get(r2Key);
      if (obj) {
        const headers = new Headers();
        obj.writeHttpMetadata(headers);
        headers.set("ETag", obj.httpEtag);
        headers.set("Content-Length", String(obj.size));
        headers.set("Access-Control-Allow-Origin", "*");
        headers.set("X-Mirror-Source", "cloudflare-r2");
        headers.set("Cache-Control", "public, max-age=86400, immutable");
        return new Response(request.method === "HEAD" ? null : obj.body, { status: 200, headers });
      }
    } catch (_) {}
  }

  // 1. Secondary upstream: CloudFront CDN (auto-hydrates R2 on first GET of large assets!)
  try {
    const cfResp = await fetch(`${CF_ORIGIN}/releases/${joined}`, {
      method: request.method,
      headers: { "User-Agent": "RailFanAI-Pages-Proxy/1.0" },
      cf: { cacheTtl: 86400, cacheEverything: true },
    });
    if (cfResp.ok) {
      if (request.method === "GET" && env && env.RELEASES_BUCKET && ctx) {
        const contentLen = Number(cfResp.headers.get("content-length") || "0");
        if (contentLen > 0) {
          const clone = cfResp.clone();
          const ctype = cfResp.headers.get("content-type") || "application/octet-stream";
          ctx.waitUntil((async () => {
            try {
              const fls = new FixedLengthStream(contentLen);
              const pipePromise = clone.body.pipeTo(fls.writable);
              await env.RELEASES_BUCKET.put(r2Key, fls.readable, {
                httpMetadata: { contentType: ctype, cacheControl: "public, max-age=31536000, immutable" },
              });
              await pipePromise;
            } catch (_) {}
          })());
        }
      }
      const headers = new Headers(cfResp.headers);
      headers.set("Access-Control-Allow-Origin", "*");
      headers.set("X-Mirror-Source", "cloudfront");
      headers.set("Cache-Control", "public, max-age=86400, immutable");
      return new Response(cfResp.body, { status: cfResp.status, headers });
    }
  } catch (_) {}

  if (slug === "openrailfanai") {
    const ghUrl = "https://github.com/" + REPO_MAP[slug] + "/releases/download/" + tag + "/" + name;
    const ghHeaders = { "User-Agent": "RailFanAI-Pages-Proxy/1.0" };
    try {
      const ghResp = await fetch(ghUrl, { method: request.method, headers: ghHeaders, redirect: "follow" });
      if (ghResp.ok) {
        const headers = new Headers(ghResp.headers);
        headers.set("Access-Control-Allow-Origin", "*");
        headers.set("X-Mirror-Source", "github-fallback");
        return new Response(ghResp.body, { status: ghResp.status, headers });
      }
    } catch (_) {}
  }

  return missing();
}

async function handleDelays(request, pathname) {
  if (request.method !== "GET" && request.method !== "HEAD") {
    return new Response("Method Not Allowed", { status: 405 });
  }
  const rest = pathname.replace(/^\/delays\//, "");
  if (!rest) return new Response("Not Found", { status: 404 });
  const isSummary = rest === "summary.json";
  const resp = await fetch(`${CF_ORIGIN}/delays/${rest}`, {
    method: request.method,
    headers: { "User-Agent": "RailFanAI-Pages-Proxy/1.0" },
    cf: { cacheTtl: isSummary ? 300 : 1800, cacheEverything: true },
  });
  const headers = new Headers(resp.headers);
  headers.set("Access-Control-Allow-Origin", "*");
  headers.set("X-Mirror-Source", "cloudfront");
  return new Response(resp.body, { status: resp.status, headers });
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (url.pathname.startsWith("/api/checkout/")) {
      // Bind directly to a private Worker. Only the canonical production hostname
      // may reach the merchant, and only Cloudflare supplies the client address.
      if (url.origin !== "https://railfanai.pages.dev" || !env.CHECKOUT) {
        return Response.json({state:"unavailable"}, {status:503,headers:{"cache-control":"no-store"}});
      }
      try {
        return await env.CHECKOUT.fetch(request);
      } catch {
        return Response.json({state:"unavailable"}, {status:503,headers:{"cache-control":"no-store"}});
      }
    }
    if (url.pathname === "/buy" || url.pathname === "/buy.html" || url.pathname === "/buy/") {
      const asset=await env.ASSETS.fetch(request);
      const res=new Response(asset.body,asset);
      res.headers.set("Cache-Control","no-store");
      res.headers.set("Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'");
      res.headers.set("Referrer-Policy","no-referrer");
      res.headers.set("X-Content-Type-Options","nosniff");
      return res;
    }
    if (url.pathname.startsWith("/releases/chinese-railway-gtfs/")) {
      return handleGtfs(request, url, env, ctx);
    }
    if (url.pathname.startsWith("/releases/railfanai-data/")) {
      return handleDesktopData(request, url);
    }
    if (url.pathname.startsWith("/releases/")) {
      return handleReleases(request, env, ctx, url.pathname);
    }
    if (url.pathname.startsWith("/delays/")) {
      return handleDelays(request, url.pathname);
    }
    return env.ASSETS.fetch(request);
  },
};
