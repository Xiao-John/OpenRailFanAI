const CF_ORIGIN = "https://d3ozxrdoeaixxv.cloudfront.net";
const REPO_MAP = {
  openrailfanai: "Xiao-John/OpenRailFanAI",
  railfanai: "Xiao-John/RailFanAI",
  "chinese-railway-gtfs": "wensimehrp/chinese-railway-gtfs",
};

async function handleReleases(request, env, pathname) {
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

  // 0. Primary zero-egress store: Cloudflare R2 binding (APAC)
  if (env && env.RELEASES_BUCKET) {
    try {
      const r2Key = `releases/${joined}`;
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
        headers.set("Cache-Control", isIndex ? "public, max-age=120" : "public, max-age=86400, immutable");
        return new Response(request.method === "HEAD" ? null : obj.body, { status: 200, headers });
      }
    } catch (_) {}
  }

  // 1. Secondary upstream: CloudFront CDN
  try {
    const cfResp = await fetch(`${CF_ORIGIN}/releases/${joined}`, {
      method: request.method,
      headers: { "User-Agent": "RailFanAI-Pages-Proxy/1.0" },
      cf: { cacheTtl, cacheEverything: true },
    });
    if (cfResp.ok) {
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
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname.startsWith("/releases/")) {
      return handleReleases(request, env, url.pathname);
    }
    if (url.pathname.startsWith("/delays/")) {
      return handleDelays(request, url.pathname);
    }
    return env.ASSETS.fetch(request);
  },
};
