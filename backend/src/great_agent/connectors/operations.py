"""Durable source imports. HTTP submits intent; workers never wait for devices.

Publication is fenced in KnowledgeRepository's transaction. Polling or closing
the browser neither owns the work nor determines whether an import commits.
"""
from great_agent.pg import runtime as pg
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import sqlite3
from uuid import UUID, uuid4, uuid5

from .models import ConnectorError, encoded, digest

SCHEMA = '''CREATE TABLE IF NOT EXISTS source_import_operations (
 id TEXT PRIMARY KEY,owner TEXT NOT NULL,source_id TEXT NOT NULL,service_id TEXT NOT NULL,
 grant_revision INTEGER NOT NULL,request_id TEXT NOT NULL,request_digest TEXT NOT NULL,
 payload TEXT NOT NULL,state TEXT NOT NULL,job_id TEXT,lease_id TEXT,lease_until REAL,
 result TEXT,error_code TEXT,created_at REAL NOT NULL,deadline_at REAL NOT NULL,
 UNIQUE(owner,request_id));
 CREATE INDEX IF NOT EXISTS source_import_pending ON source_import_operations(state,created_at);'''
ACTIVE = ('queued', 'waiting_file', 'materializing')


class SourceImports:
    def __init__(self, repo):
        self.repo = repo

    @staticmethod
    def public(row):
        return {'operation_id': row['id'], 'source_id': row['source_id'], 'state': row['state'],
                'job_id': row['job_id'], 'result': json.loads(row['result']) if row['result'] else None,
                'error_code': row['error_code'], 'created_at': row['created_at']}

    def create(self, owner, instance, payload, request_id):
        request_digest = digest(encoded({'source_id': instance['source_id'], 'payload': payload}))
        with self.repo.db() as db:
            pg.lock(db)
            _, grant = self.repo._authorized_service(db, owner, instance['id'])
            if 'zotero_prepare_attachment' not in json.loads(grant['allowed_tools']):
                raise ConnectorError('ATTACHMENT_PERMISSION_REQUIRED', '请先在助手中批准附件读取目录。', 403)
            old = db.execute('SELECT * FROM source_import_operations WHERE owner=? AND request_id=?', (owner, request_id)).fetchone()
            if old:
                if old['request_digest'] != request_digest:
                    raise ConnectorError('IDEMPOTENCY_CONFLICT', '同一导入请求不能更改来源、目标库或附件。')
                return self.public(old)
            count = db.execute("SELECT COUNT(*) FROM source_import_operations WHERE owner=? AND state IN ('queued','waiting_file','materializing')", (owner,)).fetchone()[0]
            if count >= 16:
                raise ConnectorError('IMPORT_QUEUE_FULL', '等待导入的文件较多，请稍后重试。', 429)
            identifier = str(uuid4())
            db.execute('INSERT INTO source_import_operations VALUES (?,?,?,?,?,?,?,?,?,NULL,NULL,NULL,NULL,NULL,?,?)',
                (identifier, owner, instance['source_id'], instance['id'], grant['revision'], request_id, request_digest,
                 encoded(payload), 'queued', self.repo.clock(), self.repo.clock() + 900))
            return self.public(db.execute('SELECT * FROM source_import_operations WHERE id=?', (identifier,)).fetchone())

    def get(self, owner, identifier):
        self.repo._account(owner)
        with self.repo.db() as db:
            row = db.execute('SELECT * FROM source_import_operations WHERE id=? AND owner=?', (identifier, owner)).fetchone()
            if not row:
                raise ConnectorError('IMPORT_NOT_FOUND', '导入任务不存在。', 404)
            return self.public(row)

    def cancel(self, owner, identifier):
        self.get(owner, identifier)
        with self.repo.db() as db:
            pg.lock(db)
            row = db.execute('SELECT * FROM source_import_operations WHERE id=? AND owner=?', (identifier, owner)).fetchone()
            if row['state'] in ACTIVE:
                db.execute("UPDATE source_import_operations SET state='cancelled',error_code='IMPORT_CANCELLED' WHERE id=?", (identifier,))
                if row['job_id']:
                    db.execute("UPDATE connector_jobs SET state='cancelled',finished_at=? WHERE job_id=? AND state IN ('queued','leased','running')", (self.repo.clock(), row['job_id']))
        return self.get(owner, identifier)


