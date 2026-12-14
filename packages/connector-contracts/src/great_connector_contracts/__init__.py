"""Trusted, transport-independent policy shared by server, device and provider.

This catalog is distributed with the reviewed program. A remote configuration
cannot register commands or broaden tools by supplying an MCP annotation.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
from types import MappingProxyType


@dataclass(frozen=True)
class ProviderManifest:
    id: str
    name: str
    version: str
    tools: dict
    attachment_tools: frozenset[str]
    capabilities: tuple[str, ...] = ('literature.v1',)
    transport: str = 'stdio'

    def catalog(self):
        return {'provider_id': self.id, 'name': self.name, 'version': self.version, 'transport': self.transport,
                'capabilities': list(self.capabilities), 'platforms': ['windows-x64'],
                'allowed_tools': list(self.tools), 'read_only': True, 'policy_digest': self.policy_digest}

    @property
    def policy_digest(self):
        payload = [self.id, self.version, {name: sorted(args) for name, args in self.tools.items()}, sorted(self.attachment_tools)]
        return sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


ZOTERO = ProviderManifest('great-zotero', 'Zotero', '1.1.0', MappingProxyType({
    'zotero_health': frozenset(),
    'zotero_list_libraries': frozenset(),
    'zotero_list_collections': frozenset({'start', 'cursor'}),
    'zotero_list_items': frozenset({'query', 'tag', 'collection', 'start', 'cursor', 'qmode'}),
    'zotero_get_item': frozenset({'item_key'}),
    'zotero_list_attachments': frozenset({'item_key', 'start', 'cursor'}),
    'zotero_list_notes': frozenset({'item_key', 'start', 'cursor'}),
    'zotero_export_bibliography': frozenset({'item_key', 'format'}),
    'zotero_prepare_attachment': frozenset({'attachment_key', 'max_bytes', 'expected_version', 'expected_server_id'}),
}), frozenset({'zotero_prepare_attachment'}))
PROVIDERS = MappingProxyType({ZOTERO.id: ZOTERO})


def catalog_digest(tools):
    value = [{key: tool.get(key) for key in ('name', 'inputSchema', 'outputSchema')}
             for tool in sorted(tools, key=lambda tool: tool['name'])]
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
