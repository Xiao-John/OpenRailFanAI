"""Publish explicit railway numbers through source-derived receipts.

Model prose is not parsed into timetable or fare fields. Concrete time/fare
assertions are replaced as a whole with a receipt rendered from validated cards
and station-board rows, preserving train/date/station/action/seat associations.
This deliberately sacrifices prose variety for deterministic factual rendering.
It is not a proof of arbitrary non-numeric natural-language claims.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re

from app.rail_code.lexer import parse as tokenize
from app.repetition import cut

_CLOCK = re.compile(r'(?<!\d)(?:[01]?\d|2[0-3])[:：][0-5]\d(?!\d)|(?<!\d)(?:[01]?\d|2[0-3])点(?:[0-5]?\d分?|整)?')
_MONEY = re.compile(r'[¥￥]\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*元')
_DATE = re.compile(r'\d{4}[-/年]\d{1,2}[-/月]\d{1,2}|\d{1,2}月\d{1,2}日|今天|今日|今早|今晨|今晚|明天|明日|明早|明晚|昨[天日晚早]|后天|前天|当前')
_OPERATION = re.compile(r'发车|开车|出发|到达|抵达|经停|时刻|开行|停运|担当|交路|票价|余票|售罄|有票|无票|车站|大屏')
_EXAMPLE = re.compile(r'示例|例子|假设|举例|例如|比如')
_QUESTION = re.compile(r'^(?:请问|请提供|请确认|请补充|您要|你要|您是想|你是想|您问的是|你问的是)|[？?]$|(?:吗|么|呢)[。]?$|几点|哪天|多少钱|何时')
_GENERAL = re.compile(r'表示|定义|是指|单位|格式|举例|示例|只是例子|仅为例子')
_UNCERTAIN = re.compile(r'^(?:尚未|未能|无法|不能|请勿|不得|不应)|不代表|不能保证')
_STATE = re.compile(r'停运|晚点|正点|准点|售罄|有票|无票|担当')


def needs_receipt(text):
    """Recognize publication-sensitive assertions, never user intent or routing.

    Modality is local to a comma-separated clause. A question, disclaimer or
    conditional suffix cannot authorize an earlier declarative assertion.
    """
    for sentence in re.findall(r'[^。！？!?；;\n]+[。！？!?；;]?|[^。！？!?；;\n]+$', text):
        sentence = sentence.strip()
        example = bool(_EXAMPLE.search(sentence)) and not _DATE.search(sentence)
        context_codes = set()
        for clause in re.split(r'[，,]', sentence):
            clause = clause.strip()
            codes = set(tokenize(clause).codes)
            context_codes = codes or context_codes
            if example or _QUESTION.search(clause):
                continue
            times, amounts = bool(_CLOCK.search(clause)), bool(_MONEY.search(clause))
            dated = bool(_DATE.search(clause))
            operational = bool(_OPERATION.search(clause))
            # General explanations of notation/units do not assert a real service.
            if not context_codes and not dated and _GENERAL.search(clause):
                continue
            if (times or amounts) and (context_codes or dated or operational):
                return True
            if context_codes and (_STATE.search(clause) or (dated and operational)) and not _UNCERTAIN.search(clause):
                return True
    return False


def _amount(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
        return format(number, 'f') if number.is_finite() and number >= 0 else None
    except InvalidOperation:
        return None


def _valid(card):
    return card.get('status') in {'success', 'partial', 'ok'}


def summary(cards, observations=()):
    """Render identities and values together from already validated data only."""
    lines = []
    def add(card):
        kind = card.get('kind')
        if kind == 'train_schedule_batch':
            for item in card.get('items', []):
                add(item)
        elif kind == 'train_schedule' and _valid(card):
            prefix = f'{card.get("train_code") or "查询车次"}（{card.get("date") or "查询日期"}）'
            if card.get('time_basis') == 'stations_only':
                lines.append(prefix + '：仅取得经停站名，具体时刻未取得。')
                return
            parts = []
            for key, station_key, label in (('start_time','from_station','出发'), ('arrive_time','to_station','到达')):
                if card.get(key):
                    parts.append(f'{card.get(station_key) or ""} {card[key]} {label}')
            lines.append(prefix + '：' + (card.get('schedule_type') or '图定参考时刻') +
                         ('，' + '；'.join(parts) if parts else '') + '，经停信息见卡片。')
            if card.get('realtime_status') == 'failed':
                lines.append('本次实时查询未成功，以上保留内容为图定参考。')
        elif kind == 'ticket_fare' and _valid(card):
            prefix = f'{card.get("train_code") or "查询车次"}（{card.get("date") or "查询日期"}，{card.get("from_station") or ""}→{card.get("to_station") or ""}）'
            prices = []
            if card.get('fare_status', card.get('status')) in {'success','partial'}:
                for price in card.get('prices', []):
                    amount = _amount(price.get('amount'))
                    if amount is not None:
                        prices.append(f'{price.get("seat") or "席别"} {amount} 元')
            basis = '公布参考票价' if card.get('fare_basis') == 'published' else '查询执行票价'
            lines.append(prefix + ('：' + basis + '，' + '、'.join(prices) if prices else '：余票和票价状态见卡片。'))
        elif kind == 'emu_routing' and _valid(card):
            lines.append(f'{card.get("query") or "本次查询"}：已取得交路记录，记录日期和车组见卡片。')
        elif kind == 'raillog_summary' and _valid(card):
            lines.append('已取得本机已保存的旅行记录或统计，具体字段见运转本卡片；历史记录不表示当前运行状态。')
        elif kind == 'memory_candidates':
            lines.append('记忆候选已生成，字段见卡片，需由您确认后保存。')
        elif kind == 'memory_results':
            lines.append('相关记忆及来源见卡片；这些是个人背景，不代表当前运行事实。')
        elif kind == 'raillog_draft':
            lines.append('运转本草稿已生成，字段见卡片，需由您确认后保存。')
        elif kind == 'ocr_extract':
            lines.append('已从您提供的文字中提取候选实体，见识别卡片；候选尚需核对，不代表已验证的运行事实。')
        elif kind in {'spotting_window', 'transfer_plan', 'rail_route', 'station_screen'}:
            lines.append({'spotting_window': '拍车窗口', 'transfer_plan': '联程方案',
                          'rail_route': '线路路径', 'station_screen': '车站大屏'}[kind] +
                         '的已取得结果、缺失项及来源见卡片。')
        elif kind == 'rail_news':
            lines.append(card.get('message') or '铁路新闻及原文链接见卡片。')
        elif kind == 'rail_code_alias' and _valid(card):
            lines.append(f'{card.get("query") or "本次车次"}：新旧号候选及区间见对照卡片。')
        elif kind == 'photo_spots' and _valid(card):
            count = len(card.get('clean_spots') or []) or len(card.get('documents') or [])
            scope = card.get('scope') or '目标地点'
            lines.append(f'{scope}：已筛选 {count} 条拍车机位线索，详情见卡片。')
    for card in cards:
        add(card)
    # station.screen's actual normalized schema uses data.rows, train_date and
    # each row's train/depart_time/arrive_time. Render receipt rows alongside
    # the dedicated station_screen card for readable text-only delivery.
    for observation in observations:
        for receipt in observation.get('results', []) if isinstance(observation, dict) else []:
            if receipt.get('tool') != 'station.screen' or receipt.get('status') != 'ok':
                continue
            data = receipt.get('data') or {}
            station, day = data.get('station') or '查询车站', data.get('train_date') or '查询日期'
            lines.append(f'{station}（{day}）车站大屏，以下为计划时刻：')
            for row in data.get('rows', []):
                if not isinstance(row, dict) or not row.get('train'):
                    continue
                values = [f'{label} {row[key]}' for key, label in (('arrive_time','到达'),('depart_time','出发')) if row.get(key)]
                if values:
                    lines.append(f'{row["train"]}：' + '；'.join(values))
            if receipt.get('truncated'):
                lines.append(f'已展示 {receipt.get("shown", "部分")} 条，结果已截断。')
            lines.append('站台与运行状态以车站现场信息为准。')
    return '\n'.join(dict.fromkeys(lines)) or '本次尚未取得可支持具体运行事实或票价的有效记录，请补充查询条件或重新查询。'


def publish(text, cards, observations=()):
    text, repeated = cut(text)
    replaced = needs_receipt(text)
    if replaced:
        text = '具体运行事实与票价按本次工具结果展示。\n' + summary(cards, observations)
    return {'answer': text, 'degraded': replaced, 'repeated': repeated,
            'reason': 'structured_fact_projection' if replaced else None}
