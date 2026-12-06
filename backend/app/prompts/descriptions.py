"""Tool guidance lives in the prompt bundle; schemas and enforcement stay in code."""
from functools import lru_cache
import json
from . import load_text


@lru_cache(maxsize=1)
def _catalog():
    value = json.loads(load_text('tools/catalog.json'))
    if not isinstance(value, dict) or any(not isinstance(k,str) or not isinstance(v,str) or not v.strip() for k,v in value.items()):
        raise ValueError('工具提示词目录格式无效')
    return value


def describe(name):
    try:
        return _catalog()[name]
    except KeyError:
        raise ValueError('工具缺少对应提示词说明') from None
