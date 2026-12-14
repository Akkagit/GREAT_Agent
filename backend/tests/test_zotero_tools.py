from pathlib import Path
import json

import httpx
import pytest


def adapter(handler, **kwargs):
    from great_agent.tools.zotero import ZoteroAPI
    return ZoteroAPI({'backend': 'local', 'library_type': 'users', 'library_id': '0',
                      'collection_key': '', 'roots': [], **kwargs},
                     transport=httpx.MockTransport(handler))


def test_scoped_search_is_bounded_and_projects_metadata():
    def handle(request):
        assert request.method == 'GET'
        assert request.url.path == '/api/users/0/collections/ABCD1234/items/top'
        assert request.url.params['limit'] == '25'
        assert request.url.params['start'] == '25'
        return httpx.Response(200, json=[{'key': 'ITEM1234', 'version': 3,
            'data': {'title': '论文', 'itemType': 'journalArticle', 'note': 'private note'},
            'meta': {'numChildren': 2}}], headers={'Total-Results': '26'})
    with adapter(handle, collection_key='ABCD1234') as api:
        result = api.items(query='clock', start=25)
    assert result['items'][0]['title'] == '论文'
    assert result['total'] == 26
    assert 'private note' not in json.dumps(result)


def test_attachment_scope_and_local_path_escape(tmp_path):
    from great_agent.tools.zotero import ToolError
    root = tmp_path / 'allowed'; root.mkdir()
    outside = tmp_path / 'secret.pdf'; outside.write_bytes(b'%PDF-secret')
    def handle(request):
        if request.url.path.endswith('/file'):
            return httpx.Response(302, headers={'Location': outside.as_uri()})
        return httpx.Response(200, json={'key': 'PDF12345', 'version': 1, 'data': {
            'itemType': 'attachment', 'contentType': 'application/pdf', 'filename': 'paper.pdf'}})
    with adapter(handle, roots=[str(root)]) as api:
        with pytest.raises(ToolError, match='目录'):
            api.download('PDF12345', tmp_path / 'out.part', 1024)
    assert not (tmp_path / 'out.part').exists()


def test_cloud_download_strips_api_key_and_checks_pdf(tmp_path):
    seen = []
    def handle(request):
        seen.append(request)
        if request.url.host == 'zotero.s3.amazonaws.com':
            assert 'Zotero-API-Key' not in request.headers
            return httpx.Response(200, content=b'%PDF-1.7\ncontent')
        assert request.headers['Zotero-API-Key'] == 'private-key'
        if request.url.path.endswith('/file'):
            return httpx.Response(302, headers={'Location': 'https://zotero.s3.amazonaws.com/file?signature=secret'})
        return httpx.Response(200, json={'key': 'PDF12345', 'version': 1, 'data': {
            'itemType': 'attachment', 'contentType': 'application/pdf', 'filename': 'paper.pdf'}})
    with adapter(handle, backend='web', api_key='private-key', library_id='123') as api:
        result = api.download('PDF12345', tmp_path / 'out.part', 1024)
    assert result['filename'] == 'paper.pdf'
    assert 'signature' not in json.dumps(result)
    assert len(seen) == 4  # metadata, download, signed content, version recheck


def test_connections_private_encrypted_and_local_admin_only(tmp_path):
    from great_agent.tools.store import ToolStore
    from great_agent.tools.zotero import ToolError
    store = ToolStore(tmp_path / 'db.sqlite', protect=lambda s: 'encrypted:' + s[::-1],
                      unprotect=lambda s: s.removeprefix('encrypted:')[::-1])
    conn = store.create('alice', False, dict(name='My library', backend='web', library_type='users',
        library_id='123', api_key='secret-key', collection_key='', roots=[]))
    assert 'secret-key' not in json.dumps(conn)
    assert 'secret-key' not in (tmp_path / 'db.sqlite').read_bytes().decode('latin1')
    assert store.list('bob') == []
    with pytest.raises(ToolError): store.get(conn['id'], 'bob')
    with pytest.raises(ToolError):
        store.create('bob', False, dict(name='local', backend='local', library_type='users', library_id='0', roots=[]))
    assert store.get(conn['id'], 'alice', secret=True)['api_key'] == 'secret-key'


@pytest.mark.parametrize('status,message', [(403, '权限'), (404, '不存在'), (429, '频繁'), (503, '暂时')])
def test_upstream_errors_are_actionable_and_redacted(status, message):
    from great_agent.tools.zotero import ToolError
    with adapter(lambda _: httpx.Response(status, text='secret-upstream-key')) as api:
        with pytest.raises(ToolError, match=message) as error:
            api.items()
    assert 'secret' not in str(error.value)


@pytest.mark.parametrize('url', ['http://127.0.0.1/admin', 'https://evil.example/a',
    'https://api.zotero.org@evil.example/a', 'https://zotero.s3.amazonaws.com:8443/a', 'file:///C:/secret.pdf'])
