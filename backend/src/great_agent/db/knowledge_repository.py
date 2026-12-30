"""Transactional local knowledge catalogue and explicitly lexical retrieval.

Document text is inert data. SQL identifiers and FTS syntax are always generated
here; source content never controls queries, paths, parsers or job ownership.
"""
from __future__ import annotations
from great_agent.pg import runtime as pg

import hashlib
from datetime import timedelta
import json
import math
from pathlib import PurePosixPath
import re
from uuid import uuid4

from sqlalchemy import bindparam, delete, func, or_, select, text

from great_agent.db import knowledge_artifacts as artifacts
from great_agent.db.knowledge_schema import ensure_lexical_generation
from great_agent.db.knowledge_models import KnowledgeExtractionClaimModel as ExtractionClaim

from great_agent.db.knowledge_models import (
    KnowledgeBaseModel as Library, KnowledgeBlobModel as Blob,
    KnowledgeChunkModel as Chunk, KnowledgeDocumentModel as Document,
    KnowledgeElementModel as Element, KnowledgeJobModel as Job,
    KnowledgePageModel as Page, KnowledgeVersionModel as Version,
)
from great_agent.db.models import utc_now


class KnowledgeNotFound(Exception):
    pass


class KnowledgeConflict(Exception):
    pass


class KnowledgeValidationError(ValueError):
    pass


_BUSY = ("queued", "parsing", "indexing")
_OWNED = ("parsing", "indexing")
_PUBLISHED = ("ready", "completed_with_warnings")

# A deliberately small, fixed vocabulary. These are lexical synonyms, not
# embeddings, generated translations, stemming or a semantic relevance model.
_GNSS_LEXICAL_GROUPS = (
    ("模糊度固定", "模糊度解算", "ambiguity", "ambiguities", "ambiguity resolution", "ambiguity fixing"),
    ("精密单点定位", "ppp", "precise point positioning"),
    ("卫星轨道", "轨道", "orbit", "orbital"),
    ("卫星钟差", "钟差", "clock"),
    ("电离层", "ionosphere", "ionospheric"),
    ("对流层", "troposphere", "tropospheric"),
    ("北斗", "beidou", "bds"),
)


def _lexical_terms(query):
    normalized = query.casefold()
    terms = list(dict.fromkeys(re.findall(r"[^\W_]+", normalized, re.UNICODE)))[:64]
    # Also score multi-token technical identifiers such as PPP-AR and BDS-3 as FTS phrases.
    terms.extend(re.findall(r"(?<![a-z0-9])[a-z][a-z0-9]*(?:[-\u2010-\u2013][a-z0-9]+)+", normalized)[:16])
    for aliases in _GNSS_LEXICAL_GROUPS:
        def mentioned(alias):
            if re.search(r"[\u3400-\u9fff]", alias):
                return alias in normalized
            return re.search(r"(?<![a-z0-9])" + re.escape(alias) + r"(?![a-z0-9])", normalized) is not None
        if any(mentioned(alias) for alias in aliases):
            terms.extend(aliases)
    return list(dict.fromkeys(terms))[:96]


