"""Keep model prose and correct unsupported railway claims locally.

Use the original tool evidence for checks, independently of which cards the
assistant chooses to display. These checks cover explicit assertions only.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re

from app.dates import resolve_date
from app.rail_code.lexer import parse as tokenize
from app.repetition import cut
from app.ticket_copy import seat_label

_CLOCK = re.compile(r'(?<![a-zA-Z\d])(?:[01]?\d|2[0-3])[:：][0-5]\d(?!\d|[:：]\d\d)|(?<!\d)(?:[01]?\d|2[0-3])点(?:[0-5]?\d分?|整)?')
_MONEY = re.compile(r'[¥￥]\s*\d+(?:\.\d+)?|(?<!\d)\d+(?:\.\d+)?\s*元')
_DATE = re.compile(r'\d{4}[-/年]\d{1,2}[-/月]\d{1,2}|\d{1,2}月\d{1,2}日|今天|今日|今早|今晨|今晚|明天|明日|明早|明晚|昨[天日晚早]|后天|前天|当前')
_OPERATION = re.compile(r'发车|开车|出发|到达|抵达|经停|图定|时刻|票价|大屏')
_EXAMPLE = re.compile(r'示例|例子|假设|举例|例如|比如')
_QUESTION = re.compile(r'^(?:请问|请提供|请确认|请补充|您要|你要|您是想|你是想|您问的是|你问的是)|[？?]$|(?:吗|么|呢)[。]?$|几点|哪天|多少钱|何时')
_GENERAL = re.compile(r'表示|定义|是指|单位|格式|举例|示例|只是例子|仅为例子')
_UNCERTAIN = re.compile(r'^(?:尚未|未能|无法|不能|请勿|不得|不应)|不代表|不能保证')
_INVENTORY = re.compile(
    r'(?:剩余?|余票|余量|仅余|还有|尚有|余|有票|可售|可订|可购|候补|售罄|无票|有|[一二三]等座|商务座|硬座|软座|[软硬]卧|无座)'
    r'\s*(?:票|座位)?\s*[:：]?\s*[零〇一二两三四五六七八九十百千\d]+\s*(?:张|席|个座位)'
    r'|(?:[一二三]等座|商务座|硬座|软座|[软硬]卧|无座)\s*(?:[有无](?:票|座|$|[，。！？；])|售罄|候补|余票仅剩)'
    r'|(?:还有|尚有|有票|售罄|无票|仅剩)\s*(?:[一二三]等座|商务座|硬座|软座|[软硬]卧|无座)')
_DELAY = re.compile(r'(?:晚点|晚了|延误|迟到|实际(?:提前|晚到|晚开|早到|早开))'
                    r'(?:了|约|近|达|将近|超过|大约|[:：])*[零〇一二两三四五六七八九十百千半\d.]+(?:小时|分钟?|h|min)'
                    r'|(?:准点率|晚点率)\D{0,6}\d+(?:\.\d+)?%')
_SEAT = re.compile(r'[一二三]等座|商务座|特等座|硬座|软座|[软硬]卧|无座')
_EXPECTED = re.compile(r'^[-#>\d.]*(?:建议|预留|至少提前|最好提前|如果|假如|万一|即使|假设|一旦)|赶不上|赶得上')
_DIFFERENCE = re.compile(r'价差|差价|多付|多花|多出|省下|贵|便宜|相差|节省|合计|加(?:价|这|上|了)?\d')
_CLAUSE = re.compile(r'[^，,。！？!?；;\n]+[，,。！？!?；;]?|[，,。！？!?；;\n]')
_END = re.compile(r'[。！？!?；;\n]$')


def _evidence(cards):
    for card in cards:
        kind = card.get('kind')
        if kind == 'train_schedule_batch':
            yield from _evidence(card.get('items') or [])
        elif _valid(card) and kind in {'train_schedule', 'ticket_fare'}:
            yield card
        elif _valid(card) and kind == 'station_screen':
            for row in card.get('rows') or []:
                yield dict(kind=kind, train_code=row.get('train_code') or row.get('train'),
                           date=card.get('date'), from_station=card.get('station'),
                           to_station=card.get('station'), start_time=row.get('depart_time'),
                           arrive_time=row.get('arrive_time'))


def _clock(value):
    match = re.fullmatch(r'(\d{1,2})[:：点](\d{1,2})?[分整]?', str(value))
    if match:
        return int(match[1]) % 24, int(match[2] or 0)


def _is_constraint(clause, match):
    # Filter cutoffs describe the user's choice, not the timetable.
    prefix, suffix = clause[:match.start()], clause[match.end():]
    return (re.search(r'滑块|筛选|截止|设为|不早于|不晚于|至少到|最晚要|最早能|上限|下限|设好', prefix + suffix)
            or re.match(r'(?:以|之)?[前后]|截止|为界|起算|及以后|及以前', suffix))


def _matches_time(card, clause, times):
    if card.get('time_basis') == 'stations_only':
        return False
    # Keep station, action and time associated, including intermediate stops.
    points = [(card.get('from_station'), '开', card.get('start_time')),
              (card.get('to_station'), '到', card.get('arrive_time'))]
    for stop in card.get('stops') or []:
        points.extend([(stop.get('station'), '开', stop.get('start_time')),
                       (stop.get('station'), '到', stop.get('arrive_time'))])
    for match in times:
        start, end = match.span()
        # Bind each clock to its own table cell or enumerated stop.
        left = max(clause.rfind(sep, 0, start) for sep in '|、→') + 1
        right = min((clause.find(sep, end) for sep in '|、→' if sep in clause[end:]), default=len(clause))
        cell = clause[left:right]
        named = {name for name, _, _ in points if name and name in cell}
        if not named and re.search(r'(?:[在从至]|到(?!达))[\u4e00-\u9fff]{2,}(?=\d|发车|出发|开车)', cell):
            return False
        # Prefer the verb attached to this clock. A preceding arrival verb
        # may belong to the previous clock in a stop's arrival/departure pair.
        suffix = clause[end:right]
        prefix = clause[left:start]
        verb = re.match('到达?|抵达|开车?|出发|发车', suffix) or re.search('(?:到达?|抵达|开车?|出发|发车)(?:是|为)?$', prefix)
        action = None if not verb else '到' if verb[0].startswith(('到', '抵')) else '开'
        if not any(_clock(value) == _clock(match[0]) and (not named or name in named)
                   and (not action or direction == action) for name, direction, value in points):
            return False
    return True


def _matches_fare(card, clause, prices):
    if card.get('kind') != 'ticket_fare' or card.get('fare_status', card['status']) not in {'success', 'partial'}:
        return False
    for match in prices:
        seats = _SEAT.findall(clause[:match.start()])
        amount = Decimal(match[0].strip('¥￥元 '))
        if not any(_amount(p.get('amount')) is not None and Decimal(str(p['amount'])) == amount
                   and (not seats or seat_label(p.get('seat')) == seats[-1]) for p in card.get('prices') or []):
            return False
    return True


def _matches_inventory(card, clause):
    snapshot = card.get('availability') or {}
    if not snapshot.get('fetched_at') or snapshot.get('status') not in {'success', 'partial'}:
        return False
    quantities = re.findall(r'(\d+)(?:张|席|个座位)', clause)
    seats = _SEAT.findall(clause)
    if len(seats) != 1 or len(quantities) > 1:
        return False
    for row in snapshot.get('seats') or []:
        if row.get('seat') != seats[0]:
            continue
        if quantities:
            return str(row.get('availability')) == quantities[0] and row.get('status') == 'available'
        if re.search('无票|售罄|座无', clause):
            return row.get('status') == 'unavailable'
        if '候补' in clause:
            return row.get('status') == 'waitlist'
        return row.get('status') == 'available' and not re.search('张|席|个座位', clause)
    return False


def _unsupported(clause, codes, day, evidence, *, names_train):
    if _QUESTION.search(clause) or _UNCERTAIN.search(clause) or _EXPECTED.search(clause):
        return False
    if not day and (_EXAMPLE.search(clause) or (not codes and _GENERAL.search(clause))):
        return False
    # Relative differences between two timetables are not measured delays.
    if _DELAY.search(clause) and not re.search(r'相比|比[A-Za-z]\d', clause):
        return True
    if codes and re.search(r'已停运|停运了|已开行|(?:今天|明天|明日|今日)开行|(?:准点|正点)(?:到|发|开)|已晚点', clause):
        return True
    inventory = _INVENTORY.search(clause) or (codes and re.search(r'\d+张', clause))
    # A code in a previous clause can identify a train, but cannot turn
    # every subsequent clock (e.g. a meeting time) into a train time.
    times = ([m for m in _CLOCK.finditer(clause) if not _is_constraint(clause, m)]
             if names_train or _OPERATION.search(clause) else [])
    # Check direct fare quotes. A budget, an upgrade cost or the total for a
    # group is not a quote for a single ticket.
    prices = [m for m in _MONEY.finditer(clause) if (
        '票价' in clause or _SEAT.search(clause[:m.start()]) or names_train
    ) and not _DIFFERENCE.search(clause)]
    if not (times or prices or inventory):
        return False
    candidates = [c for c in evidence if (not codes or c.get('train_code') in codes)
                  and (not day or c.get('date') == day)]
    if inventory and not any(_matches_inventory(c, clause) for c in candidates):
        return True
    if times and re.search(r'实际|实到|实开', clause):
        return True
    # Multiple trains can be compared in one clause, e.g. "分别到达 14:35 / 14:39".
    if times and len(codes) != 1 and len(times) > 1:
        if not all(any(_matches_time(c, clause, [t]) for c in candidates) for t in times):
            return True
    elif times and not any(_matches_time(c, clause, times) for c in candidates):
        return True
    if prices and not any(_matches_fare(c, clause, prices) for c in candidates):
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
                        prices.append(f'{seat_label(price.get("seat") or "席别")} {amount} 元')
            availability = card.get('availability') or {}
            if availability.get('status') in {'success', 'partial'} and availability.get('fetched_at'):
                values = [f"{s['seat']} {s['availability']}" for s in availability.get('seats', [])
                          if s.get('status') in {'available','unavailable','waitlist'} and s.get('seat') and s.get('availability')]
                if values:
                    lines.append(f"{prefix}：余票快照（{availability['fetched_at']}）" + '、'.join(values))
            if card.get('comparison'):
                lines.append(card['comparison'])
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
            if receipt.get('tool') == 'train.delay_history':
                lines.append(receipt.get('text') or receipt.get('error') or '历史正晚点统计暂不可用。')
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


def publish(text, cards, observations=(), *, evidence_cards=None):
    text, repeated = cut(text)
    evidence = list(_evidence(cards if evidence_cards is None else evidence_cards))
    parts = []
    codes, day = (), None
    replaced = False
    for match in _CLAUSE.finditer(text):
        original = match[0]
        plain = re.sub(r'[*`_]', '', original)
        named = tokenize(plain).codes
        codes = named or codes
        # Keep adjacent numbers separate (G1 08:00, 2026-12-06 08:00).
        clause = re.sub(r'(?<!\d) | (?!\d)', '', ' '.join(plain.split()))
        date_match = _DATE.search(clause)
        if date_match:
            day = resolve_date(date_match[0])[0]
        if _unsupported(clause, codes, day, evidence, names_train=bool(named)):
            # Avoid inserting an entire timetable into the middle of a sentence.
            parts.append(None)
            replaced = True
        else:
            parts.append(original)
        if _END.search(original):
            codes, day = (), None
    if replaced:
        if any(part and part.strip() for part in parts):
            parts = [part if part is not None else '（这项数据未能核实）' for part in parts]
        else:
            parts = [summary(cards, observations)]
    return {'answer': ''.join(parts), 'degraded': replaced, 'repeated': repeated,
            'reason': 'structured_fact_projection' if replaced else None}
