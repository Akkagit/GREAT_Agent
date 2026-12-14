"""Bounded synchronous compatibility facade for existing literature routes.

Those routes run in FastAPI's worker pool. New tool APIs return 202 immediately.
Every polling read and attachment publication revalidates the current grant.
"""
import hashlib
from pathlib import Path
import time
from uuid import uuid4

from .models import ConnectorError
from .providers import Page
from great_agent.tools.zotero import ToolError, key


class ConnectorZoteroAPI:
    def __init__(self, connection, *, store, owner, cooldown=None, timeout=90):
        self.connection, self.store, self.owner = connection, store, owner
        self.timeout, self.server_id = timeout, ''
        self.instance = store.service_by_connection(connection['id'], owner)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def _call(self, name, **arguments):
        try:
            job = self.store.enqueue(self.owner, self.instance['id'], name, arguments, str(uuid4()))
            identifier = job['job_id']
            limit = 300 if name == 'zotero_prepare_attachment' else self.timeout
            deadline = time.monotonic() + limit
            while time.monotonic() < deadline:
                value = self.store.job(self.owner, identifier)
                if value['state'] == 'succeeded':
                    result = value['result']
                    if not isinstance(result, dict):
                        raise ToolError('文献服务返回了无效结构。', 502, code='INVALID_LITERATURE_RESULT')
                    self.server_id = result.get('server_id', '')
                    return result
                if value['state'] in ('failed', 'cancelled', 'expired'):
                    code = value.get('error_code') or 'CONNECTOR_JOB_FAILED'
                    messages = {
                        'ZOTERO_UNAVAILABLE': '请打开此设备上的 Zotero，助手会自动重新检测。',
                        'ZOTERO_LOCAL_API_DISABLED': '请在 Zotero 高级设置中开启本地通信。',
                        'SOURCE_CHANGED': '文献来源已变化，请刷新后重试。',
                    }
                    raise ToolError(messages.get(code, '本机服务调用未完成，请查看设备和服务状态。'),
                                    409 if code == 'SOURCE_CHANGED' else 502, code=code)
                time.sleep(.2)
            self.store.cancel(self.owner, identifier)
            raise ToolError('本机服务未及时响应，请确认连接助手仍在运行。', 504, code='CONNECTOR_TIMEOUT')
        except ConnectorError as error:
            raise ToolError(error.message, error.status, code=error.code) from None

    def _page(self, tool, **arguments):
        raw = self._call(tool, **arguments)
        try:
            value = Page.model_validate(raw).model_dump()
        except ValueError:
            raise ToolError('文献服务的分页结构无效。', 502, code='INVALID_LITERATURE_RESULT') from None
        if value['source_instance_id'] != self.instance['id']:
            raise ToolError('文献结果不属于当前来源。', 502, code='SOURCE_MISMATCH')
        # Older browser components expect a number plus total_known. The new
        # source API uses the contract's null to represent an unknown total.
        if value['total'] is None:
            value['total'] = value['start'] + value['scanned_count']
        return value

    def test(self):
        return self._call('zotero_health')

    def collections(self, start=0):
        return self._page('zotero_list_collections', start=start)

    def items(self, *, query='', tag='', collection='', start=0, qmode='titleCreatorYear'):
        return self._page('zotero_list_items', query=query, tag=tag, collection=collection,
                          start=start, qmode=qmode or 'titleCreatorYear')

    def item(self, item_key):
        return self._call('zotero_get_item', item_key=key(item_key))

    def attachments(self, item_key, start=0):
        return self._page('zotero_list_attachments', item_key=key(item_key), start=start)

    def notes(self, item_key, start=0):
        return self._page('zotero_list_notes', item_key=key(item_key), start=start)

    def export(self, item_key, format):
        return self._call('zotero_export_bibliography', item_key=key(item_key), format=format)['text']

    def download(self, attachment_key, target, max_bytes):
        result = self._call('zotero_prepare_attachment', attachment_key=key(attachment_key),
                            max_bytes=min(max_bytes, 50 * 1024 * 1024))
        artifact = self.store.artifact(self.owner, result['artifact_id'])
        digest, size = hashlib.sha256(), 0
        target = Path(target)
        try:
            with artifact['path'].open('rb') as source, target.open('wb') as destination:
                head = source.read(1024)
                if not head.lstrip().startswith(b'%PDF-'):
                    raise ToolError('附件不是有效 PDF。', 502)
                source.seek(0)
                for chunk in iter(lambda: source.read(65536), b''):
                    size += len(chunk)
                    if size > max_bytes:
                        raise ToolError('附件超过大小限制。', 413)
                    digest.update(chunk)
                    destination.write(chunk)
            if digest.hexdigest() != result.get('sha256') or digest.hexdigest() != artifact['sha256']:
                raise ToolError('附件内容校验失败。', 502)
            self.store.artifact(self.owner, result['artifact_id'])
            return {**{k: v for k, v in result.items() if k not in ('artifact_id', 'size_bytes')},
                    'connector_service_instance_id': artifact['service_instance_id'],
                    'connector_grant_revision': artifact['grant_revision'],
                    'connector_job_id': artifact['job_id'], 'connector_artifact_id': artifact['artifact_id']}
        except BaseException:
            target.unlink(missing_ok=True)
            raise
