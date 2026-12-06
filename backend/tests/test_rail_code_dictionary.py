"""Transactional alias updates become visible to both lookup and card projection."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from app.rail_code import lookup as codes
from app.rail_code import dictionary as updates


class DictionaryAliases(unittest.IsolatedAsyncioTestCase):
    async def test_update_hot_reload_rollback_and_monotonic_version(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'dict.db'
            snapshot={'effective_origin_date':'2026-11-25','rows':[['K285','北京','烟台','V25']]}
            with patch('app.data.dict.db_path',return_value=path):
                self.assertEqual(updates.install(snapshot,'2026-12-06T00:00:00Z',path)['status'],'updated')
                result=await codes.lookup('V25','2026-12-06')
                self.assertEqual(result['exact_matches'][0]['old_code'],'K285')
                self.assertEqual(codes.status()['snapshot_source'],'dictionary')
                self.assertEqual(codes.status()['alias_count'],1)
                self.assertEqual(updates.install(snapshot,'2026-12-06T00:00:00Z',path)['status'],'unchanged')
                bad={**snapshot,'rows':[['K285','北京','烟台','G1 G2']]}
                with self.assertRaises(ValueError): updates.install(bad,'2026-12-07T00:00:00Z',path)
                with self.assertRaises(ValueError): updates.install(snapshot,'2026-12-05T00:00:00Z',path)
                self.assertEqual(codes.status()['alias_count'],1)
                from app.updates.dictionary import local
                self.assertTrue(local(path)['available'])
                snapshot2={**snapshot,'rows':snapshot['rows']+[['T109','北京','上海','N3']]}
                updates.install(snapshot2,'2026-12-07T00:00:00Z',path)
                self.assertEqual(codes.status()['alias_count'],2)
                from app.agent_v2.projection import _upgrade
                card=_upgrade({'kind':'train_schedule','train_code':'N3','date':'2026-12-08'})
                self.assertEqual(card['train_meta']['reform_alias']['old'],'T109')

    def test_bad_payload_creates_no_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'bad.db'
            with self.assertRaises(ValueError):updates.install({'rows':[]},'2026-12-06T00:00:00Z',path)
            self.assertFalse(path.exists())

    def test_missing_and_null_dates_never_default_to_today(self):
        base = {'effective_origin_date': '2026-11-25', 'rows': [['K285', '北京', '烟台', 'V25']]}
        for snapshot in ({'rows': base['rows']}, {**base, 'effective_origin_date': None},
                         {**base, 'phases': [{'name': 'phase2', 'rows': base['rows']}]},
                         {**base, 'rows': None}, {**base, 'phases': None}):
            with self.subTest(snapshot=snapshot), self.assertRaises(ValueError):
                updates.validate(snapshot, '2026-12-06T00:00:00Z')
        with self.assertRaises(ValueError):
            updates.validate(base, None)

    def test_failed_write_rolls_back_other_transaction_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'dict.db'
            base = {'effective_origin_date': '2026-11-25', 'rows': [['K285', '北京', '烟台', 'V25']]}
            updates.install(base, '2026-12-06T00:00:00Z', path)
            with sqlite3.connect(path) as conn:
                conn.execute("INSERT INTO meta VALUES ('rollback_probe', 'before')")
            with self.assertRaises(ValueError):
                with sqlite3.connect(path) as conn:
                    conn.execute("UPDATE meta SET value='after' WHERE key='rollback_probe'")
                    updates.write(conn, {**base, 'rows': [['T109', '北京', '上海', 'N3']]}, '2026-12-06T00:00:00Z')
            with sqlite3.connect(path) as conn:
                self.assertEqual(conn.execute("SELECT value FROM meta WHERE key='rollback_probe'").fetchone()[0], 'before')
            self.assertEqual(updates.current(path)[0], updates.validate(base, '2026-12-06T00:00:00Z')[0])

    def test_gtfs_bad_alias_attachment_is_domain_error(self):
        import io
        import zipfile
        from app.updates import dictionary, github
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'feed.zip'
            with zipfile.ZipFile(archive, 'w') as z:
                z.writestr('stops.txt', 'stop_id,stop_name\nA,北京南\n')
                z.writestr('trips.txt', 'trip_id,trip_short_name\nG1,G1\n')
                z.writestr('stop_times.txt', 'trip_id,stop_sequence,stop_id\nG1,1,A\n')
                z.writestr('rail_code_aliases.json', '[]')
            with self.assertRaises(github.UpdateError):
                dictionary.build_feed(archive, Path(directory) / 'new.db', 'gtfs-20261206-000000')

    def test_gtfs_and_aliases_rollback_together(self):
        from app.updates import dictionary, github
        from app.updates.dictionary_schema import SCHEMA
        with tempfile.TemporaryDirectory() as directory:
            source, target = (Path(directory) / n for n in ('source.db', 'target.db'))
            for path, tag in ((source, 'gtfs-20261206-000000'), (target, 'gtfs-20261205-000000')):
                with sqlite3.connect(path) as conn:
                    conn.executescript(SCHEMA)
                    conn.execute('INSERT INTO meta VALUES (?,?)', ('gtfs_tag', tag))
                    conn.execute("INSERT INTO g_stop VALUES ('A', '北京南', NULL, NULL)")
                    conn.execute("INSERT INTO g_trip VALUES ('G1', 'R', 'G1', 0)")
                    conn.execute("INSERT INTO g_stop_time VALUES ('G1', 1, 'A', '', '', NULL)")
            base = {'effective_origin_date': '2026-11-25', 'rows': [['K285', '北京', '烟台', 'V25']]}
            with sqlite3.connect(source) as conn:
                updates.write(conn, base, '2026-12-06T00:00:00Z')
            replace = dictionary._replace_tables
            def replace_then_fail(*args):
                replace(*args)
                raise sqlite3.OperationalError('simulate commit failure')
            with patch.object(dictionary, '_replace_tables', side_effect=replace_then_fail):
                with self.assertRaises(github.UpdateError):
                    dictionary.merge(source, target)
            self.assertEqual(dictionary.local(target)['version'], 'gtfs-20261205-000000')
            self.assertIsNone(updates.current(target))


if __name__=='__main__': unittest.main()
