"""Read-only Zotero v3 adapter; fixed origins, bounded results and attachments."""
from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
from pathlib import Path, PureWindowsPath
import re
from threading import BoundedSemaphore
import time
from html.parser import HTMLParser
from urllib.parse import urlsplit
from urllib.request import url2pathname

import httpx

from .http_logging import private_http


class ToolError(Exception):
    def __init__(self, message, status=422, code='zotero_error', retry_after=0):
        super().__init__(message)
        self.message, self.status, self.code, self.retry_after = message, status, code, retry_after


def plain_note(value):
    class Text(HTMLParser):
        def __init__(self): super().__init__(); self.parts=[]; self.hidden=0
        def handle_starttag(self, tag, attrs):
            if tag in ('script','style'): self.hidden+=1
            if tag in ('p','div','br','li'): self.parts.append('\n')
        def handle_endtag(self, tag):
            if tag in ('script','style'): self.hidden=max(0,self.hidden-1)
        def handle_data(self, data):
            if not self.hidden: self.parts.append(data)
    parser=Text(); parser.feed(str(value)); return ''.join(parser.parts).strip()[:12000]


def key(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Z0-9]{8}', value):
        raise ToolError('Zotero 条目标识无效。')
    return value


def summary(item):
    data = item.get('data', {})
    abstract = str(data.get('abstractNote') or '')
    return {'key': key(item.get('key')), 'version': item.get('version', 0),
            'title': str(data.get('title') or data.get('filename') or '未命名条目')[:500],
            'item_type': data.get('itemType', ''), 'date': str(data.get('date', ''))[:100],
            'authors': ', '.join(str(c.get('name') or ' '.join(filter(None, [c.get('firstName'), c.get('lastName')])))
                                 for c in data.get('creators', [])[:20]),
            'creators': [{k: str(c.get(k, ''))[:300] for k in ('creatorType', 'firstName', 'lastName', 'name')}
                         for c in data.get('creators', [])[:100]],
            'doi': str(data.get('DOI', ''))[:256],
            'publication_title': str(data.get('publicationTitle') or '')[:300],
            'abstract': abstract[:12000], 'abstract_truncated': len(abstract) > 12000,
            'parent_key': key(data['parentItem']) if data.get('parentItem') else '',
            'collections': [key(value) for value in data.get('collections', [])[:200]],
            'tags': [str(t.get('tag', ''))[:200] for t in data.get('tags', [])[:30]],
            'children': item.get('meta', {}).get('numChildren', 0),
            'is_pdf': data.get('itemType') == 'attachment' and data.get('contentType') == 'application/pdf',
            'link_mode': data.get('linkMode', ''), 'filename': str(data.get('filename', ''))[:255]}


_slots = BoundedSemaphore(4)


def attachment_snapshot(api, attachment_key):
    """Read only the selected attachment and its bibliographic parent."""
    row = api.item(attachment_key)
    server = api.server_id
    attachment = summary(row)
    if attachment['key'] != attachment_key or not attachment['is_pdf']:
        raise ToolError('请选择 PDF 附件。')
    parent_key = attachment['parent_key']
    parent = summary(api.item(parent_key)) if parent_key else attachment
    if api.server_id != server or parent['key'] != (parent_key or attachment_key):
        raise ToolError('Zotero 来源已变化，请重新检查。',409)
    fields = ('title','authors','date','doi','tags','item_type','abstract')
    metadata = {name:parent[name] for name in fields}
    encoded = json.dumps(metadata,sort_keys=True,ensure_ascii=False).encode('utf-8')
    return {'attachment_key':attachment_key, 'attachment_version':attachment['version'],
            'server_id':server,'parent_item_key':parent_key,'parent_item_version':parent['version'],
            'metadata_hash':hashlib.sha256(encoded).hexdigest(),'display_metadata':metadata,
            'title':parent['title'],'filename':attachment['filename'],'collection_keys':parent['collections']}


def verified_download(api, snapshot, target, max_bytes):
    result = api.download(snapshot['attachment_key'],target,max_bytes)
    if (any(result.get(k) != snapshot[k] for k in ('attachment_key','attachment_version'))
            or result.get('server_id','') != snapshot['server_id']
            or result.get('item_key') != (snapshot['parent_item_key'] or snapshot['attachment_key'])):
        raise ToolError('下载期间 Zotero 来源已变化，请重新检查。',409)
    receipt = {}
    if getattr(api, 'connection', {}).get('backend') == 'connector':
        # Only this authenticated first-party facade can supply commit fencing.
        for name in ('connector_service_instance_id', 'connector_grant_revision',
                     'connector_job_id', 'connector_artifact_id'):
            receipt[name] = result[name]
    return {**snapshot,'filename':result['filename'],'sha256':result['sha256'],'item_key':result['item_key'], **receipt}


