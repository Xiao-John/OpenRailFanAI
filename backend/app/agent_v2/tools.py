"""Public tools backed by the shared data-source implementations."""
from __future__ import annotations

from app.prompts.descriptions import describe
import asyncio
from copy import deepcopy
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import asdict
import json
import importlib
import math
from typing import Any

from app.dates import resolve_date, railway_today
from app.data.rail_graph import MAX_VIA_STATIONS
from app.tools.base import ToolResult
from app.query_cache import QueryCache, query_scope
from app.tools.ticket_snapshot import request_scope
from . import projection

LABELS = {
    'train_code_lookup': '新旧车次核验', 'train_schedule': '12306 时刻表',
    'ticket_query': '12306 余票与票价', 'emu_routing': '动车组交路查询',
    'station_screen': '12306 车站大屏', 'station_lookup': '车站与电报码查询',
    'rail_route_mileage': '铁路径路与里程', 'photo_spot_search': '拍车机位检索',
    'rail_news': '铁路新闻', 'train_delay_history': '历史正晚点',
    'rail_knowledge_lookup': '铁路知识与黑话词典', 'local_data_export': '本地数据筛选导出',
    'web_search': '公开资料检索',
}

_DESCRIPTIONS = {name: describe(name) for name in LABELS}


def text(description: str = '', **kw) -> dict:
    return {'type': 'string', 'minLength': 1, 'maxLength': 500, 'description': description, **kw}


_DAY = text('业务日期，支持 YYYY-MM-DD 或今天/明天；未给出时使用铁路业务今天')
_LIMIT = {'type': 'integer', 'minimum': 1, 'maximum': 100}
_OD = {'from_station': text('用户明确给出的乘车出发站'), 'to_station': text('用户明确给出的乘车到达站')}
_SPECS = {
    'train_code_lookup': ({'q': text('车次号或区间关键词'), 'date': _DAY}, ['q']),
    'train_schedule': ({'train': text('单一完整车次号'), 'trains': {'type': 'array', 'items': text(), 'minItems': 1, 'maxItems': 10}, 'date': _DAY, **_OD, 'include_reference': {'type': 'boolean'}}, []),
    'ticket_query': ({**_OD, 'train': text('可选车次过滤'), 'date': _DAY,
        'operation': text(enum=['availability', 'fare', 'both']), 'refresh': {'type': 'boolean', 'description': '强制刷新本次余票快照'}, 'fare_basis': text(enum=['executed', 'published']),
        'after_time': text('发车时间下界 HH:MM'), 'before_time': text('发车时间上界 HH:MM'),
        'seat': text('席别，例如 second_class'), 'train_type': text('车次前缀过滤'), 'limit': _LIMIT}, ['from_station', 'to_station']),
    'emu_routing': ({'train': text('车次号，与 emu_no 二选一'), 'emu_no': text('车组号或车型系列，与 train 二选一'),
        'date': _DAY, 'recent': {'type': 'boolean'}, 'limit': _LIMIT}, []),
    'station_screen': ({'station': text('车站名或电报码'), 'date': _DAY, 'direction': text(enum=['departure', 'arrival', 'all']),
        'after_time': text('时刻下界 HH:MM'), 'before_time': text('时刻上界 HH:MM'),
        'window_start': text('窗口起始 HH:MM，与after_time等价'), 'window_end': text('窗口结束 HH:MM，与before_time等价'), 'train_type': text('车次前缀过滤'),
        'align_now': {'type': 'boolean'}, 'include_route': {'type': 'boolean'}, 'limit': _LIMIT}, ['station']),
    'station_lookup': ({'name': text('车站名、拼音或电报码'), 'limit': _LIMIT}, ['name']),
    'train_delay_history': ({'train': text('车次号'), 'station': text('车站名或电报码'),
                             'top': {'type': 'integer', 'minimum': 1, 'maximum': 30}}, []),
    'rail_news': ({'channel': text(enum=['all', 'report', 'notice']),
                   'keyword': text('标题关键词', maxLength=40), 'refresh': {'type': 'boolean'},
                   'limit': {'type': 'integer', 'minimum': 1, 'maximum': 20}}, []),
    'rail_route_mileage': ({'mode': text(enum=['shortest', 'designated', 'compare', 'high_speed_shortest', 'designated_line']), **_OD,
        'via_stations': {'type': 'array', 'minItems': 1, 'maxItems': MAX_VIA_STATIONS,
                         'items': text('经由车站名', maxLength=64),
                         'description': 'shortest 或 compare，按给定顺序经过用户明确要求的车站，仅查本地轨网'},
        'line': text('指定线路名称，兼容字段'), 'line_name': text('指定线路名称')}, []),
    'photo_spot_search': ({'location': text('车站或地点范围'), 'line': text('可选线路或拍摄目标'), 'limit': _LIMIT}, ['location']),
    'rail_knowledge_lookup': ({'query': text('关键词、外号或铁路术语'), 'category': text(enum=['emu_nickname', 'loco_nickname', 'bureau_depot', 'railfan_slang', 'rail_basics', 'rail_meme']), 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 15}}, ['query']),
    'local_data_export': ({
        'dataset': text('数据集名称', enum=['emu_archive', 'station_profile', 'photo_spot_clean', 'rail_lore', 'line_station', 'line_master', 'g_stop', 'g_trip']),
        'keyword': text('全局模糊搜索关键词'),
        'filters': {'type': 'object', 'description': '按字段筛选（逗号分隔支持多值或匹配，如 {"bureau":"上海","model":"CR400BF"}）', 'additionalProperties': {'type': 'string', 'maxLength': 200}},
        'columns': {'type': 'array', 'items': text('导出列名'), 'maxItems': 20},
        'sort_by': text('排序列名'),
        'sort_dir': text(enum=['asc', 'desc']),
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 10000},
        'format': text(enum=['csv', 'json', 'jsonl']),
    }, ['dataset']),
    'web_search': ({'query': text('公开资料搜索词'), 'url': text('抓取完整公开网页URL', maxLength=2000),
        'freshness': text(enum=['day', 'week', 'month']), 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 10}}, []),
}
_SCHEMAS = {name: {'type': 'object', 'properties': props, 'required': required, 'additionalProperties': False}
            for name, (props, required) in _SPECS.items()}