class SourceImportRunner:
    def __init__(self, repo, knowledge, parser_registry):
        self.repo, self.knowledge, self.parsers = repo, knowledge, parser_registry
        self.imports = SourceImports(repo)

    @contextmanager
    def identity(self, owner):
        from great_agent.knowledge.access import principal, revalidate, admin_role, KnowledgeForbidden
        def current_account():
            try:
                with pg.account_reader(self.repo.path) as db:
                    row = db.execute('SELECT id,role,enabled FROM account WHERE id=?', (int(owner[8:]),)).fetchone()
                return {'id': row[0], 'role': row[1]} if row and row[2] else None
            except (sqlite3.Error, ValueError):
                return None
        account = current_account() if owner.startswith('account:') else None
        if owner != 'local' and not account:
            raise KnowledgeForbidden('导入所属账号已停用。')
        tokens = (principal.set(owner), revalidate.set(current_account if account else None),
                  admin_role.set(owner == 'local' or account['role'] == 'admin'))
        try:
            yield
        finally:
            principal.reset(tokens[0]); revalidate.reset(tokens[1]); admin_role.reset(tokens[2])

    def tick(self):
        with self.repo.db() as db:
            rows = db.execute("SELECT * FROM source_import_operations WHERE state IN ('queued','waiting_file','materializing') ORDER BY created_at LIMIT 16").fetchall()
        for row in rows:
            try:
                if row['deadline_at'] <= self.repo.clock():
                    raise ConnectorError('IMPORT_EXPIRED', '导入等待超时，请重试。')
                with self.identity(row['owner']):
                    self.advance(dict(row))
            except pg.DBAPIError as exc:
                if pg.failure(exc) not in {"busy","timeout","retry_transaction","unknown_commit"}:
                    raise
                continue
            except sqlite3.OperationalError:
                continue  # Transient database contention; durable work is retried.
            except Exception as error:
                code = error.code if isinstance(error, ConnectorError) else 'IMPORT_VALIDATION_FAILED'
                with self.repo.db() as db:
                    db.execute("UPDATE source_import_operations SET state='failed',error_code=? WHERE id=? AND state IN ('queued','waiting_file','materializing')",
                               (code, row['id']))

    def advance(self, row):
        payload = json.loads(row['payload'])
        self.knowledge.repository.get_base(payload['base_id'], manage=True)
        self.parsers.validate_selection(payload['parser'])
        with self.repo.db() as db:
            instance, _ = self.repo._authorized_service(db, row['owner'], row['service_id'], revision=row['grant_revision'])
            connection_id, scope = instance['legacy_connection_id'], json.loads(instance['scope'])
        if row['state'] == 'queued':
            request_id = str(uuid5(UUID(row['id']), 'prepare-attachment'))
            arguments = {key: payload[key] for key in ('attachment_key', 'expected_version', 'expected_server_id') if payload.get(key) is not None}
            arguments['max_bytes'] = min(self.knowledge.storage.max_upload_bytes, 50 * 1024 * 1024)
            job = self.repo.enqueue(row['owner'], row['service_id'], 'zotero_prepare_attachment', arguments, request_id)
            with self.repo.db() as db:
                updated = db.execute("UPDATE source_import_operations SET state='waiting_file',job_id=? WHERE id=? AND state='queued'", (job['job_id'], row['id'])).rowcount
            if not updated:
                self.repo.cancel(row['owner'], job['job_id'])
            return
        job = self.repo.job(row['owner'], row['job_id'])
        if job['state'] in ('failed', 'cancelled', 'expired'):
            raise ConnectorError(job.get('error_code') or 'IMPORT_SOURCE_FAILED', '附件读取未完成。')
        if job['state'] != 'succeeded':
            return
        lease = str(uuid4())
        with self.repo.db() as db:
            taken = db.execute("""UPDATE source_import_operations SET state='materializing',lease_id=?,lease_until=?
                WHERE id=? AND (state='waiting_file' OR (state='materializing' AND lease_until<=?))""",
                (lease, self.repo.clock() + 120, row['id'], self.repo.clock())).rowcount
        if not taken:
            return
        result = job['result']
        artifact = self.repo.artifact(row['owner'], result['artifact_id'])
        staging = self.knowledge.storage.original_path('staging')
        staging.mkdir(parents=True, exist_ok=True)
        target = staging / ('source-import-' + row['id'] + '-' + lease + '.part')
        try:
            size, sha = 0, hashlib.sha256()
            with artifact['path'].open('rb') as source, target.open('xb') as destination:
                if not source.read(1024).lstrip().startswith(b'%PDF-'):
                    raise ConnectorError('INVALID_PDF', '附件不是 PDF。')
                source.seek(0)
                for chunk in iter(lambda: source.read(65536), b''):
                    size += len(chunk)
                    if size > min(self.knowledge.storage.max_upload_bytes, 50 * 1024 * 1024):
                        raise ConnectorError('ARTIFACT_TOO_LARGE', '附件超过限制。')
                    destination.write(chunk); sha.update(chunk)
            if size != artifact['size_bytes'] or sha.hexdigest() != artifact['sha256'] or (payload.get('expected_sha256') and sha.hexdigest() != payload['expected_sha256']):
                raise ConnectorError('ARTIFACT_CHANGED', '附件内容校验失败，请重新选择。')
            provenance = {**result, 'connection_id': connection_id, 'owner': row['owner'], 'backend': 'connector',
                **scope, 'parser_name': payload['parser'], 'fetched_at': datetime.now(timezone.utc).isoformat(),
                'connector_service_instance_id': row['service_id'], 'connector_grant_revision': row['grant_revision'],
                'connector_job_id': job['job_id'], 'connector_artifact_id': result['artifact_id'],
                'connector_import_operation_id': row['id'], 'connector_import_lease_id': lease,
                'connector_publish_to_shared_library': payload['publish_to_shared_library']}
            self.knowledge.register_staged_upload(payload['base_id'], result['filename'], target, payload['parser'], source=provenance)
        finally:
            target.unlink(missing_ok=True)

    async def run(self):
        # Dedicated worker capacity: source delays cannot starve device heartbeats.
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='source-import')
        try:
            while True:
                try:
                    await asyncio.get_running_loop().run_in_executor(executor, self.tick)
                except (sqlite3.OperationalError, OSError):
                    import logging
                    logging.getLogger(__name__).warning('Source import storage temporarily unavailable; retrying')
                    await asyncio.sleep(1)
                await asyncio.sleep(.25)
        finally:
            executor.shutdown(wait=True, cancel_futures=True)
