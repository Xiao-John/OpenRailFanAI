"""Version-two metadata layered on the shared, source-derived card projection."""
from __future__ import annotations

from copy import deepcopy
from app.display_result import serialize_display_results


def _upgrade(card: dict, service_date=None) -> dict:
    from app.rail_code import parse
    card['schema_version'] = 2
    day = card.get('date') or card.get('focus_date') or service_date
    code = card.get('train_code') or (card.get('query') if card.get('query_kind') == 'train' else None)
    if code:
        try:
            parsed = parse(code, day)
        except ValueError:
            parsed = []
        if parsed:
            card['train_meta'] = parsed[0]
            alias = card.get('reform_alias')
            if not isinstance(alias, dict) and day:
                from app.rail_code.lookup import get_index
                matches = get_index().lookup(code, day)
                if len(matches) == 1:
                    row = matches[0]
                    if row['direction'] == 'new_to_old' and row['effective'] and not row['reused_warning']:
                        alias = {'old': row['old_code'], 'new': row['new_code'],
                                 **{k: row[k] for k in ('origin', 'destination', 'effective_date')}}
            if isinstance(alias, dict):
                card['train_meta']['reform_alias'] = deepcopy(alias)
    for key in ('items', 'records', 'historical_records', 'stops'):
        for child in card.get(key, []):
            if isinstance(child, dict):
                _upgrade(child, day)
    return card



def _receipt_base(kind: str, receipts: list[dict]) -> dict:
    states = [r['status'] for r in receipts]
    status = 'partial' if 'ok' in states and 'error' in states else 'success' if 'ok' in states else 'failed' if 'error' in states else 'empty'
    return {'schema_version': 2, 'kind': kind, 'status': status,
            'sources': list(dict.fromkeys(source for receipt in receipts for source in receipt.get('sources', []))),
            'fetched_at': max((r.get('fetched_at', '') for r in receipts), default='') or None,
            'note': '；'.join(dict.fromkeys(r.get('note') for r in receipts if r.get('note'))),
            'errors': [r.get('error') or '查询失败' for r in receipts if r['status'] == 'error']}


def _station_screen(receipts: list[dict]) -> dict:
    card = _receipt_base('station_screen', receipts)
    context = receipts[0].get('query_context', {})
    payloads = [r.get('data') for r in receipts if isinstance(r.get('data'), dict)]
    data = payloads[0] if payloads else {}
    direction = context.get('_requested_direction') or context.get('direction', 'all')
    rows = []
    identities = set()
    for payload in payloads:
        for raw in payload.get('rows', []):
            if not isinstance(raw, dict):
                continue
            row = deepcopy(raw)
            row['train_code'] = row.get('train_code') or row.get('train')
            identity = (row['train_code'], row.get('arrive_time'), row.get('depart_time'), row.get('direction'))
            if identity in identities:
                continue
            identities.add(identity)
            row['time'] = row.get('arrive_time') if direction == 'arrival' else row.get('depart_time') or row.get('arrive_time')
            row['check_in_gate'] = row.get('check_in_gate') or row.get('ticket_gate') or None
            rows.append(row)
    aligned = any(p.get('aligned_to_now') for p in payloads)
    now = next((p.get('now') for p in payloads if p.get('now')), None)
    def time_key(row):
        value = row.get('time')
        if not value:
            return (2, '')
        if aligned and now and value < now:
            try:
                hour, minute = map(int, value.split(':'))
                return (1, -(hour * 60 + minute))
            except (TypeError, ValueError):
                return (2, '')
        return (0, value)
    rows.sort(key=time_key)
    original_shown = len(rows)
    limit = context.get('limit', 100)
    incomplete = any(r.get('truncated') for r in receipts)
    if len(receipts) == 1:
        total = receipts[0].get('total')
    else:
        total = None if incomplete else original_shown
    rows = rows[:limit]
    card.update(station=data.get('station') or context.get('station'), station_code=data.get('station_code'),
                date=data.get('train_date') or context.get('date'), direction=direction,
                window_start=context.get('after_time'), window_end=context.get('before_time'),
                rows=rows, total=total, shown=len(rows), truncated=incomplete or original_shown > limit,
                count_departure=max((p.get('count_departure', 0) for p in payloads), default=0),
                count_arrival=max((p.get('count_arrival', 0) for p in payloads), default=0),
                filters=deepcopy(receipts[0].get('filters') or {}), aligned_to_now=aligned, now=now,
                time_semantics='大屏时刻为计划到发时刻；站台与检票信息以车站现场为准。')
    if card['status'] == 'empty':
        card['message'] = '；'.join(dict.fromkeys(r.get('error') or r.get('note') or '未取得到发记录' for r in receipts))
    for row in card['rows']:
        _upgrade(row, card['date'])
    return card


