"""Dictionary replacement, transaction ownership and in-flight online fills."""
from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from app.data import dict as dictionary
from app.updates.dictionary_schema import SCHEMA


def new_db(path, label):
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA)
        db.execute("INSERT INTO meta VALUES('label', ?)", (label,))
        db.execute("INSERT INTO meta VALUES('data_generation', 'shared')")


def marker():
    return dictionary._read("SELECT value FROM meta WHERE key = 'label'")[0][0]


class ReaderIsolation(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "字典 #1?.db"
        self.current = self.enterContext(patch.object(dictionary, "db_path", return_value=self.path))
        new_db(self.path, "original")

    def test_path_change_and_replacement_never_reuse_previous_file(self):
        other = self.root / 'other.db'
        replacement = self.root / 'next.db'
        new_db(other, "other")
        new_db(replacement, "next")
        with ThreadPoolExecutor(max_workers=1) as executor:
            self.assertEqual(executor.submit(marker).result(), "original")
            old_generation = dictionary.generation()
            self.current.return_value = other
            self.assertEqual(executor.submit(marker).result(), "other")
            self.current.return_value = self.path
            replacement.replace(self.path)
            self.assertNotEqual(dictionary.generation(), old_generation)
            self.assertEqual(executor.submit(marker).result(), "next")
            self.assertEqual(marker(), "next")
        self.path.unlink()
        self.assertEqual(dictionary._read("SELECT * FROM meta"), [])
        self.assertFalse(self.path.exists())

    def test_wal_readers_see_only_committed_data(self):
        with closing(sqlite3.connect(self.path)) as db, ThreadPoolExecutor(max_workers=4) as pool:
            db.execute("PRAGMA journal_mode=WAL")
            old_generation = dictionary.generation()
            db.execute("UPDATE meta SET value='committed' WHERE key='label'")
            db.execute("UPDATE meta SET value='new' WHERE key='data_generation'")
            self.assertEqual(list(pool.map(lambda _: marker(), range(24))), ['original'] * 24)
            self.assertEqual(dictionary.generation(), old_generation)
            db.commit()
            self.assertNotEqual(dictionary.generation(), old_generation)
            self.assertEqual(list(pool.map(lambda _: marker(), range(24))), ['committed'] * 24)

    def test_late_community_response_preserves_newer_local_fill(self):
        async def fetch(_params):
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("INSERT INTO station_profile(station,telecode) VALUES ('甲站', 'NEW')")
            return "<tr>" + "".join(f"<td>{v}</td>" for v in ['甲站','JIA','OLD','3','4','5','6','7','8']) + "</tr>"

        with patch.object(dictionary, '_polite_get', side_effect=fetch):
            value = asyncio.run(dictionary.station_profile("甲站"))
        self.assertEqual(value['telecode'], 'NEW')
        original = ('甲站', 'JIA', 'OLD', '3', '4', '5', '6', '7', '8', '', '2026-10-01')
        self.assertEqual(dictionary._store_profile(original, True)['telecode'], 'OLD')
        self.assertEqual(dictionary._read("SELECT source FROM data_row_source WHERE row_key='甲站'")[0][0],
                         'jprailfan')

    def test_concurrent_line_fills_return_one_committed_sequence(self):
        barrier = threading.Barrier(4)
        def fill(label):
            rows = [('测试线', i, label + str(i), '', '', '', '', '', '', '', '', '', '', 0, '')
                    for i in range(1, 5)]
            barrier.wait(timeout=10)
            return [r['station'] for r in dictionary._store_line('测试线', rows, False)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            sequences = list(pool.map(fill, "ABCD"))
        self.assertEqual(len(sequences[0]), 4)
        self.assertTrue(all(rows == sequences[0] for rows in sequences))

    def test_distance_uses_best_valid_trip_even_for_a_reused_train_code(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executemany('INSERT INTO g_stop(stop_id,name) VALUES (?,?)', [('1','甲'), ('2','乙')])
            for trip, start, end in [('a', 0, 88), ('b', 200, 232), ('c', 100, 99), ('d', 0, float("inf"))]:
                db.execute("INSERT INTO g_trip(trip_id,short_name) VALUES (?, 'G1')", (trip,))
                db.executemany('INSERT INTO g_stop_time(trip_id,seq,stop_id,dist) VALUES (?,?,?,?)',
                               [(trip, 1, '1', start), (trip, 2, '2', end)])
        self.assertEqual(dictionary.distance_between('甲','乙')['km'], 32)
        self.assertIsNone(dictionary.distance_between('乙','甲'))


if __name__ == "__main__":
    unittest.main()
