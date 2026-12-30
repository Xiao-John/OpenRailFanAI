"""Shared place matching for photo cards, articles and reviewed annotations."""
from __future__ import annotations

from dataclasses import dataclass
import re

_MUNICIPALITIES = {'北京', '上海', '天津', '重庆'}
_ROAD = re.compile(r'(?:[东西南北中]?(?:大街|大道|大路|胡同|路|街|巷|弄))')


def _place(value: str) -> str:
    for suffix in ('火车站', '高铁站', '站', '市', '区'):
        if value.endswith(suffix) and len(value) >= len(suffix) + 2:
            return value[:-len(suffix)]
    return value


def _station_city(conn, name):
    if {'name', 'city'} <= {r[1] for r in conn.execute('PRAGMA table_info(station_lookup)')}:
        row = conn.execute('SELECT city FROM station_lookup WHERE name=?', (name,)).fetchone()
        if row and row[0]:
            return row[0].strip().removesuffix('市')
    # station_profile is optional in older and standalone photo dictionaries.
    if not {'station', 'region'} <= {r[1] for r in conn.execute('PRAGMA table_info(station_profile)')}:
        return ''
    row = conn.execute('SELECT region FROM station_profile WHERE station=?', (name,)).fetchone()
    region = (row[0] or '').removesuffix('市') if row else ''
    return region if region in _MUNICIPALITIES else ''


@dataclass(frozen=True)
class PhotoLocation:
    city: str
    place: str

    @classmethod
    def resolve(cls, conn, scope, city=None):
        raw = (scope or '').strip()
        city = (city or '').strip().removesuffix('市')
        place = _place(raw)
        cities = _MUNICIPALITIES | {city}
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='photo_spot_clean'").fetchone():
            cities |= {r[0].strip().removesuffix('市') for r in conn.execute('SELECT DISTINCT city FROM photo_spot_clean') if r[0]}
        # Never shorten station names like 北京南站 into a generic 南站.
        if place and place not in cities:
            station_city = _station_city(conn, place)
            if station_city:
                return cls(city or station_city, place)
        for prefix in sorted(filter(None, cities), key=len, reverse=True):
            if not place.startswith(prefix) or (city and prefix != city):
                continue
            rest = place[len(prefix):].removeprefix('市').strip()
            if not rest or len(rest) >= 2 and not _ROAD.fullmatch(rest):
                return cls(prefix, rest)
        return cls(city, place)

    def matches(self, *values):
        if not self.place:
            return True
        # A place embedded only in a street name is a different search.
        # An explicit street name still matches the full landmark.
        term = self.place.casefold()
        for value in values:
            text = (value or '').casefold()
            start = text.find(term)
            while start >= 0:
                if not _ROAD.match(text, start + len(term)):
                    return True
                start = text.find(term, start + len(term))
        return False
