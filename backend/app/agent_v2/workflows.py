"""Bounded composite railway workflows shared by Agent and direct workbench calls."""
from __future__ import annotations
from app.prompts.descriptions import describe

import asyncio
from contextvars import ContextVar
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
import re

from app.dates import railway_today, resolve_date
from app.rail_code import parse, routing_supported

_ZONE = timezone(timedelta(hours=8))
_TIMEOUT = 90
_CHILDREN = ContextVar('workflow_children', default=None)
_CALL_GATE = ContextVar('workflow_call_gate', default=None)
_TEXT = {'type':'string','minLength':1,'maxLength':120}
_DAY = {**_TEXT, 'description':'铁路业务日期 YYYY-MM-DD 或今天/明天'}
_LIMIT = {'type':'integer','minimum':1,'maximum':20}

def _schema(properties, required):
    return {'type':'object','properties':properties,'required':required,'additionalProperties':False}

SPECS = {
    'build_spotting_window': {
        'label':'拍车时段参考',
        'description':describe('build_spotting_window'),
        'parameters':_schema({'station_or_spot':_TEXT, 'station':{**_TEXT,'description':'用户明确给出的机位参考车站；不会据地标猜站'},
            'date':_DAY,'start_time':_TEXT,'end_time':_TEXT,'limit':_LIMIT,
            'filter':_schema({'train_kind':{**_TEXT,'enum':['all','emu','conventional']},'model':_TEXT},[])},
            ['station_or_spot','date','start_time','end_time'])},
    'plan_rail_transfer': {
        'label':'铁路联程规划',
        'description':describe('plan_rail_transfer'),
        'parameters':_schema({'origin':_TEXT,'destination':_TEXT,'date':_DAY,'via_station':_TEXT,
            'via_departure_station':{**_TEXT,'description':'跨站换乘时用户明确给出的第二段出发站'},
            'min_transfer_min':{'type':'integer','minimum':0,'maximum':1440},
            'prefer_tier':_TEXT,'prefer_emu':{'type':'boolean'},'limit':_LIMIT}, ['origin','destination','date'])},
}


def _clock(value):
    if not isinstance(value,str) or not re.fullmatch(r'\d{2}:\d{2}',value):
        raise ValueError('时刻须为有效 HH:MM')
    try:
        return time.fromisoformat(value)
    except ValueError:
        raise ValueError('时刻须为有效 HH:MM') from None


def normalize(name, args):
    args = dict(args)
    day, recognized = resolve_date(args.get('date'))
    if not day or not recognized:
        raise ValueError('请提供明确有效的业务日期')
    args['date'] = day
    args.setdefault('limit',10)
    if name == 'build_spotting_window':
        _clock(args['start_time']); _clock(args['end_time'])
        if args['start_time'] == args['end_time']:
            raise ValueError('开始和结束时刻相同，请明确拍车时段')
        args.setdefault('filter',{})
        args['filter'].setdefault('train_kind','all')
    elif name == 'plan_rail_transfer':
        if args['origin'] == args['destination']:
            raise ValueError('出发站和到达站应不同')
        if args.get('via_departure_station') and not args.get('via_station'):
            raise ValueError('跨站换乘需要同时提供 via_station')
        if args.get('via_station') in {args['origin'],args['destination']}:
            raise ValueError('换乘站应位于出发站和到达站之间')
        args.setdefault('min_transfer_min',20)
    else:
        raise ValueError('未知复合工具')
    return args


def _sources(results):
    return list(dict.fromkeys(source for result in results for source in result.get('sources',[])))


def _receipts(result, tool=None):
    values = result.get('observation',{}).get('results',[])
    return [r for r in values if isinstance(r,dict) and (tool is None or r.get('tool') == tool)]


async def _call(name,args):
    from app.agent_v2 import tools
    async def invoke():
        try:
            return await tools.execute(name,args,user_context=None)
        except asyncio.CancelledError:
            raise
        except Exception:
            return {'status':'error','summary':'单项查询失败','sources':[],'cards':[],'observation':{'results':[]}}
    gate = _CALL_GATE.get()
    if gate is None:
        result = await invoke()
    else:
        async with gate:
            result = await invoke()
    records = _CHILDREN.get()
    if records is not None:
        records.append({'tool':name,'arguments':dict(args), **result})
    return result


