"""Compile model-selected layouts against this turn's railway snapshots."""
from __future__ import annotations

from datetime import date, timedelta
import re


METRICS = {"earliest", "fastest", "latest", "fewest"}
VIEWS = {"timeline", "table", "stops"}
CONTROLS = {"sort", "after", "before", "actions"}
SORTS = {"departure", "arrival", "duration", "stops"}
_CLOCK = re.compile(r"(\d{1,2}):([0-5]\d)")


def layout_rows(spec):
    """Only accept registered components. Compact metrics can share a row."""
    rows, seen = [], set()
    if not isinstance(spec, list):
        return []
    for raw in spec:
        group = raw if isinstance(raw, list) else [raw]
        row = []
        for name in group:
            if not isinstance(name, str) or name in seen or name not in METRICS | VIEWS | CONTROLS:
                continue
            seen.add(name)
            if name in METRICS:
                if len(row) == 2:
                    rows.append(row)
                    row = []
                row.append(name)
            else:
                if row:
                    rows.append(row)
                    row = []
                rows.append([name])
        if row:
            rows.append(row)
    return rows if seen & VIEWS else []


def _minute(value):
    # GTFS permits hours above 23 for the next service day.
    match = _CLOCK.fullmatch(value.strip()) if isinstance(value, str) else None
    if match:
        return int(match[1]) * 60 + int(match[2])


def _station(value):
    return value.strip().removesuffix("站") if isinstance(value, str) else ""


def _segment(card, origin, destination):
    if card.get("status") not in {"success", "partial"}:
        return None, "未查到时刻表"
    if card.get("time_basis") != "reference":
        return None, "仅有站名"
    stops = card.get("stops") or []
    names = [_station(stop.get("station")) for stop in stops]
    if names.count(origin) != 1 or names.count(destination) != 1:
        return None, "缺少区间站或存在重名站"
    start, end = names.index(origin), names.index(destination)
    if start >= end:
        return None, "方向不符"
    # A wrapped clock (23:58 -> 00:03) and an extended GTFS clock (24:03)
    # both refer to the same next day. Start at the first stop to retain day offsets.
    previous = 0
    points = []
    for index, stop in enumerate(stops[:end + 1]):
        times = {}
        for field in ("arrive_time", "start_time"):
            value = _minute(stop.get(field))
            if value is not None:
                if value < 1440:
                    value += previous // 1440 * 1440
                    if value < previous:
                        value += 1440
                if value < previous:
                    return None, "跨日时刻冲突"
                previous = value
            times[field] = value
        if index >= start:
            points.append({"station": names[index], "arrival": times["arrive_time"],
                           "departure": times["start_time"]})
    depart, arrive = points[0]["departure"], points[-1]["arrival"]
    if depart is None or arrive is None or arrive <= depart:
        return None, "区间到发时刻不完整"
    return {"departure": depart, "arrival": arrive, "duration": arrive - depart,
            "via": points[1:-1], "stops": len(points) - 2}, None


def build(spec, selected, card_id):
    if not isinstance(spec, dict):
        return None
    origin, destination = _station(spec.get("from")), _station(spec.get("to"))
    rows = layout_rows(spec.get("layout"))
    if not rows or not origin or not destination or origin == destination:
        return None
    schedules = []
    for card in selected:
        if card.get("kind") == "train_schedule_batch":
            schedules.extend(card.get("items") or [])
        elif card.get("kind") == "train_schedule":
            schedules.append(card)
    if not 2 <= len(schedules) <= 10:
        return None

    trains, omitted, sources = [], [], []
    day = None
    seen = set()
    for card in schedules:
        code = card.get("train_code")
        if not code or (code, card.get("date")) in seen:
            continue
        seen.add((code, card.get("date")))
        segment, reason = _segment(card, origin, destination)
        if not reason:
            try:
                stamp = date.fromisoformat(card.get("date") or "")
            except ValueError:
                reason = "日期缺失"
            else:
                if day is not None and stamp != day:
                    reason = "始发日期不同"
        if reason:
            omitted.append({"train_code": code, "reason": reason})
            continue
        day = stamp
        trains.append({"train_code": code, **segment,
                       "boarding_date": (day + timedelta(days=segment["departure"] // 1440)).isoformat(),
                       "basis": card.get("schedule_type") or "图定参考"})
        sources.extend(card.get("sources") or [])
    if not trains or len(seen) < 2:
        return None
    fields = {name for row in rows for name in row}
    sort = spec.get("sort")
    return {
        "kind": "train_comparison", "schema_version": 2, "card_id": card_id,
        "status": "partial" if omitted else "success",
        "date": day.isoformat(), "from_station": origin, "to_station": destination,
        "layout": rows, "trains": trains, "omitted": omitted,
        "sort": sort if isinstance(sort, str) and sort in SORTS else "departure",
        "after": _minute(spec.get("after")) if "after" in fields else None,
        "before": _minute(spec.get("before")) if "before" in fields else None,
        "sources": list(dict.fromkeys(sources)),
    }
