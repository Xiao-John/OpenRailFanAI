"""Fare analytics engine: executed 12306 snapshots, published tariff reference, and Pareto analysis.

Strict data-provenance rule:
- Executed market fares (`fare_snapshot`, basis='executed') always carry `sampled_at` & `source`.
- Published ceiling fares (`published_fare`, basis='published') come from official tables.
- Conventional railway tariff formula (`conventional_tariff_yuan`, basis='tariff_formula')
  is explicitly labeled as a theoretical baseline from China Railway's published tapering rates
  and is NEVER presented as a live 12306 executed price.
"""
from __future__ import annotations

from contextlib import closing
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import sqlite3
from typing import Any, Iterable

FARE_SNAPSHOT_SCHEMA = """
CREATE TABLE IF NOT EXISTS fare_snapshot (
    train_code TEXT NOT NULL,
    from_code TEXT NOT NULL,
    to_code TEXT NOT NULL,
    service_date TEXT NOT NULL,
    sampled_at TEXT NOT NULL,
    seat TEXT NOT NULL,
    price_fen INTEGER NOT NULL,
    published_fen INTEGER,
    discount_bps INTEGER,
    availability TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL,
    PRIMARY KEY (train_code, from_code, to_code, service_date, sampled_at, seat)
);
CREATE INDEX IF NOT EXISTS ix_fare_snapshot_od_day
    ON fare_snapshot(from_code, to_code, service_date, seat);
CREATE INDEX IF NOT EXISTS ix_fare_snapshot_train
    ON fare_snapshot(train_code, service_date);
"""

# China Railway published conventional base passenger rate (yuan / passenger-km)
# and official distance-tapering brackets (递远递减率).
_BASE_HARD_SEAT_RATE = Decimal("0.05861")
_TAPER_BRACKETS: tuple[tuple[int, Decimal], ...] = (
    (200, Decimal("1.00")),
    (300, Decimal("0.90")),   # 201..500
    (500, Decimal("0.80")),   # 501..1000
    (500, Decimal("0.70")),   # 1001..1500
    (1000, Decimal("0.60")),  # 1501..2500
    (10_000_000, Decimal("0.50")),  # >2500
)


