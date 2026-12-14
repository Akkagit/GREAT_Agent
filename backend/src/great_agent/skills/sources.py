"""Read-only adapters for public GitHub, Tencent SkillHub and ClawHub skills."""
from __future__ import annotations

import asyncio
import base64
import binascii
from dataclasses import dataclass
import io
import json
import re
from urllib.parse import quote, unquote, urlencode, urlsplit
import zipfile

from .errors import SkillError
from .source_http import MAX_DOWNLOAD, RemoteClient


@dataclass(frozen=True)
class SourceArchive:
    source: str
    identity: str
    version: str
    revision: str
    origin_url: str
    archive: bytes
    selected_path: str | None = None


def _url(base: str, **params) -> str:
    query = urlencode({key: value for key, value in params.items() if value})
    return base + ('?' + query if query else '')


def _object(value) -> dict:
    return value if isinstance(value, dict) else {}


def _segment(value: str) -> str:
    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,200}', value) or value in ('.', '..'):
        raise SkillError('invalid_skill_reference', '技能名称或发布者格式无效。')
    return value


def _web_parts(reference: str, hosts: set[str]) -> list[str]:
    parsed = urlsplit(reference)
    if (parsed.scheme != 'https' or parsed.hostname not in hosts or parsed.username or parsed.password
            or parsed.port not in (None, 443) or parsed.fragment or parsed.query or '\\' in reference):
        raise SkillError('invalid_skill_reference', '请填写对应来源的公开 HTTPS 技能链接。')
    return [unquote(item) for item in parsed.path.strip('/').split('/') if item]


def _coordinate(source: str, reference: str) -> tuple[str, str]:
    reference = reference.strip()
    if '://' in reference:
        hosts = {'skillhub.cn', 'www.skillhub.cn', 'api.skillhub.cn'} if source == 'skillhub' else {'clawhub.ai', 'www.clawhub.ai'}
        parts = _web_parts(reference, hosts)
        if len(parts) == 3 and parts[1] == 'skills':
            parts = [parts[0], parts[2]]
        elif len(parts) == 2 and parts[0] == 'skills':
            parts = parts[1:]
    else:
        parts = reference.lstrip('@').split('/')
    if len(parts) == 1:
        return '', _segment(parts[0])
    if len(parts) == 2:
        return _segment(parts[0].lstrip('@')), _segment(parts[1])
    raise SkillError('invalid_skill_reference', '请填写技能名称、@发布者/技能名或技能页面链接。')


async def search(source: str, query: str) -> list[dict]:
    try:
        return await _search(source, query)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise SkillError('source_invalid_response', '技能来源返回了无法识别的数据。', 502) from None


async def _search(source: str, query: str) -> list[dict]:
    query = query.strip()
    if not query or len(query) > 200:
        raise SkillError('invalid_skill_query', '搜索关键词长度应为 1–200 个字符。')
    async with RemoteClient() as client:
        if source == 'github':
            data = await client.json(_url('https://api.github.com/search/repositories', q=query + ' skill', per_page=20))
            return [{'source': source, 'reference': item['html_url'], 'name': item['full_name'],
                'description': item.get('description') or '', 'publisher': _object(item.get('owner')).get('login', ''),
                'version': '', 'url': item['html_url']} for item in data.get('items', []) if isinstance(item, dict)]
        if source == 'skillhub':
            data = await client.json(_url('https://api.skillhub.cn/api/skills', keyword=query, pageSize=20))
            if data.get('code', 0) != 0:
                raise SkillError('source_invalid_response', 'SkillHub 搜索暂时不可用。', 502)
            items = _object(data.get('data')).get('skills', [])
        elif source == 'clawhub':
            data = await client.json(_url('https://clawhub.ai/api/v1/search', q=query, limit=20))
            items = data.get('results', [])
        else:
            raise SkillError('unsupported_skill_source', '不支持的技能来源。')
        result = []
        for item in items:
            if not isinstance(item, dict) or not item.get('slug'):
                continue
            ns = _object(item.get('namespace'))
            publisher = str(ns.get('handle') or item.get('ownerHandle') or _object(item.get('owner')).get('handle') or item.get('ownerName') or '')
            if source == 'skillhub':
                reference = str(ns.get('canonicalName') or (f"@{ns['handle']}/{ns.get('publicSlug') or item['slug']}" if ns.get('handle') else item['slug']))
                url = str(item.get('homepage') or f"https://skillhub.cn/skills/{item['slug']}")
            else:
                reference = f"@{publisher}/{item['slug']}" if publisher else str(item['slug'])
                url = str(item.get('url') or (f"https://clawhub.ai/{publisher}/skills/{item['slug']}" if publisher else f"https://clawhub.ai/skills/{item['slug']}"))
            result.append({'source': source, 'reference': reference, 'name': str(item.get('name') or item.get('displayName') or item['slug']),
                'description': str(item.get('description_zh') or item.get('description') or item.get('summary') or ''),
                'publisher': publisher, 'version': str(item.get('version') or ''), 'url': url})
        return result[:20]