_CACHE = QueryCache('agent_v2.tools')
_GATE = ContextVar('agent_v2_data_gate', default=None)


@contextmanager
def execution_scope():
    if _GATE.get() is not None:
        yield
        return
    token = _GATE.set(asyncio.Semaphore(4))
    try:
        yield
    finally:
        _GATE.reset(token)


_EXTENSIONS = {}
_EXTENSION_MODULES = ('app.agent_v2.workflows', 'app.raillog.capabilities', 'app.ocr_extract', 'app.memory_v2.capabilities')


def _load_extensions():
    for path in _EXTENSION_MODULES:
        try:
            module = importlib.import_module(path)
        except ModuleNotFoundError as exc:
            if exc.name == path or path.startswith(exc.name + '.'):
                continue
            raise
        for name, spec in module.SPECS.items():
            if name in _SCHEMAS and name not in _EXTENSIONS:
                raise ValueError('重复能力名称')
            _SCHEMAS[name] = spec['parameters']
            LABELS[name] = spec['label']
            _DESCRIPTIONS[name] = spec['description']
            _EXTENSIONS[name] = module


def schemas() -> list[dict]:
    _load_extensions()
    return [{'type': 'function', 'function': {'name': name, 'description': _DESCRIPTIONS[name], 'parameters': deepcopy(schema)}}
            for name, schema in _SCHEMAS.items()]


