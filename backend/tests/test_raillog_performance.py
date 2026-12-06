"""Indexed journal behavior on a fixed 6,000-row legacy database."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from app.raillog import store as journal


def legacy_database(path, count=6000):
    with sqlite3.connect(path) as db:
        db.executescript('CREATE TABLE records (id TEXT PRIMARY KEY, collection TEXT NOT NULL, payload TEXT NOT NULL, revision INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL); PRAGMA user_version=1;')
        rows = []
        for i in range(count):
            entry = {'date': f'202{4+i%3}-{1+i%12:02d}-{1+i%28:02d}', 'train_code': f'G{1+i%100}',
                     'from_station': f'起站{i%40}', 'to_station': f'终站{i%50}', 'emu_no': f'CR400BF-{5000+i%200}',
                     'emu_model': 'CR400BF' if i%2 else '', 'line': f'线路{i%10}', 'notes': '固定备注'*300}
            if i % 4:
                entry['mileage_km'] = ('0.10', '0.200', '100.001')[i%3]
            stamp = f'2026-12-06T00:{i%60:02d}:00+00:00'
            rows.append((f'{i:08d}', 'entries', json.dumps(entry, ensure_ascii=False), 1, stamp, stamp))
        db.executemany('INSERT INTO records VALUES (?,?,?,?,?,?)', rows)


def legacy_query(store, **kwargs):
    with store.connection() as db:
        rows = [store.record(row) for row in db.execute("SELECT * FROM records WHERE collection='entries' ORDER BY created_at DESC,id")]
    rows = [r for r in rows if (not kwargs.get('filter_date') or r['date'] == kwargs['filter_date'])
            and (not kwargs.get('filter_train') or r['train_code'] == kwargs['filter_train'].upper())
            and (not kwargs.get('filter_station') or kwargs['filter_station'] in (r['from_station'], r['to_station']))
            and (not kwargs.get('filter_emu') or kwargs['filter_emu'] in (r['emu_no'], r['emu_model']))]
    rows.sort(key=lambda r: r['date'], reverse=True)
    offset, limit = kwargs.get('offset', 0), kwargs.get('limit', 100)
    return {'collection': 'entries', 'total': len(rows), 'items': rows[offset:offset+limit], 'offset': offset, 'limit': limit}


class IndexedJournal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/'journal.db'
        legacy_database(self.path)
        self.store = journal.Store(self.path)

    def test_migration_filters_order_and_pagination_match_legacy(self):
        for args in ({'limit': 15, 'offset': 123}, {'filter_date': '2026-12-12'}, {'filter_train': 'g17'},
                     {'filter_station': '起站1'}, {'filter_station': '终站1'}, {'filter_emu': 'CR400BF-5001'},
                     {'filter_emu': 'CR400BF'}, {'filter_station': '起站1', 'filter_train': 'G2'}, {'filter_emu': 'missing'}):
            with self.subTest(args=args):
                self.assertEqual(self.store.query(**args), legacy_query(self.store, **args))
        with self.store.connection() as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 2)
            plan = db.execute("EXPLAIN QUERY PLAN SELECT id FROM record_search WHERE collection='entries' AND train_code='G1' ORDER BY day DESC,created_at DESC,id LIMIT 20").fetchall()
        self.assertTrue(any('record_search_train' in row[3] for row in plan))

    def test_page_decodes_only_requested_rows_and_stats_no_json(self):
        with patch.object(self.store, 'record', wraps=self.store.record) as decode:
            self.store.query(filter_station='起站1', limit=7, offset=3)
            self.assertEqual(decode.call_count, 7)
        with patch.object(journal.json, 'loads', side_effect=AssertionError('stats decoded journal payload')):
            stats = self.store.stats('station')
        self.assertEqual(stats['trip_count'], 6000)
        self.assertEqual(stats['mileage_missing_count'], 1500)
        self.assertEqual(stats['mileage_km'], '150451.500')
        self.assertEqual(stats['station_count'], 90)

    def test_index_and_payload_commit_together(self):
        target = self.store.query(limit=1)['items'][0]
        draft = self.store.propose('s', 'update', target['id'], {'train_code': 'G999'})
        with patch.object(self.store, '_index_record', side_effect=sqlite3.OperationalError('index failure')):
            with self.assertRaises(sqlite3.OperationalError):
                self.store.confirm('s', draft['draft_id'], True)
        self.assertEqual(self.store.query(filter_train='G999')['total'], 0)
        self.assertEqual(self.store.query(limit=1)['items'][0], target)
        self.store.confirm('s', draft['draft_id'], True)
        self.assertEqual(self.store.query(filter_train='G999')['total'], 1)
        draft = self.store.propose('s', 'delete', target['id'])
        self.store.confirm('s', draft['draft_id'], True)
        self.assertEqual(self.store.query(filter_train='G999')['total'], 0)

    def test_initialized_store_skips_ddl_and_cache_detects_replacement(self):
        statements = []
        connect = sqlite3.connect
        def traced(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.set_trace_callback(statements.append)
            return db
        with patch.object(journal.sqlite3, 'connect', side_effect=traced):
            journal.Store(self.path)
        self.assertFalse(any('CREATE ' in s or 'BEGIN IMMEDIATE' in s for s in statements))
        from types import SimpleNamespace
        with patch('app.config.get_settings', return_value=SimpleNamespace(raillog_path=str(self.path))):
            first = journal.get_store()
            self.assertIs(first, journal.get_store())
            other = self.path.with_suffix('.replacement')
            legacy_database(other, 2)
            other.replace(self.path)
            second = journal.get_store()
            self.assertIsNot(first, second)
            self.assertEqual(second.query()['total'], 2)


class AsyncJournalBoundary(unittest.IsolatedAsyncioTestCase):
    async def test_tool_store_initialization_and_reads_use_worker_threads(self):
        import asyncio
        import threading
        from types import SimpleNamespace
        from app.raillog import capabilities
        event_thread = threading.get_ident()
        observed = []
        def read(**args):
            observed.append(threading.get_ident())
            return {'total': 0, 'items': []}
        def initialize():
            observed.append(threading.get_ident())
            return SimpleNamespace(query=read)
        with patch.object(capabilities, 'get_store', side_effect=initialize):
            result = await capabilities.execute('raillog_query', {})
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(len(observed), 2)
        self.assertTrue(all(identity != event_thread for identity in observed))


if __name__ == '__main__':
    unittest.main()