def _json(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    except (ValueError, TypeError, RecursionError) as error:
        raise KnowledgeValidationError("invalid JSON data") from error


def _string(value, label, maximum=None, *, empty=False):
    if not isinstance(value, str) or "\0" in value or (not empty and not value.strip()):
        raise KnowledgeValidationError(f"invalid {label}")
    if maximum is not None and len(value) > maximum:
        raise KnowledgeValidationError(f"{label} is too long")
    return value


def _integer(value, label, minimum=0, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise KnowledgeValidationError(f"invalid {label}")
    if maximum is not None and value > maximum:
        raise KnowledgeValidationError(f"invalid {label}")
    return value


def _serialize(row):
    result = {}
    fields = row._mapping.items() if hasattr(row, "_mapping") else (
        (column.name, getattr(row, column.name)) for column in row.__table__.columns)
    for name, value in fields:
        if name.endswith("_json"):
            result[name[:-5]] = json.loads(value)
        else:
            result[name] = value.isoformat() if hasattr(value, "isoformat") else value
    if isinstance(row, Version):
        result["parser"] = {"name": result["parser_name"], "version": result["parser_version"],
                            "config": result.pop("parser_config")}
    return result


def display_metadata(session, document_id):
    # Standalone knowledge deployments can have no tool service installed.
    if not (pg.postgres(session) or session.scalar(text("SELECT 1 FROM sqlite_master WHERE name='tool_imports'"))):
        return {}
    record = session.scalar(text("SELECT provenance FROM tool_imports WHERE document_id=:id "
                                 "ORDER BY created_at DESC,id DESC LIMIT 1"), {'id':document_id})
    return json.loads(record).get('display_metadata',{}) if record else {}


def require_source_connection(session, source, *, base_id=None):
    from great_agent.knowledge.access import can_create_shared, KnowledgeForbidden, require_current_account
    require_current_account()
    backend = session.scalar(text("""SELECT c.backend FROM tool_connections c, tool_services s
            WHERE c.id=:id AND c.owner=:owner AND c.enabled=1 AND s.id='zotero' AND s.enabled=1"""),
            {'id':source['connection_id'],'owner':source['owner']})
    if not backend:
        raise KnowledgeValidationError('Zotero 连接已撤销或停用。')
    if backend=='local' and (pg.postgres(session) or not can_create_shared()):
        raise KnowledgeForbidden('服务器本机连接需要管理员权限。')
    if backend == 'connector':
        # This runs in the document/publication transaction, under its SQLite
        # write lock. A check before downloading cannot fence a later revoke.
        current = session.execute(text('''SELECT i.id,g.revision FROM service_instances i
            JOIN connector_devices d ON d.device_id=i.device_id AND d.owner=i.owner
            JOIN service_grants g ON g.instance_id=i.id AND g.owner=i.owner
            WHERE i.legacy_connection_id=:connection_id AND i.owner=:owner
              AND i.enabled=1 AND d.status='active' '''),
            {'connection_id': source['connection_id'], 'owner': source['owner']}).mappings().first()
        if not current:
            raise KnowledgeValidationError('本机设备或服务授权已撤销、暂停或失效。')
        fields = ('connector_service_instance_id', 'connector_grant_revision',
                  'connector_job_id', 'connector_artifact_id')
        if base_id is not None or any(key in source for key in fields):
            if any(key not in source for key in fields):
                raise KnowledgeValidationError('本机来源缺少可验证的任务授权快照。')
            if (source['connector_service_instance_id'] != current['id']
                    or source['connector_grant_revision'] != current['revision']):
                raise KnowledgeValidationError('本机服务的授权范围已变化，请重新读取附件。')
            receipt = session.scalar(text('''SELECT 1 FROM connector_jobs j
                JOIN connector_artifacts a ON a.job_id=j.job_id AND a.owner=j.owner
                  AND a.lease_id=j.lease_id AND a.attempt=j.attempt
                WHERE j.job_id=:job_id AND j.owner=:owner AND j.service_instance_id=:instance_id
                  AND j.grant_revision=:revision AND j.state='succeeded'
                  AND j.tool_name='zotero_prepare_attachment'
                  AND a.artifact_id=:artifact_id AND a.sha256=:sha256'''),
                {'job_id': source['connector_job_id'], 'owner': source['owner'],
                 'instance_id': current['id'], 'revision': current['revision'],
                 'artifact_id': source['connector_artifact_id'], 'sha256': source.get('sha256')})
            if not receipt:
                raise KnowledgeValidationError('本机附件任务已取消或附件与任务不一致。')
        operation_id = source.get('connector_import_operation_id')
        if operation_id:
            import time
            base_expr = "payload::jsonb->>'base_id'" if pg.postgres(session) else "json_extract(payload,'$.base_id')"
            active = session.scalar(text(f'''SELECT 1 FROM source_import_operations WHERE id=:id AND owner=:owner
                AND service_id=:service AND grant_revision=:revision AND job_id=:job
                AND state='materializing' AND lease_id=:lease AND lease_until>:now
                AND {base_expr}=:base_id'''),
                {'id': operation_id, 'owner': source['owner'], 'service': current['id'], 'revision': current['revision'],
                 'job': source['connector_job_id'], 'lease': source.get('connector_import_lease_id'),
                 'now': time.time(), 'base_id': str(base_id)})
            if not active:
                raise KnowledgeValidationError('导入任务已取消、超时或被接管。')
        if base_id is not None:
            from great_agent.knowledge.access import policy
            if (policy(session, base_id)['visibility'] == 'shared'
                    and source.get('connector_publish_to_shared_library') is not True):
                raise KnowledgeForbidden('文献库已变为共享范围，请重新确认共享后导入。')


class KnowledgeRepository:
    def __init__(self, session_factory):
        self.sessions = session_factory

    @staticmethod
    def _require(session, model, identifier):
        row = session.get(model, str(identifier))
        if row is None:
            raise KnowledgeNotFound(f"unknown {model.__tablename__}")
        from great_agent.knowledge.access import require_row
        require_row(session,row)
        return row

    @staticmethod
    def _begin(session):
        # SQLite's write reservation serializes read-then-write decisions and
        # prevents two API processes from claiming the same queued job.
        pg.lock(session)

    @staticmethod
    def _job(session, row):
        result = _serialize(row)
        if row.status in _BUSY and row.error_code == "ingestion_retry":
            # The internal checkpoint is not a parser failure or a public diagnostic.
            result.update(error_code=None, error_message=None)
            if row.status == "queued":
                result["started_at"] = None
        version = session.scalar(select(Version).where(Version.job_id == row.id))
        result["version_id"] = version.id if version else None
        result["warnings"] = json.loads(version.warnings_json) if version else []
        return result

    @staticmethod
    def _document(session, row, *, details=False):
        result = _serialize(row)
        result["blob"] = _serialize(session.get(Blob, row.blob_id))
        active = session.get(Version, row.active_version_id) if row.active_version_id else None
        result['page_count'] = int(session.scalar(select(func.count()).select_from(Page).where(
            Page.version_id == active.id)) or 0) if active else 0
        result['chunk_count'] = int(session.scalar(select(func.count()).select_from(Chunk).where(
            Chunk.version_id == active.id)) or 0) if active else 0
        result['display_metadata'] = display_metadata(session,row.id)
        title = result['display_metadata'].get('title') or (
            json.loads(artifacts.extraction_version(session, active).metadata_json).get("title") if active else None)
        result["title"] = title if isinstance(title, str) and title.strip() else row.filename
        result["warnings"] = json.loads(active.warnings_json) if active else []
        latest = session.scalar(select(Job).where(Job.document_id == row.id)
                                .order_by(Job.created_at.desc(), Job.id.desc()).limit(1))
        result["latest_job"] = KnowledgeRepository._job(session, latest) if latest else None
        if details:
            result["versions"] = [KnowledgeRepository._version(session, version) for version in session.scalars(
                select(Version).where(Version.document_id == row.id).order_by(Version.created_at, Version.id))]
            result["jobs"] = [KnowledgeRepository._job(session, job) for job in session.scalars(
                select(Job).where(Job.document_id == row.id).order_by(Job.created_at, Job.id))]
        return result

    @staticmethod
    def _version(session, version):
        result = _serialize(version)
        owner = artifacts.extraction_version(session, version)
        if owner.id != version.id:
            result.update(metadata=json.loads(owner.metadata_json), raw_document=json.loads(owner.raw_document_json))
        return result

    @staticmethod
    def _base(session, row):
        from great_agent.knowledge.access import policy, can_manage
        value = policy(session, row.id)
        return {**_serialize(row), **{key:value[key] for key in ('visibility','publication_status','source_type')},
                'can_manage':can_manage(value)}

    @staticmethod
    def validate_base(name, visibility, source_type):
        from great_agent.knowledge.access import can_create_shared, principal, KnowledgeForbidden, require_current_account
        require_current_account()
        name = _string(name, "base name", 200).strip()
        if visibility not in ('shared','private') or source_type not in ('local_files','zotero_snapshot'):
            raise KnowledgeValidationError('invalid library type')
        if principal.get() == 'anonymous' or (visibility == 'private' and principal.get() is None):
            raise KnowledgeForbidden('创建文献库需要登录。')
        if visibility == 'shared' and not can_create_shared():
            raise KnowledgeForbidden('共享文献库需要管理员权限。')
        return name

    def _create_base(self, session, name, visibility, source_type):
        from great_agent.knowledge.access import BASE_SCHEMA, principal
        name = self.validate_base(name, visibility, source_type)
        row = Library(id=str(uuid4()), name=name)
        session.add(row)
        session.flush()
        if not pg.postgres(session):
            session.execute(text(BASE_SCHEMA))
        session.execute(text("""INSERT INTO knowledge_base_access
            (base_id,owner,visibility,source_type,publication_status) VALUES (:id,:owner,:visibility,:source,:status)"""),
            {'id':row.id,'owner':principal.get() or 'local','visibility':visibility,'source':source_type,
             'status':'published' if visibility=='shared' and principal.get() is None else 'draft'})
        return self._base(session,row)

    def create_base(self, name, visibility=None, source_type='local_files'):
        from great_agent.knowledge.access import principal
        if visibility is None:
            visibility = 'shared' if principal.get() is None else 'private'
        with self.sessions.begin() as session:
            self._begin(session)
            return self._create_base(session,name,visibility,source_type)

    def list_bases(self):
        from great_agent.knowledge.access import allowed
        with self.sessions() as session:
            return [self._base(session,row) for row in session.scalars(select(Library).order_by(Library.created_at, Library.id))
                    if allowed(session,row.id)]

    def get_base(self, base_id, *, manage=False):
        from great_agent.knowledge.access import require_manage
        with self.sessions() as session:
            row = self._require(session, Library, base_id)
            if manage:
                require_manage(session,base_id)
            return self._base(session,row)

    def publish_base(self, base_id, allow_partial=False):
        from great_agent.knowledge.access import require_manage
        with self.sessions.begin() as session:
            self._begin(session)
            row = self._require(session,Library,base_id)
            require_manage(session,base_id)
            base = self._base(session,row)
            if base['visibility']!='shared':
                raise KnowledgeConflict('请使用共享文献库发布。')
            if base['publication_status']=='published':
                return base
            docs = list(session.scalars(select(Document).where(Document.base_id==base_id,Document.enabled.is_(True))))
            if any(doc.status in _BUSY for doc in docs):
                raise KnowledgeConflict('文献仍在处理中。')
            ready = [doc for doc in docs if doc.active_version_id]
            if not ready or (len(ready)!=len(docs) and not allow_partial):
                raise KnowledgeConflict('至少需要一份可用文献，部分失败时请确认仅发布已就绪文献。')
            for doc in docs:
                if not doc.active_version_id:
                    doc.enabled = False
            session.execute(text("UPDATE knowledge_base_access SET publication_status='published' WHERE base_id=:id"),{'id':base_id})
            return self._base(session,row)

    def register_upload(self, base_id, sha256, size_bytes, media_type, original_relpath, filename, parser_name, *, source=None):
        with self.sessions.begin() as session:
            self._begin(session)
            return self._register_upload(session,base_id,sha256,size_bytes,media_type,original_relpath,filename,parser_name,source=source)

    def _register_upload(self, session, base_id, sha256, size_bytes, media_type, original_relpath, filename, parser_name, *, source=None):
        if not isinstance(sha256, str) or re.fullmatch(r"[0-9a-f]{64}", sha256) is None:
            raise KnowledgeValidationError("invalid SHA256")
        _integer(size_bytes, "size_bytes", 1)
        if media_type not in ("application/pdf", "text/plain", "text/markdown"):
            raise KnowledgeValidationError("unsupported media type")
        _string(filename, "filename", 255)
        _string(original_relpath, "original path", 300)
        source_path = PurePosixPath(original_relpath)
        if (source_path.is_absolute() or "\\" in original_relpath or ":" in original_relpath
                or ".." in source_path.parts or not source_path.parts or source_path.parts[0] != "blobs"):
            raise KnowledgeValidationError("invalid original path")
        _string(parser_name, "parser", 64)
        from great_agent.knowledge.access import require_manage
        require_manage(session,base_id)
        self._require(session, Library, base_id)
        blob = session.scalar(select(Blob).where(Blob.sha256 == sha256))
        if blob is None:
            blob = Blob(id=str(uuid4()), sha256=sha256, size_bytes=size_bytes, media_type=media_type,
                        original_relpath=original_relpath)
            session.add(blob)
            session.flush()
        elif blob.size_bytes != size_bytes:
            raise KnowledgeConflict("blob hash already registered with a different size")
        row = session.scalar(select(Document).where(Document.base_id == str(base_id), Document.blob_id == blob.id))
        duplicate = row is not None
        if row is None:
            row = Document(id=str(uuid4()), base_id=str(base_id), blob_id=blob.id,
                           filename=filename, enabled=True, status="queued")
            session.add(row)
            session.flush()
            job = Job(id=str(uuid4()), document_id=row.id, parser_name=parser_name,
                      request_id="upload", status="queued")
            session.add(job)
            session.flush()
        else:
            job = session.scalar(select(Job).where(Job.document_id == row.id)
                                 .order_by(Job.created_at.desc(), Job.id.desc()).limit(1))
        if source is not None:
            # Source publication and document registration commit together, including retries.
            from sqlalchemy import text
            from datetime import datetime, timezone
            if source.get('sha256') != sha256:
                raise KnowledgeValidationError('source file hash changed')
            require_source_connection(session,source,base_id=base_id)
            session.execute(text('''INSERT INTO tool_imports
                (id,connection_id,owner,base_id,document_id,sha256,attachment_key,provenance,created_at)
                VALUES (:id,:connection_id,:owner,:base_id,:document_id,:sha256,:attachment_key,:provenance,:created_at)
                ON CONFLICT(connection_id,base_id,attachment_key,sha256) DO UPDATE SET
                provenance=excluded.provenance,created_at=excluded.created_at'''),
                dict(id=str(uuid4()), connection_id=source['connection_id'], owner=source['owner'],
                     base_id=str(base_id), document_id=row.id, sha256=sha256, attachment_key=source['attachment_key'],
                     provenance=json.dumps(source, ensure_ascii=False), created_at=datetime.now(timezone.utc).isoformat()))
        result = {"document": self._document(session, row), "job": self._job(session, job), "duplicate": duplicate}
        if source and source.get('connector_import_operation_id'):
            # Document registration and its operation receipt commit together.
            session.execute(text("UPDATE source_import_operations SET state='succeeded',result=:result,error_code=NULL WHERE id=:id"),
                {'result': json.dumps(result, ensure_ascii=False), 'id': source['connector_import_operation_id']})
        return result

    @staticmethod
    def _display_titles(session, base_id=None, document_id=None):
        from great_agent.knowledge.access import principal

        owner = principal.get()
        if owner in (None, 'anonymous') or not (pg.postgres(session) or session.scalar(text(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_document_titles'"
        ))):
            return {}

        rows = session.execute(text("""
            SELECT t.document_id, t.custom_title
            FROM knowledge_document_titles t
            JOIN knowledge_documents d ON d.id = t.document_id
            WHERE (CAST(:base_id AS text) IS NULL OR d.base_id = :base_id) AND t.owner = :owner
              AND (CAST(:document_id AS text) IS NULL OR t.document_id = :document_id)
        """), {'base_id': base_id, 'owner': owner, 'document_id': document_id})
        return {row.document_id: row.custom_title for row in rows}

    def list_documents(self, base_id):
        from great_agent.knowledge.access import document_visible

        with self.sessions() as session:
            base = self._require(session, Library, base_id)
            titles = self._display_titles(session, base.id)
            rows = session.scalars(select(Document).where(Document.base_id == base.id)
                                   .order_by(Document.created_at, Document.id))
            items = []
            for row in rows:
                if document_visible(session, row.base_id, row.enabled):
                    item = self._document(session, row)
                    if row.id in titles:
                        item['custom_title'] = titles[row.id]
                    items.append(item)
            return items

    def get_document(self, document_id):
        with self.sessions() as session:
            row = self._require(session, Document, document_id)
            item = self._document(session, row, details=True)
            titles = self._display_titles(session, row.base_id, row.id)
            if row.id in titles:
                item['custom_title'] = titles[row.id]
            return item

    def rename_document(self, document_id, title):
        from great_agent.knowledge.access import KnowledgeForbidden, principal, require_current_account

        title = _string(title, 'document display title', 200).strip()
        with self.sessions.begin() as session:
            self._begin(session)
            require_current_account()
            owner = principal.get()
            if owner in (None, 'anonymous'):
                raise KnowledgeForbidden('重命名文献需要登录。')
            row = self._require(session, Document, document_id)
            # A shared document can have a different display title for each reader.
            session.execute(text("""
                INSERT INTO knowledge_document_titles (document_id, owner, custom_title)
                VALUES (:id, :owner, :title)
                ON CONFLICT (document_id, owner) DO UPDATE SET custom_title = excluded.custom_title
            """), {'id': row.id, 'owner': owner, 'title': title})
            return {'id': row.id, 'custom_title': title}

    def set_enabled(self, document_id, enabled):
        if not isinstance(enabled, bool):
            raise KnowledgeValidationError("enabled must be boolean")
        with self.sessions.begin() as session:
            self._begin(session)
            row = self._require(session, Document, document_id)
            from great_agent.knowledge.access import require_manage
            require_manage(session,row.base_id)
            row.enabled = enabled
            session.flush()
            return self._document(session, row)

    def queue_reparse(self, document_id, parser_name, request_id, *, validate_parser=None):
        _string(parser_name, "parser", 64)
        _string(request_id, "request ID", 128)
        with self.sessions.begin() as session:
            self._begin(session)
            document = self._require(session, Document, document_id)
            from great_agent.knowledge.access import require_manage
            require_manage(session,document.base_id)
            job = session.scalar(select(Job).where(Job.document_id == document.id, Job.request_id == request_id))
            if job:
                if job.parser_name != parser_name:
                    raise KnowledgeConflict("request ID already used for another parser")
                return self._job(session, job)
            if validate_parser is not None:
                validate_parser(parser_name)
            if session.scalar(select(Job.id).where(Job.document_id == document.id, Job.status.in_(_BUSY)).limit(1)):
                raise KnowledgeConflict("document already has an active ingestion job")
            job = Job(id=str(uuid4()), document_id=document.id, parser_name=parser_name,
                      request_id=request_id, status="queued")
            session.add(job)
            document.status = "queued"
            session.flush()
            return self._job(session, job)

    def get_job(self, job_id):
        with self.sessions() as session:
            job = self._require(session, Job, job_id)
            return self._job(session, job)

    def recover_jobs(self, owner_id, *, expired_before=None):
        _string(owner_id, "owner", 128)
        candidates = select(Job).where(Job.status.in_(_OWNED))
        if expired_before is not None:
            # This sweep runs between jobs on the sole worker. Never revoke another
            # worker's claim here. Startup recovery separately owns the OS/API lock.
            candidates = candidates.where(Job.owner_id == owner_id, Job.started_at <= expired_before)
            with self.sessions() as session:
                if not session.scalar(select(candidates.exists())):
                    return 0
        with self.sessions.begin() as session:
            self._begin(session)
            jobs = session.scalars(candidates).all()
            count = 0
            for job in jobs:
                if expired_before is not None:
                    # A known live owner failed to settle this lease even after
                    # repeated recovery polls. Retire the job rather than losing
                    # its retry count and starting the same bad parse forever.
                    self._fail(session, job, "ingestion_lease_expired", "入库租约已过期，请检查服务状态。")
                    count += 1
                elif job.owner_id != owner_id:
                    self._requeue(session, job)
                    count += 1
            return count

    def claim_job(self, owner_id):
        _string(owner_id, "owner", 128)
        # Idle polls share the database with chat. Recheck under the write
        # lock before claiming, since another worker may have taken the job.
        queued = select(Job).where(Job.status == "queued",
                                   or_(Job.started_at.is_(None), Job.started_at <= utc_now()))
        with self.sessions() as session:
            if not session.scalar(select(queued.exists())):
                return None
        with self.sessions.begin() as session:
            self._begin(session)
            if pg.postgres(session):
                queued = queued.with_for_update(skip_locked=True)
            job = session.scalar(queued.order_by(Job.created_at, Job.id).limit(1))
            if job is None:
                return None
            job.status, job.owner_id, job.started_at = "parsing", owner_id, utc_now()
            job.finished_at = None
            if job.error_code != "ingestion_retry":
                job.error_code, job.error_message = None, None
            document = session.get(Document, job.document_id)
            document.status = "parsing"
            session.flush()
            result = _serialize(job)
            if job.error_code == "ingestion_retry":
                result["_retry"] = json.loads(job.error_message)
                result.update(error_code=None, error_message=None)
            result["document"] = self._document(session, document)
            result["blob"] = result["document"]["blob"]
            return result

    @staticmethod
    def _owned(session, job_id, owner_id):
        job = session.get(Job, str(job_id))
        return job if job and job.owner_id == owner_id and job.status in _OWNED else None

    def mark_indexing(self, job_id, owner_id):
        with self.sessions.begin() as session:
            self._begin(session)
            job = self._owned(session, job_id, owner_id)
            if job is None:
                return False
            job.status = "indexing"
            session.get(Document, job.document_id).status = "indexing"
            return True

    @staticmethod
    def _validate_parsed(parsed):
        if not isinstance(parsed, dict):
            raise KnowledgeValidationError("parsed result must be an object")
        _json(parsed)
        parser = parsed.get("parser")
        if not isinstance(parser, dict) or not isinstance(parser.get("config"), dict):
            raise KnowledgeValidationError("invalid parser metadata")
        _string(parser.get("name"), "parser name", 64)
        _string(parser.get("version"), "parser version", 100)
        if not isinstance(parsed.get("metadata"), dict):
            raise KnowledgeValidationError("metadata must be an object")
        warnings = parsed.get("warnings")
        if not isinstance(warnings, list) or any(not isinstance(value, str) for value in warnings):
            raise KnowledgeValidationError("warnings must be strings")
        pages, elements, chunks = (parsed.get(key) for key in ("pages", "elements", "chunks"))
        if not all(isinstance(rows, list) for rows in (pages, elements, chunks)) or not pages or not chunks:
            raise KnowledgeValidationError("cannot publish an empty index")
        page_map = {}
        for page in pages:
            if not isinstance(page, dict):
                raise KnowledgeValidationError("invalid page")
            index = _integer(page.get("page_index"), "page index")
            if index in page_map:
                raise KnowledgeValidationError("duplicate page index")
            for key in ("width", "height"):
                value = page.get(key)
                if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                          or not math.isfinite(value) or value <= 0):
                    raise KnowledgeValidationError("invalid page dimensions")
            _string(page.get("page_label"), "page label", empty=True)
            _string(page.get("role"), "page role", 64)
            _string(page.get("raw_text"), "raw page text", empty=True)
            page_map[index] = page

        def validate_locations(locations):
            if not isinstance(locations, list) or not locations:
                raise KnowledgeValidationError("source locations required")
            for location in locations:
                if not isinstance(location, dict):
                    raise KnowledgeValidationError("invalid location")
                index = _integer(location.get("page_index"), "location page index")
                if index not in page_map:
                    raise KnowledgeValidationError("unknown location page")
                page = page_map[index]
                if location.get("page_label") != page["page_label"]:
                    raise KnowledgeValidationError("inconsistent location page label")
                bbox = location.get("bbox")
                # Text files have no physical coordinates; explicit null is valid.
                if bbox is None:
                    if page.get("width") is not None or page.get("height") is not None:
                        raise KnowledgeValidationError("physical page requires bbox")
                    continue
                if (not isinstance(bbox, list) or len(bbox) != 4
                        or any(isinstance(n, bool) or not isinstance(n, (int, float)) or not math.isfinite(n) for n in bbox)):
                    raise KnowledgeValidationError("invalid bounding box")
                x0, y0, x1, y1 = bbox
                if x0 < 0 or y0 < 0 or x1 < x0 or y1 < y0:
                    raise KnowledgeValidationError("invalid bounding box bounds")
                if ((page.get("width") is not None and x1 > page["width"])
                        or (page.get("height") is not None and y1 > page["height"])):
                    raise KnowledgeValidationError("bounding box exceeds page")

        def validate_block(block):
            if not isinstance(block, dict):
                raise KnowledgeValidationError("invalid source block")
            _string(block.get("kind"), "block kind", 64)
            _string(block.get("text"), "block text", empty=True)
            if block.get("section") is not None:
                _string(block["section"], "block section", empty=True)
            flags = block.get("quality_flags")
            if not isinstance(flags, list) or any(not isinstance(flag, str) for flag in flags):
                raise KnowledgeValidationError("invalid quality flags")
            validate_locations(block.get("locations"))

        element_ids = set()
        for element in elements:
            validate_block(element)
            identifier = _string(element.get("id"), "element ID", 200)
            if identifier in element_ids:
                raise KnowledgeValidationError("duplicate element ID")
            element_ids.add(identifier)
        ordinals = set()
        for chunk in chunks:
            validate_block(chunk)
            _string(chunk["text"], "chunk text")
            ordinal = _integer(chunk.get("ordinal"), "chunk ordinal")
            if ordinal in ordinals:
                raise KnowledgeValidationError("duplicate chunk ordinal")
            ordinals.add(ordinal)
            refs = chunk.get("element_ids")
            if not isinstance(refs, list) or not refs or any(not isinstance(ref, str) or ref not in element_ids for ref in refs):
                raise KnowledgeValidationError("unknown chunk element reference")

    @staticmethod
    def _parse_fingerprint(blob_sha, descriptor):
        return hashlib.sha256(_json({"blob": blob_sha, "parse_cache": descriptor}).encode("utf-8")).hexdigest()

    def claim_extraction(self, job_id, owner_id, descriptor):
        """A reservation follows the durable job lease and is released by every terminal path."""
        with self.sessions.begin() as session:
            self._begin(session)
            job = self._owned(session, job_id, owner_id)
            if job is None:
                return "finished"
            document = session.get(Document, job.document_id)
            blob = session.get(Blob, document.blob_id)
            parse_key, _, _ = artifacts.processing_keys(blob.sha256, descriptor)
            if session.get(ExtractionClaim, parse_key):
                return "busy"
            session.add(ExtractionClaim(parse_key=parse_key, job_id=job.id, owner_id=owner_id))
            return "claimed"

    @staticmethod
    def _finish(session, job, document, version, blob, artifact, *, promote=False, source_head=None):
        if pg.postgres(session):
            # All expensive work is private to this transaction, including COPY.
            # The index publisher holds the generation's shared advisory lock
            # through commit. Only serialize the final pointer change. Select
            # scalar values to avoid reading the pre-staging ORM identity map.
            session.flush()
            pg.lock(session)
            registry = artifacts.Artifact
            current = session.execute(
                select(Job.owner_id, Job.status, Job.started_at, Job.parser_name,
                       Document.id, Document.active_version_id, Blob.id, Blob.sha256,
                       registry.id)
                .select_from(Job).join(Document, Document.id == Job.document_id)
                .join(Blob, Blob.id == Document.blob_id)
                .join(registry, registry.blob_id == Blob.id)
                .where(Job.id == job.id, registry.chunk_key == artifact.chunk_key,
                       registry.content_hash == artifact.content_hash)
            ).one_or_none()
            expected = (job.owner_id, job.status, job.started_at, job.parser_name,
                        document.id, document.active_version_id, blob.id, blob.sha256, artifact.id)
            if current != expected:
                raise KnowledgeConflict("publication ownership or source changed")
            if source_head is not None:
                from great_agent.db.knowledge_models import KnowledgeExtractionHeadModel as Head
                if session.scalar(select(Head.artifact_id).where(Head.parse_key == artifact.parse_key)) != source_head:
                    raise KnowledgeConflict("reused extraction changed")
        if promote:
            KnowledgeRepository._promote_extraction(session, artifact)
        document.active_version_id, document.status = version.id, version.status
        job.status = "completed" if version.status == "ready" else version.status
        job.error_code, job.error_message = None, None
        job.finished_at = utc_now()
        session.execute(delete(ExtractionClaim).where(ExtractionClaim.job_id == job.id))
        return True

    @staticmethod
    def _new_version(session, job, document, fingerprint, parser, warnings, *,
                     metadata=None, raw=None):
        version = Version(id=str(uuid4()), document_id=document.id, job_id=job.id,
                          status="completed_with_warnings" if warnings else "ready",
                          fingerprint=fingerprint, parser_name=parser["name"], parser_version=parser["version"],
                          parser_config_json=_json(parser["config"]), metadata_json=_json(metadata or {}),
                          warnings_json=_json(warnings), raw_document_json=_json(raw))
        session.add(version)
        session.flush()
        return version

    def _attach(self, session, job, document, blob, artifact, descriptor, fingerprint, *,
                promote=False, source_head=None):
        source = session.get(Version, artifact.chunk_version_id)
        parser = {"name": source.parser_name, "version": source.parser_version,
                  "config": json.loads(source.parser_config_json)}
        if descriptor is not None:
            parser["config"]["ingestion_adapter"] = descriptor
        version = self._new_version(session, job, document, fingerprint, parser, json.loads(source.warnings_json))
        artifacts.add_shells(session, version, artifact.parse_version_id, artifact.chunk_version_id)
        session.add(artifacts.Binding(version_id=version.id, artifact_id=artifact.id))
        return self._finish(session, job, document, version, blob, artifact,
                            promote=promote, source_head=source_head)

    @staticmethod
    def _promote_extraction(session, artifact):
        from great_agent.db.knowledge_models import KnowledgeExtractionHeadModel as Head
        session.merge(Head(parse_key=artifact.parse_key, artifact_id=artifact.id))

    def _register_legacy(self, session, blob, parse_key):
        candidates = session.scalars(select(Version).join(Document, Version.document_id == Document.id)
            .outerjoin(artifacts.Binding, artifacts.Binding.version_id == Version.id)
            .where(Document.blob_id == blob.id, artifacts.Binding.version_id.is_(None), Version.status.in_(_PUBLISHED))
            .order_by(Version.created_at.desc(), Version.id.desc()))
        for source in candidates:
            try:
                descriptor = json.loads(source.parser_config_json).get("ingestion_adapter")
                if not descriptor or source.fingerprint != self._parse_fingerprint(blob.sha256, descriptor):
                    continue
                keys = artifacts.processing_keys(blob.sha256, descriptor)
                if keys[0] != parse_key:
                    continue
                db = pg.reader(session)
                parsed = artifacts.stored_extraction(db, source.id)
                parsed["chunks"] = artifacts.stored_chunks(db, source.id)
                self._validate_parsed(parsed)
            except (ValueError, KeyError, TypeError, AttributeError):
                # Old/incomplete layouts keep their original IDs and remain readable.
                continue
            extraction_hash, content_hash = artifacts.result_hashes(parsed)
            artifact = artifacts.Artifact(id=str(uuid4()), blob_id=blob.id, parse_key=keys[0],
                chunk_key=keys[1], fts_key=keys[2], extraction_hash=extraction_hash, content_hash=content_hash,
                page_count=len(parsed["pages"]), element_count=len(parsed["elements"]), chunk_count=len(parsed["chunks"]),
                parse_version_id=source.id, chunk_version_id=source.id)
            session.add(artifact)
            session.flush()
            session.add(artifacts.Binding(version_id=source.id, artifact_id=artifact.id))
            self._promote_extraction(session, artifact)
            return artifact
        return None

    def reuse_parsed_job(self, job_id, owner_id, descriptor):
        with self.sessions.begin() as session:
            if not pg.postgres(session):
                self._begin(session)
            job = self._owned(session, job_id, owner_id)
            if not job or job.request_id != "upload":
                return False
            document = session.get(Document, job.document_id)
            blob = session.get(Blob, document.blob_id)
            fingerprint = self._parse_fingerprint(blob.sha256, descriptor)
            keys = artifacts.processing_keys(blob.sha256, descriptor)
            from great_agent.db.knowledge_models import KnowledgeExtractionHeadModel as Head
            ensure_lexical_generation(session.connection())
            head = session.get(Head, keys[0])
            extracted = session.get(artifacts.Artifact, head.artifact_id) if head else self._register_legacy(session, blob, keys[0])
            if extracted is None:
                return False
            artifact = extracted
            if extracted.chunk_key != keys[1]:
                registry = artifacts.Artifact
                artifact = session.scalar(select(registry)
                    .join(artifacts.Binding, artifacts.Binding.artifact_id == registry.id)
                    .where(registry.chunk_key == keys[1], registry.extraction_hash == extracted.extraction_hash)
                    .order_by(text(f"knowledge_artifact_bindings.{pg.creation_order(session)} DESC")).limit(1))
            if artifact:
                return self._attach(session, job, document, blob, artifact, descriptor, fingerprint,
                                    source_head=extracted.id)
            parsed = artifacts.stored_extraction(pg.reader(session), extracted.parse_version_id)
            parsed = artifacts.rechunk(parsed, descriptor["config"])
            self._validate_parsed(parsed)
            return self._publish(session, job, document, blob, parsed, descriptor, keys, fingerprint,
                                 extracted=extracted)

    def publish_job(self, job_id, owner_id, parsed_dict, *, cache_descriptor=None):
        with self.sessions.begin() as session:
            if not pg.postgres(session):
                self._begin(session)
            job = self._owned(session, job_id, owner_id)
            if job is None:
                return False
            self._validate_parsed(parsed_dict)
            ensure_lexical_generation(session.connection())
            document = session.get(Document, job.document_id)
            blob = session.get(Blob, document.blob_id)
            if cache_descriptor is not None:
                config = cache_descriptor["config"]
                if any(key in config and parsed_dict["parser"]["config"].get(key) != config[key]
                       for key in artifacts.CHUNK_OPTIONS):
                    parsed_dict = artifacts.rechunk(parsed_dict, config)
                    self._validate_parsed(parsed_dict)
            parser = parsed_dict["parser"]
            fingerprint = (self._parse_fingerprint(blob.sha256, cache_descriptor) if cache_descriptor is not None
                           else hashlib.sha256(_json({"blob": blob.sha256, "parser": parser}).encode()).hexdigest())
            # A direct publication lacks a pre-extraction descriptor. Its output
            # is still deduplicated by content, but cannot authorize a later skip.
            descriptor = cache_descriptor or {**parser, "mode": "direct_publication"}
            keys = artifacts.processing_keys(blob.sha256, descriptor)
            return self._publish(session, job, document, blob, parsed_dict, cache_descriptor, keys, fingerprint)

    def _publish(self, session, job, document, blob, parsed, descriptor, keys, fingerprint, extracted=None):
        actual_parse = extracted is None
        source_head = extracted.id if extracted else None
        extraction_hash, content_hash = artifacts.result_hashes(parsed)
        registry = artifacts.Artifact
        existing = session.scalar(select(registry).where(registry.chunk_key == keys[1],
                                                         registry.content_hash == content_hash))
        if existing:
            return self._attach(session, job, document, blob, existing, descriptor, fingerprint,
                                promote=actual_parse, source_head=source_head)
        if extracted is None:
            extracted = session.scalar(select(registry).where(registry.parse_key == keys[0],
                registry.extraction_hash == extraction_hash).limit(1))
        parser = dict(parsed["parser"])
        if descriptor is not None:
            parser["config"] = {**parser["config"], "ingestion_adapter": descriptor}
        version = self._new_version(session, job, document, fingerprint, parser, parsed["warnings"],
            metadata=None if extracted else parsed["metadata"], raw=None if extracted else parsed.get("raw_document"))
        if extracted:
            element_map = artifacts.add_shells(session, version, extracted.parse_version_id)
        else:
            for page in parsed["pages"]:
                session.add(Page(id=str(uuid4()), version_id=version.id, **page))
            element_map = {element["id"]: str(uuid4()) for element in parsed["elements"]}
            for e in parsed["elements"]:
                session.add(Element(id=element_map[e["id"]], version_id=version.id, source_id=e["id"],
                    kind=e["kind"], text=e["text"], section=e.get("section") or "", locations_json=_json(e["locations"]),
                    quality_flags_json=_json(e["quality_flags"]), structure_json=_json(e.get("structure"))))
        records = []
        for c in parsed["chunks"]:
            identifier = str(uuid4())
            if c["text"]:
                records.append((identifier, c["text"], c.get("section") or ""))
            session.add(Chunk(id=identifier, document_id=document.id, version_id=version.id,
                ordinal=c["ordinal"], kind=c["kind"], text=c["text"], section=c.get("section") or "",
                locations_json=_json(c["locations"]), element_ids_json=_json([element_map[i] for i in c["element_ids"]]),
                quality_flags_json=_json(c["quality_flags"])))
        artifact = registry(id=str(uuid4()), blob_id=blob.id, parse_key=keys[0], chunk_key=keys[1], fts_key=keys[2],
            extraction_hash=extraction_hash, content_hash=content_hash, chunk_version_id=version.id,
            page_count=len(parsed["pages"]), element_count=len(parsed["elements"]), chunk_count=len(parsed["chunks"]),
            parse_version_id=extracted.parse_version_id if extracted else version.id)
        session.add(artifact)
        session.flush()
        if pg.postgres(session) and records:
            from great_agent.pg.lexical_index import index_version
            index_version(session.connection().connection.driver_connection, version.id, rows=tuple(records))
        session.add(artifacts.Binding(version_id=version.id, artifact_id=artifact.id))
        return self._finish(session, job, document, version, blob, artifact,
                            promote=actual_parse, source_head=source_head)

    def fail_job(self, job_id, owner_id, error_code, error_message):
        _string(error_code, "error code", 100)
        _string(error_message, "error message", 10000)
        with self.sessions.begin() as session:
            self._begin(session)
            job = self._owned(session, job_id, owner_id)
            if job is None:
                return False
            self._fail(session, job, error_code, error_message)
            return True

    @staticmethod
    def _fail(session, job, error_code, error_message):
        session.execute(delete(ExtractionClaim).where(ExtractionClaim.job_id == job.id))
        job.status, job.error_code, job.error_message, job.finished_at = "failed", error_code, error_message, utc_now()
        document = session.get(Document, job.document_id)
        old = session.get(Version, document.active_version_id) if document.active_version_id else None
        document.status = old.status if old else "failed"

    @staticmethod
    def _requeue(session, job):
        session.execute(delete(ExtractionClaim).where(ExtractionClaim.job_id == job.id))
        job.status, job.owner_id, job.started_at, job.finished_at = "queued", None, None, None
        session.get(Document, job.document_id).status = "queued"

    def release_job(self, job_id, owner_id):
        with self.sessions.begin() as session:
            self._begin(session)
            job = self._owned(session, job_id, owner_id)
            if job is None:
                return False
            self._requeue(session, job)
            return True

    def defer_job(self, job_id, owner_id, retry, delay):
        """Release the extraction key and record a due time atomically.

        A queued job has no running lease. Its started_at stores the earliest
        claim time until claim_job installs a real lease. A retry checkpoint
        contains counters and content digests only, never extracted text.
        """
        with self.sessions.begin() as session:
            self._begin(session)
            job = self._owned(session, job_id, owner_id)
            if not job:
                return False
            self._requeue(session, job)
            job.started_at = utc_now() + timedelta(seconds=delay)
            job.error_code, job.error_message = "ingestion_retry", _json(retry)
            return True

    def publication_state(self, job_id, owner_id):
        """Resolve an uncertain commit in a fresh transaction before replay."""
        with self.sessions() as session:
            row = session.execute(select(Job.status, Job.owner_id, Version.id)
                .outerjoin(Version, Version.job_id == Job.id).where(Job.id == job_id)).one_or_none()
            if row and row[2] and row[0] in ("completed", "completed_with_warnings"):
                return "committed"
            if row and not row[2] and row[0] in _OWNED and row[1] == owner_id:
                return "owned"
            return "lost"

    def list_chunks(self, document_id, version_id=None, offset=0, limit=50):
        _integer(offset, "offset")
        _integer(limit, "limit", 1, 200)
        with self.sessions() as session:
            document = self._require(session, Document, document_id)
            if not document.enabled:
                raise KnowledgeNotFound("document is disabled")
            selected_version = version_id if version_id is not None else document.active_version_id
            if selected_version is None:
                return {"items": [], "total": 0}
            version = self._require(session, Version, selected_version)
            if version.document_id != document.id or version.status not in _PUBLISHED:
                raise KnowledgeNotFound("unknown published version")
            filters = (Chunk.document_id == document.id, Chunk.version_id == version.id)
            total = session.scalar(select(func.count()).select_from(Chunk).where(*filters))
            chunks = artifacts.CHUNKS
            items = [_serialize(row) for row in session.execute(select(chunks).where(
                chunks.c.document_id == document.id, chunks.c.version_id == version.id)
                .order_by(chunks.c.ordinal).offset(offset).limit(limit))]
            return {"items": items, "total": total}

    def get_chunk(self, chunk_id):
        with self.sessions() as session:
            chunk = self._require(session, Chunk, chunk_id)
            document = self._require(session, Document, chunk.document_id)
            version = self._require(session, Version, chunk.version_id)
            if not document.enabled or version.status not in _PUBLISHED:
                raise KnowledgeNotFound("chunk source is unavailable")
            resolved = artifacts.read_chunk(session, chunk.id)
            if resolved is None:
                raise KnowledgeNotFound("chunk source is unavailable")
            return _serialize(resolved)

    def _search_pg_items(self, session, base_id, matches, document_ids=None):
        """Fetch local shells, canonical text and document metadata in batches."""
        if not matches:
            return []
        chunks = artifacts.CHUNKS
        extraction = Version.__table__.alias("extraction")
        rows = session.execute(
            select(chunks, Document.filename, extraction.c.metadata_json.label("document_metadata_json"))
            .select_from(chunks)
            .join(Document, Document.id == chunks.c.document_id)
            .join(Version, Version.id == chunks.c.version_id)
            .outerjoin(artifacts.Binding, artifacts.Binding.version_id == Version.id)
            .outerjoin(artifacts.Artifact, artifacts.Artifact.id == artifacts.Binding.artifact_id)
            .join(extraction, extraction.c.id == func.coalesce(artifacts.Artifact.parse_version_id, Version.id))
            .where(Document.base_id == str(base_id), Document.enabled.is_(True),
                   Document.id.in_(document_ids) if document_ids is not None else True,
                   Document.active_version_id == Version.id, Version.document_id == Document.id,
                   Version.status.in_(_PUBLISHED), chunks.c.id.in_([key for key, _ in matches]))
        ).all()
        if not rows:
            return []
        titles = {}
        latest = text("""
            SELECT document_id, provenance FROM (
                SELECT document_id, provenance, row_number() OVER (
                  PARTITION BY document_id ORDER BY created_at DESC, id DESC) AS import_rank
                FROM tool_imports WHERE document_id IN :ids
            ) ranked WHERE import_rank=1
        """).bindparams(bindparam("ids", expanding=True))
        for identifier, provenance in session.execute(latest, {"ids": list({r.document_id for r in rows})}):
            if provenance:
                titles[identifier] = json.loads(provenance).get("display_metadata", {}).get("title")
        # A library can be withdrawn while the search is running.
        self._require(session, Library, base_id)
        parents = {}
        for row in rows:
            item = _serialize(row)
            metadata = item.pop("document_metadata")
            title = titles.get(row.document_id) or metadata.get("title") or row.filename
            item.update(title=title, base_id=str(base_id), chunk_id=row.id)
            parents[row.id] = item
        return [{**parents[key], "score": float(score)} for key, score in matches if key in parents]

    def search(self, base_id, query, document_ids=None, limit=8):
        _string(query, "query", 4000, empty=True)
        _integer(limit, "limit", 1, 50)
        if document_ids is not None and (not isinstance(document_ids, list)
                or len(document_ids) > 200 or any(not isinstance(identifier, str) for identifier in document_ids)):
            raise KnowledgeValidationError("invalid document IDs")
        # Quoting every term removes FTS operators/column selectors and all SQL
        # values stay bound. Scientific words remain a lexical OR query.
        terms = _lexical_terms(query)
        with self.sessions.begin() as session:
            self._require(session, Library, base_id)
            if not terms or document_ids == []:
                return {"mode": "lexical", "items": []}
            if pg.postgres(session):
                from great_agent.pg.search import lexical
                matches = lexical(session, base_id, query, limit, document_ids, expanded=terms)
                return {"mode": "lexical", "items": self._search_pg_items(session, base_id, matches, document_ids)}
            else:
                ensure_lexical_generation(session.connection())
                match = " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)
                parameters = {"base_id": str(base_id), "match": match, "limit": limit}
                extra = ""
                if document_ids is not None:
                    parameters.update({f"doc{index}": value for index, value in enumerate(document_ids)})
                    extra = " AND d.id IN (" + ",".join(f":doc{index}" for index in range(len(document_ids))) + ")"
                matches = session.execute(text("""SELECT c.id, bm25(knowledge_chunks_fts) AS score
                    """ + artifacts.FTS_FROM + """
                    WHERE knowledge_chunks_fts MATCH :match AND d.base_id=:base_id
                    AND d.enabled=1 AND d.active_version_id=c.version_id
                    AND v.status IN ('ready','completed_with_warnings')""" + extra +
                    " ORDER BY score, c.ordinal, c.id LIMIT :limit"), parameters).all()
            items = []
            titles = {}
            for identifier, score in matches:
                chunk = session.get(Chunk, identifier)
                document = session.get(Document, chunk.document_id)
                version = session.get(Version, chunk.version_id)
                resolved = artifacts.read_chunk(session, chunk.id)
                if resolved is None:
                    continue
                result = _serialize(resolved)
                if document.id not in titles:
                    titles[document.id] = display_metadata(session,document.id).get('title') or (
                        json.loads(artifacts.extraction_version(session,version).metadata_json).get('title') or document.filename)
                result.update(filename=document.filename, title=titles[document.id], base_id=document.base_id,
                              chunk_id=chunk.id, score=float(score))
                items.append(result)
            return {"mode": "lexical", "items": items}
