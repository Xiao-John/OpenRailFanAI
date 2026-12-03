"""Static-boundary fixtures for authenticated GTFS mirror downloads."""
import hashlib
import importlib.util
from pathlib import Path
import sqlite3
import unittest


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('mirror_dict', ROOT / 'scripts/mirror_dict.py')
mirror = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mirror)

TAG = 'gtfs-20261004-052300'


def release(blob, **asset_changes):
    asset = {
        'id': 1,
        'name': mirror.GTFS_ASSET,
        'size': len(blob),
        'digest': 'sha256:' + hashlib.sha256(blob).hexdigest(),
        'browser_download_url': (
            f'https://github.com/{mirror.GTFS_REPO}/releases/download/{TAG}/{mirror.GTFS_ASSET}'
        ),
    }
    asset.update(asset_changes)
    return {'tag_name': TAG, 'draft': False, 'prerelease': False, 'assets': [asset]}


class MirrorDictionaryIntegrityTest(unittest.TestCase):
    def test_authenticated_metadata_accepts_matching_mirror_bytes(self):
        blob = b'fixture GTFS archive'
        tag, asset = mirror._gtfs_asset(release(blob))
        mirror._verify_gtfs_blob(blob, asset)
        self.assertEqual(tag, TAG)
        self.assertEqual(asset['sha256'], hashlib.sha256(blob).hexdigest())
        self.assertEqual(asset['url'], release(blob)['assets'][0]['browser_download_url'])

    def test_tampered_or_truncated_mirror_bytes_are_rejected(self):
        blob = b'fixture GTFS archive'
        _, asset = mirror._gtfs_asset(release(blob))
        with self.assertRaisesRegex(mirror.github_updates.UpdateError, 'SHA-256'):
            mirror._verify_gtfs_blob(b'fixture GTFS archivf', asset)
        with self.assertRaisesRegex(mirror.github_updates.UpdateError, '字节数不符'):
            mirror._verify_gtfs_blob(blob[:-1], asset)

    def test_untrusted_release_metadata_is_rejected(self):
        blob = b'fixture GTFS archive'
        unsafe = (
            {'digest': None},
            {'browser_download_url': f'https://example.com/{mirror.GTFS_ASSET}'},
            {'name': 'unreviewed.zip'},
        )
        for changes in unsafe:
            with self.subTest(changes=changes), self.assertRaises(mirror.github_updates.UpdateError):
                mirror._gtfs_asset(release(blob, **changes))

    def test_fresh_snapshot_skips_only_with_matching_provenance(self):
        connection = sqlite3.connect(':memory:')
        self.addCleanup(connection.close)
        connection.row_factory = sqlite3.Row
        connection.execute('CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT NOT NULL)')
        connection.executemany('INSERT INTO meta VALUES(?,?)', (
            ('gtfs_tag', TAG),
            ('gtfs_asset_sha256', 'a' * 64),
            ('gtfs_asset_url',
             f'https://github.com/{mirror.GTFS_REPO}/releases/download/{TAG}/{mirror.GTFS_ASSET}'),
        ))
        self.assertTrue(mirror._has_gtfs_provenance(connection))
        connection.execute("UPDATE meta SET value='gtfs-20261003-052300' WHERE key='gtfs_tag'")
        self.assertFalse(mirror._has_gtfs_provenance(connection))


if __name__ == '__main__':
    unittest.main()