async def fetch(source: str, reference: str, version: str | None = None) -> SourceArchive:
    if not reference.strip() or len(reference) > 2000 or (version and len(version) > 200):
        raise SkillError('invalid_skill_reference', '技能地址或版本格式无效。')
    try:
        async with asyncio.timeout(180):
            async with RemoteClient() as client:
                if source == 'github':
                    return await _github(client, reference.strip(), version)
                if source in ('skillhub', 'clawhub'):
                    return await _registry(client, source, reference.strip(), version)
                raise SkillError('unsupported_skill_source', '不支持的技能来源。')
    except TimeoutError:
        raise SkillError('source_timeout', '技能下载超时，请缩小目录范围或稍后重试。', 504) from None
    except (KeyError, TypeError, ValueError, AttributeError):
        raise SkillError('source_invalid_response', '技能来源返回了无法识别的数据。', 502) from None


async def _registry(client, source: str, reference: str, requested_version: str | None) -> SourceArchive:
    owner, slug = _coordinate(source, reference)
    base = 'https://api.skillhub.cn' if source == 'skillhub' else 'https://clawhub.ai'
    if source == 'skillhub' and owner:
        detail = await client.json(_url(base + '/api/v1/skills/resolve', coordinate=f'@{owner}/{slug}'))
    else:
        detail = await client.json(_url(base + '/api/v1/skills/' + quote(slug, safe=''),
            ownerHandle=owner if source == 'clawhub' else ''))
    info, ns = _object(detail.get('skill')), _object(detail.get('namespace'))
    if not info:
        raise SkillError('source_invalid_response', '技能来源未返回有效详情。', 502)
    if source == 'skillhub':
        if owner:
            if str(ns.get('handle', '')).lower() != owner.lower():
                raise SkillError('source_identity_mismatch', '来源返回的发布者与所选技能不符。', 502)
        if ns.get('handle'):
            owner = str(ns['handle'])
            slug = str(ns.get('publicSlug') or slug)
        else:
            slug = str(info.get('slug') or slug)
        identity = f'@{owner}/{slug}' if owner else slug
    else:
        canonical_owner = str(_object(detail.get('owner')).get('handle') or '')
        if not canonical_owner:
            raise SkillError('source_identity_mismatch', '来源未提供技能发布者，无法确认技能身份。', 502)
        if owner and canonical_owner.lower() != owner.lower():
            raise SkillError('source_identity_mismatch', '来源返回的发布者与所选技能不符。', 502)
        owner = canonical_owner or owner
        slug = str(info.get('slug') or slug)
        identity = f'@{owner}/{slug}' if owner else slug
    version = requested_version or str(_object(detail.get('latestVersion')).get('version') or info.get('version') or '')
    params = {'slug': slug}
    if owner:
        params['namespace' if source == 'skillhub' else 'ownerHandle'] = owner
    params['version'] = version
    payload = await client.get(_url(base + '/api/v1/download', **params))
    origin = f'https://skillhub.cn/{owner}/{slug}' if source == 'skillhub' and owner else f'https://skillhub.cn/skills/{slug}'
    if source == 'clawhub':
        origin = f'https://clawhub.ai/{owner}/skills/{slug}' if owner else f'https://clawhub.ai/skills/{slug}'
    # ClawHub may return a public GitHub handoff instead of a hosted ZIP.
    if payload.lstrip().startswith(b'{'):
        try:
            handoff = json.loads(payload)
            commit = str(handoff.get('commit', ''))
            repo = str(handoff.get('repo', '')).removeprefix('https://github.com/').removesuffix('.git')
            path = str(handoff.get('path') or '').strip('/')
            if (source != 'clawhub' or handoff.get('sourceRef') != 'public-github'
                    or not re.fullmatch(r'[a-fA-F0-9]{40}', commit) or len(repo.split('/')) != 2):
                raise ValueError('unsupported handoff')
            resolved = await _github(client, f'https://github.com/{repo}/tree/{commit}/{path}', commit)
            return SourceArchive(source, identity, version or commit[:12], commit, origin, resolved.archive, resolved.selected_path)
        except (ValueError, TypeError, AttributeError):
            raise SkillError('source_invalid_response', '技能来源未返回 ZIP 技能包。', 502) from None
    if not version:
        raise SkillError('source_invalid_response', '技能来源未提供可固定的版本。', 502)
    return SourceArchive(source, identity, version, version, origin, payload)


