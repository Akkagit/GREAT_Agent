"""Version-pinned skill declarations for trusted host parser adapters."""
from __future__ import annotations

import hashlib
import json
import re
from zipfile import ZipFile

from great_agent.knowledge.parser_adapters import (
    SUPPORTED_PARSERS, parser_availability, parser_cache_descriptor,
)
from great_agent.skills.errors import SkillError

MANIFEST = 'great-assistant.json'


class SkillParserRegistry:
    def __init__(self, library, *, artifacts_path=None):
        self.library, self.artifacts_path = library, artifacts_path

    def _manifest(self, record):
        try:
            path = self.library._archive_path(record['id'], record['version_id'])
            with ZipFile(path) as archive:
                if archive.getinfo(MANIFEST).file_size > 16384:
                    raise ValueError('解析器声明超过大小限制。')
                raw = archive.read(MANIFEST)
            expected = next(f['sha256'] for f in record['files'] if f['path'] == MANIFEST)
            if hashlib.sha256(raw).hexdigest() != expected:
                raise ValueError('解析器声明与固定技能版本不一致。')
            data = json.loads(raw)
            if (not isinstance(data, dict) or set(data) != {'schema_version', 'document_parser'}
                    or type(data['schema_version']) is not int or data['schema_version'] != 1):
                raise ValueError('不支持该解析器声明格式。')
            binding = data['document_parser']
            if not isinstance(binding, dict) or set(binding) != {'adapter'}:
                raise ValueError('解析器仅支持已注册适配器，不接受脚本命令。')
            if binding['adapter'] not in SUPPORTED_PARSERS:
                raise ValueError('尚未接入该解析器适配器。')
            return binding['adapter']
        except (KeyError, StopIteration, UnicodeError, TypeError, OSError) as exc:
            raise ValueError('技能解析器声明不可用。') from exc

    def list_parsers(self):
        items = []
        for name, label in SUPPORTED_PARSERS.items():
            available, reason = parser_availability(name, self.artifacts_path)
            items.append({'id': name, 'label': label, 'available': available, 'reason': reason})
        for record in self.library.list_skills() if self.library else []:
            if not record['enabled'] or not any(f['path'] == MANIFEST for f in record['files']):
                continue
            try:
                host = self._manifest(record)
                available, reason = parser_availability(host, self.artifacts_path)
            except (ValueError, SkillError):
                available, reason = False, '解析器声明无效或尚无受支持的适配器。'
            items.append({'id': 'skill:' + record['version_id'], 'label': record['name'],
                          'available': available, 'reason': reason, 'skill_id': record['id'],
                          'skill_version_id': record['version_id']})
        return items

    def validate_selection(self, selector):
        item = next((item for item in self.list_parsers() if item['id'] == selector), None)
        if item is None or not item['available']:
            raise ValueError(item['reason'] if item else '解析器已停用、更新或不可用，请重新选择。')

    def resolve(self, selector, media_type, *, max_pages, artifacts_path=None):
        record = None
        if selector in SUPPORTED_PARSERS:
            host = selector
        elif re.fullmatch(r'skill:[a-f0-9]{32}', selector):
            try:
                record = self.library.immutable_version(selector[6:])
                host = self._manifest(record)
            except SkillError as exc:
                raise ValueError('固定的技能解析器版本不可用。') from exc
        else:
            raise ValueError('unsupported parser')
        descriptor = parser_cache_descriptor(host, media_type, max_pages=max_pages,
                                             artifacts_path=artifacts_path or self.artifacts_path)
        if record:
            descriptor['config'].update(skill_version_id=record['version_id'], skill_sha256=record['sha256'])
        return {'host_parser': host, 'descriptor': descriptor}
