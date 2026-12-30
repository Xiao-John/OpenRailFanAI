"""Service-day layering and compatibility with staged, leased dictionary updates."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from app.updates import dictionary, github, service_calendar

TAG = "gtfs-20261219-060701"
NEXT = "gtfs-20261220-065539"
DATES = "service_id,date,exception_type\nS1,20261221,1\n"
WEEKLY = ("service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
          "S1,1,1,1,1,1,0,0,20261220,20261226\n")


class ServiceCalendarTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.target = self.folder / "active.db"

    def build(self, tag=TAG, dates=DATES, weekly=None, shape_bytes=0):
        archive = self.folder / (tag + ".zip")
        with ZipFile(archive, "w") as z:
            z.writestr("stops.txt", "stop_id,stop_name,stop_lat,stop_lon\nA,甲,41,124\nB,乙,42,125\n")
            z.writestr("trips.txt", "trip_id,route_id,trip_short_name,service_id,shape_id\nX,R,G1,S1,shape-1\n")
            z.writestr("stop_times.txt", "trip_id,stop_sequence,stop_id,arrival_time,departure_time\n"
                       "X,2,B,30:04:00,30:04:00\nX,1,A,19:40:00,19:40:00\n")
            if dates is not None:
                z.writestr("calendar_dates.txt", dates)
            if weekly is not None:
                z.writestr("calendar.txt", weekly)
            if shape_bytes:
                z.writestr("shapes.txt", b"x" * shape_bytes)
        db = archive.with_suffix(".db")
        dictionary.build_feed(archive, db, tag)
        return db

    @staticmethod
    def days(db):
        with closing(sqlite3.connect(db)) as conn:
            return conn.execute("SELECT day,trip_id,shape_id FROM g_service_day "
                                "JOIN g_trip_service USING(service_id) ORDER BY day").fetchall()

    def test_weekly_overrides_and_removals(self):
        db = self.build(dates="service_id,date,exception_type\nS1,20261221,2\nS1,20261226,1\n", weekly=WEEKLY)
        self.assertEqual(self.days(db), [(str(20261200 + i), "X", "shape-1") for i in range(22,27)])

    def test_partial_calendar_does_not_match(self):
        db = self.build()
        with sqlite3.connect(db) as c:
            c.execute("DELETE FROM g_service_day")
        with self.assertRaises(github.UpdateError):
            dictionary.merge(db, self.target)
        self.assertFalse(self.target.exists())

    def test_bad_date_and_duplicate_exception(self):
        for index, row in enumerate(("S1,20260230,1", "S1,20261221,2", "S1,20261224,3")):
            with self.subTest(row=row), self.assertRaises(github.UpdateError):
                self.build(f"gtfs-20261219-06070{index}", dates=DATES + row + "\n")

    def test_missing_service(self):
        with self.assertRaises(github.UpdateError):
            self.build(dates=DATES.replace("S1","absent"))

    def test_legacy_snapshot_removes_stale_calendar(self):
        dictionary.merge(self.build(), self.target)
        self.assertEqual(self.days(self.target), [("20261221", "X", "shape-1")])
        other = self.build(NEXT,dates=None)
        with sqlite3.connect(other) as db:
            for table in service_calendar.TABLES:
                db.execute("DROP TABLE " + table)
        dictionary.merge(other, self.target)
        self.assertEqual(self.days(self.target), [])

    def test_transaction_pins_calendar_and_lost_lease_rolls_back(self):
        dictionary.merge(self.build(), self.target)
        other = self.build(NEXT,dates=DATES.replace("1221","1222"))
        def lost():
            raise RuntimeError("expired")
        with self.assertRaises(RuntimeError):
            dictionary.merge(other, self.target, guard=lost)
        self.assertEqual(self.days(self.target), [("20261221", "X", "shape-1")])
        with closing(sqlite3.connect(self.target)) as reader:
            reader.execute("PRAGMA journal_mode=WAL")
            reader.execute("BEGIN")
            self.assertEqual(reader.execute("SELECT day FROM g_service_day").fetchone()[0], "20261221")
            dictionary.merge(other, self.target)
            self.assertEqual(reader.execute("SELECT day FROM g_service_day").fetchone()[0], "20261221")
            self.assertEqual(self.days(self.target), [("20261222", "X", "shape-1")])

    def test_geometry_has_its_own_limit(self):
        with patch.object(dictionary,"EXPANDED_LIMIT",1024), patch.object(dictionary,"SHAPES_LIMIT",4096):
            snapshot = self.build(shape_bytes=2048)
            self.assertEqual(len(self.days(snapshot)), 1)
            with self.assertRaises(github.UpdateError) as exc:
                self.build(NEXT,shape_bytes=4097)
            self.assertEqual(exc.exception.code,"expanded_size")


if __name__ == "__main__":
    unittest.main()