def _check(value: Any, schema: dict, path: str) -> Any:
    kind = schema.get('type', 'object')
    if isinstance(kind, list):
        for option in kind:
            try:
                return _check(value, {**schema, 'type': option}, path)
            except ValueError:
                pass
        raise ValueError(f'{path} 参数类型无效')
    valid = {'object': isinstance(value, dict), 'string': isinstance(value, str),
             'integer': isinstance(value, int) and not isinstance(value, bool),
             'number': isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value),
             'null': value is None, 'boolean': isinstance(value, bool), 'array': isinstance(value, list)}.get(kind, False)
    if not valid:
        raise ValueError(f'{path} 参数类型应为 {kind}')
    if kind == 'object':
        props = schema.get('properties', {})
        unknown = set(value) - set(props)
        if unknown and schema.get('additionalProperties', False) is False:
            raise ValueError(f'{path} 包含未知参数')
        if len(value) > schema.get('maxProperties', 64):
            raise ValueError(f'{path} 字段过多')
        for key in schema.get('required', []):
            if key not in value:
                raise ValueError(f'缺少参数：{key}')
        return {k: _check(v, props.get(k, schema.get('additionalProperties')), k)
                if isinstance(props.get(k, schema.get('additionalProperties')), dict) else v for k, v in value.items()}
    if kind == 'string':
        value = value.strip()
        if not schema.get('minLength', 0) <= len(value) <= schema.get('maxLength', 500):
            raise ValueError(f'{path} 为空或过长')
    if kind in {'integer', 'number'} and not schema.get('minimum', -float('inf')) <= value <= schema.get('maximum', float('inf')):
        raise ValueError(f'{path} 超出允许范围')
    if kind == 'array':
        if not schema.get('minItems', 0) <= len(value) <= schema.get('maxItems', 100):
            raise ValueError(f'{path} 数量超出允许范围')
        value = [_check(v, schema['items'], path) for v in value]
    if 'enum' in schema and value not in schema['enum']:
        raise ValueError(f'{path} 不支持该值')
    return value


