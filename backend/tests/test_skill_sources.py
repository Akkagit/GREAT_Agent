from __future__ import annotations

import io
import base64
import json
import zipfile
from unittest.mock import AsyncMock

import httpx
import pytest

from great_agent.skills import sources
from great_agent.skills.errors import SkillError
from great_agent.skills.source_http import RemoteClient


def archive():
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as z:
        z.writestr('SKILL.md', '---\nname: example\ndescription: Example\n---\nUse references.')
    return out.getvalue()


class FakeRemote:
    routes = {}
    calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def get(self, url, *, limit=None):
        self.calls.append(url)
        value = self.routes[url]
        if isinstance(value, Exception):
            raise value
        return value if isinstance(value, bytes) else json.dumps(value).encode()

    async def json(self, url, *, limit=None):
        return json.loads(await self.get(url, limit=limit))


@pytest.fixture
def remote(monkeypatch):
    FakeRemote.routes = {}
    FakeRemote.calls = []
    monkeypatch.setattr(sources, 'RemoteClient', FakeRemote)
    return FakeRemote


async def test_skillhub_namespace_is_preserved_in_resolution_and_download(remote):
    remote.routes = {
        'https://api.skillhub.cn/api/v1/skills/resolve?coordinate=%40alice%2Fweather': {
            'skill': {'slug': 'internal-weather'}, 'namespace': {
                'handle': 'alice', 'publicSlug': 'weather', 'canonicalName': '@alice/weather'},
            'latestVersion': {'version': '1.2.0'},
        },
        'https://api.skillhub.cn/api/v1/download?slug=weather&namespace=alice&version=1.2.0': archive(),
    }
    package = await sources.fetch('skillhub', '@alice/weather')
    assert package.identity == '@alice/weather'
    assert package.version == '1.2.0'
    assert package.archive == archive()


async def test_registry_errors_do_not_silently_fallback_to_unqualified_skill(remote):
    remote.routes = {'https://api.skillhub.cn/api/v1/skills/resolve?coordinate=%40alice%2Fweather':
                     SkillError('source_rate_limited', 'busy', 429)}
    with pytest.raises(SkillError, match='busy'):
        await sources.fetch('skillhub', '@alice/weather')
    assert len(remote.calls) == 1


async def test_unqualified_skillhub_result_normalizes_namespace_before_download(remote):
    remote.routes = {
        'https://api.skillhub.cn/api/v1/skills/weather': {
            'skill': {'slug': 'internal'}, 'namespace': {'handle': 'alice', 'publicSlug': 'weather'},
            'latestVersion': {'version': '1.0.0'}},
        'https://api.skillhub.cn/api/v1/download?slug=weather&namespace=alice&version=1.0.0': archive(),
    }
    assert (await sources.fetch('skillhub', 'weather')).identity == '@alice/weather'


async def test_github_root_version_update_does_not_change_source_identity(remote):
    remote.routes = {
        'https://api.github.com/repos/team/repo': {'default_branch': 'main'},
        'https://api.github.com/repos/team/repo/commits/v2': {'sha': 'b' * 40, 'commit': {'tree': {'sha': 'root'}}},
        'https://api.github.com/repos/team/repo/git/trees/root?recursive=1': {'tree': [
            {'path': 'SKILL.md', 'type': 'blob', 'mode': '100644', 'size': 4}]},
        f'https://raw.githubusercontent.com/team/repo/{"b" * 40}/SKILL.md': b'test',
    }
    package = await sources.fetch('github', 'https://github.com/team/repo', 'v2')
    assert package.identity == 'https://github.com/team/repo/tree/main'
    assert package.revision == 'b' * 40


async def test_github_slash_branch_and_explicit_version_keep_directory(remote):
    remote.routes = {
        'https://api.github.com/repos/team/repo/commits/feature': SkillError('source_not_found', 'missing', 404),
        'https://api.github.com/repos/team/repo/commits/feature%2Ftopic': {'sha': 'a' * 40, 'commit': {'tree': {'sha': 'root'}}},
        'https://api.github.com/repos/team/repo/commits/v2': {'sha': 'b' * 40, 'commit': {'tree': {'sha': 'root2'}}},
        'https://api.github.com/repos/team/repo/git/trees/root2': {'tree': [{'path': 'demo', 'type': 'tree', 'sha': 'demo'}]},
        'https://api.github.com/repos/team/repo/git/trees/demo?recursive=1': {'tree': [
            {'path': 'SKILL.md', 'type': 'blob', 'mode': '100644', 'size': 4}]},
        f'https://raw.githubusercontent.com/team/repo/{"b" * 40}/demo/SKILL.md': b'test',
    }
    package = await sources.fetch('github', 'https://github.com/team/repo/tree/feature/topic/demo', 'v2')
    assert package.identity == 'https://github.com/team/repo/tree/feature/topic/demo'
    assert package.selected_path == 'demo'