async def _parallel(coroutines):
    tasks = [asyncio.create_task(coro) for coro in coroutines]
    try:
        return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done(): task.cancel()
        if tasks: await asyncio.gather(*tasks,return_exceptions=True)


def _result(name,args,status,items,notes,*,coverage=None,extra=None):
    children = _CHILDREN.get() or []
    sources = _sources(children)
    kind = 'spotting_window' if name == 'build_spotting_window' else 'transfer_plan'
    card = {'schema_version':2,'kind':kind,'status':status,'query':dict(args),'date':args['date'],
            'items':items,'sources':sources,'notes':notes,'coverage':coverage or {}, **(extra or {})}
    summary = ('请补充确认查询条件。' if status == 'clarification' else
               f'已整理 {len(items)} 项参考结果。' if items else '本次未取得可用结果。')
    return {'status':'ok' if status in {'success','partial'} else 'error' if status == 'failed' else 'empty',
            'summary':summary + (' ' + notes[0] if notes else ''), 'sources':sources,'cards':[card],
            'observation':{'status':status,'card':card,'steps':[{
                'tool':c['tool'],'status':c.get('status'),'summary':c.get('summary'),'sources':c.get('sources',[])} for c in children]}}


def _exact_station(result, query):
    exact = {}
    for receipt in _receipts(result,'station.lookup'):
        if receipt.get('status') != 'ok': continue
        for row in (receipt.get('data') or {}).get('stations',[]):
            if not isinstance(row,dict): continue
            if str(row.get('name','')).removesuffix('站') == query.removesuffix('站') or str(row.get('code','')).upper() == query.upper():
                exact[row.get('code') or row.get('name')] = row
    return next(iter(exact.values())) if len(exact) == 1 else None


def _meta(code, day):
    values = parse(str(code or ''),day)
    return values[0] if values else None