def _rail_route(receipts: list[dict]) -> dict:
    card = _receipt_base('rail_route', receipts)
    receipt = receipts[0]
    context = receipt.get('query_context', {})
    data = receipt.get('data') if isinstance(receipt.get('data'), dict) else {}
    mode = 'shortest' if context.get('mode') in {'high_speed_shortest', 'shortest'} else 'designated'
    raw_nodes = data.get('route') or []
    nodes = []
    for index, row in enumerate(raw_nodes):
        if not isinstance(row, dict):
            continue
        nodes.append({'index': index, 'station': row.get('station'), 'telecode': row.get('telecode'),
                      'line': row.get('line') or None, 'segment_km': row.get('km'),
                      'is_via': bool(row.get('is_via')), 'geometry_index': row.get('geometry_index'),
                      'cumulative_km': row.get('cum_km'), 'cumulative_confirmed': bool(row.get('cum_from_total')),
                      'settlement_station': row.get('settlement_station'), 'raw_mileage': row.get('raw_mileage')})
    if not nodes:
        nodes = [{'index': index, 'station': station, 'line': data.get('line'), 'segment_km': None,
                  'cumulative_km': None, 'cumulative_confirmed': False, 'settlement_station': None}
                 for index, station in enumerate(data.get('stations') or []) if isinstance(station, str)]
    total = data.get('total_km')
    confidence = bool(data.get('total_km_confident'))
    if total is None and nodes and nodes[-1].get('cumulative_confirmed'):
        total, confidence = nodes[-1]['cumulative_km'], True
    mileage_basis = data.get('mileage_basis')
    if not mileage_basis and nodes:
        mileage_basis = ('osm_track_geometry' if data.get('source') in {'local_osm_graph', 'local_osm_dict'}
                         else 'passenger_tariff_route')
    via_stations = data.get('via_stations') or context.get('via_stations') or []
    if data.get('is_partial') and card['status'] == 'success':
        card['status'] = 'partial'
    card.update(mode=mode, mileage_basis=mileage_basis,
                via_stations=via_stations, geometry=data.get('geometry') or [],
                is_partial=bool(data.get('is_partial')), known_endpoints=data.get('known_endpoints') or [],
                mode_label='经由最短径路' if via_stations else '铁路最短径路' if mode == 'shortest' else '指定线路径路',
                from_station=data.get('from_station') or context.get('from_station'),
                to_station=data.get('to_station') or context.get('to_station'),
                line_name=data.get('line') or context.get('line'), total_km=total, total_km_confident=confidence,
                nodes=nodes, lines=data.get('lines') or list(dict.fromkeys(n['line'] for n in nodes if n['line'])),
                total=receipt.get('total'), shown=len(nodes), truncated=bool(receipt.get('truncated')))
    if card['status'] == 'empty':
        card['message'] = receipt.get('error') or receipt.get('note') or '暂无匹配径路'
    return card