async def test_clawhub_owner_mismatch_is_rejected_before_download(remote):
    remote.routes = {'https://clawhub.ai/api/v1/skills/weather?ownerHandle=alice': {
        'skill': {'slug': 'weather'}, 'owner': {'handle': 'bob'},
        'latestVersion': {'version': '1.0.0'},
    }}
    with pytest.raises(SkillError, match='发布者'):
        await sources.fetch('clawhub', 'https://clawhub.ai/alice/skills/weather')
    assert len(remote.calls) == 1


async def test_search_retains_namespaced_coordinates(remote):
    remote.routes = {'https://api.skillhub.cn/api/skills?keyword=weather&pageSize=20': {
        'code': 0, 'data': {'skills': [{'slug': 'internal-weather', 'name': 'Weather',
        'namespace': {'handle': 'alice', 'publicSlug': 'weather', 'canonicalName': '@alice/weather'}}]}}}
    result = await sources.search('skillhub', 'weather')
    assert result[0]['reference'] == '@alice/weather'


async def test_github_folder_is_pinned_to_commit_and_includes_all_its_files(remote):
    sha = 'a' * 40
    remote.routes = {
        'https://api.github.com/repos/team/repo/commits/main': {'sha': sha, 'commit': {'tree': {'sha': 'root'}}},
        'https://api.github.com/repos/team/repo/git/trees/root': {'tree': [{'path': 'skills', 'type': 'tree', 'sha': 'folder'}]},
        'https://api.github.com/repos/team/repo/git/trees/folder': {'tree': [{'path': 'demo', 'type': 'tree', 'sha': 'demo'}]},
        'https://api.github.com/repos/team/repo/git/trees/demo?recursive=1': {'tree': [
            {'path': 'SKILL.md', 'type': 'blob', 'mode': '100644', 'size': 4, 'sha': 'c' * 40},
            {'path': 'assets/data.bin', 'type': 'blob', 'mode': '100644', 'size': 3, 'sha': 'd' * 40}]},
        f'https://api.github.com/repos/team/repo/git/blobs/{"c" * 40}': {
            'encoding': 'base64', 'size': 4, 'content': base64.b64encode(b'test').decode()},
        f'https://api.github.com/repos/team/repo/git/blobs/{"d" * 40}': {
            'encoding': 'base64', 'size': 3, 'content': base64.b64encode(b'\x00\x01\xff').decode()},
    }
    package = await sources.fetch('github', 'https://github.com/team/repo/tree/main/skills/demo')
    assert package.revision == sha
    assert package.selected_path == 'skills/demo'
    with zipfile.ZipFile(io.BytesIO(package.archive)) as z:
        assert sorted(z.namelist()) == ['skills/demo/SKILL.md', 'skills/demo/assets/data.bin']
        assert z.read('skills/demo/assets/data.bin') == b'\x00\x01\xff'
    assert not any('raw.githubusercontent.com' in call for call in remote.calls)


@pytest.mark.parametrize('url', ['http://github.com/a/b', 'https://github.com.evil.test/a/b',
                              'https://user:pass@github.com/a/b', 'https://127.0.0.1/a/b'])
async def test_github_rejects_noncanonical_host_without_network(remote, url):
    with pytest.raises(SkillError):
        await sources.fetch('github', url)
    assert not remote.calls


async def test_remote_pins_public_ip_but_keeps_tls_hostname_and_rejects_private_redirect():
    seen = []
    def handle(request):
        seen.append(request)
        return httpx.Response(302, headers={'location': 'https://127.0.0.1/private'})
    resolver = AsyncMock(return_value=['93.184.216.34'])
    async with RemoteClient(transport=httpx.MockTransport(handle), resolver=resolver) as client:
        with pytest.raises(SkillError, match='公网'):
            await client.get('https://example.com/file')
    assert len(seen) == 1
    assert seen[0].url.host == '93.184.216.34'
    assert seen[0].headers['host'] == 'example.com'
    assert seen[0].extensions['sni_hostname'] == 'example.com'


async def test_remote_enforces_stream_size_even_without_content_length():
    resolver = AsyncMock(return_value=['93.184.216.34'])
    async with RemoteClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b'12345')),
                            resolver=resolver) as client:
        with pytest.raises(SkillError, match='大小'):
            await client.get('https://example.com/file', limit=4)


async def test_remote_rejects_content_encoding_before_stream_decoding():
    import gzip
    resolver = AsyncMock(return_value=['93.184.216.34'])
    transport = httpx.MockTransport(lambda r: httpx.Response(200,
        headers={'Content-Encoding': 'gzip'}, content=gzip.compress(b'x' * 10000)))
    async with RemoteClient(transport=transport, resolver=resolver) as client:
        with pytest.raises(SkillError, match='编码'):
            await client.get('https://example.com/file')


async def test_remote_does_not_cache_or_return_signed_redirect_url():
    requests = []
    def handle(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(302, headers={'location': 'https://cdn.example.com/data?signature=secret'})
        return httpx.Response(200, content=b'ok')
    async with RemoteClient(transport=httpx.MockTransport(handle),
                            resolver=AsyncMock(return_value=['93.184.216.34'])) as client:
        assert await client.get('https://example.com/download') == b'ok'
    assert requests[1].headers['host'] == 'cdn.example.com'