def _round_yuan_to_fen(yuan: Decimal) -> int:
    """Round conventional tariff yuan to nearest integer yuan (in fen), min 100 fen."""
    rounded = max(Decimal("1"), yuan.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return int(rounded * 100)


def conventional_tariff_fen(
    distance_km: float,
    *,
    seat: str = "hard_seat",
    air_conditioned: bool = True,
    express_tier: str = "fast",  # "local" | "fast" (K) | "express" (T/Z)
) -> int:
    """Compute China Railway conventional theoretical baseline fare in fen (basis='tariff_formula').

    Uses published tapering hard-seat base rate + standard AC/express/sleeper multipliers.
    """
    if distance_km <= 0:
        raise ValueError("distance_km must be positive")
    rem = Decimal(str(max(20.0, float(distance_km))))
    base_hard_seat = Decimal("0")
    for span, factor in _TAPER_BRACKETS:
        if rem <= 0:
            break
        take = min(rem, Decimal(span))
        base_hard_seat += take * _BASE_HARD_SEAT_RATE * factor
        rem -= take

    # Base seat rate multiplier (hard_seat=1.0, soft_seat=2.0)
    seat_low = seat.strip().lower()
    if seat_low == "hard_seat":
        ticket = base_hard_seat
    elif seat_low == "soft_seat":
        ticket = base_hard_seat * Decimal("2.00")
    elif seat_low == "hard_sleeper":
        # Hard seat base + middle berth sleeper supplement (~1.20x base)
        ticket = base_hard_seat * Decimal("2.20")
    elif seat_low == "soft_sleeper":
        # Soft seat base + lower/upper soft berth supplement (~1.85x base)
        ticket = base_hard_seat * Decimal("3.85")
    else:
        raise ValueError(f"Unsupported conventional seat: {seat}")

    # Express surcharge (加快票: K=+20% base, T/Z=+40% base)
    if express_tier == "fast":
        ticket += base_hard_seat * Decimal("0.20")
    elif express_tier == "express":
        ticket += base_hard_seat * Decimal("0.40")
    elif express_tier != "local":
        raise ValueError(f"Unsupported express_tier: {express_tier}")

    # Air-conditioning surcharge (+25% base hard seat)
    if air_conditioned:
        ticket += base_hard_seat * Decimal("0.25")

    return _round_yuan_to_fen(ticket)


@dataclass(frozen=True)
class FareOption:
    id: str
    train_code: str
    duration_min: int
    price_fen: int
    distance_km: float | None = None
    published_fen: int | None = None
    basis: str = "executed"

    @property
    def yuan_per_km(self) -> float | None:
        if not self.distance_km or self.distance_km <= 0:
            return None
        return round((self.price_fen / 100.0) / self.distance_km, 3)

    @property
    def discount_ratio(self) -> float | None:
        if not self.published_fen or self.published_fen <= 0:
            return None
        return round(self.price_fen / self.published_fen, 4)


def pareto_optimal_ids(options: Iterable[FareOption]) -> set[str]:
    """Return IDs of non-dominated options on (duration_min ASC, price_fen ASC).

    An option A dominates B iff A.duration_min <= B.duration_min and A.price_fen <= B.price_fen
    with at least one strict inequality. Ties on identical (duration, price) both remain optimal.
    """
    valid = [o for o in options if o.duration_min > 0 and o.price_fen > 0]
    if not valid:
        return set()
    # Sort by duration ASC, then price ASC
    ordered = sorted(valid, key=lambda o: (o.duration_min, o.price_fen))
    optimal: set[str] = set()
    best_price_so_far = 10**18
    i = 0
    n = len(ordered)
    while i < n:
        dur = ordered[i].duration_min
        # Group all options with the same duration; only the minimum price in this group can be non-dominated.
        j = i
        min_price_here = ordered[i].price_fen
        while j < n and ordered[j].duration_min == dur:
            if ordered[j].price_fen < min_price_here:
                min_price_here = ordered[j].price_fen
            j += 1
        if min_price_here < best_price_so_far:
            for k in range(i, j):
                if ordered[k].price_fen == min_price_here:
                    optimal.add(ordered[k].id)
            best_price_so_far = min_price_here
        i = j
    return optimal


def ensure_fare_schema(db_path: Path) -> None:
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.executescript(FARE_SNAPSHOT_SCHEMA)
        conn.commit()


def upsert_fare_snapshots(db_path: Path, rows: Iterable[dict[str, Any]]) -> int:
    """Insert or replace executed fare snapshot rows into SQLite."""
    ensure_fare_schema(db_path)
    now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    count = 0
    with closing(sqlite3.connect(str(db_path))) as conn:
        for r in rows:
            price_fen = int(r["price_fen"])
            if price_fen <= 0:
                continue
            pub_raw = r.get("published_fen")
            pub_fen = int(pub_raw) if pub_raw not in (None, "") else None
            disc_bps = r.get("discount_bps")
            if disc_bps in (None, "") and pub_fen and pub_fen > 0:
                disc_bps = int(round(price_fen * 10000 / pub_fen))
            conn.execute(
                """INSERT OR REPLACE INTO fare_snapshot
                   (train_code, from_code, to_code, service_date, sampled_at, seat,
                    price_fen, published_fen, discount_bps, availability, source)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(r["train_code"]).strip().upper(),
                    str(r["from_code"]).strip().upper(),
                    str(r["to_code"]).strip().upper(),
                    str(r["service_date"]).strip(),
                    str(r.get("sampled_at") or now_iso).strip(),
                    str(r["seat"]).strip(),
                    price_fen,
                    pub_fen,
                    int(disc_bps) if disc_bps not in (None, "") else None,
                    str(r.get("availability") or "").strip(),
                    str(r.get("source") or "12306").strip(),
                ),
            )
            count += 1
        conn.commit()
    return count


def import_fare_csv(db_path: Path, csv_path: Path, *, default_source: str = "user_csv") -> int:
    """Import fare snapshots from a UTF-8/UTF-8-BOM CSV file."""
    rows: list[dict[str, Any]] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if not row.get("train_code") or not row.get("from_code") or not row.get("to_code"):
                continue
            price_fen = row.get("price_fen")
            if not price_fen and row.get("price_yuan"):
                price_fen = int(round(float(row["price_yuan"]) * 100))
            if not price_fen:
                continue
            pub_fen = row.get("published_fen")
            if not pub_fen and row.get("published_yuan"):
                pub_fen = int(round(float(row["published_yuan"]) * 100))
            rows.append(
                {
                    "train_code": row["train_code"],
                    "from_code": row["from_code"],
                    "to_code": row["to_code"],
                    "service_date": row.get("service_date") or "",
                    "sampled_at": row.get("sampled_at") or "",
                    "seat": row.get("seat") or "second_class",
                    "price_fen": int(price_fen),
                    "published_fen": int(pub_fen) if pub_fen else None,
                    "discount_bps": row.get("discount_bps"),
                    "availability": row.get("availability") or "",
                    "source": row.get("source") or default_source,
                }
            )
    return upsert_fare_snapshots(db_path, rows)


def compare_fare_cards(cards: list[dict]) -> None:
    """Annotate comparable ticket cards in place. Never mix dates, OD, seat or price basis."""
    import re
    from app.ticket_copy import seat_label

    groups = {}
    for index, card in enumerate(cards):
        if card.get("kind") != "ticket_fare" or card.get("fare_status", card.get("status")) not in {"success", "partial"}:
            continue
        identity = tuple(card.get(k) for k in ("date", "from_station", "to_station", "fare_basis"))
        if not all(identity) or not card.get("train_code"):
            continue
        availability = card.get("availability") or {}
        if availability.get("time_discrepancy"):
            continue
        duration = card.get("duration") or availability.get("duration") or ""
        match = re.fullmatch(r"(\d{1,3}):([0-5]\d)", str(duration))
        if not match:
            continue
        minutes = int(match[1]) * 60 + int(match[2])
        seats = {s["seat"]: s["status"] for s in availability.get("seats", [])}
        for price in card.get("prices", []):
            seat = seat_label(price.get("seat"))
            if not seat or not price.get("amount") or seats.get(seat) in {"unavailable", "waitlist"}:
                continue
            fen = Decimal(price["amount"]) * 100
            if not 0 < fen < 10**12 or fen != int(fen) or minutes <= 0:
                continue
            option = FareOption(str(index), card["train_code"], minutes, int(fen), basis=identity[-1])
            groups.setdefault((*identity, seat), []).append(option)

    for (*_, basis, seat), options in groups.items():
        if len({o.train_code for o in options}) < 2:
            continue
        winners = pareto_optimal_ids(options)
        fastest = min(o.duration_min for o in options)
        cheapest = min(o.price_fen for o in options)
        for option in options:
            if option.id not in winners:
                continue
            reasons = []
            if option.price_fen == cheapest:
                reasons.append("最低价")
            if option.duration_min == fastest:
                reasons.append("最快")
            if not reasons:
                reasons.append("价格与历时折中")
            card = cards[int(option.id)]
            label = "公布参考价" if basis == "published" else "执行价"
            detail = f"{seat} · {label} · {'、'.join(reasons)}"
            card["comparison"] = " / ".join(filter(None, (card.get("comparison"), detail)))
