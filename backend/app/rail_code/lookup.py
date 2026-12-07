"""Bidirectional aliases, with explicit reused identities and bounded external fallback."""
from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import date, timedelta
from hashlib import sha256
import json
from pathlib import Path
from typing import Protocol

from app.config import get_settings
from app.query_cache import QueryCache
from app.rail_code.parser import parse, is_train_code
from app.rail_code.taxonomy import regime, service_day

SOURCE = 'https://mobile.12306.cn/otsmobile/h5/otsbussiness/trainPrefix/trainPrefix.html?tab=t2'
SNAPSHOT = Path(__file__).with_name('snapshots') / 'aliases.json'


class AliasIndex:
    def __init__(self, payload: bytes):
        snapshot = json.loads(payload)
        self.effective = service_day(snapshot['effective_origin_date'])
        self.revision = 'phase1-' + sha256(payload).hexdigest()[:16]
        self.rows = []
        self.by_old, self.by_new = defaultdict(list), defaultdict(list)
        seen = set()
        phase_rows = [(row, self.effective, 'phase1') for row in snapshot['rows']]
        for phase in snapshot.get('phases', []):
            if not isinstance(phase, dict) or not isinstance(phase.get('name'), str) or not phase['name']:
                raise ValueError('车次快照阶段格式错误')
            effective = service_day(phase['effective_origin_date'])
            phase_rows.extend((row, effective, phase['name']) for row in phase['rows'])
        for row, effective, phase_name in phase_rows:
            if not isinstance(row, list) or len(row) != 4 or any(not isinstance(v, str) or not v or len(v) > 100 for v in row):
                raise ValueError('车次快照行格式错误')
            identity = (*row, effective)
            if identity in seen:
                raise ValueError('车次快照包含重复行')
            seen.add(identity)
            old, origin, destination, new = row
            if any(code != code.strip().upper() or not is_train_code(code, effective) for code in (old, new)):
                raise ValueError('车次快照必须包含完整单一车次号')
            item = dict(old_code=old, new_code=new, origin=origin, destination=destination,
                        effective_date=effective, phase=phase_name, source='12306 官方车次对照表')
            self.rows.append(item)
            self.by_old[old].append(item)
            self.by_new[new].append(item)
        self.reused_codes = {
            code for code in self.by_old.keys() & self.by_new.keys()
            if {(r['origin'], r['destination']) for r in self.by_old[code]}
            != {(r['origin'], r['destination']) for r in self.by_new[code]}
        }

    def lookup(self, q, day):
        output = []
        for direction, rows in [('old_to_new', self.by_old.get(q, [])), ('new_to_old', self.by_new.get(q, []))]:
            for row in rows:
                identity = (row['old_code'], row['new_code'], row['origin'], row['destination'], row['effective_date'])
                if any(tuple(item[k] for k in ('old_code','new_code','origin','destination','effective_date')) == identity for item in output):
                    continue
                old = parse(row['old_code'], (date.fromisoformat(row['effective_date']) - timedelta(days=1)).isoformat())
                new = parse(row['new_code'], max(day, row['effective_date']))
                output.append({**row, 'direction': 'unchanged' if row['old_code'] == row['new_code'] else direction,
                               'reused_warning': q in self.reused_codes,
                               'effective': day >= row['effective_date'],
                               'old_tier': old[0]['tier'] if old else 'conventional_legacy',
                               'new_tier': new[0]['tier'] if new else 'unknown',
                               'new_tier_label': new[0]['tier_label'] if new else '未知'})
        return output


INDEX = AliasIndex(SNAPSHOT.read_bytes())
CACHE = QueryCache('rail_code.lookup', capacity=128)
_INDEX_STAMP = None
_ACTIVE_INDEX = INDEX
_ACTIVE_SOURCE = 'bundled'


def get_index():
    """A committed dictionary replacement takes effect without restarting the app."""
    global _INDEX_STAMP, _ACTIVE_INDEX, _ACTIVE_SOURCE
    from app.data.dict import db_path
    from app.rail_code.dictionary import current
    path=db_path()
    def stat(p):
        try: return p.stat().st_mtime_ns,p.stat().st_size
        except OSError: return None
    stamp=(str(path),stat(path),stat(path.with_name(path.name+'-wal')))
    if stamp != _INDEX_STAMP:
        incoming=current(path)
        selected=AliasIndex(incoming[2].encode('utf-8')) if incoming else INDEX
        _ACTIVE_INDEX, _ACTIVE_SOURCE, _INDEX_STAMP=selected, 'dictionary' if incoming else 'bundled', stamp
    return _ACTIVE_INDEX