def _comparison(receipt: dict) -> dict:
    card = _receipt_base('rail_route', [receipt])
    context = receipt.get('query_context', {})
    data = receipt.get('data') or {}
    options = []
    for option in data.get('options', []):
        child = _rail_route([{
            'status': 'error' if option.get('error') else 'ok', 'query_context': option,
            'data': option, 'sources': option['sources'], 'note': option.get('note'),
            'error': option.get('error'), 'total': len(option.get('route', [])),
        }])
        for key in ('label', 'delta_km', 'shared_km', 'difference_note', 'overlay'):
            if key in option:
                child[key] = option[key]
        options.append(child)
    partial = bool(data.get('partial'))
    if partial and card['status'] == 'success':
        card['status'] = 'partial'
    card.update(mode='compare', mode_label='径路对比', from_station=context.get('from_station'),
                to_station=context.get('to_station'), options=options, partial=partial,
                message=receipt.get('error') or receipt.get('text'))
    return card


def _photo_spots(receipts: list[dict]) -> list[dict]:
    clean_spots: list[dict] = []
    seen_spots: set[str] = set()
    documents: list[dict] = []
    seen_urls: set[str] = set()
    sources: list[str] = []
    scopes: list[str] = []
    requested_limit: int | None = None
    errors: list[str] = []
    for receipt in receipts:
        qctx = receipt.get('query_context') or {}
        if isinstance(qctx.get('limit'), int) and qctx['limit'] > 0:
            requested_limit = qctx['limit'] if requested_limit is None else max(requested_limit, qctx['limit'])
        for src in receipt.get('sources') or []:
            if src and src not in sources:
                sources.append(src)
        if receipt.get('status') == 'error':
            if receipt.get('error'):
                errors.append(str(receipt['error']))
            continue
        data = receipt.get('data')
        if not isinstance(data, dict):
            continue
        scope = str(data.get('scope') or qctx.get('location') or '').strip()
        if scope and scope not in scopes:
            scopes.append(scope)
        for sp in data.get('clean_spots') or []:
            if not isinstance(sp, dict):
                continue
            sid = str(sp.get('spot_id') or sp.get('name') or '').strip()
            if sid and sid in seen_spots:
                continue
            if sid:
                seen_spots.add(sid)
            clean_spots.append(deepcopy(sp))
        for doc in data.get('spot_docs') or []:
            if not isinstance(doc, dict):
                continue
            url = str(doc.get('url') or '').strip()
            if url and url in seen_urls:
                continue
            if url:
                seen_urls.add(url)
            documents.append(deepcopy(doc))
    if not clean_spots and not documents:
        if errors:
            return [{'schema_version': 2, 'kind': 'error', 'status': 'failed', 'tool': 'photo_spot_search',
                     'message': '；'.join(dict.fromkeys(errors))}]
        return []
    return [{
        'schema_version': 2,
        'kind': 'photo_spots',
        'status': 'success',
        'scope': '、'.join(scopes),
        'requested_limit': requested_limit,
        'clean_spots': clean_spots,
        'documents': documents,
        'sources': sources,
    }]


def _data_export(receipt: dict) -> dict:
    data = receipt.get('data')
    if receipt.get('status') != 'ok' or not isinstance(data, dict):
        empty = receipt.get('status') == 'empty'
        card = _receipt_base('empty' if empty else 'error', [receipt])
        card.update(tool='local_data_export', message=receipt.get('error') or receipt.get('note')
                    or ('未筛出符合条件的记录' if empty else '本地数据导出失败'))
        return card
    card = _receipt_base('data_export', [receipt])
    for key in ('dataset', 'label', 'format', 'mime', 'filename', 'size_bytes',
                'total_matched', 'exported_rows', 'truncated', 'columns', 'preview_rows',
                'query_params', 'inline_content'):
        if key in data:
            card[key] = deepcopy(data[key])
    return card