def validate(name: str, arguments: dict) -> dict:
    _load_extensions()
    if name not in _SCHEMAS:
        raise ValueError('未知工具')
    args = _check(arguments, _SCHEMAS[name], name)
    if name in _EXTENSIONS:
        normalize = getattr(_EXTENSIONS[name], 'normalize', None)
        return normalize(name, args) if normalize else args
    if name == 'station_screen':
        for public, legacy in [('window_start', 'after_time'), ('window_end', 'before_time')]:
            if public in args:
                if legacy in args and args[legacy] != args[public]:
                    raise ValueError(f'{public} 与 {legacy} 不一致')
                args[legacy] = args.pop(public)
    if name == 'rail_route_mileage':
        args['mode'] = {'shortest': 'high_speed_shortest', 'designated': 'designated_line'}.get(args.get('mode', 'shortest'), args.get('mode', 'shortest'))
        if 'line_name' in args:
            if 'line' in args and args['line'] != args['line_name']:
                raise ValueError('line 与 line_name 不一致')
            args['line'] = args.pop('line_name')
    if 'date' in _SCHEMAS[name]['properties']:
        raw = args.get('date')
        day, recognized = resolve_date(raw)
        if raw and not recognized:
            raise ValueError('无法识别业务日期，请提供 YYYY-MM-DD')
        args['date'] = day or railway_today().isoformat()
    if name == 'train_delay_history' and args.get('station') and args.get('train'):
        raise ValueError('请分别查询车次或车站的历史统计')
    if name == 'train_schedule':
        args.setdefault('include_reference', True)
        if bool(args.get('from_station')) != bool(args.get('to_station')):
            raise ValueError('区间查询需要同时提供出发站和到达站')
        if bool(args.get('train')) == bool(args.get('trains')):
            raise ValueError('请提供 train 或 trains 中的一项')
        if 'trains' in args:
            args['trains'] = list(dict.fromkeys(t.upper() for t in args['trains']))
    if name == 'emu_routing' and bool(args.get('train')) == bool(args.get('emu_no')):
        raise ValueError('请提供 train 或 emu_no 中的一项')
    if name == 'web_search' and bool(args.get('query')) == bool(args.get('url')):
        raise ValueError('请提供 query 或 url 中的一项')
    if name == 'rail_route_mileage':
        if args['mode'] == 'compare':
            if not all(args.get(k) for k in _OD) or not (args.get('via_stations') or args.get('line')):
                raise ValueError('径路对比需要起终点，以及经由站或指定线路')
            if args['from_station'] == args['to_station'] or any(len(args.get(k, '')) > 64 for k in (*_OD, 'line')):
                raise ValueError('请核对起终点和线路名，名称最长 64 个字')
        if args['mode'] == 'high_speed_shortest' and not all(args.get(k) for k in _OD):
            raise ValueError('最短径路查询需要出发站和到达站')
        if args['mode'] == 'high_speed_shortest' and args.get('line'):
            raise ValueError('指定线路名时请选择指定线路模式')
        if args['mode'] == 'designated_line' and args.get('via_stations'):
            raise ValueError('指定线路模式不支持经由站')
        if args['mode'] == 'designated_line' and not args.get('line'):
            raise ValueError('指定线路查询需要 line')
        if bool(args.get('from_station')) != bool(args.get('to_station')):
            raise ValueError('区间查询需要同时提供出发站和到达站')
        if args.get('from_station'):
            points = [args['from_station'], *args.get('via_stations', []), args['to_station']]
            if any(a == b for a, b in zip(points, points[1:])):
                raise ValueError('相邻站点不能相同')
    if name == 'ticket_query':
        args.setdefault('operation', 'both')
        args.setdefault('refresh', False)
        args.setdefault('fare_basis', 'executed')
        args.setdefault('limit', 10)
    if name == 'emu_routing':
        args.setdefault('recent', False)
        args.setdefault('limit', 20)
        if args.get('emu_no'):
            args['emu_no'] = args['emu_no'].replace('-', '').replace(' ', '').upper()
    if name == 'train_code_lookup':
        args['q'] = args['q'].upper()
    if name == 'web_search' and 'query' in args:
        args.setdefault('limit', 5)
    if name == 'photo_spot_search':
        args.setdefault('limit', 3)
    if name == 'rail_news':
        args.setdefault('channel', 'all')
        args.setdefault('limit', 10)
    if name == 'rail_knowledge_lookup':
        args.setdefault('limit', 6)
    if name == 'local_data_export':
        args.setdefault('format', 'csv')
        args.setdefault('limit', 500)
    if name in {'station_screen', 'station_lookup'}:
        from app.config import get_settings
        field = 'station_screen_limit' if name == 'station_screen' else 'station_list_limit'
        args.setdefault('limit', max(1, min(100, getattr(get_settings(), field))))
    if name == 'station_screen':
        args.setdefault('direction', 'all')
        args.setdefault('align_now', True)
        args.setdefault('include_route', False)
    for key in ('after_time', 'before_time'):
        if key in args:
            if key == 'before_time' and args[key] == '24:00':
                continue
            from datetime import datetime
            try:
                parsed_time = datetime.strptime(args[key], '%H:%M')
            except ValueError:
                raise ValueError(f'{key} 应为有效 HH:MM') from None
            args[key] = parsed_time.strftime('%H:%M')
    if args.get('after_time') and args.get('before_time') and args['after_time'] >= args['before_time']:
        raise ValueError('时间窗口结束须晚于起始；跨日请分日期查询')
    for key in ('train',):
        if key in args:
            args[key] = args[key].upper()
    from app.rail_code import is_train_code
    for train in args.get('trains', []) or ([args['train']] if args.get('train') else []):
        if not is_train_code(train, args.get('date')):
            raise ValueError('请提供完整且可识别的车次号')
    return args


def result_status(result: ToolResult) -> str:
    if result.status in {'ok', 'empty', 'error'}:
        return result.status
    data = result.data if isinstance(result.data, dict) else {}
    if data.get('availability_status') == 'empty' or data.get('status') in {'empty', 'not_found'}:
        return 'empty'
    if not result.ok:
        return 'error'
    if result.shown == 0 or result.total == 0:
        return 'empty'
    if any(key in data and data[key] == [] for key in ('trains', 'records', 'spots', 'matches')):
        return 'empty'
    return 'ok'


async def _invoke(name: str, args: dict) -> ToolResult:
    # The registry supplies implementations only; its legacy alias rewrites are bypassed.
    from app.tools.registry import get
    tool = get(name)
    if tool is None or not tool.enabled:
        return ToolResult(ok=False, status='error', error='数据工具尚未启用')
    return await tool.invoke(args)


