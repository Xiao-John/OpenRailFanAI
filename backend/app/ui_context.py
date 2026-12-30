"""Bounded, untrusted page snapshots shared by chat and native OCR handoff."""
from __future__ import annotations

from app.prompts import load_text
import json
from typing import Literal, get_args
from pydantic import BaseModel, Field, root_validator

Page = Literal[
    'station_screen', 'rail_route', 'rail_code_lookup', 'raillog', 'photo_spot',
    'ocr_extract', 'spotting_window', 'transfer_plan', 'favorites', 'rail_news',
    'train_schedule', 'ticket_query', 'emu_routing', 'photo_spot_search',
    'rail_knowledge_lookup', 'data_export', 'delay_history',
]
PAGES = get_args(Page)


class UIContext(BaseModel):
    source_page: Page
    summary: str = Field('', max_length=1000)
    payload: dict = Field(default_factory=dict)

    class Config:
        extra = 'forbid'

    @root_validator(pre=True)
    def bounded_json(cls, value):
        try:
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
        except (ValueError, TypeError, RecursionError):
            raise ValueError('页面上下文必须为有效 JSON') from None
        if len(encoded) > 16384:
            raise ValueError('页面上下文不能超过 16 KiB')
        def check(item, depth=0):
            if depth > 10:
                raise ValueError('页面上下文嵌套过深')
            if isinstance(item, dict):
                for key, child in item.items():
                    if str(key).lower().replace('-', '').replace('_', '') in {'apikey', 'authorization', 'accesstoken', 'password'}:
                        raise ValueError('页面上下文不能包含凭据字段')
                    check(child, depth+1)
            elif isinstance(item, list):
                for child in item:
                    check(child, depth+1)
        check(value)
        return value


def context_message(value):
    if value is None:
        return ''
    context = value if isinstance(value, UIContext) else UIContext.parse_obj(value)
    return (load_text('context/ui.md') + '\n'
            + json.dumps(context.dict(), ensure_ascii=False, separators=(',', ':')))