def project(name: str, receipts: list[dict]) -> list[dict]:
    if name == 'rail_news':
        card = _receipt_base('rail_news', receipts)
        receipt = receipts[0]
        data = receipt.get('data') or {}
        card.update(items=data.get('items', []), feeds=data.get('feeds', []),
                    keyword=data.get('keyword', ''), channel=data.get('channel', 'all'), limit=data.get('limit', 10),
                    partial=bool(data.get('partial')), total=receipt.get('total'), shown=receipt.get('shown'),
                    message=data.get('message') or receipt.get('error'), truncated=bool(receipt.get('truncated')))
        if card['partial'] and card['status'] == 'success':
            card['status'] = 'partial'
        return [card]
    if name == 'local_data_export':
        return [_data_export(receipt) for receipt in receipts]
    if name == 'photo_spot_search':
        return _photo_spots(receipts)
    if name == 'station_screen':
        return [_station_screen(receipts)]
    if name == 'rail_route_mileage':
        if receipts[0].get('query_context', {}).get('mode') == 'compare':
            return [_comparison(receipts[0])]
        return [_rail_route(receipts)]
    if name == 'train_code_lookup':
        receipt = receipts[0]
        data = receipt.get('data')
        if receipt.get('status') == 'error' or not isinstance(data, dict) or 'query' not in data:
            return [{'schema_version': 2, 'kind': 'error', 'status': 'failed', 'tool': name,
                     'message': receipt.get('error') or '新旧车次核验失败'}]
        return [{'schema_version': 2, 'kind': 'rail_code_alias', 'status': 'success' if receipt['status'] == 'ok' else 'empty',
                 'query': data['query'], 'ambiguous': data.get('ambiguous', False),
                 'items': deepcopy(data.get('exact_matches', [])), 'related_matches': deepcopy(data.get('related_matches', [])),
                 'sources': receipt.get('sources', []), 'note': data.get('note', '')}]
    good, errors = [], []
    for receipt in receipts:
        if receipt['status'] != 'error':
            item = deepcopy(receipt)
            # Older ticket tools signalled emptiness via ok=False and did not include a list.
            if item['tool'] == 'ticket.query' and item['status'] == 'empty':
                item['data'] = {**(item.get('data') or {}), 'trains': []}
            good.append(item)
        else:
            errors.append({**receipt, 'message': receipt.get('error') or '查询失败',
                           'train_code': receipt.get('query_context', {}).get('train'),
                           'date': receipt.get('query_context', {}).get('date')})
    cards = serialize_display_results(good, errors)
    if name == "ticket_query":
        from app.data.fare_analytics import compare_fare_cards
        compare_fare_cards(cards)
    if not cards and any(r['status'] == 'empty' for r in receipts):
        cards = [{'kind': 'empty', 'status': 'empty', 'tool': name,
                  'message': '；'.join(dict.fromkeys(r.get('error') or r.get('note') or '未查询到符合条件的记录' for r in receipts)), 'sources': list(dict.fromkeys(s for r in receipts for s in r.get('sources', [])))}]
    aliases = {}
    for receipt in receipts:
        data = receipt.get('data') or {}
        if isinstance(data, dict) and isinstance(data.get('reform_alias'), dict):
            alias = data['reform_alias']
            aliases[alias.get('new')] = alias
    def add_alias(card):
        if card.get('train_code') in aliases:
            card['reform_alias'] = deepcopy(aliases[card['train_code']])
        for child in card.get('items', []):
            add_alias(child)
    def retain_reference_failure(card):
        if card.get('kind') == 'train_schedule':
            for receipt in receipts:
                data = receipt.get('data') or {}
                if (isinstance(data, dict) and data.get('realtime_error')
                        and data.get('train_code') == card.get('train_code')
                        and receipt.get('query_date') == card.get('date')):
                    card['realtime_status'] = 'failed'
                    card['realtime_error'] = data['realtime_error']
                    card['note'] = receipt.get('note') or '实时查询未成功，保留图定参考资料。'
        for child in card.get('items', []):
            retain_reference_failure(child)
    for card in cards:
        add_alias(card)
        retain_reference_failure(card)
    return [_upgrade(card) for card in cards]