async def _github(client, reference: str, version: str | None) -> SourceArchive:
    if '://' not in reference:
        reference = 'https://github.com/' + reference
    parts = _web_parts(reference, {'github.com', 'www.github.com'})
    if len(parts) < 2:
        raise SkillError('invalid_skill_reference', '请填写 GitHub 仓库或技能子目录链接。')
    owner, repo = _segment(parts[0]).lower(), _segment(parts[1].removesuffix('.git')).lower()
    base = f'https://api.github.com/repos/{owner}/{repo}'
    path_parts = []
    if len(parts) == 2:
        ref = str((await client.json(base)).get('default_branch') or 'HEAD')
        commit = await client.json(base + '/commits/' + quote(version or ref, safe=''))
    else:
        if len(parts) < 4 or parts[2] not in ('tree', 'blob'):
            raise SkillError('invalid_skill_reference', '请填写 GitHub 仓库、tree 子目录或 SKILL.md 链接。')
        # Resolve slash-containing branch names without assuming the first segment exists.
        commit = None
        for end in range(4, min(len(parts), 12) + 1):
            ref = '/'.join(parts[3:end])
            try:
                commit = await client.json(base + '/commits/' + quote(ref, safe=''))
                path_parts = parts[end:]
                break
            except SkillError as exc:
                if exc.code != 'source_not_found':
                    raise
        if commit is None:
            raise SkillError('source_not_found', '未找到 GitHub 分支或版本。', 404)
        if version and version != ref:
            commit = await client.json(base + '/commits/' + quote(version, safe=''))
        if parts[2] == 'blob':
            if not path_parts or path_parts[-1] != 'SKILL.md':
                raise SkillError('invalid_skill_reference', '文件链接应指向 SKILL.md。')
            path_parts = path_parts[:-1]
    if any(part in ('', '.', '..') or '/' in part or '\\' in part for part in path_parts):
        raise SkillError('invalid_skill_reference', 'GitHub 技能目录无效。')
    sha = str(commit.get('sha', ''))
    tree_sha = str(_object(_object(commit.get('commit')).get('tree')).get('sha', ''))
    if not re.fullmatch(r'[a-fA-F0-9]{40}', sha) or not tree_sha:
        raise SkillError('source_invalid_response', 'GitHub 未返回可固定的提交。', 502)
    for segment in path_parts:
        tree = await client.json(base + '/git/trees/' + tree_sha)
        found = next((entry for entry in tree.get('tree', []) if entry.get('path') == segment and entry.get('type') == 'tree'), None)
        if not found:
            raise SkillError('source_not_found', '未找到 GitHub 技能目录。', 404)
        tree_sha = found['sha']
    tree = await client.json(base + '/git/trees/' + tree_sha + '?recursive=1')
    entries = [entry for entry in tree.get('tree', []) if entry.get('type') != 'tree']
    if tree.get('truncated') or len(entries) > 2000 or sum(int(entry.get('size', 0)) for entry in entries) > 64 * 1024 * 1024:
        raise SkillError('source_too_large', 'GitHub 目录过大，请填写具体技能子目录链接。', 413)
    if not any(entry.get('path') == 'SKILL.md' or str(entry.get('path', '')).endswith('/SKILL.md') for entry in entries):
        raise SkillError('skill_manifest_missing', '所选目录中没有 SKILL.md。')
    if any(entry.get('type') != 'blob' or entry.get('mode') not in ('100644', '100755') for entry in entries):
        raise SkillError('unsafe_source_file', '技能目录包含符号链接或子模块，暂不支持安装。')
    prefix = '/'.join(path_parts)
    output = io.BytesIO()
    total = 0
    # Fetch sequentially: keep memory bounded, prevent anonymous API bursts.
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for entry in entries:
            name = str(entry['path'])
            if any(p in ('', '.', '..') for p in name.split('/')) or '\\' in name or name.startswith('/'):
                raise SkillError('unsafe_source_file', 'GitHub 返回了无效文件路径。', 502)
            path = prefix + '/' + name if prefix else name
            limit = min(MAX_DOWNLOAD, 64 * 1024 * 1024 - total)
            if int(entry.get('size', 0)) > limit:
                raise SkillError('source_too_large', 'GitHub 技能包含超过 32 MiB 的单个文件，请改用较小的技能包。', 413)
            blob_sha = entry.get('sha')
            if blob_sha:
                # The public Git objects API preserves every binary asset and
                # avoids raw.githubusercontent.com, often unavailable locally.
                if not re.fullmatch(r'[a-fA-F0-9]{40}', blob_sha):
                    raise SkillError('source_invalid_response', 'GitHub 文件版本无效。', 502)
                # GitHub wraps base64 lines; JSON escaping adds overhead beyond 4/3.
                blob = await client.json(base + '/git/blobs/' + blob_sha, limit=(limit * 3 // 2) + 65536)
                if blob.get('encoding') != 'base64' or int(blob.get('size', 0)) > limit:
                    raise SkillError('source_too_large', 'GitHub 技能文件过大或编码不受支持。', 413)
                try:
                    payload = base64.b64decode(''.join(blob['content'].split()), validate=True)
                except (binascii.Error, ValueError):
                    raise SkillError('source_invalid_response', 'GitHub 文件内容无法解码。', 502) from None
                if len(payload) > limit or len(payload) != int(blob['size']):
                    raise SkillError('source_invalid_response', 'GitHub 文件大小与声明不一致。', 502)
            else:
                payload = await client.get(f'https://raw.githubusercontent.com/{owner}/{repo}/{sha}/' + quote(path, safe='/'), limit=limit)
            total += len(payload)
            item = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
            item.compress_type = zipfile.ZIP_DEFLATED
            item.external_attr = 0o100644 << 16
            archive.writestr(item, payload)
            if output.tell() > MAX_DOWNLOAD:
                raise SkillError('source_too_large', '技能下载超过允许的大小限制。', 413)
    origin = f'https://github.com/{owner}/{repo}/tree/' + quote(ref, safe='/') + ('/' + quote(prefix, safe='/') if prefix else '')
    return SourceArchive('github', origin, sha[:12], sha, origin, output.getvalue(), prefix or None)
