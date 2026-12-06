"""Offline reproducible RailLog baseline. Run from backend:

    PYTHONPATH=. .venv/bin/python tests/benchmark_raillog.py --output ../docs/v2-raillog-latency.json

All records live in a temporary directory. The baseline below preserves the
pre-index query/statistics algorithms, independent of an old checkout.
"""
from __future__ import annotations

import argparse
from decimal import Decimal
import json
import math
from pathlib import Path
import platform
import sqlite3
import statistics
import tempfile
import time
from datetime import datetime, timezone

from app.raillog.store import Store
from tests.test_raillog_performance import legacy_database, legacy_query


class LegacyStore:
    connection = Store.connection
    record = staticmethod(Store.record)
    all_records = Store.all_records

    def __init__(self, path):
        self.path = path
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS records (
                    id TEXT PRIMARY KEY, collection TEXT NOT NULL,
                    payload TEXT NOT NULL, revision INTEGER NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS records_collection ON records(collection);
                CREATE TABLE IF NOT EXISTS drafts (
                    id TEXT PRIMARY KEY, session TEXT NOT NULL, operation TEXT NOT NULL,
                    target_id TEXT, fields TEXT NOT NULL, revision INTEGER,
                    result TEXT, created_at TEXT NOT NULL);
                PRAGMA user_version=1;
            """)

    def query(self, **kwargs):
        return legacy_query(self, **kwargs)

    def stats(self, group_by='year'):
        rows = self.all_records()
        def summary(items):
            known = [Decimal(r['mileage_km']) for r in items if r.get('mileage_km') is not None]
            return {'trip_count': len(items), 'mileage_km': format(sum(known, Decimal(0)), 'f'),
                    'mileage_known_count': len(known), 'mileage_missing_count': len(items)-len(known)}
        groups = {}
        for row in rows:
            keys = {row['from_station'], row['to_station']} if group_by == 'station' else {
                row['date'][:4] if group_by == 'year' else row.get(group_by) or '未记录'}
            for key in keys:
                groups.setdefault(key, []).append(row)
        return {**summary(rows), 'group_by': group_by,
                'groups': [{'key': key, **summary(items)} for key, items in sorted(groups.items())],
                'station_group_overlap': group_by == 'station', 'station_scope': 'recorded_endpoints',
                'station_count': len({station for r in rows for station in (r['from_station'], r['to_station'])}),
                'emu_count': len({r['emu_no'] for r in rows if r.get('emu_no')}),
                'observed_emu_models': sorted({r['emu_model'] for r in rows if r.get('emu_model')}),
                'unlocked_models': None, 'model_catalog_complete': False}


def measure(function, samples):
    timings = []
    for _ in range(samples):
        started = time.perf_counter_ns()
        function()
        timings.append((time.perf_counter_ns()-started)/1_000_000)
    ordered = sorted(timings)
    return {'n': samples, 'median_ms': round(statistics.median(timings), 4),
            'p95_ms': round(ordered[math.ceil(.95*samples)-1], 4),
            'samples_ms': [round(value, 4) for value in timings]}


def benchmark(rows=6000, samples=25):
    if rows < 1 or samples < 1:
        raise ValueError('rows and samples must be positive')
    cases = {
        'page': lambda store: store.query(limit=20, offset=100),
        'train_filter': lambda store: store.query(filter_train='G17', limit=20),
        'station_filter': lambda store: store.query(filter_station='起站1', limit=20),
        'stats_year': lambda store: store.stats('year'),
        'stats_station': lambda store: store.stats('station'),
    }
    with tempfile.TemporaryDirectory(prefix='raillog-benchmark-') as directory:
        path = Path(directory)/'journal.db'
        legacy_database(path, rows)
        legacy = LegacyStore(path)
        expected = {name: operation(legacy) for name, operation in cases.items()}
        before = {name: measure(lambda operation=operation: operation(legacy), samples)
                  for name, operation in cases.items()}
        size_before = path.stat().st_size
        started = time.perf_counter_ns()
        optimized = Store(path)
        migration_ms = (time.perf_counter_ns()-started)/1_000_000
        size_after = path.stat().st_size
        for name, operation in cases.items():
            if operation(optimized) != expected[name]:
                raise AssertionError(f'Optimized result differs from baseline: {name}')
        after = {name: measure(lambda operation=operation: operation(optimized), samples)
                 for name, operation in cases.items()}
    return {
        'recorded_at': datetime.now(timezone.utc).isoformat(),
        'environment': {'python': platform.python_version(), 'sqlite': sqlite3.sqlite_version,
                        'platform': platform.platform(), 'machine': platform.machine()},
        'fixture': {'rows': rows, 'schema_before': 1, 'schema_after': 2,
                    'generator': 'tests.test_raillog_performance.legacy_database',
                    'notes_per_record': '固定备注 repeated 300 times', 'database': 'temporary; removed after measurement'},
        'method': {'samples_per_case': samples, 'p95': 'nearest rank: ceil(0.95*n)',
                   'warmup': 'one equivalence read per case before each measured phase',
                   'order': 'baseline phase, transactional migration, optimized phase',
                   'scope': 'in-process local SQLite; no model, network, HTTP or UI latency',
                   'equivalence': 'full result equality checked for every case'},
        'before': before, 'after': after,
        'median_speedup': {name: round(before[name]['median_ms']/after[name]['median_ms'], 2) for name in cases},
        'migration': {'n': 1, 'elapsed_ms': round(migration_ms, 4)},
        'database_bytes': {'before': size_before, 'after': size_after, 'increase': size_after-size_before},
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rows', type=int, default=6000)
    parser.add_argument('--samples', type=int, default=25)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    result = benchmark(args.rows, args.samples)
    encoded = json.dumps(result, ensure_ascii=False, indent=2) + '\n'
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded, encoding='utf-8')
    print(encoded, end='')
