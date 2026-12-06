"""One lexical parser plus date-aware business metadata."""
from __future__ import annotations

from app.rail_code.lexer import parse as tokenize, Status, Version
from app.rail_code.taxonomy import classify, service_day, current_rules


def parse(text: str, service_date=None) -> list[dict]:
    day = service_day(service_date)
    # Preserve old and new identifiers for lookup, including historical queries.
    result = tokenize(text, version=Version.REFORM_2026)
    output = []
    for token in result.tokens:
        if token.status is not Status.CANDIDATE:
            continue
        meta = classify(token.normalized, token.prefix, day)
        meta['domain'] = ('passenger_candidate' if not token.prefix and len(token.number) <= 4
                          else token.domain.value)
        rules = current_rules()
        if token.prefix in rules['legacy_prefixes'] and token.prefix not in rules['prefixes'] and len(token.number) <= 4:
            meta['domain'] = 'passenger_candidate'
        if day < rules['phase1_date'] and token.prefix and token.prefix not in rules['legacy_prefixes']:
            meta.update(domain='unknown', is_emu=False, routing_supported=False)
        if token.leading_zero:
            meta.update(is_emu=False, routing_supported=False)
        if token.normalized not in {item['code'] for item in output}:
            output.append(meta)
    return output


def is_train_code(value, service_date=None) -> bool:
    if not isinstance(value, str):
        return False
    value = value.strip().upper()
    return any(item['code'] == value for item in parse(value, service_date))


def is_emu_train_code(value, service_date=None) -> bool:
    return any(item['code'] == str(value).strip().upper() and item['is_emu']
               for item in parse(str(value or ''), service_date))


def routing_supported(value, service_date=None) -> bool:
    return any(item['code'] == str(value).strip().upper() and item['routing_supported']
               for item in parse(str(value or ''), service_date))


def is_passenger_code(value, service_date=None) -> bool:
    """Passenger API admission is stricter than lexical identifier recognition."""
    return any(item['code'] == str(value).strip().upper() and item['domain'] == 'passenger_candidate'
               for item in parse(str(value or ''), service_date))