async def _spotting(args):
    name = 'build_spotting_window'
    location = args['station_or_spot']
    requested_station = args.get('station') or location
    lookup, photos = await _parallel([
        _call('station_lookup',{'name':requested_station,'limit':20}),
        _call('photo_spot_search',{'location':location,'limit':3})])
    station = _exact_station(lookup,requested_station)
    photo_docs = [doc for r in _receipts(photos,'photo.spot') if r.get('status') == 'ok'
                  for doc in (r.get('data') or {}).get('spot_docs',[])]
    if station is None:
        return _result(name,args,'clarification',[],['机位资料没有可确认的车站映射，请明确提供参考车站；未估算机位过车时刻。'],
                       coverage={'station_mapping':'unresolved'}, extra={'spot_docs':photo_docs,'station':None})
    start = datetime.combine(date.fromisoformat(args['date']),_clock(args['start_time']),_ZONE)
    end = datetime.combine(start.date(),_clock(args['end_time']),_ZONE)
    if end < start: end += timedelta(days=1)
    boards = []
    for offset in range((end.date()-start.date()).days+1):
        day = start.date()+timedelta(days=offset)
        for direction in ('departure','arrival'):
            boards.append(_call('station_screen',{'station':station['name'],'date':day.isoformat(),
                'direction':direction,'align_now':False,'include_route':False,'limit':100}))
    results = await _parallel(boards)
    items, identities, incomplete = [],set(),False
    for result in results:
        if result.get('status') == 'error': incomplete=True
        for receipt in _receipts(result,'station.screen'):
            if receipt.get('status') != 'ok': continue
            data = receipt.get('data') or {}
            day = data.get('train_date')
            if not day or data.get('station') != station['name']:
                incomplete=True; continue
            incomplete |= bool(receipt.get('truncated'))
            action = data.get('direction')
            key = 'depart_time' if action == 'departure' else 'arrive_time'
            for row in data.get('rows',[]):
                code, clock = row.get('train'),row.get(key)
                if not code or not clock: continue
                try: at = datetime.combine(date.fromisoformat(day),_clock(clock),_ZONE)
                except ValueError: incomplete=True; continue
                if not start <= at < end: continue
                identity = (code,day,clock,action)
                if identity in identities: continue
                identities.add(identity)
                meta = _meta(code,day)
                wanted = args['filter']['train_kind']
                if wanted != 'all' and (meta is None or bool(meta['is_emu']) != (wanted == 'emu')): continue
                items.append({'train_code':code,'train_meta':meta,'date':day,'station':station['name'],
                    'station_time':clock,'station_datetime':at.isoformat(),'station_time_kind':action,
                    'time_basis':'station_planned','spot_pass_time':None,'direction':row.get('direction'),
                    'rolling_stock':row.get('rolling_stock') or None,'rolling_stock_own':row.get('rolling_stock_own') or None,
                    'emu_records':[],'aliases':[],'sources':receipt.get('sources',[]),'fetched_at':receipt.get('fetched_at') or None})
    items.sort(key=lambda item:(item['station_datetime'],item['train_code'],item['station_time_kind']))
    before_limit = len(items)
    # Enrichment is limited to the candidates we can expose; every omitted scope
    # is described in coverage rather than masquerading as an exhaustive search.
    items = items[:args['limit']]
    unique = list(dict.fromkeys((i['train_code'],i['date']) for i in items))
    async def enrich(code,day):
        aliases = await _call('train_code_lookup',{'q':code,'date':day})
        routing = None
        if date.fromisoformat(day) <= railway_today() and routing_supported(code,day):
            routing = await _call('emu_routing',{'train':code,'date':day,'recent':False,'limit':20})
        return code,day,aliases,routing
    for code,day,aliases,routing in await _parallel([enrich(*key) for key in unique]):
        matches = [m for r in _receipts(aliases,'train_code_lookup') if r.get('status') == 'ok'
                   for m in (r.get('data') or {}).get('exact_matches',[])]
        records = [r for receipt in _receipts(routing or {},'emu.routing') if receipt.get('status') == 'ok'
                   for r in (receipt.get('data') or {}).get('records',[]) if r.get('train_code') == code and r.get('date') == day]
        if aliases.get('status') == 'error' or routing and routing.get('status') == 'error': incomplete=True
        for item in items:
            if (item['train_code'],item['date']) == (code,day):
                item['aliases'],item['emu_records'] = matches,records
                item['sources'] = list(dict.fromkeys(item['sources'] + _sources([aliases]+([routing] if routing else []))))
    model = args['filter'].get('model')
    unknown_model = 0
    if model:
        filtered=[]
        for item in items:
            actual = [item['rolling_stock'],item['rolling_stock_own']] + [r.get('emu_no_display') or r.get('emu_no') for r in item['emu_records']]
            known = [str(v).upper().replace('-','') for v in actual if v]
            unknown_model += not bool(known)
            if any(model.upper().replace('-','') in value for value in known): filtered.append(item)
        items=filtered
    partial = incomplete or before_limit > args['limit'] or unknown_model > 0
    status = 'partial' if partial and items else 'success' if items else 'failed' if any(r.get('status')=='error' for r in results) else 'partial' if partial else 'empty'
    return _result(name,args,status,items,['所列为参考车站计划到发时刻，机位经过时刻未知。',
        '交路仅附本次日期已有记录，未来日期不查询交路。'],
        coverage={'board_candidates':before_limit,'displayed':len(items),'limit':args['limit'],'truncated':before_limit>args['limit'],
                  'partial':partial,'unknown_model_count':unknown_model,'model_filter_scope':'已展示上限内候选的车底与同日交路字段','station_mapping':'explicit_station' if args.get('station') else 'exact_station'},
        extra={'station':station['name'],'spot_docs':photo_docs,'start_datetime':start.isoformat(),'end_datetime':end.isoformat()})


def _duration(value):
    match = re.fullmatch(r'(\d{1,3}):([0-5]\d)',str(value or ''))
    if match: return int(match[1])*60+int(match[2])
    match = re.fullmatch(r'(?:(\d+)天)?(?:(\d+)小时)?(?:(\d+)分(?:钟)?)?',str(value or ''))
    return sum(int(v or 0)*unit for v,unit in zip(match.groups(),(1440,60,1))) if match and any(match.groups()) else None


def _decimal(value):
    if value is None or isinstance(value,bool): return None
    try:
        number=Decimal(str(value))
        return number if number.is_finite() and number >= 0 else None
    except InvalidOperation: return None


