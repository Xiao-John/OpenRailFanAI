#!/usr/bin/env python3
"""Mirror GitHub Releases (OpenRailFanAI, RailFanAI, and GTFS dictionary) to AWS S3 + CloudFront.

Gives China mainland users fast, reliable HTTPS downloads via CloudFront while keeping
GitHub Releases as an automatic fallback. Treats ORFA and RFA equally.

Usage:
  python3 scripts/sync_releases_to_cloudfront.py --all
  python3 scripts/sync_releases_to_cloudfront.py --repo Xiao-John/OpenRailFanAI --limit 5
  python3 scripts/sync_releases_to_cloudfront.py --repo Xiao-John/RailFanAI --limit 5
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

DEFAULT_BUCKET = os.environ.get("RAILFANAI_S3_BUCKET", "railfanai-data-694913395199-apse2")
DEFAULT_CF_DIST = os.environ.get("RAILFANAI_CF_DIST_ID", "E3N1PPII4I4FPU")
DEFAULT_CDN_HOST = os.environ.get("ORFA_CDN_HOST", "d3ozxrdoeaixxv.cloudfront.net")
DEFAULT_CF_PAGES_HOST = os.environ.get("ORFA_CF_PAGES_HOST", "railfanai.pages.dev")
DEFAULT_R2_BUCKET = os.environ.get("RAILFANAI_R2_BUCKET", "railfanai-releases")
DEFAULT_R2_ENDPOINT = os.environ.get("RAILFANAI_R2_ENDPOINT", "https://a11a0179e3ff27146564df84ba2e1fad.r2.cloudflarestorage.com")

REPO_SLUGS = {
    "Xiao-John/OpenRailFanAI": "openrailfanai",
    "Xiao-John/RailFanAI": "railfanai",
    "wensimehrp/chinese-railway-gtfs": "chinese-railway-gtfs",
}


def run(cmd: list[str], *, check: bool = True, capture: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=check, text=True, capture_output=capture)


def fetch_releases_via_gh(repo: str, limit: int) -> list[dict]:
    """Use `gh api` so private repos (e.g. Xiao-John/RailFanAI) work seamlessly."""
    p = run(["gh", "api", f"repos/{repo}/releases?per_page={limit}"], check=False)
    if p.returncode != 0:
        raise RuntimeError(f"gh api repos/{repo}/releases failed: {p.stderr.strip()}")
    data = json.loads(p.stdout)
    if not isinstance(data, list):
        raise RuntimeError(f"Unexpected releases payload for {repo}")
    return [r for r in data if isinstance(r, dict) and not r.get("draft") and not r.get("prerelease")]


def s3_head(bucket: str, key: str) -> dict | None:
    p = run(["aws", "s3api", "head-object", "--bucket", bucket, "--key", key, "--output", "json"], check=False)
    if p.returncode != 0:
        return None
    return json.loads(p.stdout)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def download_asset(repo: str, tag: str, asset: dict, dest: Path) -> None:
    """Download release asset via `gh release download` (supports private repos + auth)."""
    p = run([
        "gh", "release", "download", tag,
        "--repo", repo,
        "--pattern", asset["name"],
        "--output", str(dest),
        "--clobber",
    ], check=False)
    if p.returncode == 0 and dest.exists():
        return
    # Fallback to direct HTTPS for public repos
    url = asset.get("browser_download_url", "")
    if not url:
        raise RuntimeError(f"Cannot download {repo}@{tag}/{asset['name']}: {p.stderr}")
    req = urllib.request.Request(url, headers={"User-Agent": "OpenRailFanAI-release-sync"})
    with urllib.request.urlopen(req, timeout=180) as resp, dest.open("wb") as out:
        while chunk := resp.read(256 * 1024):
            out.write(chunk)


def sync_repo(repo: str, *, bucket: str, cdn_host: str, limit: int, dry_run: bool) -> list[str]:
    slug = REPO_SLUGS.get(repo)
    if not slug:
        raise ValueError(f"Unsupported repo: {repo} (known: {sorted(REPO_SLUGS)})")

    print(f"\n=== Syncing {repo} -> s3://{bucket}/public/releases/{slug}/ (limit={limit}) ===")
    releases = fetch_releases_via_gh(repo, limit)
    if not releases:
        print(f"  [skip] no published releases found for {repo}")
        return []

    mirrored_releases: list[dict] = []
    invalidations: list[str] = []

    with tempfile.TemporaryDirectory(prefix=f"sync-{slug}-") as tmpdir:
        tmp = Path(tmpdir)
        for rel in releases:
            tag = str(rel.get("tag_name") or "").strip()
            if not tag:
                continue
            mirrored_assets: list[dict] = []
            for raw in rel.get("assets") or []:
                if not isinstance(raw, dict):
                    continue
                name = str(raw.get("name") or "").strip()
                size = raw.get("size")
                aid = raw.get("id")
                url = str(raw.get("browser_download_url") or "")
                digest = str(raw.get("digest") or "")
                if not name or not isinstance(size, int) or size <= 0:
                    continue

                s3_key = f"public/releases/{slug}/{tag}/{name}"
                mirror_url = f"https://{cdn_host}/releases/{slug}/{tag}/{name}"

                head = s3_head(bucket, s3_key)
                existing_sha = (head or {}).get("Metadata", {}).get("sha256", "")
                expected_sha = digest[7:].lower() if digest.startswith("sha256:") else ""

                already_synced = (
                    head is not None
                    and head.get("ContentLength") == size
                    and (not expected_sha or existing_sha == expected_sha)
                )

                if already_synced:
                    final_sha = expected_sha or existing_sha
                    print(f"  [hit]  {tag}/{name} ({size / 1024 / 1024:.2f} MB)")
                else:
                    if dry_run:
                        print(f"  [dry]  would upload {tag}/{name} ({size / 1024 / 1024:.2f} MB) -> {s3_key}")
                        final_sha = expected_sha
                    else:
                        local_file = tmp / f"{tag}-{name}"
                        print(f"  [pull] {tag}/{name} ({size / 1024 / 1024:.2f} MB)...")
                        download_asset(repo, tag, raw, local_file)
                        final_sha = sha256_file(local_file)
                        if expected_sha and final_sha != expected_sha:
                            raise RuntimeError(f"SHA256 mismatch on {tag}/{name}: {final_sha} != {expected_sha}")
                        if local_file.stat().st_size != size:
                            raise RuntimeError(f"Size mismatch on {tag}/{name}")
                        run([
                            "aws", "s3", "cp", str(local_file), f"s3://{bucket}/{s3_key}",
                            "--cache-control", "public, max-age=31536000, immutable",
                            "--metadata", f"sha256={final_sha}",
                        ], capture=False)
                        print(f"  [push] s3://{bucket}/{s3_key}")
                        # Optional direct R2 S3-API dual-write when R2 profile is configured
                        r2_profile = os.environ.get("RAILFANAI_R2_PROFILE", "").strip()
                        if r2_profile and DEFAULT_R2_BUCKET and DEFAULT_R2_ENDPOINT:
                            r2_key = f"releases/{slug}/{tag}/{name}"
                            run([
                                "aws", "--profile", r2_profile, "--endpoint-url", DEFAULT_R2_ENDPOINT,
                                "s3", "cp", str(local_file), f"s3://{DEFAULT_R2_BUCKET}/{r2_key}",
                                "--cache-control", "public, max-age=31536000, immutable",
                                "--metadata", f"sha256={final_sha}",
                            ], capture=False)
                            print(f"  [r2]   r2://{DEFAULT_R2_BUCKET}/{r2_key}")
                        local_file.unlink(missing_ok=True)
                        # Trigger Cloudflare Pages Worker auto-hydration into R2 on first miss
                        if DEFAULT_CF_PAGES_HOST and not r2_profile:
                            warm_url = f"https://{DEFAULT_CF_PAGES_HOST}/releases/{slug}/{tag}/{name}"
                            try:
                                req = urllib.request.Request(warm_url, headers={"User-Agent": "OpenRailFanAI-r2-warm"})
                                with urllib.request.urlopen(req, timeout=180) as wr:
                                    while wr.read(1024 * 1024):
                                        pass
                                    print(f"  [r2]   hydrated via CF Pages ({wr.headers.get('X-Mirror-Source', 'ok')})")
                            except Exception as exc:  # noqa: BLE001
                                print(f"  [warn] R2 warm skipped for {name}: {exc}", file=sys.stderr)

                asset_entry = {
                    "id": aid,
                    "name": name,
                    "size": size,
                    "digest": f"sha256:{final_sha}" if final_sha else digest,
                    "browser_download_url": url,
                    "mirror_url": mirror_url,
                }
                mirrored_assets.append(asset_entry)

            mirrored_releases.append({
                "tag_name": tag,
                "name": rel.get("name") or tag,
                "draft": False,
                "prerelease": False,
                "published_at": rel.get("published_at"),
                "body": rel.get("body") or "",
                "html_url": rel.get("html_url") or f"https://github.com/{repo}/releases/tag/{tag}",
                "assets": mirrored_assets,
            })

        # Write GitHub-compatible releases.json and latest.json
        rel_json = tmp / "releases.json"
        rel_json.write_text(json.dumps(mirrored_releases, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        latest_json = tmp / "latest.json"
        latest_json.write_text(json.dumps(mirrored_releases[0], ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

        if dry_run:
            print(f"  [dry]  would upload releases.json ({len(mirrored_releases)} releases) & latest.json")
        else:
            for fname, local_p in [("releases.json", rel_json), ("latest.json", latest_json)]:
                key = f"public/releases/{slug}/{fname}"
                run([
                    "aws", "s3", "cp", str(local_p), f"s3://{bucket}/{key}",
                    "--content-type", "application/json",
                    "--cache-control", "public, max-age=120",
                ])
                invalidations.append(f"/releases/{slug}/{fname}")
                print(f"  [idx]  https://{cdn_host}/releases/{slug}/{fname}")

    return invalidations


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync GitHub Releases (ORFA, RFA, GTFS) to AWS S3 + CloudFront.")
    parser.add_argument("--repo", action="append", help="GitHub repo owner/name (repeatable)")
    parser.add_argument("--all", action="store_true", help="Sync OpenRailFanAI, RailFanAI, and chinese-railway-gtfs")
    parser.add_argument("--limit", type=int, default=5, help="Max recent releases per repo (default: 5)")
    parser.add_argument("--bucket", default=DEFAULT_BUCKET)
    parser.add_argument("--cf-dist-id", default=DEFAULT_CF_DIST)
    parser.add_argument("--cdn-host", default=DEFAULT_CDN_HOST)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    repos = list(REPO_SLUGS.keys()) if args.all else (args.repo or ["Xiao-John/OpenRailFanAI", "Xiao-John/RailFanAI"])
    all_invs: list[str] = []
    for repo in repos:
        lim = 1 if repo == "wensimehrp/chinese-railway-gtfs" else args.limit
        try:
            all_invs.extend(sync_repo(repo, bucket=args.bucket, cdn_host=args.cdn_host, limit=lim, dry_run=args.dry_run))
        except Exception as exc:  # noqa: BLE001
            print(f"  [warn] {repo} sync error: {exc}", file=sys.stderr)

    if all_invs and args.cf_dist_id and not args.dry_run:
        run([
            "aws", "cloudfront", "create-invalidation",
            "--distribution-id", args.cf_dist_id,
            "--paths", *all_invs,
        ])
        print(f"\n[cf] invalidated {len(all_invs)} index paths on {args.cf_dist_id}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
