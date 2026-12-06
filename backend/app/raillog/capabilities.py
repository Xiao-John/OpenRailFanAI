"""RailLog domain capabilities. There is deliberately no agent confirm tool."""
from app.prompts.descriptions import describe
import asyncio
from .context import current_session
from .store import get_store, validate_fields, ENTRY_FIELDS, FAVORITE_FIELDS, OPERATIONS


def obj(properties, required=()):
    return {'type': 'object', 'properties': properties, 'required': list(required), 'additionalProperties': False}


text = {'type': 'string'}
SPECS = {
    'raillog_query': {'label': '查阅旅行记录与收藏', 'description': describe('raillog_query'),
                     'parameters': obj({'collection': {'type': 'string', 'enum': ['entries', 'favorites']}, **{k: text for k in ('filter_date', 'filter_train', 'filter_station', 'filter_emu')}, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100}, 'offset': {'type': 'integer', 'minimum': 0}})},
    'raillog_stats': {'label': '统计旅行记录', 'description': describe('raillog_stats'),
                     'parameters': obj({'group_by': {'type': 'string', 'enum': ['year', 'emu_model', 'station', 'line']}})},
    'raillog_propose_entry': {'label': '拟定旅行记录或收藏', 'description': describe('raillog_propose_entry'),
                            'parameters': obj({'operation': {'type': 'string', 'enum': list(OPERATIONS)}, 'entry_id': text,
                                               **{k: text for k in (ENTRY_FIELDS | FAVORITE_FIELDS) - {'mileage_km'}},
                                               'mileage_km': {'type': ['string', 'number', 'null']}})},
}


def normalize(name, args):
    args = dict(args)
    if name == 'raillog_propose_entry':
        operation = args.get('operation', 'create')
        if operation not in OPERATIONS:
            raise ValueError('操作不受支持')
        favorite = operation.startswith('favorite_')
        fields = {k: v for k, v in args.items() if k not in ('operation', 'entry_id')}
        validate_fields(fields, favorite, partial=operation not in ('create', 'favorite_add'))
        if operation not in ('create', 'favorite_add') and not args.get('entry_id'):
            raise ValueError('请指定要修改或删除的记录 ID')
    return args


async def execute(name, arguments, *, session_id=None, user_context=None):
    args = normalize(name, arguments)
    store = await asyncio.to_thread(get_store)
    if name == 'raillog_query':
        result = await asyncio.to_thread(store.query, **args)
        summary = f"已找到 {result['total']} 条本机已保存记录。"
        kind = 'raillog_summary'
    elif name == 'raillog_stats':
        result = await asyncio.to_thread(store.stats, **args)
        summary = f"已记录 {result['trip_count']} 次旅行，已知里程 {result['mileage_km']} 公里；{result['mileage_missing_count']} 条记录缺少里程。"
        kind = 'raillog_summary'
    elif name == 'raillog_propose_entry':
        operation = args.pop('operation', 'create')
        entry_id = args.pop('entry_id', None)
        result = await asyncio.to_thread(store.propose, session_id or current_session(), operation, entry_id, args)
        summary = '已生成草稿，请检查字段并确认后保存。'
        kind = 'raillog_draft'
    else:
        raise ValueError('RailLog 能力不存在')
    return {'status': 'ok', 'summary': summary, 'sources': ['local:raillog'],
            'cards': [{'schema_version': 2, 'kind': kind, 'status': 'pending_confirmation' if kind == 'raillog_draft' else 'success', 'data': result}], 'observation': result}
