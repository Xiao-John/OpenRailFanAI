#!/usr/bin/env python3
"""Mirror GitHub Releases (OpenRailFanAI, RailFanAI, and GTFS dictionary) to AWS S3 + CloudFront.

Publish two stable application versions and one latest release per dataset.
Reclaim superseded dictionary/GTFS objects from S3 after the new indexes are live.
GitHub releases and application packages are retained.

Usage:
  python3 scripts/sync_releases_to_cloudfront.py --all
  python3 scripts/sync_releases_to_cloudfront.py --all --dry-run
  python3 scripts/sync_releases_to_cloudfront.py --repo Xiao-John/RailFanAI
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path

DEFAULT_BUCKET = os.environ.get("RAILFANAI_S3_BUCKET", "railfanai-data-694913395199-apse2")
DEFAULT_CF_DIST = os.environ.get("RAILFANAI_CF_DIST_ID", "E3N1PPII4I4FPU")
DEFAULT_CDN_HOST = os.environ.get("ORFA_CDN_HOST", "d3ozxrdoeaixxv.cloudfront.net")
DEFAULT_R2_BUCKET = os.environ.get("RAILFANAI_R2_BUCKET", "railfanai-releases")
DEFAULT_R2_ENDPOINT = os.environ.get("RAILFANAI_R2_ENDPOINT", "https://a11a0179e3ff27146564df84ba2e1fad.r2.cloudflarestorage.com")

REPO_SLUGS = {
    "Xiao-John/OpenRailFanAI": "openrailfanai",
    "Xiao-John/RailFanAI": "railfanai",
    "wensimehrp/chinese-railway-gtfs": "chinese-railway-gtfs",
}

DATA_FILES = {
    "openrailfanai": {"dict.db.gz", "dict.db.gz.sha256", "manifest.json"},
    "chinese-railway-gtfs": {"lines.json", "output_gtfs.zip"},
}


def data_version(slug: str, tag: str) -> tuple[int, int] | None:
    if slug not in DATA_FILES:
        return None
    gtfs = slug == "chinese-railway-gtfs"
    pattern = r"gtfs-([0-9]{8})-([0-9]{6})" if gtfs else r"data-([0-9]{8})(?:-([0-9]{1,6}))?"
    match = re.fullmatch(pattern, tag)
    if not match:
        return None
    day, suffix = match.groups()
    try:
        datetime.strptime(day, "%Y%m%d")
        if gtfs:
            datetime.strptime(suffix, "%H%M%S")
    except ValueError:
        return None
    return int(day), int(suffix or 0)


def run(cmd: list[str], *, check: bool = True, capture: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=check, text=True, capture_output=capture)


def read_github(*args: str) -> subprocess.CompletedProcess:
    """Retry transient transport failures on read-only release requests."""
    for attempt in range(3):
        result = run(["gh", *args], check=False)
        if result.returncode == 0 or not re.search(
            r"EOF|timed? out|timeout|connection reset|HTTP 50[234]", result.stderr, re.I
        ):
            return result
        if attempt < 2:
            time.sleep(2 ** attempt)
    return result


def select_releases(slug: str, releases: list[dict]) -> list[dict]:
    """Sort versions numerically and keep Android and its dictionary independent."""
    apps, data = {}, {}
    for release in releases:
        if not isinstance(release, dict) or release.get("draft") or release.get("prerelease"):
            continue
        tag = release.get("tag_name") or ""
        assets = [a for a in release.get("assets") or []
                  if isinstance(a, dict) and a.get("state", "uploaded") == "uploaded"
                  and isinstance(a.get("size"), int) and a["size"] > 0 and a.get("name")]
        names = {a["name"] for a in assets}
        if slug == "chinese-railway-gtfs":
            key = data_version(slug, tag)
            if not key or "output_gtfs.zip" not in names:
                continue
            group, packages = data, {"output_gtfs.zip", "lines.json"}
        elif slug == "openrailfanai" and tag.startswith("data-"):
            key = data_version(slug, tag)
            if not key or "dict.db.gz" not in names:
                continue
            group, packages = data, {"dict.db.gz", "manifest.json"}
        else:
            match = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", tag)
            if not match:
                continue
            key = tuple(map(int, match.groups()))
            group = apps
            if slug == "railfanai":
                packages = {f"RailFanAI-{tag[1:]}-Pro-{suffix}" for suffix in (
                    "macOS-arm64.dmg", "macOS-arm64.zip", "Windows-x64-Setup.exe", "Windows-x64.zip",
                )}
            else:
                packages = {name for name in names if name.lower().endswith(".apk")}
        packages &= names
        if not packages:
            continue
        allowed = packages | {name + ".sha256" for name in packages}
        group[key] = {**release, "assets": [a for a in assets if a["name"] in allowed]}

    # Keep latest.json pointed at the newest application even when a dictionary ships later.
    return ([apps[key] for key in sorted(apps, reverse=True)[:2]]
            + [data[key] for key in sorted(data, reverse=True)[:1]])


def fetch_releases_via_gh(repo: str, limit: int) -> list[dict]:
    """A page of releases may contain only data packs, drafts or pre-releases."""
    slug = REPO_SLUGS[repo]
    page = 1
    candidates = []
    while True:
        p = read_github("api", f"repos/{repo}/releases?per_page={limit}&page={page}")
        if p.returncode != 0:
            raise RuntimeError(f"gh api repos/{repo}/releases failed: {p.stderr.strip()}")
        rows = json.loads(p.stdout)
        if not isinstance(rows, list):
            raise RuntimeError(f"Unexpected releases payload for {repo}")
        candidates = select_releases(slug, candidates + rows)
        if len(rows) < limit or (slug == "chinese-railway-gtfs" and candidates):
            return candidates
        page += 1


def s3_head(bucket: str, key: str, options: tuple[str, ...] = ()) -> dict | None:
    p = run(["aws", *options, "s3api", "head-object", "--bucket", bucket, "--key", key, "--output", "json"], check=False)
    if p.returncode != 0:
        if "404" in p.stderr or "Not Found" in p.stderr or "NoSuchKey" in p.stderr:
            return None
        raise RuntimeError(f"Cannot inspect {bucket}/{key}: {p.stderr.strip()}")
    return json.loads(p.stdout)


def stored_hash(head: dict | None, size: int, expected: str) -> str:
    digest = (head or {}).get("Metadata", {}).get("sha256", "")
    if (not head or head.get("ContentLength") != size or not re.fullmatch("[a-f0-9]{64}", digest)
            or (expected and expected != digest)):
        return ""
    return digest


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def download_asset(repo: str, tag: str, asset: dict, dest: Path) -> None:
    """Download release asset via `gh release download` (supports private repos + auth)."""
    p = read_github(
        "release", "download", tag,
        "--repo", repo,
        "--pattern", asset["name"],
        "--output", str(dest),
        "--clobber",
    )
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


def prune_old_data(bucket: str, cdn_host: str, slug: str, releases: list[dict]) -> None:
    """Operate on fully verified data snapshots only. Keep unknown keys and newer versions."""
    datasets = [r for r in releases if data_version(slug, r["tag_name"])]
    if len(datasets) != 1:
        return
    current = datasets[0]
    tag = current["tag_name"]
    version = data_version(slug, tag)
    assets = {a["name"]: a for a in current["assets"]}
    if not DATA_FILES[slug] <= assets.keys():
        print(f"  [keep] incomplete snapshot {tag}; retaining earlier data")
        return
    base = f"public/releases/{slug}/"
    prefix = base + ("data-" if slug == "openrailfanai" else "gtfs-")
    listing = run(["aws", "s3api", "list-objects-v2", "--bucket", bucket, "--prefix", prefix,
                   "--query", "Contents[].Key", "--output", "json"])
    obsolete = []
    for key in json.loads(listing.stdout) or []:
        if not key.startswith(prefix):
            continue
        previous, _, name = key[len(base):].partition("/")
        old = data_version(slug, previous)
        if old and old < version and name in DATA_FILES[slug]:
            obsolete.append(key)
    if not obsolete:
        return

    for name in DATA_FILES[slug]:
        asset = assets[name]
        head = s3_head(bucket, f"{base}{tag}/{name}")
        if not stored_hash(head, asset["size"], asset["digest"].removeprefix("sha256:")):
            raise RuntimeError(f"Unverified replacement {tag}/{name}")
    for name, expected in (("releases.json", releases), ("latest.json", releases[0])):
        stored = run(["aws", "s3", "cp", f"s3://{bucket}/{base}{name}", "-", "--only-show-errors"])
        if json.loads(stored.stdout) != expected:
            raise RuntimeError(f"S3 index changed: {slug}/{name}")
        with urllib.request.urlopen(f"https://{cdn_host}/releases/{slug}/{name}", timeout=30) as response:
            if json.load(response) != expected:
                raise RuntimeError(f"CloudFront index mismatch: {slug}/{name}")
    for key in obsolete:
        run(["aws", "s3api", "delete-object", "--bucket", bucket, "--key", key])
        print(f"  [prune] s3://{bucket}/{key}")


def sync_repo(repo: str, *, bucket: str, cdn_host: str, limit: int, dry_run: bool,
              catalogs: dict[str, list[dict]] | None = None) -> list[str]:
    slug = REPO_SLUGS.get(repo)
    if not slug:
        raise ValueError(f"Unsupported repo: {repo} (known: {sorted(REPO_SLUGS)})")

    print(f"\n=== Syncing {repo} -> s3://{bucket}/public/releases/{slug}/ ===")
    releases = fetch_releases_via_gh(repo, limit)
    if not releases:
        raise RuntimeError(f"No matching published releases found for {repo}")
    print("  [keep] " + ", ".join(r["tag_name"] for r in releases))
    if dry_run:
        for release in releases:
            for asset in release["assets"]:
                print(f"  [dry]  {release['tag_name']}/{asset['name']} ({asset['size']} bytes)")
        return []

    mirrored_releases: list[dict] = []
    invalidations: list[str] = []
    # Daily GTFS snapshots stay on CloudFront. Only applications and dict packs use R2.
    use_r2 = slug != "chinese-railway-gtfs"
    r2_profile = os.environ.get("RAILFANAI_R2_PROFILE", "").strip() if use_r2 else ""
    r2_options = ("--profile", r2_profile, "--endpoint-url", DEFAULT_R2_ENDPOINT)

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

                expected_sha = digest[7:].lower() if digest.startswith("sha256:") else ""
                s3_sha = stored_hash(s3_head(bucket, s3_key), size, expected_sha)
                r2_key = f"releases/{slug}/{tag}/{name}"
                r2_sha = ""
                if r2_profile:
                    r2_sha = stored_hash(s3_head(DEFAULT_R2_BUCKET, r2_key, r2_options), size, expected_sha or s3_sha)
                if s3_sha and (not r2_profile or r2_sha):
                    final_sha = s3_sha
                    print(f"  [hit]  {tag}/{name} ({size / 1024 / 1024:.2f} MB)")
                else:
                    local_file = tmp / f"{tag}-{name}"
                    print(f"  [pull] {tag}/{name} ({size / 1024 / 1024:.2f} MB)...")
                    download_asset(repo, tag, raw, local_file)
                    final_sha = sha256_file(local_file)
                    if expected_sha and final_sha != expected_sha:
                        raise RuntimeError(f"SHA256 mismatch on {tag}/{name}: {final_sha} != {expected_sha}")
                    if local_file.stat().st_size != size:
                        raise RuntimeError(f"Size mismatch on {tag}/{name}")
                    metadata = ["--cache-control", "public, max-age=31536000, immutable",
                                "--metadata", f"sha256={final_sha}"]
                    if s3_sha != final_sha:
                        run(["aws", "s3", "cp", str(local_file), f"s3://{bucket}/{s3_key}",
                             *metadata], capture=False)
                        print(f"  [push] s3://{bucket}/{s3_key}")
                    if r2_profile and r2_sha != final_sha:
                        # Retry an interrupted dual write even if the S3 copy is already complete.
                        run(["aws", *r2_options, "s3", "cp", str(local_file),
                             f"s3://{DEFAULT_R2_BUCKET}/{r2_key}", *metadata], capture=False)
                        print(f"  [r2]   r2://{DEFAULT_R2_BUCKET}/{r2_key}")
                    local_file.unlink(missing_ok=True)
                    # Without direct R2 credentials the first GET warms R2 once the
                    # new catalog is published. Earlier requests still see the old window.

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

        for fname, local_p in [("releases.json", rel_json), ("latest.json", latest_json)]:
            key = f"public/releases/{slug}/{fname}"
            run([
                "aws", "s3", "cp", str(local_p), f"s3://{bucket}/{key}",
                "--content-type", "application/json",
                "--cache-control", "public, max-age=120",
            ])
            invalidations.append(f"/releases/{slug}/{fname}")
            print(f"  [idx]  https://{cdn_host}/releases/{slug}/{fname}")

    if catalogs is not None and slug in DATA_FILES:
        catalogs[slug] = mirrored_releases
    return invalidations


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync GitHub Releases (ORFA, RFA, GTFS) to AWS S3 + CloudFront.")
    parser.add_argument("--repo", action="append", help="GitHub repo owner/name (repeatable)")
    parser.add_argument("--all", action="store_true", help="Sync OpenRailFanAI, RailFanAI, and chinese-railway-gtfs")
    parser.add_argument("--page-size", "--limit", type=int, default=100, help="GitHub API page size (1-100)")
    parser.add_argument("--bucket", default=DEFAULT_BUCKET)
    parser.add_argument("--cf-dist-id", default=DEFAULT_CF_DIST)
    parser.add_argument("--cdn-host", default=DEFAULT_CDN_HOST)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.page_size <= 100:
        parser.error("--page-size must be between 1 and 100")

    repos = list(REPO_SLUGS.keys()) if args.all else (args.repo or ["Xiao-John/OpenRailFanAI", "Xiao-John/RailFanAI"])
    all_invs: list[str] = []
    catalogs = {}
    failed = False
    for repo in repos:
        lim = min(args.page_size, 10) if repo == "wensimehrp/chinese-railway-gtfs" else args.page_size
        try:
            all_invs.extend(sync_repo(repo, bucket=args.bucket, cdn_host=args.cdn_host, limit=lim,
                                      dry_run=args.dry_run, catalogs=catalogs))
        except Exception as exc:  # noqa: BLE001
            failed = True
            print(f"  [error] {repo} sync error: {exc}", file=sys.stderr)

    if all_invs and args.cf_dist_id and not args.dry_run:
        result = run([
            "aws", "cloudfront", "create-invalidation",
            "--distribution-id", args.cf_dist_id,
            "--query", "Invalidation.Id", "--output", "text",
            "--paths", *all_invs,
        ])
        print(f"\n[cf] invalidated {len(all_invs)} index paths on {args.cf_dist_id}")
        if catalogs and not failed:
            run(["aws", "cloudfront", "wait", "invalidation-completed",
                 "--distribution-id", args.cf_dist_id, "--id", result.stdout.strip()])
            for slug, releases in catalogs.items():
                prune_old_data(args.bucket, args.cdn_host, slug, releases)

    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