def _legs(result,origin,destination,day,args):
    legs=[]; rejected=0
    for card in result.get('cards',[]):
        if card.get('kind')!='ticket_fare' or card.get('status') not in {'success','partial'}: continue
        if (card.get('date'),card.get('from_station'),card.get('to_station')) != (day,origin,destination):
            rejected+=1; continue
        availability=card.get('availability') or {}
        if availability.get('status') not in {'success','partial'}:
            rejected+=1; continue
        try:
            departure=datetime.combine(date.fromisoformat(day),_clock(card.get('start_time')),_ZONE)
            duration=_duration(card.get('duration'))
            if duration is None or duration <= 0: raise ValueError()
            arrival=departure+timedelta(minutes=duration)
            if arrival.time()!=_clock(card.get('arrive_time')): raise ValueError()
        except (ValueError,TypeError):
            rejected+=1; continue
        code=card.get('train_code')
        if not code: rejected+=1; continue
        meta=_meta(code,day)
        if args.get('prefer_tier') and (not meta or meta.get('tier') != args['prefer_tier']): continue
        if 'prefer_emu' in args and (not meta or meta.get('is_emu') != args['prefer_emu']): continue
        fares=[]
        if card.get('fare_status',card.get('status')) in {'success','partial'}:
            for price in card.get('prices',[]):
                amount=_decimal(price.get('amount'))
                if amount is not None: fares.append((amount,price.get('seat')))
        cheapest=min(fares,key=lambda p:p[0]) if fares else None
        legs.append({'train_code':code,'train_meta':meta,'from_station':origin,'to_station':destination,
            'departure_datetime':departure.isoformat(),'arrival_datetime':arrival.isoformat(),'date':day,
            'start_time':card['start_time'],'arrive_time':card['arrive_time'],'duration_min':duration,
            'arrival_day_offset':(arrival.date()-departure.date()).days,
            'availability':availability,'reference_price':str(cheapest[0]) if cheapest else None,
            'price_seat':cheapest[1] if cheapest else None,'fare_basis':card.get('fare_basis') or 'executed',
            'mileage_km':None,'sources':card.get('sources',[]),'fetched_at':card.get('fetched_at'),
            'refresh_action':{'kind':'ticket_fare','from_station':origin,'to_station':destination,'date':day,'train':code},
            'raillog_action':{'tool':'raillog_propose_entry','arguments':{
                'operation':'create','date':day,'train_code':code,'from_station':origin,'to_station':destination},
                'label':'生成运转记录草稿'}})
    return legs,rejected