def test_untrusted_cloud_redirect_never_requested(tmp_path, url):
    from great_agent.tools.zotero import ToolError
    seen = []
    def handle(request):
        seen.append(request.url.host)
        if request.url.path.endswith('/file'): return httpx.Response(302, headers={'Location': url})
        return httpx.Response(200, json={'key': 'PDF12345', 'version': 1, 'data': {
            'itemType': 'attachment', 'contentType': 'application/pdf', 'filename': 'paper.pdf'}})
    with adapter(handle, backend='web', library_id='123', api_key='key') as api:
        with pytest.raises(ToolError): api.download('PDF12345', tmp_path / 'partial', 1024)
    assert seen == ['api.zotero.org', 'api.zotero.org']
    assert not (tmp_path / 'partial').exists()


def test_scoped_attachment_checks_parent_before_file_access(tmp_path):
    from great_agent.tools.zotero import ToolError
    def handle(request):
        assert not request.url.path.endswith('/file')
        if request.url.path.endswith('ITEM1234'):
            return httpx.Response(200, json={'key': 'ITEM1234', 'data': {'collections': ['OTHER123']}})
        return httpx.Response(200, json={'key': 'PDF12345', 'data': {'itemType': 'attachment',
            'contentType': 'application/pdf', 'parentItem': 'ITEM1234'}})
    with adapter(handle, collection_key='ABCD1234') as api:
        with pytest.raises(ToolError, match='范围'): api.download('PDF12345', tmp_path / 'file', 100)


@pytest.mark.parametrize('payload,limit', [(b'%PDF-' + b'x' * 100, 50), (b'<!doctype html>', 100)])
def test_partial_or_non_pdf_download_is_removed(tmp_path, payload, limit):
    from great_agent.tools.zotero import ToolError
    def handle(request):
        if request.url.path.endswith('/file'): return httpx.Response(200, content=payload)
        return httpx.Response(200, json={'key': 'PDF12345', 'data': {'itemType': 'attachment', 'contentType': 'application/pdf'}})
    with adapter(handle) as api:
        with pytest.raises(ToolError): api.download('PDF12345', tmp_path / 'file', limit)
    assert not (tmp_path / 'file').exists()


def test_changed_attachment_version_is_not_published(tmp_path):
    from great_agent.tools.zotero import ToolError
    count = 0
    def handle(request):
        nonlocal count
        if request.url.path.endswith('/file'): return httpx.Response(200, content=b'%PDF-1.7')
        count += 1
        return httpx.Response(200, json={'key': 'PDF12345', 'version': count, 'data': {'itemType': 'attachment', 'contentType': 'application/pdf'}})
    with adapter(handle) as api:
        with pytest.raises(ToolError, match='已更新'): api.download('PDF12345', tmp_path / 'file', 100)
    assert not (tmp_path / 'file').exists()


def test_backoff_blocks_subsequent_request_on_same_adapter():
    from great_agent.tools.zotero import ToolError
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(200, json=[], headers={'Backoff': '60'})
    with adapter(handle) as api:
        api.items()
        with pytest.raises(ToolError, match='频繁'): api.items()
    assert len(calls) == 1


def test_dpapi_round_trip_without_plaintext():
    import os
    if os.name != 'nt': pytest.skip('Windows credential backend')
    from great_agent.tools.credentials import protect, unprotect
    encrypted = protect('test-only-secret')
    assert 'test-only-secret' not in encrypted
    assert unprotect(encrypted) == 'test-only-secret'


def test_http_diagnostics_do_not_disclose_signed_download_url(tmp_path, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    secret = 'private-signature-do-not-log'
    def handle(request):
        logging.getLogger('httpcore.http11').debug('headers %s', {'location': secret})
        if request.url.host == 'zotero.s3.amazonaws.com': return httpx.Response(200, content=b'%PDF-1.7')
        if request.url.path.endswith('/file'): return httpx.Response(302, headers={
            'Location': 'https://zotero.s3.amazonaws.com/pdf?signature=' + secret})
        return httpx.Response(200, json={'key': 'PDF12345', 'version': 1, 'data': {
            'itemType': 'attachment', 'contentType': 'application/pdf'}})
    with adapter(handle, backend='web', library_id='123', api_key=secret) as api:
        api.download('PDF12345', tmp_path / 'file', 1024)
    assert secret not in caplog.text
    logging.getLogger('httpx').info('Unrelated diagnostic preserved')
    assert 'Unrelated diagnostic preserved' in caplog.text


def test_saved_attachment_root_cannot_move_via_reparse_point(tmp_path, monkeypatch):
    from great_agent.tools.zotero import ToolError
    root = tmp_path / 'storage'; root.mkdir()
    outside = tmp_path / 'private'; outside.mkdir()
    file = outside / 'private.pdf'; file.write_bytes(b'%PDF-secret')
    original_resolve = Path.resolve
    def changed_root(path, *args, **kwargs):
        return outside if path == root else original_resolve(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'resolve', changed_root)
    with adapter(lambda _: None, roots=[str(root)]) as api:
        with pytest.raises(ToolError, match='目录'): api._local_path(file.as_uri())
