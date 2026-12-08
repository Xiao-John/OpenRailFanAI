"""Local memory retrieval and proposals; confirmation belongs to the UI."""
from app.prompts.descriptions import describe
import asyncio
from app.raillog.context import current_session
from .store import get_store


def obj(properties, required=()):
    return {'type':'object','properties':properties,'required':list(required),'additionalProperties':False}


FIELDS = {
    'kind':{'type':'string','enum':['preference','profile','plan','note']},
    'text':{'type':'string','minLength':1,'maxLength':2100},
    'tags':{'type':'array','maxItems':16,'items':{'type':'string','minLength':1,'maxLength':40}},
    'scope':{'type':'string','enum':['global','session']},
    'valid_from':{'type':['string','null'],'maxLength':64},
    'expires_at':{'type':['string','null'],'maxLength':64},
    'semantic_key':{'type':['string','null'],'maxLength':100},
    'archived':{'type':'boolean'},
}
SPECS = {
    'memory_search':{'label':'检索个人记忆','description':describe('memory_search'),
        'parameters':obj({'query':{'type':'string','maxLength':4000},'limit':{'type':'integer','minimum':1,'maximum':8},
                          'char_budget':{'type':'integer','minimum':1,'maximum':4000}},['query'])},
    'memory_propose':{'label':'拟定个人记忆','description':describe('memory_propose'),
        'parameters':obj({'operation':{'type':'string','enum':['create','update','delete','archive']},
                          'record_id':{'type':'string','maxLength':128},'expected_revision':{'type':'integer','minimum':1},
                          'fields':obj(FIELDS)})},
    'memory_session_search': {'label': '搜索历史会话', 'description': describe('memory_session_search'),
        'parameters': obj({'query': {'type': 'string', 'minLength': 1, 'maxLength': 500},
                           'limit': {'type': 'integer', 'minimum': 1, 'maximum': 5}}, ['query'])},
    'memory_session_read': {'label': '读取原始会话', 'description': describe('memory_session_read'),
        'parameters': obj({'session_id': {'type': 'string', 'minLength': 1, 'maxLength': 128},
                           'offset': {'type': 'integer', 'minimum': 0}, 'char_offset': {'type': 'integer', 'minimum': 0},
                           'limit': {'type': 'integer', 'minimum': 1, 'maximum': 12},
                           'char_budget': {'type': 'integer', 'minimum': 500, 'maximum': 12000}}, ['session_id'])},
}


def normalize(name, args):
    args=dict(args)
    if name=='memory_search':
        args.setdefault('limit',8);args.setdefault('char_budget',4000)
    elif name=='memory_propose':
        args.setdefault('operation','create');args.setdefault('fields',{})
        if args['operation']!='create' and not args.get('record_id'):
            raise ValueError('需要指定记忆记录 ID')
        if args['operation']!='create' and (type(args.get('expected_revision')) is not int or args['expected_revision']<1):
            raise ValueError('需要提供当前记忆记录修订号 expected_revision')
    elif name == 'memory_session_search':
        args.setdefault('limit', 5)
    elif name == 'memory_session_read':
        args.setdefault('offset', 0); args.setdefault('char_offset', 0)
        args.setdefault('limit', 8); args.setdefault('char_budget', 8000)
    else:
        raise ValueError('记忆能力不存在')
    return args


async def execute(name, arguments, *, user_context=None):
    args=normalize(name,arguments)
    session=current_session()
    from .context import excluded_ids
    excluded = excluded_ids()
    if name in ('memory_session_search', 'memory_session_read'):
        def read_session():
            state = get_store().settings()
            if not state['enabled'] or not state['cross_session_enabled']:
                raise ValueError('请先开启跨对话记忆和跨对话访问')
            from . import sessions
            return sessions.search(**args, current_session=session) if name.endswith('search') else sessions.read(**args)
        data, revision = await asyncio.to_thread(read_session)
        refs = [r['session_id'] for r in data.get('sessions', [])] if name.endswith('search') else [data['session_id']]
        return {'status': 'ok' if refs else 'empty', 'summary': f'找到 {len(refs)} 个相关会话。' if name.endswith('search') else f"已读取原始会话的 {len(data['messages'])} 条消息片段。",
                'sources': ['local:session:' + ref for ref in refs], 'cards': [], 'observation': data,
                '_session_revision': revision, '_session_refs': refs}
    if name == "memory_propose" and args.get("record_id") in excluded:
        raise ValueError("本轮已排除此记忆，请通过记忆管理界面操作")
    def run():
        store=get_store()
        state=store.settings()
        if not state['enabled']:
            raise ValueError('个人记忆已关闭，请在设置中明确开启后使用')
        if name=='memory_search':
            return store.retrieve(**args,session_id=session,exclude_ids=excluded)
        fields=dict(args.pop('fields'))
        if args['operation'] in {'create','update'}:
            fields['source']='agent_proposal'
        if fields.get('scope')=='session':
            fields['session_id']=session
        return store.propose(session_id=session,fields=fields,require_enabled=True,store_revision=state["revision"],**args)
    result=await asyncio.to_thread(run)
    proposal=name=='memory_propose'
    empty=not proposal and not result['records']
    return {'status':'empty' if empty else 'ok',
            'summary':'已生成记忆草稿，请核对并确认。' if proposal else f"找到 {len(result['records'])} 条相关记忆。",
            'sources':['local:memory'],
            'cards':[{'schema_version':2,'kind':'memory_candidates' if proposal else 'memory_results',
                      'status':'pending_confirmation' if proposal else 'empty' if empty else 'success','data':result}],
            'observation':result}