class ZoteroAPI:
    def __init__(self, connection, *, transport=None, cooldown=None):
        if connection['backend'] not in {'local', 'web'}:
            raise ToolError('此来源需要对应的连接适配器。', 409, code='SOURCE_BACKEND_UNSUPPORTED')
        self.connection = connection
        self.base = 'http://127.0.0.1:23119/api' if connection['backend'] == 'local' else 'https://api.zotero.org'
        self.library = f"/{connection['library_type']}/{connection['library_id']}"
        self.scope = connection.get('collection_key', '')
        self.server_id = ''
        self.next_request_at = 0.0
        self.cooldown = cooldown or (lambda seconds: None)
        self.client = httpx.Client(transport=transport, timeout=httpx.Timeout(30, connect=5),
                                   follow_redirects=False, trust_env=False)

    def __enter__(self): return self
    def __exit__(self, *args): self.client.close()

    def _headers(self, url):
        headers = {'Zotero-API-Version': '3', 'Accept': 'application/json'}
        if urlsplit(url).hostname == 'api.zotero.org' and self.connection.get('api_key'):
            headers['Zotero-API-Key'] = self.connection['api_key']
        return headers

    def _status(self, response):
        self.server_id = response.headers.get('Zotero-Server-ID', '')[:200]
        delay = 0
        for name in ('Backoff', 'Retry-After'):
            value = response.headers.get(name, '')
            try:
                seconds = float(value) if re.fullmatch(r'\d+(\.\d+)?', value) else (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()
                delay = max(delay, min(3600, max(0, int(seconds))))
            except (ValueError, TypeError, OverflowError): pass
        if delay:
            self.next_request_at = time.monotonic() + delay
            self.cooldown(delay)
        status = response.status_code
        messages = {401: 'Zotero 密钥无效，请重新配置。', 403: 'Zotero 权限不足，请检查密钥的文献库读取权限。',
                    404: 'Zotero 条目或附件不存在，或文件尚未同步。',
                    409: 'Zotero 数据冲突，请同步后重新预览。',
                    412: 'Zotero 文献库已更新，请重新预览后再保存。',
                    429: 'Zotero 请求过于频繁，请稍后重试。',
                    503: 'Zotero 服务暂时不可用，请稍后重试。'}
        if status >= 400:
            if status == 429 and not delay:
                delay = 60; self.cooldown(delay)
            code = {401: 'ZOTERO_AUTH_REQUIRED', 403: 'ZOTERO_ACCESS_DENIED',
                    404: 'ZOTERO_NOT_FOUND', 409: 'SOURCE_CHANGED', 412: 'SOURCE_CHANGED',
                    429: 'ZOTERO_RATE_LIMITED'}.get(status, 'ZOTERO_UPSTREAM_ERROR')
            if status == 403 and self.connection['backend'] == 'local':
                code = 'ZOTERO_LOCAL_API_DISABLED'
                messages[403] = 'Zotero 本地通信权限未开启，请在设置 → 高级中允许本机其他应用与 Zotero 通信。'
            raise ToolError(messages.get(status, 'Zotero 请求失败，请检查连接。'),
                            409 if status in (409,412) else 429 if status == 429 else 502, code=code, retry_after=delay)

    def _read(self, url, *, params=None, limit=4 * 1024 * 1024):
        self._check_backoff()
        try:
            with private_http(), _slots, self.client.stream('GET', url, params=params, headers=self._headers(url)) as response:
                self._status(response)
                if response.is_redirect: raise ToolError('Zotero 返回了非预期的重定向。', 502)
                chunks = bytearray()
                for chunk in response.iter_bytes():
                    chunks.extend(chunk)
                    if len(chunks) > limit: raise ToolError('Zotero 返回内容超过限制。', 502)
                return json.loads(chunks), response.headers
        except httpx.HTTPError:
            raise ToolError('无法连接 Zotero，请确认服务已启动或网络可用。', 502, code='ZOTERO_UNAVAILABLE') from None
        except (ValueError, TypeError, KeyError):
            raise ToolError('Zotero 返回数据格式有误。', 502) from None

    def _check_backoff(self):
        remaining = self.next_request_at - time.monotonic()
        if remaining > 0:
            raise ToolError('Zotero 请求过于频繁，请稍后重试。', 429, retry_after=int(remaining) + 1)

    def _get(self, path, params=None):
        return self._read(self.base + self.library + path, params=params)

    def test(self):
        value, headers = self._get('/items/top', {'limit': 1, 'format': 'json'})
        if not isinstance(value, list): raise ToolError('Zotero 返回数据格式有误。', 502)
        if self.scope: self._get('/collections/' + key(self.scope))
        return {'status': 'connected', 'server_id': self.server_id, 'read_only': True,
                'source_version': headers.get('Last-Modified-Version', ''),
                'capabilities': {'topic_metadata_v1': True, 'abstracts': True,
                                 'query_modes': ['titleCreatorYear', 'everything'],
                                 'semantic': False, 'fulltext': False}}

    def collections(self, start=0):
        headers = {}
        if self.scope:
            value, headers = self._get('/collections/' + key(self.scope))
            rows, total = ([value] if start == 0 else []), 1
        else:
            rows, headers = self._get('/collections', {'start': start, 'limit': 25, 'format': 'json'})
            total = self._total(headers, start, len(rows))
        return {'items': [{'key': key(row['key']), 'name': str(row['data']['name'])[:300],
                          'parent': row['data'].get('parentCollection') or ''} for row in rows], 'total': total, 'start': start,
                'total_known': bool(self.scope) or headers.get('Total-Results','').isdecimal(),
                'next_start': start + len(rows) if rows and not self.scope and
                    (not headers.get('Total-Results','').isdecimal() or start + len(rows) < total) else None,
                'source_version': headers.get('Last-Modified-Version', ''),
                'server_id':self.server_id}

    @staticmethod
    def _total(headers, start, count):
        value = headers.get('Total-Results', '')
        return int(value) if value.isdecimal() else start + count

    def items(self, *, query='', tag='', collection='', start=0, qmode='titleCreatorYear'):
        if qmode not in ('titleCreatorYear', 'everything'):
            raise ToolError('Zotero 检索模式无效。')
        if not isinstance(query, str) or len(query) > 300 or type(start) is not int or not 0 <= start <= 1000000:
            raise ToolError('Zotero 检索参数无效。')
        chosen = self.scope or collection
        if self.scope and collection and collection != self.scope: raise ToolError('分类超出连接范围。', 403)
        path = '/collections/' + key(chosen) + '/items/top' if chosen else '/items/top'
        params = {'limit': 25, 'start': start, 'format': 'json', 'itemType': '-note', 'sort': 'dateModified', 'direction': 'desc'}
        if query: params.update(q=query, qmode=qmode)
        if tag: params['tag'] = tag
        rows, headers = self._get(path, params)
        total_known = headers.get('Total-Results', '').isdecimal()
        total = self._total(headers, start, len(rows))
        # A short page without a total is not proof of exhaustion (proxies and
        # older local versions can cap pages). Probe until an empty page.
        next_start = start + len(rows) if rows and (not total_known or start + len(rows) < total) else None
        return {'items': [summary(row) for row in rows], 'total': total, 'start': start,
                'total_known': total_known, 'next_start': next_start,
                'source_version': headers.get('Last-Modified-Version', ''), 'server_id': self.server_id}

    def item(self, item_key):
        row, _ = self._get('/items/' + key(item_key))
        if row.get('key') != item_key: raise ToolError('Zotero 条目标识不一致。', 502)
        if self.scope:
            server = self.server_id
            parent = row['data'].get('parentItem')
            target = self._get('/items/' + key(parent))[0] if parent else row
            if self.server_id != server:
                raise ToolError('Zotero 实例已变化，请重新检查。',409)
            if self.scope not in target['data'].get('collections', []): raise ToolError('条目超出连接分类范围。', 403)
        return row

    def attachments(self, item_key, start=0):
        row = self.item(item_key)
        server = self.server_id
        headers = {}
        if row['data']['itemType'] == 'attachment':
            rows, total, more = ([row] if start == 0 else []), 1, False
        else:
            rows, headers = self._get('/items/' + key(item_key) + '/children', {'limit': 25, 'start': start, 'format': 'json'})
            if self.server_id != server:
                raise ToolError('Zotero 实例已变化，请重新检查。',409)
            total = self._total(headers, start, len(rows))
            more = bool(rows) and (not headers.get('Total-Results','').isdecimal() or start+len(rows)<total)
        return {'item': summary(row), 'items': [summary(r) for r in rows if r['data']['itemType'] == 'attachment'],
                'total': total, 'start': start,'server_id':server,'next_start':start+len(rows) if more else None,
                'total_known': row['data']['itemType'] == 'attachment',
                'scanned_count': len(rows), 'source_version': headers.get('Last-Modified-Version', '')}

    def notes(self, item_key, start=0):
        row=self.item(item_key)
        server = self.server_id
        rows,headers=self._get('/items/'+key(item_key)+'/children', {'limit':25,'start':start,'format':'json'})
        if self.server_id != server:
            raise ToolError('Zotero 实例已变化，请重新检查。', 409, code='SOURCE_CHANGED')
        items=[]
        for child in rows:
            data=child['data']; kind=data.get('itemType')
            if kind not in ('note','annotation'): continue
            items.append({'key':key(child['key']),'version':child.get('version',0),
                'kind':'user_note' if kind=='note' else 'annotation',
                'text':plain_note(data.get('note','')) if kind=='note' else str(data.get('annotationText',''))[:12000],
                'comment':str(data.get('annotationComment',''))[:6000], 'page_label':str(data.get('annotationPageLabel',''))[:100]})
        return {'item':summary(row),'items':items,'total':self._total(headers,start,len(rows)),'start':start,
                'total_known': False, 'scanned_count': len(rows), 'server_id': server,
                'next_start': start + len(rows) if rows and (not headers.get('Total-Results','').isdecimal()
                    or start + len(rows) < int(headers['Total-Results'])) else None,
                'source_version': headers.get('Last-Modified-Version', ''),
                'notice':'个人笔记与批注，不等同论文原文。'}

    def export(self, item_key, format):
        self.item(item_key)
        if format not in ('bibtex','ris'): raise ToolError('不支持的导出格式。')
        url=self.base+self.library+'/items/'+key(item_key)
        try:
            self._check_backoff()
            with private_http(), _slots, self.client.stream('GET',url,params={'format':format},headers=self._headers(url)) as response:
                self._status(response)
                if response.is_redirect: raise ToolError('导出返回非预期重定向。',502)
                body=bytearray()
                for part in response.iter_bytes():
                    body.extend(part)
                    if len(body)>1024*1024: raise ToolError('导出内容超过限制。')
                return body.decode('utf-8')
        except (httpx.HTTPError,UnicodeError): raise ToolError('书目导出失败。',502) from None

    def save_note(self, parent, parent_version, note_key, html, token):
        if self.connection['backend']!='web': raise ToolError('报告写回请使用云端连接。')
        # Reconcile a previous successful but unacknowledged write before retrying.
        try: existing=self.item(note_key)
        except ToolError as error:
            if error.status!=502 or '不存在' not in error.message: raise
        else:
            data=existing['data']
            if data.get('itemType')=='note' and data.get('parentItem')==parent and data.get('note')==html:
                return {'key':note_key,'duplicate':True}
            raise ToolError('目标笔记标识冲突，未写入。',409)
        row=self.item(parent)
        if row.get('version')!=parent_version: raise ToolError('目标文献已更新，请重新预览。',409)
        if row['data'].get('itemType') in ('attachment','note','annotation'): raise ToolError('请选择书目条目作为写回目标。')
        payload=[{'key':key(note_key),'version':0,'itemType':'note','parentItem':key(parent),'note':html,'tags':[], 'collections':[], 'relations':{}}]
        current=self.item(parent)
        if current.get('version')!=parent_version: raise ToolError('目标文献已更新，请重新预览。',409)
        # Multi-object endpoints expose the library version; a single item's
        # Last-Modified-Version is its object version and cannot guard POST /items.
        _,library_headers=self._get('/collections/'+key(self.scope)+'/items' if self.scope else '/items',{'limit':1,'format':'json'})
        library_version=library_headers.get('Last-Modified-Version')
        precondition={'If-Unmodified-Since-Version':library_version} if library_version else {}
        self._check_backoff()
        try:
            with private_http(), _slots:
                response=self.client.post(self.base+self.library+'/items',json=payload,
                    headers={**self._headers(self.base),**precondition,'Zotero-Write-Token':token,'Content-Type':'application/json'})
                self._status(response)
                if response.is_redirect: raise ToolError('写回返回非预期重定向。',502)
                result=response.json()
                if result.get('failed') or result.get('successful',{}).get('0',{}).get('key')!=note_key:
                    raise ToolError('Zotero 未确认笔记保存，请检查权限后重试。',502)
                return {'key':note_key,'duplicate':False}
        except (httpx.HTTPError,ValueError): raise ToolError('写回结果尚未确认，可使用同一预览重试以核对结果。',502) from None

    def _local_path(self, location):
        parsed = urlsplit(location)
        if parsed.scheme != 'file' or parsed.netloc not in ('', 'localhost') or parsed.query or parsed.fragment:
            raise ToolError('Zotero 本机附件地址无效。', 502)
        path = Path(url2pathname(parsed.path)).resolve()
        # Stored roots were resolved when configured. Do not silently authorize
        # a different directory if one is later replaced by a junction/symlink.
        roots = [Path(p) for p in self.connection.get('roots', [])]
        if any(root.resolve() != root for root in roots):
            raise ToolError('已授权目录发生变化，请重新配置附件目录。', 403)
        if not any(path.is_relative_to(root) and path != root for root in roots):
            raise ToolError('附件不在已授权目录中，请在工具服务中配置附件目录。', 403)
        if not path.is_file(): raise ToolError('本机附件不存在，请先在 Zotero 下载文件。', 404)
        return path

    @staticmethod
    def _download_url(url):
        parsed = urlsplit(url)
        host = parsed.hostname or ''
        allowed = host in ('api.zotero.org', 'files.zotero.net', 'zotero.s3.amazonaws.com', 'zotero.s3.us-east-1.amazonaws.com')
        if parsed.scheme != 'https' or parsed.port not in (None, 443) or parsed.username or parsed.password or not allowed:
            raise ToolError('附件下载地址未获允许，请使用本机连接导入。', 502)

    def download(self, attachment_key, target, max_bytes):
        row = self.item(attachment_key)
        server = self.server_id
        meta = summary(row)
        if not meta['is_pdf']: raise ToolError('请选择 PDF 附件。')
        name = PureWindowsPath(meta['filename']).name
        if not name.lower().endswith('.pdf') or any(ord(c) < 32 or c in ':/' for c in name):
            name = attachment_key + '.pdf'
        url = self.base + self.library + '/items/' + key(attachment_key) + '/file'
        target = Path(target)
        deadline = time.monotonic() + 90
        size = 0; digest = hashlib.sha256(); md5 = hashlib.md5(usedforsecurity=False)
        def save(parts):
            nonlocal size
            with target.open('xb') as stream:
                for part in parts:
                    size += len(part)
                    if size > max_bytes or time.monotonic() > deadline:
                        raise ToolError('附件超过大小或下载时间限制。', 413)
                    digest.update(part); md5.update(part); stream.write(part)
            with target.open('rb') as stream:
                if not stream.read(1024).lstrip().startswith(b'%PDF-'): raise ToolError('附件内容不是有效 PDF。')
        try:
            for hop in range(4):
                self._check_backoff()
                if hop and self.connection['backend'] == 'web': self._download_url(url)
                with private_http(), _slots, self.client.stream('GET', url, headers=self._headers(url)) as response:
                    self._status(response)
                    if self.connection['backend']=='local' and self.server_id != server:
                        raise ToolError('下载期间 Zotero 实例已变化。',409)
                    if response.is_redirect:
                        location = response.headers.get('location', '')
                        if self.connection['backend'] == 'local':
                            path = self._local_path(location)
                            with path.open('rb') as stream: save(iter(lambda: stream.read(65536), b''))
                            break
                        self._download_url(location); url = location
                        continue
                    length = response.headers.get('content-length', '')
                    if length.isdecimal() and int(length) > max_bytes: raise ToolError('附件超过大小限制。', 413)
                    save(response.iter_bytes(65536)); break
            else: raise ToolError('附件重定向次数超过限制。', 502)
            # Recheck immutable source identity after transfer; never publish mixed versions.
            after = self.item(attachment_key)
            if (after.get('version') != row.get('version') or self.server_id != server
                    or after['data'].get('parentItem') != row['data'].get('parentItem')):
                raise ToolError('下载期间 Zotero 附件已更新，请重新导入。', 409)
            expected = row['data'].get('md5')
            if expected and expected.lower() != md5.hexdigest(): raise ToolError('附件与 Zotero 记录不一致，请同步后重试。', 409)
            return {'filename': name, 'sha256': digest.hexdigest(), 'attachment_key': attachment_key,
                    'item_key': row['data'].get('parentItem') or attachment_key, 'attachment_version': row.get('version', 0),
                    'server_id': self.server_id, 'title': meta['title']}
        except httpx.HTTPError:
            raise ToolError('Zotero 附件下载失败，请检查连接后重试。', 502) from None
        except OSError:
            raise ToolError('无法读取或保存附件，请检查文件和目录权限。', 502) from None
        finally:
            # Caller owns successful staging files; errors must never leave partial files.
            import sys
            if sys.exc_info()[0] is not None: target.unlink(missing_ok=True)
