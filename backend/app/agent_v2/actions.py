"""Validated card actions use the same tools without a model round trip."""
from __future__ import annotations

import re

from .tools import validate


def news_command(message: str) -> dict | None:
    """Only a standalone command bypasses the model. Leave prose and questions to it."""
    match = re.fullmatch(r'铁路新闻(?:[：:][ \t]*([^\r\n]{1,40}))?', message.strip())
    if not match:
        return None
    keyword = (match[1] or '').strip()
    return {'kind': 'rail_news', **({'keyword': keyword} if keyword else {})}


def resolve(action: dict) -> list[dict]:
    if not isinstance(action, dict):
        raise ValueError('卡片操作参数无效')
    if 'tool' in action:
        if set(action) - {'tool', 'arguments', 'label', 'kind'} or action.get('kind') not in {None, 'capability'}:
            raise ValueError('能力操作参数无效')
        name = action['tool']
        if not isinstance(name, str):
            raise ValueError('能力名称应为字符串')
        return [{'name': name, 'arguments': validate(name, action.get('arguments', {}))}]
    kind = action.get('kind')
    allowed = {'rail_news': {'kind', 'keyword', 'channel', 'limit', 'refresh'},
               'train_schedule': {'kind', 'train', 'train_code', 'date'},
               'train_schedule_batch': {'kind', 'trains', 'date'},
               'emu_routing': {'kind', 'query', 'query_kind', 'train', 'emu_no', 'date', 'recent'},
               'ticket_fare': {'kind', 'train', 'train_code', 'date', 'from_station', 'to_station', 'operation', 'fare_basis'},
               'ticket_query': {'kind', 'train', 'train_code', 'date', 'from_station', 'to_station', 'operation', 'fare_basis'},
               'station_screen': {'kind', 'station', 'date', 'window_start', 'window_end', 'direction', 'after_time', 'before_time', 'train_type', 'limit', 'align_now', 'include_route'},
               'rail_route': {'kind', 'from_station', 'to_station', 'via_stations', 'mode', 'line_name', 'line'}}
    if not isinstance(kind, str) or kind not in allowed or set(action) - allowed[kind]:
        raise ValueError('不支持的卡片操作')
    if kind == 'train_schedule' and 'train' in action and 'train_code' in action:
        raise ValueError('请只提供一个车次字段')
    if action.get('query_kind') not in {None, 'train', 'emu'}:
        raise ValueError('不支持的交路查询类型')
    args = {k: v for k, v in action.items() if k != 'kind' and v is not None}
    if kind == 'emu_routing' and 'date' in action and action['date'] is None:
        args.setdefault('recent', True)
    name = kind
    if kind == 'train_schedule_batch':
        name = 'train_schedule'
    elif kind in {'ticket_fare', 'ticket_query'}:
        name = 'ticket_query'
        if 'train_code' in args:
            if 'train' in args and args['train'] != args['train_code']:
                raise ValueError('车次字段不一致')
            args['train'] = args.pop('train_code')
        args.setdefault('operation', 'availability')
        args['refresh'] = True
    elif kind == 'rail_route':
        name = 'rail_route_mileage'
    elif kind == 'train_schedule':
        if 'train_code' in args:
            args['train'] = args.pop('train_code')
    elif kind == 'emu_routing':
        query = args.pop('query', None)
        query_kind = args.pop('query_kind', None)
        if query is not None:
            if not isinstance(query, str):
                raise ValueError('query 应为字符串')
            field = 'emu_no' if query_kind == 'emu' or query.upper().startswith(('CRH', 'CR')) else 'train'
            args[field] = query
    return [{'name': name, 'arguments': validate(name, args)}]
