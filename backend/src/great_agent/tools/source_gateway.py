"""One owner-scoped transport resolver for browsing, chat, research and imports.

Only this module chooses a transport. Provider implementations still own their
wire protocol; callers cannot silently fall back from a device to a cloud API.
"""
from great_agent.pg import runtime as pg
from contextlib import contextmanager
import sqlite3
import time
from threading import Lock

from .zotero import ZoteroAPI, ToolError

_cooldowns = {}
_lock = Lock()


def local_allowed(store, owner):
    if pg.postgres(getattr(store,"path",None)):
        return False
    if owner == 'local':
        return True
    if not owner.startswith('account:') or not owner[8:].isdigit():
        return False
    try:
        with pg.account_reader(store.path) as db:
            row = db.execute('SELECT role,enabled FROM account WHERE id=?', (int(owner[8:]),)).fetchone()
        return bool(row and row[0] == 'admin' and row[1])
    except sqlite3.Error:
        return False


class SourceGateway:
    def __init__(self, store, owner, *, allow_local=None, factory=None, connector_repository=None):
        self.store, self.owner = store, owner
        self.allow_local, self.factory = allow_local, factory
        self.connector_repository = connector_repository

    def resolve(self, identifier):
        self._account(self.owner)
        connection = self.store.get(str(identifier), self.owner, secret=True)
        if connection['backend'] not in {'local', 'web', 'bridge', 'connector'}:
            raise ToolError('此来源的连接类型不受支持。', 409, code='SOURCE_BACKEND_UNSUPPORTED')
        allowed = self.allow_local() if callable(self.allow_local) else self.allow_local
        if connection['backend'] == 'local' and (pg.postgres(getattr(self.store,'path',None)) or not (local_allowed(self.store, self.owner) if allowed is None else allowed)):
            raise ToolError('本机连接仅管理员可用，请使用已配对设备。', 403)
        return connection

    def _account(self, owner):
        if not owner.startswith('account:'):
            return True
        try:
            with pg.account_reader(self.store.path) as db:
                row = db.execute('SELECT enabled FROM account WHERE id=?', (int(owner[8:]),)).fetchone()
            if row and row[0]:
                return True
        except (sqlite3.Error, ValueError):
            pass
        raise ToolError('当前账号已停用或不可用。', 401, code='ACCOUNT_DISABLED')

    @contextmanager
    def open(self, identifier):
        connection = self.resolve(identifier)
        slot = (str(self.store.path), self.owner, connection['id'])
        with _lock:
            remaining = _cooldowns.get(slot, 0) - time.monotonic()
        if remaining > 0:
            raise ToolError('Zotero 请求过于频繁，请稍后重试。', 429, retry_after=int(remaining) + 1)
        def cooldown(seconds):
            with _lock:
                _cooldowns[slot] = time.monotonic() + seconds
        backend = connection['backend']
        if backend == 'connector':
            from great_agent.connectors.literature import ConnectorZoteroAPI
            from great_agent.connectors.repository import ConnectorRepository
            repo = self.connector_repository or ConnectorRepository(self.store.path, initialize=False, account_validator=self._account)
            value = ConnectorZoteroAPI(connection, store=repo, owner=self.owner)
        elif backend == 'bridge':
            from .bridge import BridgeAPI, BridgeStore
            value = BridgeAPI(connection, store=BridgeStore(self.store.path), cooldown=cooldown)
        else:
            value = (self.factory or ZoteroAPI)(connection, cooldown=cooldown)
        try:
            with value as api:
                yield api, connection
                current = self.resolve(identifier)
                if any(current.get(key) != connection.get(key) for key in ('backend', 'library_type', 'library_id', 'collection_key')):
                    raise ToolError('文献来源已变化，请刷新后重试。', 409, code='SOURCE_CHANGED')
        except (KeyError, TypeError, ValueError):
            raise ToolError('Zotero 返回数据格式有误。', 502) from None