async def _receipt(name: str, args: dict) -> dict:
    from app.tools.ticket_snapshot import retain_scope
    async def fetch():
        try:
            async with retain_scope():
                gate = _GATE.get()
                if gate is None:
                    return await _invoke(name, args)
                async with gate:
                    return await _invoke(name, args)
        except Exception:
            return ToolResult(ok=False, status='error', error='数据查询失败，请稍后重试')
    ttl = 0 if args.get('refresh') else {'train.schedule': 30, 'ticket.query': 15}.get(name, 0)
    key = (query_scope(), name, json.dumps(args, ensure_ascii=False, sort_keys=True))
    result = await _CACHE.get(key, fetch, ttl=ttl, reusable=lambda r: result_status(r) != 'error')
    payload = asdict(result)
    payload.update(tool=name, status=result_status(result), query_context=args, query_date=args.get('date'))
    data = payload.get('data') or {}
    if name == 'train.schedule' and isinstance(data, dict) and data.get('realtime_error'):
        reference = data.get('reference') if isinstance(data.get('reference'), dict) else {}
        if not (data.get('stops') or data.get('routes') or reference.get('stops')):
            payload.update(ok=False, status='error', error=data['realtime_error'])
    return payload


def _provenance(args: dict, context) -> None:
    if context is None:
        return  # Verified structured card actions carry their own explicit interval.
    if isinstance(context, str):
        text_value = context
    else:
        text_value = '\n'.join(item if isinstance(item, str) else str(item.get('content', ''))
                               for item in context if isinstance(item, (str, dict)))
    for key in _OD:
        value = args[key]
        variants = {value, value.removesuffix('站')}
        if not any(v and v in text_value for v in variants):
            raise ValueError('乘车区间尚未由用户明确提供，请补充出发站和到达站')


async def _lookup(q, day):
    from app.rail_code.lookup import lookup
    gate = _GATE.get()
    if gate is None:
        return await lookup(q, day)
    async with gate:
        return await lookup(q, day)


async def _execute(name: str, args: dict, user_context) -> list[dict]:
    if name == 'train_code_lookup':
        data = await _lookup(args['q'], args['date'])
        sources = list(dict.fromkeys(m.get('source', '') for m in data.get('exact_matches', []) if m.get('source')))
        return [{'tool': name, 'status': 'ok' if data.get('exact_matches') or data.get('related_matches') else 'empty',
                 'data': data, 'sources': sources, 'text': data.get('note', ''), 'query_context': args}]
    if name == 'train_schedule':
        trains = args.get('trains') or [args['train']]
        # Bound child calls too; runtime has its own cap on public operations.
        gate = asyncio.Semaphore(4)
        async def run(train):
            async with gate:
                return await _receipt('train.schedule', {'train': train, 'date': args['date'],
                    'include_reference': args['include_reference'],
                    **({'from': args['from_station'], 'to': args['to_station']} if args.get('from_station') else {})})
        tasks = [asyncio.create_task(run(train)) for train in trains]
        try:
            return await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                if not task.done(): task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    if name == 'ticket_query':
        _provenance(args, user_context)
        operation = args.get('operation', 'both')
        clean = {k: v for k, v in args.items() if k != 'operation'}
        # One shared snapshot scope avoids fetching different sale rows for fare and availability.
        from app.tools.ticket_snapshot import retain_scope, force_refresh
        async with retain_scope():
            with force_refresh() if args.get('refresh') else nullcontext():
                names = (['ticket.query', 'ticket.price'] if operation == 'both' else
                         ['ticket.query'] if operation == 'availability' else ['ticket.price'])
                # Children inherit the same snapshot and refresh identity. QueryCache
                # coalesces concurrent raw-row reads; each receipt still uses _GATE.
                tasks = [asyncio.create_task(_receipt(target, clean)) for target in names]
                try:
                    return await asyncio.gather(*tasks)
                finally:
                    for task in tasks:
                        if not task.done(): task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
    target = {'emu_routing': 'emu.routing', 'station_screen': 'station.screen', 'station_lookup': 'station.lookup',
              'photo_spot_search': 'photo.spot', 'rail_knowledge_lookup': 'rail.lore',
              'train_delay_history': 'train.delay_history', 'rail_news': 'rail.news', 'local_data_export': 'data.export'}.get(name)
    if name == 'station_screen' and args['direction'] == 'all':
        return await asyncio.gather(*(_receipt('station.screen', {**args, 'direction': direction, '_requested_direction': 'all'})
                                      for direction in ('departure', 'arrival')))
    if name == 'rail_route_mileage':
        target = {'high_speed_shortest': 'rail.line', 'designated_line': 'rail.line_stations',
                  'compare': 'rail.compare'}[args['mode']]
    if name == 'web_search':
        target = 'web.fetch' if 'url' in args else 'web.search'
    return [await _receipt(target, args)]


