"""Extract candidates from local OCR text without inventing railway identities."""
from __future__ import annotations
from app.prompts.descriptions import describe

from datetime import date
import re
from app.rail_code.lexer import parse, Status

SPECS = {'ocr_extract': {'label':'识车识票实体提取',
    'description':describe('ocr_extract'),
    'parameters': {'type':'object','properties':{'text':{'type':'string','minLength':1,'maxLength':60000}},
                   'required':['text'],'additionalProperties':False}}}
_EMU = re.compile(r'(?<![A-Za-z0-9])CRH?\d[A-Z0-9]*(?:[-－][A-Z0-9]+)*(?![A-Za-z0-9])', re.I)
_DAY = re.compile(r'(?<!\d)(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?!\d)')
_STATION = r'[\u3400-\u9fff·]{1,25}'
_ROUTE = re.compile(rf'(?P<from>{_STATION})\s*(?:→|->|至|到)\s*(?P<to>{_STATION})')
_LABEL = {k:re.compile(rf'(?:{label})\s*[:：]\s*({_STATION})') for k,label in
          [('from_station','出发站|发站|起站'), ('to_station','到达站|到站|终到站')]}


def normalize(name, args):
    return args


def extract(text):
    if not isinstance(text,str) or not text.strip() or len(text)>60000 or '\x00' in text:
        raise ValueError('识别文字须为1–60000字符有效文本')
    tokens = parse(text)
    train_codes = list(tokens.codes)
    units = list(dict.fromkeys(m.group().upper().replace('－','-') for m in _EMU.finditer(text)))
    days=[]
    for match in _DAY.finditer(text):
        try: day=date(*map(int,match.groups())).isoformat()
        except ValueError: continue
        if day not in days: days.append(day)
    routes=[]
    for match in _ROUTE.finditer(text):
        item={'from_station':match['from'].removesuffix('站'),'to_station':match['to'].removesuffix('站')}
        if item['from_station'] != item['to_station'] and item not in routes: routes.append(item)
    labeled={key: pattern.search(text) for key,pattern in _LABEL.items()}
    if all(labeled.values()):
        item={key:m[1].removesuffix('站') for key,m in labeled.items()}
        if item not in routes: routes.append(item)
    entities={'train_codes':train_codes[:50], 'emu_candidates':[{'value':u,'kind':'unit_candidate' if re.search(r'[-]\d{3,5}[A-Z]?$',u) else 'model_or_unit_candidate'} for u in units[:50]],
              'dates':days[:50], 'routes':routes[:20],
              'unknown_train_tokens':list(dict.fromkeys(t.normalized for t in tokens.tokens if t.status is Status.UNKNOWN_PREFIX))[:20]}
    actions=[]
    for code in train_codes[:10]:
        actions.extend([{'label':f'核验 {code} 新旧号','tool':'train_code_lookup','arguments':{'q':code}},
                        {'label':f'查 {code} 时刻','tool':'train_schedule','arguments':{'train':code,**({'date':days[0]} if len(days)==1 else {})}}])
    for unit in units[:10]:
        if not re.search(r'-\d{3,5}[A-Z]?$', unit):
            continue
        actions.append({'label':'查车组交路','tool':'emu_routing','arguments':{'emu_no':unit}})
    if len(train_codes)==1 and len(days)==1 and len(routes)==1:
        actions.append({'label':'生成运转本确认草稿','tool':'raillog_propose_entry',
                        'arguments':{'date':days[0],'train_code':train_codes[0],**routes[0]}})
    total=len(train_codes)+len(units)+len(days)+len(routes)
    return {'schema_version':2,'kind':'ocr_extract','status':'success' if total else 'empty',
            'text_preview':text[:2048], 'entities':entities, 'actions':actions,
            'truncated':len(text)>2048 or len(train_codes)>50 or len(units)>50 or len(days)>50 or len(routes)>20,
            'note':'OCR结果为待核实候选。请检查原图；区间、日期和车组身份不自动确认。',
            'sources':['local_ocr_text']}


async def execute(name, args, *, user_context=None):
    card=extract(args['text'])
    status='ok' if card['status']=='success' else 'empty'
    return {'status':status, 'summary':'已提取识别候选，请核对后选择操作。' if status=='ok' else '未识别出明确铁路实体，请补充文字或更清晰图片。',
            'sources':card['sources'],'cards':[card],'observation':{'status':status,'entities':card['entities'],'note':card['note']}}


def ui_context(card):
    """Compact, explicitly untrusted handoff to the railway Agent, without raw text."""
    import json
    from app.ui_context import UIContext
    payload = {'entities': {key: list(values) for key, values in card['entities'].items()},
               'actions': list(card['actions']), 'note': card['note'], 'truncated': card['truncated']}
    value = {'source_page': 'ocr_extract', 'summary': '本地 OCR 铁路实体候选，请核对后查询。', 'payload': payload}
    while len(json.dumps(value, ensure_ascii=False).encode('utf-8')) > 16000:
        lists = [payload['actions'], *payload['entities'].values()]
        largest = max(lists, key=lambda items: len(json.dumps(items, ensure_ascii=False).encode('utf-8')))
        if not largest:
            raise ValueError('OCR 候选上下文过大')
        largest.pop()
        payload['truncated'] = True
    return UIContext.parse_obj(value).dict()
