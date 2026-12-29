const CF_ORIGIN = "https://d3ozxrdoeaixxv.cloudfront.net";
const REPO_MAP = {
  openrailfanai: "Xiao-John/OpenRailFanAI",
  railfanai: "Xiao-John/RailFanAI",
};

// GTFS rotates daily. Only the current CloudFront manifest can authorize its files.
// This route intentionally does not populate the permanent application bucket.
async function handleGtfs(request, url) {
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

async function releaseCatalog(slug, tag) {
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

  const rows = await releaseCatalog(slug, isIndex ? null : tag);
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
    if (url.pathname.startsWith("/releases/chinese-railway-gtfs/")) {
      return handleGtfs(request, url);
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
