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

async function handleReleases(request, env, ctx, pathname) {
  if (request.method !== "GET" && request.method !== "HEAD") {
    return new Response("Method Not Allowed", { status: 405 });
  }
  const parts = pathname.replace(/^\/releases\//, "").split("/").filter(Boolean);
  if (parts.length < 2) return new Response("Not Found", { status: 404 });

  const slug = parts[0];
  const repo = REPO_MAP[slug];
  if (!repo) return new Response("Unknown repository", { status: 404 });

  const joined = parts.join("/");
  const isIndex = parts.length === 2 && (parts[1] === "releases.json" || parts[1] === "latest.json");
  const cacheTtl = isIndex ? 120 : 86400;
  const r2Key = `releases/${joined}`;

  // 0. Primary zero-egress store: Cloudflare R2 binding (APAC) for immutable release assets
  if (!isIndex && env && env.RELEASES_BUCKET) {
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
      cf: { cacheTtl, cacheEverything: true },
    });
    if (cfResp.ok) {
      if (!isIndex && request.method === "GET" && env && env.RELEASES_BUCKET && ctx) {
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
      headers.set("Cache-Control", isIndex ? "public, max-age=120" : "public, max-age=86400, immutable");
      return new Response(cfResp.body, { status: cfResp.status, headers });
    }
  } catch (_) {}

  let ghUrl = null;
  const ghHeaders = { "User-Agent": "RailFanAI-Pages-Proxy/1.0" };
  if (isIndex && slug !== "railfanai") {
    ghUrl =
      parts[1] === "latest.json"
        ? `https://api.github.com/repos/${repo}/releases/latest`
        : `https://api.github.com/repos/${repo}/releases?per_page=20`;
    ghHeaders["Accept"] = "application/vnd.github+json";
  } else if (parts.length === 3 && slug !== "railfanai") {
    const [, tag, name] = parts;
    ghUrl = `https://github.com/${repo}/releases/download/${encodeURIComponent(tag)}/${encodeURIComponent(name)}`;
  }

  if (ghUrl) {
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

  return new Response("Release artifact not available", { status: 404 });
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
