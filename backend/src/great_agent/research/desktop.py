"""Approved desktop extracts never resolve to a path on the server."""
import re
from great_agent.research.materials import canonical, digest, _manifest, MAX_SNAPSHOT_BYTES, _SECRET_CONTENT
from great_agent.research.errors import ResearchError


def capture(materials, packet):
    refs = packet['cloud_refs']
    extracts = packet['local_extracts']
    if len(refs) + len(extracts) > 50 or len({i['ref_id'] for i in extracts}) != len(extracts):
        raise ResearchError('invalid_materials', '最多选择 50 项不同的资料。', 422)
    budget = 4300 if packet['mode'] == 'quick' else 11800
    if sum(len(e['text']) for e in extracts) > budget:
        raise ResearchError('material_too_large', '摘录超出本轮上下文，请缩短选段再提交。', 422)
    snapshot = materials.capture(refs)
    snapshot['desktop'] = packet['objective']
    for entry in extracts:
        content = entry['text']
        title = entry['title']
        if (not content.strip() or _SECRET_CONTENT.search(content) or
                re.search(r'(?i)(?<![a-z0-9])[a-z]:[\\/]|\\\\[^\\\s]+\\|(?:^|\s)/(?:home|Users|mnt|tmp|root)/', title + '\n' + content + '\n' + entry.get('location', ''))):
            raise ResearchError('private_content', '摘录包含路径或敏感字段，请先在本机整理。', 422)
        locator = {'desktop_ref': entry['ref_id'], 'desktop_kind': entry['kind'],
                   'format': entry['form'], 'role': entry.get('role', ''), 'location': entry.get('location', '')}
        if entry['kind'] == 'history_summary' and entry['form'] != 'summary':
            raise ResearchError('invalid_materials', '历史仅允许摘要。', 422)
        snapshot['materials'].append({
            'id': 'desktop:' + digest(canonical(entry)), 'kind': 'desktop', 'locator': locator,
            'title': title, 'content': content, 'sha256': digest(content), 'size_bytes': len(content.encode()),
            'quality_flags': ['desktop_provided', 'context_only' if entry['kind']=='history_summary' else 'excerpt_only']
        })
    if len(canonical(snapshot).encode()) > MAX_SNAPSHOT_BYTES:
        raise ResearchError('material_too_large', '资料超过科研快照容量。', 422)
    snapshot['manifest_sha256'] = _manifest(snapshot)
    materials.validate(snapshot)
    return snapshot


def seed(toolset):
    entries = []
    for item in toolset.snapshot['materials']:
        if item['kind'] == 'desktop':
            evidence = toolset._evidence(item, item['content'], kind=item['locator']['desktop_kind'])
            entries.append({k: evidence[k] for k in ('alias', 'title', 'text', 'kind', 'locator')})
    return entries


def preview(materials, ref):
    """Bounded authorized projection for a local model. Do not return server paths."""
    item = materials.capture([ref])['materials'][0]
    if item['kind'] == 'literature':
        parts = [dict(text=c['text'][:2500], locations=c['locations']) for c in item['chunks'][:80]]
    else:
        parts = [{'text': item['content'][:3000], 'locations': []}]
        for a in item.get('artifacts', [])[:20]:
            parts.append({'text': a['content'][:3500], 'locations': [{'file':a['title']}]})
    for part in parts:
        part['text'] = re.sub(r'(?i)(?:(?<![a-z0-9])[a-z]:[\\/]|/(?:home|Users|mnt|var|srv|root|opt|tmp)/)[^\s"<>]+', '〔路径〕', part['text'])
    return {'title':item['title'], 'parts':parts, 'revision':digest(canonical([item['sha256'], [a['sha256'] for a in item.get('artifacts', [])]]))}
