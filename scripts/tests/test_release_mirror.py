"""Offline tests: python3 -m unittest discover -s scripts/tests"""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from scripts import sync_releases_to_cloudfront as mirror

ANDROID = "Xiao-John/OpenRailFanAI"
DESKTOP = "Xiao-John/RailFanAI"
GTFS = "wensimehrp/chinese-railway-gtfs"


def asset(name):
    return {"name": name, "size": len(name), "digest": "sha256:" + hashlib.sha256(name.encode()).hexdigest()}


def release(tag, *names, **kwargs):
    return {"tag_name": tag, "assets": [asset(name) for name in names], **kwargs}


def desktop(version, **kwargs):
    files = [f"RailFanAI-{version}-Pro-{package}{suffix}"
             for package in ["macOS-arm64.zip", "Windows-x64.zip", "macOS-arm64.dmg", "Windows-x64-Setup.exe"]
             for suffix in ["", ".sha256"]]
    return release("v"+version, *files, "RailFanAI.exe", "unrelated.dmg", **kwargs)


def tags(releases):
    return [r["tag_name"] for r in releases]


def sync(repo, dry_run=False):
    return mirror.sync_repo(repo, bucket="storage", cdn_host="downloads.example", limit=5, dry_run=dry_run)


class MirrorTests(unittest.TestCase):
    def setUp(self):
        silent = patch("builtins.print")
        silent.start()
        self.addCleanup(silent.stop)

    def test_only_stable_desktop_packages_and_checksums(self):
        releases = [desktop("0.2.1"), desktop("0.2.4", draft=True), desktop("0.2.2"),
                    desktop("0.2.5", prerelease=True), desktop("0.2.3"), desktop("0.2.6-rc"),
                    release("v0.2.7", "RailFanAI.exe", "unrelated.dmg")]
        kept = mirror.select_releases("railfanai", releases)
        self.assertEqual(tags(kept), ["v0.2.3", "v0.2.2"])
        for row in kept:
            self.assertEqual(len(row["assets"]), 8)
            self.assertEqual(sum(a["name"].endswith(".sha256") for a in row["assets"]), 4)
        self.assertEqual(len(releases[4]["assets"]), 10)  # input stays intact

    def test_android_and_dictionary_can_be_on_different_pages(self):
        apps = [release(f"v2.2.{n}", f"app-{n}.apk", "dict.db.gz") for n in (9, 10, 8, 7, 6)]
        data = [release("data-20261222-"+n, "dict.db.gz", "dict.db.gz.sha256", "manifest.json") for n in ("2","10")]
        for first, second in ((apps, data), (data * 3, apps)):
            rows = first + second
            pages = [subprocess.CompletedProcess([], 0, json.dumps(rows[i:i+5])) for i in range(0,len(rows)+1,5)]
            fail = subprocess.CompletedProcess([], 1, "", "connection reset by peer")
            with patch.object(mirror, "run", side_effect=[fail, *pages]) as run, patch.object(mirror.time, "sleep"):
                result = mirror.fetch_releases_via_gh(ANDROID, 5)
            self.assertEqual(tags(result), ["v2.2.10", "v2.2.9", "data-20261222-10"])
            self.assertEqual(len(result[0]["assets"]), 1)
            self.assertEqual(len(result[2]["assets"]), 3)
            self.assertIn("page=2", run.call_args_list[2].args[0][-1])
            self.assertTrue(all(call.args[0][:2] == ["gh","api"] for call in run.call_args_list))

    def test_latest_complete_gtfs_release_only(self):
        rows = [release("gtfs-20261229-101000", "lines.json"),
                release("gtfs-20261228-061841", "output_gtfs.zip", "lines.json"),
                release("gtfs-20261227-101000", "output_gtfs.zip")]
        result = mirror.select_releases("chinese-railway-gtfs", rows)
        self.assertEqual(tags(result), ["gtfs-20261228-061841"])
        self.assertEqual(len(result[0]["assets"]), 2)

    def test_dry_run_only_reads_github(self):
        result = subprocess.CompletedProcess([], 0, json.dumps([desktop("0.2.3")]))
        with patch.object(mirror, "run", return_value=result) as run:
            self.assertEqual(sync(DESKTOP,dry_run=True), [])
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][:2], ["gh","api"])

    def test_indexes_and_r2_repair_without_reuploading_s3_assets(self):
        rows = mirror.select_releases("railfanai", [desktop("0.2.2"), desktop("0.2.3"), desktop("0.2.0")])
        uploads = []
        indexes = {}

        def head(bucket, key, options=()):
            if bucket != "storage":
                return None
            name = key.split("/")[-1]
            return {"ContentLength":len(name), "Metadata":{"sha256":asset(name)["digest"][7:]}}

        def upload(cmd, **kwargs):
            self.assertEqual(cmd[0], "aws")
            src, dst = cmd[cmd.index("cp")+1:cmd.index("cp")+3]
            if dst.endswith(".json"):
                indexes[Path(dst).name] = json.loads(Path(src).read_text())
            else:
                self.assertIn("--endpoint-url", cmd)
                uploads.append(dst)

        def pull(repo, tag, package, dest):
            dest.write_text(package["name"])

        with patch.dict(os.environ, {"RAILFANAI_R2_PROFILE":"mock"}), \
                patch.object(mirror, "fetch_releases_via_gh", return_value=rows), \
                patch.object(mirror, "s3_head", side_effect=head), \
                patch.object(mirror, "download_asset", side_effect=pull), \
                patch.object(mirror, "run", side_effect=upload):
            paths = sync(DESKTOP)
        self.assertEqual(len(uploads), 16)
        self.assertEqual(tags(indexes["releases.json"]), ["v0.2.3", "v0.2.2"])
        self.assertEqual(indexes["latest.json"], indexes["releases.json"][0])
        self.assertEqual(set(paths), {"/releases/railfanai/latest.json", "/releases/railfanai/releases.json"})
        for row in indexes["releases.json"]:
            for file in row["assets"]:
                suffix = "/releases/railfanai/"+row["tag_name"]+"/"+file["name"]
                self.assertEqual(file["mirror_url"], "https://downloads.example"+suffix)
                self.assertIn("s3://"+mirror.DEFAULT_R2_BUCKET+suffix, uploads)
                self.assertEqual(file["digest"], asset(file["name"])["digest"])

    def test_invalid_download_does_not_publish_indexes_and_returns_failure(self):
        with patch.object(sys, "argv", ["sync", "--repo", DESKTOP]), \
                patch.object(mirror, "fetch_releases_via_gh", return_value=[desktop("0.2.3")]), \
                patch.object(mirror, "s3_head", return_value=None), \
                patch.object(mirror, "download_asset", side_effect=lambda *args: args[-1].write_bytes(b"bad")), \
                patch.object(mirror, "run") as run:
            self.assertEqual(mirror.main(),1)
            run.assert_not_called()

    def test_gtfs_only_writes_s3_without_dual_write_or_pages_warm(self):
        rows = [release("gtfs-20261228-061841", "output_gtfs.zip", "lines.json")]
        with patch.dict(os.environ, {"RAILFANAI_R2_PROFILE":"mock"}), \
                patch.object(mirror, "fetch_releases_via_gh", return_value=rows), \
                patch.object(mirror, "s3_head", return_value=None) as head, \
                patch.object(mirror, "download_asset", side_effect=lambda *args: args[-1].write_text(args[2]["name"])), \
                patch.object(mirror.urllib.request, "urlopen") as warm, patch.object(mirror, "run") as run:
            sync("wensimehrp/chinese-railway-gtfs")
        self.assertEqual(head.call_count, 2)
        self.assertEqual(run.call_count, 4)
        for call in run.call_args_list:
            self.assertTrue(call.args[0][4].startswith("s3://storage/public/releases/chinese-railway-gtfs/"))
        warm.assert_not_called()

    def rotate(self, repo, rows, keys, *, failure=None, dry_run=False):
        """Fake both stores and CloudFront. Assert the order of the release barrier."""
        indexes, events, deleted = {}, [], []

        def aws(cmd, **kwargs):
            self.assertEqual(cmd[0], "aws")
            output = ""
            if cmd[1:3] == ["s3", "cp"]:
                if cmd[4] == "-":
                    name = Path(cmd[3]).name
                    output = "[]" if failure == "s3" else indexes[name]
                    events.append("read " + name)
                else:
                    self.assertEqual(cmd[4].split("/")[2], "storage")
                    name = Path(cmd[4]).name
                    if failure == "write" and name == "latest.json":
                        raise RuntimeError("upload failed")
                    indexes[name] = Path(cmd[3]).read_text()
            elif cmd[1:3] == ["cloudfront", "create-invalidation"]:
                output = "ID1\n"
            elif cmd[1:3] == ["cloudfront", "wait"]:
                self.assertEqual(cmd[-1], "ID1")
                if failure == "wait":
                    raise RuntimeError("invalidation failed")
                events.append("ready")
            elif cmd[1:3] == ["s3api", "list-objects-v2"]:
                output = json.dumps(keys)
            elif cmd[1:3] == ["s3api", "delete-object"]:
                self.assertEqual(events, ["ready", "read releases.json", "live releases.json",
                                          "read latest.json", "live latest.json"])
                self.assertEqual(cmd[3:6], ["--bucket", "storage", "--key"])
                deleted.append(cmd[6])
            else:
                self.fail(cmd)
            return subprocess.CompletedProcess(cmd, 0, output)

        def head(bucket, key):
            if failure == "asset" and events:
                return None
            name = key.split("/")[-1]
            return {"ContentLength": len(name), "Metadata": {"sha256": asset(name)["digest"][7:]}}

        def public_index(url, **kwargs):
            name = Path(url).name
            events.append("live " + name)
            return io.StringIO("[]" if failure == "cdn" else indexes[name])

        argv = ["sync", "--repo", repo, "--bucket", "storage", "--cf-dist-id", "test"]
        if dry_run:
            argv.append("--dry-run")
        with patch.dict(os.environ, {"RAILFANAI_R2_PROFILE": ""}), patch.object(sys, "argv", argv), \
                patch.object(mirror, "fetch_releases_via_gh", return_value=rows), \
                patch.object(mirror, "s3_head", side_effect=head), \
                patch.object(mirror.urllib.request, "urlopen", side_effect=public_index), \
                patch.object(mirror, "run", side_effect=aws) as run:
            if failure and failure != "write":
                with self.assertRaises(RuntimeError):
                    mirror.main()
            else:
                self.assertEqual(mirror.main(), int(failure == "write"))
            if dry_run:
                run.assert_not_called()
        return deleted

    def test_reclaim_only_older_allowlisted_dataset_keys(self):
        for repo, tag, older, keep in (
            (ANDROID, "data-20261222-10", ["data-20261222-2", "data-20261222", "data-20261221-99"],
             ["data-20261222-11", "data-20261223", "data-20260230", "data-20261222-bad", "v2.2.0"]),
            (GTFS, "gtfs-20261228-061841", ["gtfs-20261228-061840", "gtfs-20261227-235959"],
             ["gtfs-20261228-061842", "gtfs-20260230-000000", "gtfs-20261227-246001"]),
        ):
            slug = mirror.REPO_SLUGS[repo]
            base = "public/releases/" + slug + "/"
            names = sorted(mirror.DATA_FILES[slug])
            rows = [release(tag, *names)]
            if repo == ANDROID:
                rows.insert(0, release("v2.2.4", "app.apk"))
            obsolete = [base + t + "/" + name for t in older for name in names]
            keep_keys = [base + t + "/" + names[0] for t in [tag, *keep]]
            keep_keys += [base + older[0] + "/" + name for name in ["unknown", "app.apk", "sub/" + names[0]]]
            keep_keys.append("public/releases/railfanai/" + older[0] + "/" + names[0])
            self.assertEqual(self.rotate(repo, rows, obsolete + keep_keys), obsolete)

    def test_retain_on_partial_upload_or_stale_delivery(self):
        keys = ["public/releases/openrailfanai/data-20261001/dict.db.gz"]
        snapshot = release("data-20261222", "dict.db.gz", "dict.db.gz.sha256", "manifest.json")
        for failure in ("write", "wait", "s3", "cdn", "asset"):
            with self.subTest(failure=failure):
                self.assertEqual(self.rotate(ANDROID, [snapshot], keys, failure=failure), [])
        self.assertEqual(self.rotate(ANDROID, [snapshot], keys, dry_run=True), [])
        self.assertEqual(self.rotate(ANDROID, [release("data-20261222", "dict.db.gz")], keys), [])
        invalid = dict(snapshot, tag_name="data-20261232")
        self.assertEqual(mirror.select_releases("openrailfanai", [invalid]), [])
        self.assertEqual(self.rotate(ANDROID, [invalid], keys), [])
        self.assertEqual(self.rotate(DESKTOP, [desktop("0.2.3")], keys), [])
