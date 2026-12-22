"""Version-local GTFS service and shape references for both dictionary and desktop."""
import csv
from datetime import date, timedelta
import io

from app.updates.github import UpdateError

TABLES = ("g_trip_service", "g_service_day")
SCHEMA = """
CREATE TABLE IF NOT EXISTS g_trip_service(
    trip_id TEXT PRIMARY KEY, service_id TEXT NOT NULL, shape_id TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS g_service_day(
    day TEXT NOT NULL, service_id TEXT NOT NULL, PRIMARY KEY(day,service_id)
) WITHOUT ROWID;
"""
WEEK = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
MAX_DAYS = 2_000_000


def _date(value):
    if len(value) != 8 or not value.isascii() or not value.isdecimal():
        raise ValueError("Expected GTFS YYYYMMDD")
    return date.fromisoformat(value)


def _rows(z, name):
    with z.open(name) as raw, io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def import_calendar(z, conn):
    names = z.namelist()
    if not ("calendar.txt" in names or "calendar_dates.txt" in names):
        return
    if any(names.count(name) > 1 for name in ("calendar.txt", "calendar_dates.txt")):
        raise ValueError("Duplicate GTFS calendar")
    services = set()
    if "calendar.txt" in names:
        budget = MAX_DAYS
        for row in _rows(z, "calendar.txt"):
            sid = row["service_id"]
            first, last = _date(row["start_date"]), _date(row["end_date"])
            flags = [row[key] for key in WEEK]
            count = (last - first).days + 1
            budget -= count
            if (sid in services or not sid or count <= 0 or budget < 0
                    or any(x not in ("0", "1") for x in flags)):
                raise ValueError("Invalid calendar")
            services.add(sid)
            days = (first + timedelta(days=n) for n in range(count))
            conn.executemany("INSERT INTO g_service_day VALUES(?,?)", (
                (day.strftime("%Y%m%d"), sid) for day in days if flags[day.weekday()] == "1"))
    if "calendar_dates.txt" in names:
        # The staging table also detects contradictory exceptions for a service day.
        conn.execute("CREATE TEMP TABLE exceptions(day, sid, kind, PRIMARY KEY(day,sid)) WITHOUT ROWID")
        def exceptions():
            for n, row in enumerate(_rows(z, "calendar_dates.txt")):
                sid, day, kind = row["service_id"], row["date"], row["exception_type"]
                if not sid or kind not in ("1", "2") or n >= MAX_DAYS:
                    raise ValueError("Invalid service exception")
                _date(day)
                services.add(sid)
                yield day, sid, kind
        conn.executemany("INSERT INTO exceptions VALUES(?,?,?)", exceptions())
        conn.execute("DELETE FROM g_service_day WHERE (day,service_id) IN "
                     "(SELECT day,sid FROM exceptions WHERE kind='2')")
        conn.execute("INSERT OR IGNORE INTO g_service_day SELECT day,sid FROM exceptions WHERE kind='1'")
        conn.execute("DROP TABLE temp.exceptions")

    def references():
        for r in _rows(z, "trips.txt"):
            if r["trip_id"].startswith("DUMMY"):
                continue
            if r["service_id"] not in services:
                raise ValueError("Missing service")
            yield r["trip_id"], r["service_id"], r.get("shape_id") or ""
    conn.executemany("INSERT INTO g_trip_service VALUES(?,?,?)", references())
    if not available(conn):
        raise ValueError("Calendar has no usable service")


def available(conn):
    """Legacy feeds may omit both tables. Reject partially populated snapshots."""
    names = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN (?,?)", TABLES)}
    if not names:
        return False
    if names != set(TABLES):
        raise UpdateError("calendar", "时刻表的服务日历不完整")
    days = conn.execute("SELECT 1 FROM g_service_day LIMIT 1").fetchone()
    refs = conn.execute("SELECT 1 FROM g_trip_service LIMIT 1").fetchone()
    if not days and not refs:
        return False
    if not days or not refs or not conn.execute("""
        SELECT 1 FROM g_service_day JOIN g_trip_service USING(service_id) LIMIT 1
    """).fetchone() or conn.execute("""
        SELECT 1 FROM g_trip t LEFT JOIN g_trip_service s USING(trip_id)
        WHERE t.is_dummy=0 AND s.trip_id IS NULL
        UNION ALL
        SELECT 1 FROM g_trip_service s LEFT JOIN g_trip t USING(trip_id)
        WHERE t.trip_id IS NULL OR s.service_id='' LIMIT 1
    """).fetchone():
        raise UpdateError("calendar", "服务日历和车次记录不匹配")
    return True
