"""Published tool metadata from the fixed provider's actual SDK registration.

Discovery is local metadata inspection: no provider configuration, subprocess,
Zotero client, or user filesystem is opened. Grants remain the authority for
visibility and execution; SDK discovery never grants a new tool.
"""
from __future__ import annotations

import asyncio
from functools import lru_cache
import json

from jsonschema.validators import validator_for
from jsonschema.exceptions import SchemaError

from great_agent.connectors.models import CATALOG, TOOLS, ConnectorError, digest, encoded
from great_agent.connectors.providers import tool_definitions


def checked_tools(definitions):
    """Fail closed if a deployed SDK contract diverges from the reviewed policy."""
    result = []
    names = set()
    for tool in definitions:
        if tool.name in names or tool.name not in TOOLS:
            raise ValueError('Provider tool names differ from the reviewed policy.')
        names.add(tool.name)
        annotations = tool.annotations.model_dump(mode='json', by_alias=True, exclude_none=True) if tool.annotations else {}
        if annotations.get('readOnlyHint') is not True or annotations.get('destructiveHint') is not False:
            raise ValueError('Provider tool annotations differ from the read-only policy.')
        if set(tool.input_schema.get('properties', {})) != TOOLS[tool.name]:
            raise ValueError('Provider parameters differ from the reviewed policy.')
        for schema in (tool.input_schema, tool.output_schema):
            if schema is not None:
                validator_for(schema).check_schema(schema)
        result.append({'name': tool.name, 'read_only': True, 'description': tool.description or '',
                       'inputSchema': tool.input_schema, 'outputSchema': tool.output_schema,
                       'annotations': annotations})
    if names != set(TOOLS):
        raise ValueError('Provider tools are missing from the reviewed policy.')
    return sorted(result, key=lambda item: item['name'])


@lru_cache(maxsize=1)
def _provider_catalog_json():
    # Called by the synchronous FastAPI handler in its worker thread. Cache only
    # immutable JSON; response consumers cannot mutate the shared definitions.
    return encoded(checked_tools(asyncio.run(tool_definitions())))


def catalog_hash(items):
    """SHA-256 of the visible contract, independent of dict/tool ordering."""
    return digest(encoded({'provider_id': CATALOG['provider_id'], 'version': CATALOG['version'],
                           'items': sorted(items, key=lambda item: item['name'])}))


def service_catalog(service):
    if service['provider_id'] != CATALOG['provider_id']:
        raise ConnectorError('PROVIDER_NOT_SUPPORTED', '服务目录暂不支持此来源。', 409)
    try:
        definitions = json.loads(_provider_catalog_json())
    except (ImportError, ValueError, TypeError, SchemaError) as error:
        raise ConnectorError('CATALOG_UNAVAILABLE', '服务工具定义与审核策略不一致，请联系管理员。', 503) from error
    allowed = set(service['allowed_tools']) & TOOLS.keys()
    items = [item for item in definitions if item['name'] in allowed]
    return {'items': items, 'catalog_hash': catalog_hash(items),
            'provider_id': CATALOG['provider_id'], 'provider_version': CATALOG['version'],
            'grant_revision': service['grant_revision']}
