"""Phase-one passenger aliases from public 12306 evidence."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
import json
from pathlib import Path

from app.config import get_settings
from app.dates import resolve_date
from app.fuck_cr import Mode, selected_mode

SOURCE = "https://mobile.12306.cn/otsmobile/h5/otsbussiness/trainPrefix/trainPrefix.html?tab=t2"
EFFECTIVE = date(2026, 11, 25)



@dataclass(frozen=True)
class Alias:
    old: str
    new: str
    origin: str
    destination: str

    @property
    def note(self) -> str:
        return f"原查询 {self.old}，按 12306 新旧车次对照查询 {self.new}（{self.origin}→{self.destination}）。"


# Bundled snapshot of the 12306 public lookup table, indexed once on import.
_snapshot_bytes = (Path(__file__).resolve().parent.parent / "rail_code" / "snapshots" / "aliases.json").read_bytes()
_snapshot = json.loads(_snapshot_bytes)
if _snapshot["effective_origin_date"] != EFFECTIVE.isoformat():
    raise ValueError("第一阶段对照表生效日期不匹配")
REVISION = "phase1-" + sha256(_snapshot_bytes).hexdigest()[:16]
ALIASES = tuple(Alias(old, new, origin, destination)
                for old, origin, destination, new in _snapshot["rows"] if old != new)
_by_old = defaultdict(list)
_routes_by_new = defaultdict(set)
for old, origin, destination, new in _snapshot["rows"]:
    _routes_by_new[new].add((origin, destination))
for entry in ALIASES:
    _by_old[entry.old].append(entry)
REUSED_CODES = frozenset(entry.old for entry in ALIASES
                         if _routes_by_new[entry.old] - {(entry.origin, entry.destination)})


def candidates(code, raw_day):
    if selected_mode() is not Mode.PHASE1 or not code or not get_settings().fuck_cr_aliases_enabled:
        return ()
    day, recognized = resolve_date(raw_day)
    if not recognized or not day or date.fromisoformat(day) < EFFECTIVE:
        return ()
    return tuple(_by_old.get(code, ()))


def unresolved_note(params):
    code = str(params.get("train") or params.get("train_code") or params.get("target") or "").strip().upper()
    entries = candidates(code, params.get("date") or params.get("time"))
    if not entries:
        return ""
    options = "、".join(dict.fromkeys(entry.new for entry in entries[:5]))
    return f"12306 对照表列有候选号 {options}。本次未能按查询日期和区间确认对应关系，请核对具体车站后用新号查询。"


def effective_origin_day(value):
    """Use the sale record's origin day, never the boarding day as a proxy."""
    if len(value) != 8 or not value.isascii() or not value.isdecimal():
        return False
    try:
        return date(int(value[:4]), int(value[4:6]), int(value[6:])) >= EFFECTIVE
    except ValueError:
        return False


def match_sale_row(rows, *, old, origin, destination, aliases_by_route, boarding_day=None):
    """Return a unique verified alias for this exact boarding segment."""
    matches = set()
    for row in rows:
        fields = row.split("|")
        if len(fields) <= 13 or fields[6:8] != [origin, destination]:
            continue
        if fields[3].upper() == old:
            return None  # The literal number already exists on this boarding day.
        alias = aliases_by_route.get((fields[3].upper(), fields[4], fields[5]))
        if (alias and fields[2] and effective_origin_day(fields[13])
                and (not boarding_day or fields[13] <= boarding_day.replace("-", ""))):
            matches.add((alias, fields[2]))
    return next(iter(matches))[0] if len(matches) == 1 else None


async def resolve(tool, params):
    """Resolve at dispatch, shared by fast path, batch, and agent tool calls."""
    from app.tools import _rt12306 as rt, ticket_snapshot

    old = str(params.get("train") or params.get("train_code") or params.get("target") or "").strip().upper()
    raw_day = params.get("date") or params.get("time")
    aliases = candidates(old, raw_day)
    if not aliases:
        return None
    day, _ = resolve_date(raw_day)
    if tool == "train.schedule":
        # The timetable query date denotes the service's originating day.
        from_hint = params.get("from") or params.get("location")
        to_hint = params.get("to") or params.get("direction")
        if old in REUSED_CODES and not any(
            (from_hint, to_hint) == (alias.origin, alias.destination) for alias in aliases
        ):
            return None
        identity = await rt.search_train_identity(old, day, strict=True)
        if identity:
            return None
        matches = []
        for alias in aliases:
            identity = await rt.search_train_identity(alias.new, day, strict=True)
            if (identity and identity[1:] == (alias.origin, alias.destination)
                    and (not from_hint or from_hint == alias.origin)
                    and (not to_hint or to_hint == alias.destination)):
                matches.append(alias)
        return matches[0] if len(matches) == 1 else None
    if tool not in {"ticket.query", "ticket.price"} or params.get("fare_basis") == "published":
        return None
    origin = await rt.resolve_station_code(params.get("from_station") or params.get("from") or "")
    destination = await rt.resolve_station_code(params.get("to_station") or params.get("to") or "")
    if not origin or not destination:
        return None
    routes = {}
    for alias in aliases:
        start = await rt.resolve_station_code(alias.origin)
        end = await rt.resolve_station_code(alias.destination)
        if start and end:
            key = (alias.new, start[0], end[0])
            if key in routes and routes[key] != alias:
                return None
            routes[key] = alias
    if not routes:
        return None
    snapshot = await ticket_snapshot.query_rows(origin[0], destination[0], day)
    return match_sale_row(snapshot["rows"], old=old, origin=origin[0], destination=destination[0], aliases_by_route=routes, boarding_day=day)
