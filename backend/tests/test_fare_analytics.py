"""Tests for fare analytics: tariff baseline formula, Pareto frontier, and SQLite snapshot ingestion."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.data.fare_analytics import (
    FareOption,
    conventional_tariff_fen,
    import_fare_csv,
    pareto_optimal_ids,
    upsert_fare_snapshots,
)


class FareAnalyticsTests(unittest.TestCase):
    def test_conventional_tariff_tapering_and_tiers(self):
        # Short vs long distance should show sub-linear tapering (递远递减)
        p200 = conventional_tariff_fen(200, seat="hard_seat", air_conditioned=True, express_tier="fast")
        p1000 = conventional_tariff_fen(1000, seat="hard_seat", air_conditioned=True, express_tier="fast")
        self.assertGreater(p200, 1000)
        self.assertLess(p1000, p200 * 5)  # strictly tapered below 5x

        # Sleeper > hard seat, express > fast > local
        hs = conventional_tariff_fen(600, seat="hard_seat", express_tier="fast")
        hsl = conventional_tariff_fen(600, seat="hard_sleeper", express_tier="fast")
        ssl = conventional_tariff_fen(600, seat="soft_sleeper", express_tier="fast")
        self.assertLess(hs, hsl)
        self.assertLess(hsl, ssl)

        local = conventional_tariff_fen(600, seat="hard_seat", express_tier="local")
        exp = conventional_tariff_fen(600, seat="hard_seat", express_tier="express")
        self.assertLess(local, hs)
        self.assertLess(hs, exp)

    def test_pareto_frontier_finds_non_dominated_trains(self):
        options = [
            FareOption(id="G1", train_code="G1", duration_min=69, price_fen=14500, distance_km=285.4, published_fen=15500),
            FareOption(id="G2", train_code="G2", duration_min=75, price_fen=15000, distance_km=285.4),  # dominated by G1
            FareOption(id="G3", train_code="G3", duration_min=85, price_fen=11800, distance_km=285.4),  # slower but cheaper -> optimal
            FareOption(id="D1", train_code="D1", duration_min=110, price_fen=9500, distance_km=285.4),  # cheapest -> optimal
            FareOption(id="D2", train_code="D2", duration_min=110, price_fen=9500, distance_km=285.4),  # exact tie -> optimal
            FareOption(id="D3", train_code="D3", duration_min=110, price_fen=10500, distance_km=285.4), # dominated by D1/D2
        ]
        front = pareto_optimal_ids(options)
        self.assertEqual(front, {"G1", "G3", "D1", "D2"})
        self.assertAlmostEqual(options[0].yuan_per_km, 0.508, places=3)
        self.assertAlmostEqual(options[0].discount_ratio, 14500 / 15500, places=4)

    def test_sqlite_upsert_and_csv_import(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "fares.db"
            inserted = upsert_fare_snapshots(
                db,
                [
                    {
                        "train_code": "G1",
                        "from_code": "NKH",
                        "to_code": "AOH",
                        "service_date": "2026-12-21",
                        "sampled_at": "2026-12-22T03:00:00Z",
                        "seat": "second_class",
                        "price_fen": 14500,
                        "published_fen": 15500,
                        "availability": "有",
                        "source": "12306",
                    }
                ],
            )
            self.assertEqual(inserted, 1)

            csv_file = Path(td) / "user_fares.csv"
            csv_file.write_text(
                "\ufefftrain_code,from_code,to_code,service_date,seat,price_yuan,published_yuan,availability\n"
                "G7008,AOH,NJH,2026-12-21,second_class,139.5,155,有\n",
                encoding="utf-8",
            )
            imported = import_fare_csv(db, csv_file)
            self.assertEqual(imported, 1)

            conn = sqlite3.connect(str(db))
            rows = conn.execute("SELECT train_code, price_fen, discount_bps, source FROM fare_snapshot ORDER BY train_code").fetchall()
            conn.close()
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0][0], "G1")
            self.assertEqual(rows[0][1], 14500)
            self.assertEqual(rows[0][2], 9355)  # 145/155 = 93.55%
            self.assertEqual(rows[1][0], "G7008")
            self.assertEqual(rows[1][1], 13950)
            self.assertEqual(rows[1][3], "user_csv")


if __name__ == "__main__":
    unittest.main()