class ExternalLookupProvider(Protocol):
    async def lookup(self, q: str, day: str) -> list[dict]: ...


class HttpLookupProvider:
    def __init__(self, url):
        self.url = url

    async def lookup(self, q, day):
        from app.tools._http import get_text_ex
        text, truncated = await get_text_ex(self.url, params={'q': q, 'date': day}, max_bytes=262144)
        if truncated:
            raise ValueError('外部对照表响应过大')
        payload = json.loads(text)
        rows = payload.get('exact_matches')
        if not isinstance(rows, list) or len(rows) > 100:
            raise ValueError('外部对照格式错误')
        result = []
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError('外部对照格式错误')
            fields = ('old_code','new_code','origin','destination','effective_date')
            if any(not isinstance(row.get(k), str) or not row[k] or len(row[k]) > 100 for k in fields):
                raise ValueError('外部对照字段错误')
            effective = service_day(row['effective_date'])
            if any(row[k] != row[k].strip().upper() or not is_train_code(row[k], effective) for k in ('old_code', 'new_code')):
                raise ValueError('外部对照车次须为完整单一编号')
            if q not in (row['old_code'], row['new_code']):
                continue
            metadata = parse(row['new_code'], max(day, effective))
            if not metadata:
                continue
            result.append({**{k: row[k] for k in fields}, 'phase': str(row.get('phase', 'external'))[:40],
                           'source': self.url, 'direction': 'old_to_new' if q == row['old_code'] else 'new_to_old',
                           'effective': day >= effective, 'reused_warning': bool(row.get('reused_warning')),
                           'new_tier': metadata[0]['tier'], 'new_tier_label': metadata[0]['tier_label']})
        return result


async def lookup(
    q: str,
    service_date=None,
    *,
    provider: ExternalLookupProvider | None = None,
    live: bool = False,
) -> dict:
    day = service_day(service_date)
    q = q.strip().upper()
    if not q or len(q) > 100:
        raise ValueError('查询须为 1–100 个字符')
    parsed = parse(q, day)
    normalized = parsed[0]['code'] if len(parsed) == 1 else q
    index = get_index()
    matches = [] if live else index.lookup(normalized, day)
    related = []
    if not matches and not live:
        related = [{**row, 'effective': day >= row['effective_date']} for row in index.rows
                   if q in row['origin'].upper() or q in row['destination'].upper()][:100]
    url = get_settings().rail_code_lookup_url.strip()
    if live:
        from app.rail_code.live_12306 import LIVE_PROVIDER
        external = provider or LIVE_PROVIDER
    elif provider is not None:
        external = provider
    elif url.lower() == '12306' or url.startswith('https://mobile.12306.cn/'):
        from app.rail_code.live_12306 import LIVE_PROVIDER
        external = LIVE_PROVIDER
    elif url:
        external = HttpLookupProvider(url)
    else:
        external = None
    if not matches and external is not None:
        async def fetch():
            try:
                return await asyncio.wait_for(external.lookup(normalized, day), timeout=15 if live else 3)
            except Exception:
                return []
        # Only configured network providers are cached across calls.
        cache_tag = 'live:12306' if live else url
        matches = await CACHE.get((cache_tag, normalized, day, index.revision), fetch, ttl=300,
                                  reusable=bool) if provider is None else await fetch()
    ambiguous = normalized in index.reused_codes or len(matches) > 1 or any(r.get('reused_warning') for r in matches)
    note = '存在多个车次身份，请结合日期和始发终到站确认。' if ambiguous else (
        '对照项尚未到生效日，请按历史车次查询。' if matches and not matches[0]['effective'] else
        '对照表只确认新旧编号关系，实际开行和时刻须另行查询。' if matches else
        ('在线对照未命中；不代表该车次不存在。' if live else '本地对照未命中；不代表该车次不存在。'))
    return dict(query=q, normalized=normalized, service_date=day, parsed=parsed[0] if len(parsed) == 1 else None,
                exact_matches=matches, related_matches=related, ambiguous=ambiguous, note=note, live=live)


def status() -> dict:
    index=get_index()
    return dict(schema_version=1, active_regime=regime(), alias_revision=index.revision,
                alias_count=sum(r['old_code'] != r['new_code'] for r in index.rows),
                unchanged_count=sum(r['old_code'] == r['new_code'] for r in index.rows),
                phases_loaded=list(dict.fromkeys(r['phase'] for r in index.rows)), external_lookup_enabled=bool(get_settings().rail_code_lookup_url.strip()),
                source_url=SOURCE, snapshot_source=_ACTIVE_SOURCE)
