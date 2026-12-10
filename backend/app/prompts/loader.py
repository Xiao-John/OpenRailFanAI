"""Packaged UTF-8 prompts: explicit resources, strict templates, static-only caching."""
from functools import lru_cache
from hashlib import sha256
from importlib import resources
from string import Template

VERSION = '2.0.0'
REVISION = 10
MAIN_ORDER = tuple('main/' + name + '.md' for name in (
    'identity', 'conversation', 'tools', 'railway_facts', 'rail_lore', 'memory', 'boundaries', 'examples'))
# Resource paths and template variables are developer-owned. Never enumerate a
# filesystem directory or allow a profile to choose a prompt resource.
ALLOWED_RESOURCES = {name: frozenset() for name in MAIN_ORDER}
ALLOWED_RESOURCES.update({name: frozenset() for name in (
    'auxiliary/documents.md', 'auxiliary/memory_summary.md', 'auxiliary/conversation_title.md', 'auxiliary/auto_memory.md',
    'context/memory.md', 'context/ui.md', 'protocol/json_tools.md', 'tools/catalog.json', 'personality.md')})


@lru_cache(maxsize=64)
def load_text(name: str) -> str:
    if name not in ALLOWED_RESOURCES:
        raise ValueError(f'Unknown prompt resource: {name}')
    try:
        text = resources.files('app.prompts').joinpath(name).read_text(encoding='utf-8').strip()
    except (FileNotFoundError, UnicodeError) as exc:
        raise ValueError(f'Unreadable prompt resource: {name}') from exc
    if not text:
        raise ValueError(f'Empty prompt resource: {name}')
    template = Template(text)
    if not template.is_valid():
        raise ValueError(f'Invalid template syntax: {name}')
    unknown = set(template.get_identifiers()) - ALLOWED_RESOURCES[name]
    if unknown:
        raise ValueError(f'Unknown template variables in {name}: {sorted(unknown)}')
    return text


def render(resource: str, **variables) -> str:
    text = load_text(resource)
    required = set(Template(text).get_identifiers())
    if set(variables) != required:
        raise ValueError(f'Template variables mismatch for {resource}: expected {sorted(required)}')
    # substitute is a single pass: values containing template syntax stay data.
    return Template(text).substitute(variables)


def build_main() -> str:
    return '\n\n'.join(load_text(name) for name in MAIN_ORDER)


def manifest() -> dict:
    entries = [{'path':name,'sha256':sha256(load_text(name).encode('utf-8')).hexdigest()}
               for name in ALLOWED_RESOURCES]
    digest = sha256('\n'.join(item['path'] + ':' + item['sha256'] for item in entries).encode('utf-8')).hexdigest()
    return {'version':VERSION,'revision':REVISION,'sha256':digest,'resources':entries}
