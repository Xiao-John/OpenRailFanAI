"""Date-aware numbering metadata. Syntax and actual service existence are separate."""
from __future__ import annotations

from datetime import date
import json
import re
from pathlib import Path

from app.dates import railway_today

RULE_FILE = Path(__file__).with_name('rules_2026.json')


def load_rules(path=RULE_FILE):
    value = json.loads(path.read_text())
    if value.get('schema_version') != 1 or not isinstance(value.get('prefixes'), dict):
        raise ValueError('车次规则格式错误')
    if not isinstance(value.get('legacy_prefixes'), list) or any(not isinstance(p, str) for p in value['legacy_prefixes']):
        raise ValueError('历史车次字头格式错误')
    first = date.fromisoformat(value['phase1_date'])
    second = value.get('phase2_date')
    if second is not None and date.fromisoformat(second) < first:
        raise ValueError('第二阶段不得早于第一阶段')
    for meta in value['prefixes'].values():
        if not isinstance(meta, dict) or not all(k in meta for k in ('tier','tier_label','max_speed_kmh','is_emu','routing_supported')):
            raise ValueError('车次分类字段不完整')
        if any(type(meta[k]) is not bool for k in ('is_emu','routing_supported')):
            raise ValueError('车次能力须为布尔值')
    return value


RULES = load_rules()
_RULE_STAMP = RULE_FILE.stat().st_mtime_ns


def current_rules():
    """Reload valid rule updates atomically; retain the last good rules on a bad update."""
    global RULES, _RULE_STAMP
    try:
        stamp = RULE_FILE.stat().st_mtime_ns
        if stamp != _RULE_STAMP:
            updated = load_rules(RULE_FILE)
            RULES, _RULE_STAMP = updated, stamp
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return RULES


def service_day(value=None) -> str:
    if value is None or value == '':
        return railway_today().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    # Public API accepts ISO dates, never silently changes an invalid date.
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        raise ValueError('日期须为 YYYY-MM-DD')
    return date.fromisoformat(value).isoformat()


def regime(day=None) -> str:
    day = service_day(day)
    rules = current_rules()
    if day < rules['phase1_date']:
        return 'legacy'
    if rules['phase2_date'] and day >= rules['phase2_date']:
        return 'reform_2026_phase2'
    return 'reform_2026_phase1'


def classify(code: str, prefix: str, day=None) -> dict:
    active = regime(day)
    meta = dict(current_rules()['prefixes'].get(prefix, {
        'tier': 'service_or_freight' if code.isdecimal() and len(code) == 5 else 'conventional_v',
        'tier_label': '路用/货运' if code.isdecimal() and len(code) == 5 else '普速（旧）',
        'max_speed_kmh': None, 'is_emu': False, 'routing_supported': False,
    }))
    if active != 'reform_2026_phase2' and prefix in {'T', 'K'}:
        meta.update(tier='conventional_n' if prefix == 'T' else 'conventional_v',
                    tier_label='普速特快（旧）' if prefix == 'T' else '普速快速（旧）',
                    max_speed_kmh=140 if prefix == 'T' else 120,
                    is_emu=False, routing_supported=False)
    if active != 'reform_2026_phase2' and prefix == 'D':
        meta.update(tier_label='动车（旧体系）', max_speed_kmh=None)
    code_regime = 'legacy' if active != 'reform_2026_phase2' and (prefix in {'T', 'K', 'D'} or not prefix and len(code) <= 4) else active
    return {'code': code, 'prefix': prefix, **meta, 'regime': code_regime}