@request_scope
async def execute(name: str, arguments: dict, *, user_context=None) -> dict:
    try:
        args = validate(name, arguments)
        if name in _EXTENSIONS:
            return await _EXTENSIONS[name].execute(name, args, user_context=user_context)
        receipts = await _execute(name, args, user_context)
    except ValueError as exc:
        return failure(str(exc), name)
    except Exception:
        return failure('工具暂时不可用，请稍后重试', name)
    # Failed old-code requests expose evidence for an explicit next lookup, never substitute a number.
    if name in {'train_schedule', 'ticket_query'}:
        for receipt in receipts:
            train = receipt.get('query_context', {}).get('train')
            if train and receipt['status'] in {'empty', 'error'}:
                try:
                    aliases = await _lookup(train, receipt['query_context'].get('date'))
                except Exception:
                    aliases = {}
                if aliases.get('exact_matches'):
                    receipt['alias_candidates'] = aliases['exact_matches']
    statuses = [r['status'] for r in receipts]
    status = 'ok' if 'ok' in statuses else 'error' if 'error' in statuses else 'empty'
    cards = projection.project(name, receipts)
    if name == 'ticket_query':
        for receipt in receipts:
            if receipt['tool'] == 'ticket.price':
                receipt['comparisons'] = [{k: card.get(k) for k in
                    ('train_code', 'date', 'from_station', 'to_station', 'duration', 'comparison')}
                    for card in cards if card.get('comparison')]
    if name == 'rail_route_mileage':
        # The coordinates belong to the card. Sending the polyline to the model
        # a second time can crowd actual station and mileage evidence out of context.
        for receipt in receipts:
            data = receipt.get('data')
            if isinstance(data, dict):
                data.pop('geometry', None)
                if args.get('mode') == 'compare':
                    # Feed the model the distances and station order. Keep track
                    # samples and segment detail exclusively on the interactive card.
                    data['options'] = [
                        {**{k: v for k, v in option.items() if k not in {'geometry', 'overlay', 'route', 'stations'}},
                         'stations': [row['station'] for row in option.get('route', [])]}
                        for option in data.get('options', [])
                    ]
    sources = list(dict.fromkeys(s for r in receipts for s in r.get('sources', [])))
    summaries = [r.get('error') or r.get('note') or r.get('text') or r['status'] for r in receipts]
    summary = '；'.join(dict.fromkeys(s.splitlines()[0] for s in summaries if s))[:500]
    if name == 'train_delay_history':
        summary = receipts[0].get('text') or summary
    if name == 'rail_news' and status == 'ok' and receipts[0].get('total') is not None:
        summary = f"近 30 天匹配 {receipts[0]['total']} 条，按发布日期排序"
    partial = len(set(statuses)) > 1 or any(card.get('partial') for card in cards)
    return {'status': status, 'summary': summary, 'sources': sources, 'cards': cards,
            'observation': {'status': status, 'partial': partial, 'results': receipts}}


def failure(message: str, tool: str = '') -> dict:
    card = {'schema_version': 2, 'kind': 'error', 'status': 'failed', 'tool': tool, 'message': message}
    return {'status': 'error', 'summary': message, 'sources': [], 'cards': [card],
            'observation': {'status': 'error', 'error': message}}