def _itinerary(legs,transfer=None):
    departure=datetime.fromisoformat(legs[0]['departure_datetime'])
    arrival=datetime.fromisoformat(legs[-1]['arrival_datetime'])
    amounts=[_decimal(leg['reference_price']) for leg in legs]
    return {'legs':legs,'transfer':transfer,'total_duration_min':int((arrival-departure).total_seconds()//60),
        'total_mileage_km':None,'reference_total_price':str(sum(amounts,Decimal(0))) if all(a is not None for a in amounts) else None,
        'price_basis':'各段最低已返回席别金额之和；实际购票价格以提交时为准',
        'sources':_sources(legs)}


async def _transfer(args):
    name='plan_rail_transfer'; origin=args['origin']; destination=args['destination']; day=args['date']
    via=args.get('via_station'); board=args.get('via_departure_station') or via
    requested=list(dict.fromkeys([origin,destination]+([via,board] if via else [])))
    resolved=await _parallel([_call('station_lookup',{'name':station,'limit':20}) for station in requested])
    mapping={query:_exact_station(result,query) for query,result in zip(requested,resolved)}
    if any(value is None for value in mapping.values()):
        return _result(name,args,'clarification',[],['请提供能精确对应的铁路车站名；城市或相近候选不能自动选站。'],coverage={'search_scope':'unresolved_station'})
    origin=mapping[origin]['name'];destination=mapping[destination]['name']
    if via: via=mapping[via]['name'];board=mapping[board]['name']
    async def tickets(start,end,service_day):
        return await _call('ticket_query',{'from_station':start,'to_station':end,'date':service_day,'operation':'both','fare_basis':'executed','limit':30})
    first_result=await tickets(origin,via or destination,day)
    first,rejected=_legs(first_result,origin,via or destination,day,args)
    truncated=any(r.get('truncated') for r in _receipts(first_result))
    plans=[]; errors=first_result.get('status')=='error'; second_days=[]
    if not via:
        plans=[_itinerary([leg]) for leg in first]
    elif first:
        # Search only the actual arrival calendar days and the following day;
        # never manufacture a connection date from a clock comparison alone.
        second_days=sorted({(datetime.fromisoformat(leg['arrival_datetime']).date()+timedelta(days=offset)).isoformat()
                            for leg in first for offset in (0,1)})
        if len(second_days)>4:
            second_days=second_days[:4];truncated=True
        second_results=await _parallel([tickets(board,destination,d) for d in second_days])
        second=[]
        for queried_day,result in zip(second_days,second_results):
            rows,bad=_legs(result,board,destination,queried_day,args)
            second.extend(rows);rejected+=bad;errors|=result.get('status')=='error'
            truncated|=any(r.get('truncated') for r in _receipts(result))
        for left in first:
            arrival=datetime.fromisoformat(left['arrival_datetime'])
            for right in second:
                if left['train_code']==right['train_code']: continue
                minutes=int((datetime.fromisoformat(right['departure_datetime'])-arrival).total_seconds()//60)
                if not args['min_transfer_min']<=minutes<=1440: continue
                cross=via!=board
                warnings=(['换乘间隔少于20分钟。'] if minutes<20 else []) + (['跨站移动耗时未知，请自行核实能否赶上。'] if cross else [])
                plans.append(_itinerary([left,right],{'arrival_station':via,'departure_station':board,
                    'interval_min':minutes,'cross_station':cross,'station_transfer_travel_min':None,
                    'risk':bool(warnings),'warnings':warnings}))
    plans.sort(key=lambda p:(p['total_duration_min'],p['legs'][0]['departure_datetime']))
    count=len(plans);plans=plans[:args['limit']]
    missing_prices=sum(leg['reference_price'] is None for plan in plans for leg in plan['legs'])
    partial=errors or truncated or rejected>0 or count>len(plans) or missing_prices>0
    status='partial' if plans and partial else 'success' if plans else 'partial' if errors and first else 'failed' if errors else 'partial' if partial else 'empty'
    return _result(name,args,status,plans,['方案来自本次实际查询的票务记录，时刻为计划时刻。',
        '未指定换乘站时仅列直达候选；指定换乘站时搜索该站两段组合，非全国最优路径搜索。',
        '里程未查询时为null；任一段票价缺失则总价为null。'],
        coverage={'search_scope':'specified_transfer' if via else 'direct_only','via_station':via,'via_departure_station':board,
            'second_leg_dates':second_days,'max_transfer_min':1440,'candidates':count,'displayed':len(plans),
            'rejected_incomplete_rows':rejected,'unknown_price_legs':missing_prices,'truncated':truncated or count>len(plans),'partial':partial,
            'preferences_applied':{k:args[k] for k in ('prefer_tier','prefer_emu') if k in args}},
        extra={'partial_legs':first if errors and not plans else []})


async def execute(name,args,*,user_context=None):
    """Public zero-model entry; callers share identical validation and limits."""
    from app.agent_v2 import tools
    # Public direct callers receive the same schema validation as Agent dispatch.
    args=normalize(name,tools._check(args,SPECS[name]['parameters'],name))
    if user_context is not None:
        context=user_context if isinstance(user_context,str) else str(user_context)
        required=('origin','destination','via_station','via_departure_station') if name=='plan_rail_transfer' else ('station_or_spot','station')
        if any(args.get(key) and args[key].removesuffix('站') not in context for key in required):
            return _result(name,args,'clarification',[],['地点需要由用户明确给出，请补充确认。'])
    token=_CHILDREN.set([])
    gate_token=_CALL_GATE.set(asyncio.Semaphore(4))
    try:
        with tools.execution_scope():
            try:
                async with asyncio.timeout(_TIMEOUT):
                    return await (_spotting(args) if name=='build_spotting_window' else _transfer(args))
            except TimeoutError:
                partial_cards=[card for child in _CHILDREN.get() for card in child.get('cards',[])]
                result=_result(name,args,'partial' if partial_cards else 'failed',[],
                    ['复合查询已达到时限；保留已完成的单项结果，尚未形成完整方案。'],coverage={'timed_out':True})
                result['cards'].extend(partial_cards)
                result['observation']['partial_results']=[child.get('observation') for child in _CHILDREN.get()]
                return result
    finally:
        _CALL_GATE.reset(gate_token)
        _CHILDREN.reset(token)
