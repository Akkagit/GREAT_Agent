"""Transactional knowledge turns. Evidence is immutable data, never SDK state."""
from __future__ import annotations
from great_agent.pg import runtime as pg
from great_agent.pg.runs import run_type

import hashlib
import json
import math
import os
import re
import time
from contextlib import contextmanager
from uuid import uuid4

from sqlalchemy import select, text, tuple_

from great_agent.adapters.model_provider import MODEL_ERROR_MESSAGES
from great_agent.db import knowledge_artifacts as artifacts
from great_agent.db.knowledge_schema import ensure_lexical_generation
from great_agent.db.conversation_models import (
    ConversationModel as Conversation,
    ConversationMessageModel as Message, ConversationEventModel as Event,
)
from great_agent.db.conversation_repository import ConversationRepository, ConversationConflict
from great_agent.db.knowledge_chat_models import (
    KnowledgeConversationBindingModel as Binding, KnowledgeRetrievalTraceModel as Trace,
    KnowledgeMessageCitationModel as Citation,
)
from great_agent.db.knowledge_models import (
    KnowledgeBaseModel as Library, KnowledgeBlobModel as Blob,
    KnowledgeDocumentModel as Document, KnowledgeVersionModel as Version,
    KnowledgeChunkModel as Chunk,
    KnowledgePageModel as Page,
)
from great_agent.db.knowledge_repository import _lexical_terms, _serialize, display_metadata
from great_agent.knowledge.conversation_preferences import DEFAULT_TITLE, analysis_budget, normalize_title
from great_agent.knowledge.turn_intent import paper_section_role
from great_agent.knowledge.web_search import cited_web_blocks


class KnowledgeChatNotFound(Exception):
    pass


class KnowledgeChatConflict(ConversationConflict):
    pass


class KnowledgeChatValidationError(ValueError):
    pass


class KnowledgeChatScopeChanged(KnowledgeChatValidationError):
    pass


_PUBLISHED = ('ready', 'completed_with_warnings')


def _json(value):
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as error:
        raise KnowledgeChatValidationError('invalid JSON data') from error


def _string(value, label, maximum=4000):
    if not isinstance(value, str) or not value.strip() or '\0' in value or len(value) > maximum:
        raise KnowledgeChatValidationError(f'invalid {label}')
    return value


class KnowledgeChatRepository:
    def __init__(self, sessions):
        self.sessions = sessions
        self.conversations = ConversationRepository(sessions)

    @staticmethod
    def _begin(session):
        pg.lock(session)

    @staticmethod
    def _require(session, model, identifier):
        row = session.get(model, str(identifier))
        if row is None:
            raise KnowledgeChatNotFound('knowledge source or conversation not found')
        from great_agent.knowledge.access import require_row
        try:require_row(session,row)
        except Exception as error:
            from great_agent.db.knowledge_repository import KnowledgeNotFound
            if isinstance(error,KnowledgeNotFound):raise KnowledgeChatNotFound('knowledge source unavailable') from None
            raise
        return row

    def _conversation(self, session, conversation_id):
        conversation = self._require(session, Conversation, conversation_id)
        binding = session.get(Binding, conversation.id)
        if binding is None or conversation.scope != f'knowledge:{conversation.id}':
            raise KnowledgeChatNotFound('unknown knowledge conversation')
        return conversation, binding

    @staticmethod
    def _binding(binding):
        return {'base_id': binding.base_id, 'scope_mode': binding.scope_mode,
                'document_ids': json.loads(binding.document_ids_json),
                'model_profile_id': binding.model_profile_id, 'binding_revision': binding.binding_revision}

    def _validate_binding(self, session, base_id, scope_mode, document_ids, model_profile_id):
        if base_id is not None:
            self._require(session, Library, base_id)
        elif scope_mode!='selected' or document_ids!=[]:
            raise KnowledgeChatValidationError('unbound conversations require an empty selected scope')
        _string(model_profile_id, 'model profile', 100)
        if scope_mode not in ('selected', 'all_enabled'):
            raise KnowledgeChatValidationError('invalid scope mode')
        if (not isinstance(document_ids, list) or len(document_ids) > 200
                or any(not isinstance(identifier, str) or not identifier for identifier in document_ids)):
            raise KnowledgeChatValidationError('invalid document IDs')
        document_ids = list(dict.fromkeys(document_ids))
        for identifier in document_ids:
            document = session.get(Document, identifier)
            if document is None or document.base_id != str(base_id) or not document.enabled:
                raise KnowledgeChatValidationError('document outside available library scope')
        return document_ids if scope_mode == 'selected' else []

    def create_conversation(self, *, base_id, document_ids, scope_mode='selected', model_profile_id='default', title=None):
        if title is not None:
            _string(title, 'title', 200)
        with self.sessions.begin() as session:
            self._begin(session)
            documents = self._validate_binding(session, base_id, scope_mode, document_ids, model_profile_id)
            from great_agent.knowledge.access import CONVERSATION_SCHEMA,principal,require_current_account,KnowledgeForbidden
            if base_id is None:
                require_current_account()
                if principal.get()=='anonymous':
                    raise KnowledgeForbidden('创建会话需要登录。')
            identifier = str(uuid4())
            conversation = Conversation(id=identifier, scope=f'knowledge:{identifier}',
                                        title=title or DEFAULT_TITLE, state_json='{}')
            session.add(conversation)
            session.flush()
            binding = Binding(conversation_id=identifier, base_id=str(base_id) if base_id is not None else None, scope_mode=scope_mode,
                              document_ids_json=_json(documents), model_profile_id=model_profile_id, binding_revision=1)
            session.add(binding)
            session.flush()
            if principal.get() is not None or (scope_mode=='selected' and not documents):
                if not pg.postgres(session):
                    session.execute(text(CONVERSATION_SCHEMA))
                session.execute(text('''INSERT INTO knowledge_conversation_access
                    (conversation_id,owner,visibility) VALUES (:id,:owner,'private')'''),
                    {'id':identifier,'owner':principal.get() or 'local'})
            return self._detail(session, conversation, binding)

    def list_conversations(self, base_id=None, *, unbound=False):
        if unbound and base_id is not None:
            raise KnowledgeChatValidationError('conflicting conversation filters')
        with self.sessions() as session:
            query = select(Conversation, Binding).join(Binding, Binding.conversation_id == Conversation.id)
            if base_id is not None:
                query = query.where(Binding.base_id == str(base_id))
            elif unbound:
                query = query.where(Binding.base_id.is_(None))
            from great_agent.knowledge.access import allowed,conversation_allowed
            return [self._detail(session, conversation, binding) for conversation, binding in
                    session.execute(query.order_by(Conversation.id)) if conversation_allowed(session,conversation.id)
                    and (binding.base_id is None or allowed(session,binding.base_id))]

    def _detail(self, session, conversation, binding):
        rows = session.scalars(select(Message).where(Message.conversation_id == conversation.id).order_by(Message.sequence))
        messages = []
        latest_run_id = None
        formula_sources=set()
        for row in rows:
            latest_run_id = row.run_id
            message = self.conversations.serialize(row)
            topic_trace = session.get(Trace, row.run_id)
            if row.role == 'assistant' and topic_trace is not None and not self._zotero_available(session, topic_trace):
                message['blocks'] = [{'type': 'text', 'text': '该次 Zotero 检索的连接权限或范围已变化，结果暂不可用。'}]
                message['can_rename'] = False
            elif row.role == 'assistant' and row.status == 'completed':
                message['custom_title'] = row.custom_title
            for block in message['blocks']:
                if block.get('type') == 'citation':
                    citation = session.scalar(select(Citation).where(Citation.message_id == row.id,
                                                                    Citation.source_id == block.get('source_id')))
                    if citation is not None:
                        block.pop('formula_transcriptions',None)
                        block.update(self._citation(session, conversation, citation,formula_sources=formula_sources))
            messages.append(message)
        trace = session.get(Trace, conversation.active_run_id) if conversation.active_run_id else None
        mode_trace = trace or (session.get(Trace, latest_run_id) if latest_run_id else None)
        from great_agent.knowledge.access import can_manage, conversation_policy
        policy = conversation_policy(session, conversation.id)
        return {'id': conversation.id, 'title': conversation.title, 'custom_title': conversation.custom_title,
                'binding': self._binding(binding), 'visibility': policy['visibility'], 'can_rename': can_manage(policy),
                'messages': messages, 'active_run_id': conversation.active_run_id,
                'stage': trace.stage if trace else None,
                'retrieval_mode': mode_trace.mode if mode_trace else None,
                'retrieval_summary': self._trace_summary(session, mode_trace) if mode_trace else None}

    def _zotero_available(self, session, trace):
        if trace.mode != 'zotero_research':
            return True
        from great_agent.knowledge.access import principal
        snapshot = json.loads(trace.snapshot_json)
        scopes = json.loads(trace.timings_json).get('zotero_scope', [])
        if not scopes:
            return True  # Planning/privacy messages contain no library records.
        owner = principal.get() or 'local'
        if snapshot.get('visibility') != 'private' or snapshot.get('owner') != owner:
            return False
        enabled = session.execute(text("SELECT enabled FROM tool_services WHERE id='zotero'")).scalar()
        if not enabled:
            return False
        for scope in scopes:
            if scope.get('backend') == 'local':
                from pathlib import Path
                from types import SimpleNamespace
                from great_agent.tools.live_zotero import local_allowed
                if pg.postgres(session):
                    return False
                database_path = Path(session.get_bind().url.database)
                if not local_allowed(SimpleNamespace(path=database_path), owner):
                    return False
            row = session.execute(text('''SELECT id,backend,library_type,library_id,collection_key
                FROM tool_connections WHERE id=:id AND owner=:owner AND enabled=1'''),
                {'id': scope.get('id'), 'owner': owner}).mappings().first()
            if not row or any(str(row[k]) != str(scope.get(k, '')) for k in row):
                return False
        return True

    def _trace_summary(self, session, trace):
        snapshot=json.loads(trace.snapshot_json)
        run=session.get(run_type(session),trace.run_id)
        library=session.get(Library,snapshot['base_id']) if snapshot.get('base_id') else None
        summary={'run_id':trace.run_id,'request_id':run.request_id if run else None,
            'base_id':snapshot.get('base_id'),
            'base_name':(snapshot.get('base_name') or (library.name if library else '文献库')) if snapshot.get('base_id') else '',
            'scope_mode':snapshot.get('scope_mode'),'document_count':len(snapshot.get('document_versions',[])),
            'mode':trace.mode,'available':True}
        try:
            self._revalidate(session,snapshot)
            if not self._zotero_available(session, trace):
                raise KnowledgeChatScopeChanged('zotero scope changed')
        except (KnowledgeChatValidationError,KnowledgeChatNotFound):
            return {**summary,'available':False,'queries':[],'documents':[],'hit_count':0,'evidence_count':0}
        evidence=json.loads(trace.evidence_json)
        candidates=json.loads(trace.candidates_json)
        timings = json.loads(trace.timings_json)
        for key in ('document_coverage', 'semantic_coverage', 'channel_hit_counts'):
            if isinstance(timings.get(key), dict):
                summary[key] = timings[key]
        for key in ('retrieval_rounds', 'max_retrieval_rounds', 'physical_model_requests', 'max_model_requests'):
            if type(timings.get(key)) is int:
                summary[key] = timings[key]
        if isinstance(timings.get('retrieval_stop_reason'), str):
            summary['retrieval_stop_reason'] = timings['retrieval_stop_reason']
        topic_summary = timings.get('zotero_research')
        if trace.mode == 'zotero_research' and isinstance(topic_summary, dict):
            summary['zotero_research'] = topic_summary
        source_ids={item.get('document_id') for item in evidence+candidates}
        hits={item.get('chunk_id') or item.get('parent_chunk_id') or item.get('page_id') for item in candidates+evidence}
        return {**summary,'queries':json.loads(trace.queries_json),
            'hit_count':len(hits-{None}),'evidence_count':len(evidence),
            'documents':[{'document_id':source['document_id'],'title':source['title'],'filename':source['filename']}
                         for source in snapshot['document_versions'] if source['document_id'] in source_ids]}

    def get_retrieval_summary(self, run_id):
        with self.sessions() as session:
            trace=self._require(session,Trace,run_id)
            return self._trace_summary(session,trace)

    @contextmanager
    def _read_conversation(self, conversation_id):
        # Keep ACL, messages and trace on the same WAL snapshot while other requests write.
        with self.sessions() as session:
            session.execute(text('BEGIN'))
            conversation, binding = self._conversation(session, conversation_id)
            if self.conversations.expired_run(session, conversation) is None:
                yield session, conversation, binding
                return

        # Release the snapshot before taking a write lock. A concurrent request
        # may have recovered or finished this turn, so check ownership again.
        with self.sessions.begin() as session:
            self._begin(session)
            conversation, binding = self._conversation(session, conversation_id)
            self.conversations.recover(session, conversation)
            session.flush()
            yield session, conversation, binding

    def get_conversation(self, conversation_id):
        with self._read_conversation(conversation_id) as (session, conversation, binding):
            return self._detail(session, conversation, binding)

    def _require_title_write(self, session, conversation_id):
        from great_agent.knowledge.access import KnowledgeForbidden, can_manage, conversation_policy, require_current_account

        require_current_account()
        conversation, _ = self._conversation(session, conversation_id)
        if not can_manage(conversation_policy(session, conversation.id)):
            raise KnowledgeForbidden('没有重命名该文献对话或成果的权限。')
        return conversation

    def rename_conversation(self, conversation_id, *, title: str):
        with self.sessions.begin() as session:
            self._begin(session)
            conversation = self._require_title_write(session, conversation_id)
            conversation.custom_title = title
            return {'id': conversation.id, 'custom_title': conversation.custom_title}

    def rename_result(self, conversation_id, message_id, *, title: str):
        with self.sessions.begin() as session:
            self._begin(session)
            conversation = self._require_title_write(session, conversation_id)
            message = session.scalar(select(Message).where(
                Message.conversation_id == conversation.id, Message.id == str(message_id),
                Message.role == 'assistant', Message.status == 'completed',
            ))
            if message is None:
                raise KnowledgeChatNotFound('unknown analysis result')
            trace = session.get(Trace, message.run_id)
            if trace is not None and not self._zotero_available(session, trace):
                raise KnowledgeChatNotFound('analysis result unavailable')
            message.custom_title = title
            return {'id': message.id, 'custom_title': message.custom_title}

    def update_binding(self, conversation_id, *, expected_revision, scope_mode, document_ids, model_profile_id):
        with self.sessions.begin() as session:
            self._begin(session)
            conversation, binding = self._conversation(session, conversation_id)
            if isinstance(expected_revision, bool) or binding.binding_revision != expected_revision:
                raise KnowledgeChatConflict('knowledge binding revision changed')
            documents = self._validate_binding(session, binding.base_id, scope_mode, document_ids, model_profile_id)
            binding.scope_mode = scope_mode
            binding.document_ids_json = _json(documents)
            binding.model_profile_id = model_profile_id
            binding.binding_revision += 1
            session.flush()
            return self._detail(session, conversation, binding)

    def _snapshot(self, session, conversation, binding):
        query = select(Document).where(Document.base_id == binding.base_id, Document.enabled.is_(True))
        if binding.scope_mode == 'selected':
            ids = json.loads(binding.document_ids_json)
            query = query.where(Document.id.in_(ids))
        versions = []
        documents = session.scalars(query.order_by(Document.id)) if binding.base_id is not None else ()
        for document in documents:
            version = session.get(Version, document.active_version_id) if document.active_version_id else None
            if version is None or version.status not in _PUBLISHED or version.document_id != document.id:
                continue
            blob = self._require(session, Blob, document.blob_id)
            versions.append({'document_id': document.id, 'version_id': version.id, 'filename': document.filename,
                             'title': display_metadata(session,document.id).get('title') or
                                      json.loads(artifacts.extraction_version(session, version).metadata_json).get('title') or document.filename,
                             'sha256': blob.sha256})
        if binding.scope_mode == 'selected' and len(versions) != len(json.loads(binding.document_ids_json)):
            raise KnowledgeChatScopeChanged('selected source is unavailable or not parsed')
        from great_agent.knowledge.access import conversation_policy
        visibility=conversation_policy(session,conversation.id)
        return {'conversation_id': conversation.id, 'base_id': binding.base_id,
                'visibility':visibility['visibility'],'owner':visibility['owner'],
                'base_name':self._require(session,Library,binding.base_id).name if binding.base_id is not None else '',
                'binding_revision': binding.binding_revision, 'scope_mode': binding.scope_mode,
                'model_profile_id': binding.model_profile_id, 'document_versions': versions}

    def claim_turn(self, conversation_id, message, request_id, lease_seconds, *, analysis_depth=None, turn_skills=None,
                   web_search=False, academic_search=False):
        _string(message, 'message', 2000)
        _string(request_id, 'request ID', 128)
        try:
            analysis_budget(analysis_depth)
        except ValueError as error:
            raise KnowledgeChatValidationError(str(error)) from None
        if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, (int, float)) or not math.isfinite(lease_seconds) or lease_seconds <= 0:
            raise KnowledgeChatValidationError('invalid lease')
        with self.sessions.begin() as session:
            self._begin(session)
            conversation, binding = self._conversation(session, conversation_id)
            self.conversations.recover(session, conversation)
            run = session.scalar(select(run_type(session)).where(run_type(session).conversation_id == conversation.id, run_type(session).request_id == request_id))
            if run is not None:
                if run.input_text != message:
                    raise KnowledgeChatConflict('request ID already used with different content')
                trace = session.get(Trace, run.id)
                snapshot = json.loads(trace.snapshot_json) if trace else {}
                if (snapshot.get('web_search', False) != web_search or
                        snapshot.get('academic_search', False) != academic_search):
                    raise KnowledgeChatConflict('request ID already used with different search preferences')
                if turn_skills and not turn_skills.matches(snapshot.get('skills', [])):
                    raise KnowledgeChatConflict('request ID already used with different skills')
                if snapshot.get('analysis_depth') != analysis_depth:
                    raise KnowledgeChatConflict('request ID already used with different analysis depth')
                if run.status == 'completed':
                    response=json.loads(run.response_json)
                    response['retrieval_summary']=self._trace_summary(session,trace) if trace else {
                        'available':False,'queries':[],'documents':[],'hit_count':0,'evidence_count':0}
                    if trace and not self._zotero_available(session, trace):
                        response['assistant_message']['blocks'] = [{'type': 'text', 'text': '该次 Zotero 检索的连接权限或范围已变化，结果暂不可用。'}]
                        response['timings'] = {}
                        response['answerable'] = False
                    formula_sources=set()
                    for block in response.get('assistant_message',{}).get('blocks',[]):
                        if block.get('type') != 'citation' or 'formula_transcriptions' not in block:
                            continue
                        block.pop('formula_transcriptions',None)
                        citation=session.scalar(select(Citation).where(Citation.run_id==run.id,
                            Citation.source_id==block.get('source_id')))
                        if citation is not None:
                            refreshed=self._citation(session,conversation,citation,formula_sources=formula_sources)
                            if 'formula_transcriptions' in refreshed:
                                block['formula_transcriptions']=refreshed['formula_transcriptions']
                            if not refreshed.get('available'):
                                block.update(available=False,unavailable_reason=refreshed['unavailable_reason'])
                    return run, response, snapshot
                if run.status == 'failed':
                    return run, None, snapshot
                raise KnowledgeChatConflict('request active or interrupted; use a new request ID')
            if conversation.active_run_id:
                raise KnowledgeChatConflict('conversation already has an active turn')
            snapshot = self._snapshot(session, conversation, binding)
            if type(web_search) is not bool or type(academic_search) is not bool:
                raise KnowledgeChatValidationError('invalid search flags')
            if web_search or academic_search:
                if snapshot['visibility'] != 'private':
                    raise KnowledgeChatValidationError('external search requires a private conversation')
                snapshot.update(web_search=web_search, academic_search=academic_search)
            first_turn = session.scalar(select(run_type(session).id).where(run_type(session).conversation_id == conversation.id).limit(1)) is None
            snapshot.update(analysis_depth=analysis_depth,
                generate_title=first_turn and conversation.title == DEFAULT_TITLE)
            if turn_skills and (frozen := turn_skills.freeze(session)):
                snapshot['skills'] = frozen
            run = run_type(session)(id=str(uuid4()), conversation_id=conversation.id, request_id=request_id,
                      input_text=message, status='started', lease_until=time.time() + lease_seconds, owner_pid=os.getpid())
            session.add(run)
            session.flush()
            conversation.active_run_id = run.id
            self.conversations.message(session, run, 'user', 'completed', [{'type': 'text', 'text': message}])
            session.add(Trace(run_id=run.id, snapshot_json=_json(snapshot)))
            self._event(session, run, 'started')
            return run, None, snapshot

    def _owned(self, session, run_id):
        run = self._require(session, run_type(session), run_id)
        conversation, _ = self._conversation(session, run.conversation_id)
        if (run.status != 'started' or conversation.active_run_id != run.id
                or run.lease_until <= time.time() or run.owner_pid != os.getpid()):
            raise KnowledgeChatConflict('knowledge turn no longer active')
        trace = self._require(session, Trace, run.id)
        return run, conversation, trace

    @staticmethod
    def _event(session, run, kind, payload=None):
        if payload is not None and not isinstance(payload, dict):
            raise KnowledgeChatValidationError('invalid event metadata')
        data = dict(payload or {})
        data.update(run_id=run.id, request_id=run.request_id, status=kind)
        session.add(Event(conversation_id=run.conversation_id, run_id=run.id, kind=kind, payload_json=_json(data)))

    def stage(self, run_id, stage, payload=None):
        if stage not in ('retrieving', 'generating', 'started'):
            raise KnowledgeChatValidationError('invalid stage')
        with self.sessions.begin() as session:
            self._begin(session)
            run, _, trace = self._owned(session, run_id)
            self._revalidate(session, json.loads(trace.snapshot_json))
            trace.stage = stage
            self._event(session, run, stage, payload)

    def model_stream(self, run_id, payload):
        with self.sessions.begin() as session:
            self._begin(session)
            run, _, trace = self._owned(session, run_id)
            self._revalidate(session, json.loads(trace.snapshot_json))
            self._event(session, run, 'model_stream', payload)

    @staticmethod
    def history_fingerprint(history):
        return hashlib.sha256(json.dumps(history, ensure_ascii=False, sort_keys=True,
            separators=(',', ':')).encode()).hexdigest()

    def _revalidate(self, session, snapshot):
        if not isinstance(snapshot, dict):
            raise KnowledgeChatScopeChanged('invalid knowledge snapshot')
        try:
            _, binding = self._conversation(session, snapshot['conversation_id'])
            if binding.base_id != snapshot['base_id']:
                raise KnowledgeChatScopeChanged('knowledge library changed')
            if binding.base_id is None and (
                    binding.scope_mode!='selected' or json.loads(binding.document_ids_json)!=[]
                    or snapshot.get('scope_mode')!='selected' or snapshot['document_versions']!=[]):
                raise KnowledgeChatScopeChanged('invalid unbound conversation scope')
            current_ids = set(json.loads(binding.document_ids_json)) if binding.scope_mode == 'selected' else None
            if pg.postgres(session) and snapshot['document_versions']:
                # A fixed snapshot can include a historical version. Fetch its live
                # authorization and blob identity in one query, never by active version.
                sources = snapshot['document_versions']
                identifiers = {s['document_id'] for s in sources}
                if len(identifiers) != len(sources):
                    raise KnowledgeChatScopeChanged('duplicate snapshot source')
                if current_ids is not None and not identifiers.issubset(current_ids):
                    raise KnowledgeChatScopeChanged('knowledge source was disabled or scope was revoked')
                rows = session.execute(select(Document.id, Version.id, Blob.sha256)
                    .select_from(Document).join(Version, Version.document_id == Document.id)
                    .join(Blob, Blob.id == Document.blob_id)
                    .where(Document.base_id == binding.base_id, Document.enabled.is_(True),
                           Document.id.in_(identifiers), Version.status.in_(_PUBLISHED),
                           Version.id.in_([s['version_id'] for s in sources])))
                current = {(doc, version): sha for doc, version, sha in rows}
                for source in sources:
                    pair = (source['document_id'], source['version_id'])
                    if pair not in current:
                        raise KnowledgeChatScopeChanged('knowledge source was disabled or scope was revoked')
                    if current[pair] != source['sha256']:
                        raise KnowledgeChatScopeChanged('knowledge source identity changed')
                return snapshot
            seen = set()
            for source in snapshot['document_versions']:
                identifier = source['document_id']
                if identifier in seen:
                    raise KnowledgeChatScopeChanged('duplicate snapshot source')
                seen.add(identifier)
                document = session.get(Document, identifier)
                version = session.get(Version, source['version_id'])
                if (document is None or not document.enabled or document.base_id != binding.base_id
                        or (current_ids is not None and identifier not in current_ids)
                        or version is None or version.document_id != identifier or version.status not in _PUBLISHED):
                    raise KnowledgeChatScopeChanged('knowledge source was disabled or scope was revoked')
                blob = session.get(Blob, document.blob_id)
                if blob is None or blob.sha256 != source['sha256']:
                    raise KnowledgeChatScopeChanged('knowledge source identity changed')
        except (KeyError, TypeError, KnowledgeChatNotFound) as error:
            raise KnowledgeChatScopeChanged('invalid or unavailable knowledge snapshot') from error
        return snapshot

    def revalidate_snapshot(self, snapshot):
        with self.sessions() as session:
            return self._revalidate(session, snapshot)

    def _chunk(self, session, snapshot, chunk_id):
        chunk = session.get(Chunk, str(chunk_id))
        sources = {(source['document_id'], source['version_id']): source for source in snapshot['document_versions']}
        source = sources.get((chunk.document_id, chunk.version_id)) if chunk else None
        if chunk is None or source is None:
            raise KnowledgeChatValidationError('chunk outside fixed knowledge scope')
        resolved = artifacts.read_chunk(session, chunk.id)
        if resolved is None:
            raise KnowledgeChatValidationError('chunk source is unavailable')
        result = _serialize(resolved)
        result.update(chunk_id=chunk.id, base_id=snapshot['base_id'], title=source['title'],
                      filename=source['filename'], source_sha256=source['sha256'])
        return result

    def read_snapshot_chunk(self, snapshot, chunk_id):
        with self.sessions() as session:
            self._revalidate(session, snapshot)
            return self._chunk(session, snapshot, chunk_id)

    @staticmethod
    def _snapshot_chunks(session, snapshot, predicate):
        """Resolve shared text while retaining the authorized shell's local IDs."""
        sources = {(s['document_id'], s['version_id']): s for s in snapshot['document_versions']}
        chunks = artifacts.CHUNKS
        rows = session.execute(select(chunks).where(predicate,
            chunks.c.version_id.in_([v for _, v in sources])))
        result = {}
        for row in rows:
            source = sources.get((row.document_id, row.version_id))
            if source is not None:
                result[row.id] = {**_serialize(row), 'chunk_id': row.id, 'base_id': snapshot['base_id'],
                                  'title': source['title'], 'filename': source['filename'],
                                  'source_sha256': source['sha256']}
        return result

    def read_retrieval_parents(self, snapshot, query, chunk_ids, *, include_coverage, generation=None):
        """Recheck the snapshot after both channels, then hydrate the union once."""
        with self.sessions() as session:
            self._revalidate(session, snapshot)
            if not chunk_ids:
                return {}, None
            parents = self._snapshot_chunks(session, snapshot, artifacts.CHUNKS.c.id.in_(chunk_ids))
            coverage = None
            if include_coverage and parents and pg.postgres(session):
                from great_agent.pg.search import lexical_coverage
                pairs = snapshot['document_versions']
                coverage = lexical_coverage(session, snapshot['base_id'], query, list(parents),
                                            [p['document_id'] for p in pairs], [p['version_id'] for p in pairs],
                                            generation=generation)
            return parents, coverage

    def following_snapshot_chunks(self, snapshot, anchors):
        """Only resolve immediate successors of the requested local parents."""
        if not anchors:
            return {}
        targets = {(a['document_id'], a['version_id'], a['ordinal'] + 1): a['id'] for a in anchors}
        chunks = artifacts.CHUNKS
        with self.sessions() as session:
            self._revalidate(session, snapshot)
            rows = self._snapshot_chunks(session, snapshot,
                tuple_(chunks.c.document_id, chunks.c.version_id, chunks.c.ordinal).in_(list(targets)))
            return {targets[(r['document_id'], r['version_id'], r['ordinal'])]: r for r in rows.values()}

    def read_snapshot_pages(self, snapshot, *, limit=None, include_elements=False):
        """Read stored page text from the exact authorized versions, never active replacements."""
        if limit is not None and (type(limit) is not int or limit < 1):
            raise KnowledgeChatValidationError('invalid page limit')
        with self.sessions() as session:
            self._revalidate(session, snapshot)
            sources = {source['version_id']: source for source in snapshot['document_versions']}
            expected_counts = {}
            for version in session.scalars(select(Version).where(Version.id.in_(sources))):
                metadata = json.loads(artifacts.extraction_version(session, version).metadata_json)
                count = metadata.get('page_count')
                geometry = metadata.get('page_geometry')
                if not (type(count) is int and count > 0):
                    # Baseline PDF parsing records one geometry entry per real
                    # page even when no text/chunk was extracted from that page.
                    count = (len(geometry) if isinstance(geometry,dict) and geometry
                             and set(geometry) == {str(index) for index in range(len(geometry))} else None)
                expected_counts[version.id] = count
            pages_view = artifacts.PAGES
            query = select(pages_view).where(pages_view.c.version_id.in_(sources)).order_by(
                pages_view.c.version_id, pages_view.c.page_index)
            if limit is not None:
                query = query.limit(limit)
            pages = [{**_serialize(page), 'document_id': sources[page.version_id]['document_id'],
                      'expected_page_count': expected_counts[page.version_id]}
                     for page in session.execute(query)]
            if include_elements:
                by_page = {(page['version_id'], page['page_index']): page for page in pages}
                for page in pages:
                    page['elements'] = []
                elements = artifacts.ELEMENTS
                for element in session.execute(select(elements).where(elements.c.version_id.in_(sources))):
                    locations = json.loads(element.locations_json)
                    item = {'source_id': element.source_id, 'text': element.text, 'locations': locations}
                    for index in {location['page_index'] for location in locations}:
                        if (element.version_id, index) in by_page:
                            by_page[(element.version_id, index)]['elements'].append(item)
            return pages

    def list_snapshot_chunks(self, snapshot, *, limit=None):
        if limit is not None and (type(limit) is not int or limit < 1):
            raise KnowledgeChatValidationError('invalid chunk limit')
        with self.sessions() as session:
            self._revalidate(session, snapshot)
            versions = [source['version_id'] for source in snapshot['document_versions']]
            chunks = artifacts.CHUNKS
            query = select(chunks).where(chunks.c.version_id.in_(versions)).order_by(
                chunks.c.document_id, chunks.c.ordinal, chunks.c.id)
            if limit is not None:
                query = query.limit(limit)
            sources = {v["version_id"]: v for v in snapshot["document_versions"]}
            return [{**_serialize(c), "chunk_id": c.id, "base_id": snapshot["base_id"],
                     "title": sources[c.version_id]["title"], "filename": sources[c.version_id]["filename"],
                     "source_sha256": sources[c.version_id]["sha256"]} for c in session.execute(query)]

    def overview_snapshot_chunks(self, snapshot):
        """Resolve a small set of overview passages from a single authorized version."""
        with self.sessions() as session:
            self._revalidate(session, snapshot)
            if snapshot['scope_mode'] != 'selected' or len(snapshot['document_versions']) != 1:
                return []
            source = snapshot['document_versions'][0]
            chunks = artifacts.CHUNKS
            headings = session.execute(select(chunks.c.id, chunks.c.section)
                .where(chunks.c.document_id == source['document_id'], chunks.c.version_id == source['version_id'],
                       chunks.c.kind == 'text')
                .order_by(chunks.c.ordinal, chunks.c.id))
            best = {}
            for chunk_id, section in headings:
                role = paper_section_role(section)
                if role == 'introduction':
                    best[role] = chunk_id
                elif role in ('abstract', 'conclusion'):
                    best.setdefault(role, chunk_id)
            return [(role, self._chunk(session, snapshot, best[role]))
                    for role in ('abstract', 'conclusion', 'introduction') if role in best]

    def search_snapshot(self, snapshot, query, limit=20, *, ids_only=False):
        if not isinstance(query, str) or '\0' in query or len(query) > 4000:
            raise KnowledgeChatValidationError('invalid query')
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise KnowledgeChatValidationError('invalid result limit')
        with self.sessions.begin() as session:
            self._revalidate(session, snapshot)
            terms = _lexical_terms(query)
            if not terms or not snapshot['document_versions']:
                return {'mode': 'lexical', 'items': []}
            if pg.postgres(session):
                from great_agent.pg.search import lexical
                pairs = snapshot["document_versions"]
                docs, versions = [p["document_id"] for p in pairs], [p["version_id"] for p in pairs]
                if ids_only:
                    # Hybrid retrieval resolves these together with dense-only parents.
                    matches, generation = lexical(session, snapshot["base_id"], query, limit, docs, versions,
                                                  expanded=terms, return_generation=True)
                    return {'mode': 'lexical', 'lexical_generation': generation,
                            'items': [{'chunk_id': ident, 'score': float(score)} for ident, score in matches]}
                matches = lexical(session, snapshot["base_id"], query, limit, docs, versions, expanded=terms)
                parents = self._snapshot_chunks(session, snapshot, artifacts.CHUNKS.c.id.in_(
                    [ident for ident, _ in matches]))
                return {'mode': 'lexical', 'items': [{**parents[ident], 'score': float(score)}
                                                      for ident, score in matches if ident in parents]}
            else:
                ensure_lexical_generation(session.connection())
                parameters = {'match': ' OR '.join('"' + term.replace('"', '""') + '"' for term in terms),
                              'limit': limit, 'base': snapshot['base_id']}
                clauses = []
                for index, source in enumerate(snapshot['document_versions']):
                    parameters[f'd{index}'] = source['document_id']
                    parameters[f'v{index}'] = source['version_id']
                    clauses.append(f'(c.document_id=:d{index} AND c.version_id=:v{index})')
                matches = session.execute(text('''SELECT c.id, bm25(knowledge_chunks_fts) AS score
                    ''' + artifacts.FTS_FROM + '''
                    WHERE knowledge_chunks_fts MATCH :match AND d.base_id=:base AND d.enabled=1
                    AND v.document_id=d.id AND v.status IN ('ready','completed_with_warnings') AND ('''
                    + ' OR '.join(clauses) + ') ORDER BY score, c.ordinal, c.id LIMIT :limit'), parameters)
            items = []
            for identifier, score in matches:
                item = self._chunk(session, snapshot, identifier)
                item['score'] = float(score)
                items.append(item)
            return {'mode': 'lexical', 'items': items}

    def _validate_page_evidence(self, session, snapshot, evidence):
        """Validate exact offsets against a real page in the immutable snapshot."""
        if evidence.get('chunk_id') is not None or 'formula_transcriptions' in evidence:
            raise KnowledgeChatValidationError('invalid page evidence source kind')
        page = session.get(Page, str(evidence['page_id']))
        source = next((source for source in snapshot['document_versions']
                       if page is not None and source['version_id'] == page.version_id), None)
        if source is None:
            raise KnowledgeChatValidationError('page outside fixed knowledge scope')
        if (evidence['document_id'] != source['document_id'] or evidence['version_id'] != page.version_id
                or evidence['source_sha256'] != source['sha256']):
            raise KnowledgeChatValidationError('page evidence source identity mismatch')
        page = session.execute(select(artifacts.PAGES).where(artifacts.PAGES.c.id == page.id)).one_or_none()
        if page is None:
            raise KnowledgeChatValidationError('page source is unavailable')
        body = evidence['evidence_text']
        if not isinstance(body, str) or not body or hashlib.sha256(body.encode('utf-8')).hexdigest() != evidence['evidence_text_sha256']:
            raise KnowledgeChatValidationError('evidence text hash mismatch')
        spans = evidence['source_spans']
        if not isinstance(spans, list) or not spans:
            raise KnowledgeChatValidationError('evidence requires source spans')
        excerpts = []
        for span in spans:
            if not isinstance(span, dict) or span.get('page_id') != page.id or 'chunk_id' in span:
                raise KnowledgeChatValidationError('page evidence span source mismatch')
            start, end = span['start'], span['end']
            if (span['offset_unit'] != 'unicode_codepoint' or type(start) is not int or type(end) is not int
                    or not 0 <= start < end <= len(page.raw_text)):
                raise KnowledgeChatValidationError('invalid evidence source span')
            excerpts.append(page.raw_text[start:end])
        if body not in (''.join(excerpts), '\n'.join(excerpts)):
            raise KnowledgeChatValidationError('evidence text does not match original spans')
        locations = [{'page_index': page.page_index, 'page_label': page.page_label}]
        if evidence['locations'] != locations:
            raise KnowledgeChatValidationError('page evidence location mismatch')
        return {**evidence, 'source_kind': 'page', 'chunk_id': None,
                'title': source['title'], 'filename': source['filename']}

    def _validate_evidence_list(self, session, snapshot, evidence, *, formula_sources):
        # Read fresh on every save/replay. Never carry a body cache across a
        # transaction or scope check. A source and its spans often share IDs.
        parents = None
        if pg.postgres(session):
            ids = set()
            for item in evidence:
                if not isinstance(item, dict) or item.get('source_kind', 'chunk') != 'chunk':
                    continue
                if isinstance(item.get('chunk_id'), str):
                    ids.add(item['chunk_id'])
                spans = item.get('source_spans')
                if isinstance(spans, list):
                    ids.update(span['chunk_id'] for span in spans
                               if isinstance(span, dict) and isinstance(span.get('chunk_id'), str))
            parents = self._snapshot_chunks(session, snapshot, artifacts.CHUNKS.c.id.in_(ids)) if ids else {}
        return [self._validate_evidence(session, snapshot, item, formula_sources=formula_sources,
                                        parents=parents) for item in evidence]

    def _validate_evidence(self, session, snapshot, evidence, *, formula_sources=None, parents=None):
        if not isinstance(evidence, dict):
            raise KnowledgeChatValidationError('invalid evidence')
        try:
            if re.fullmatch(r'S[1-9][0-9]*', evidence['source_id']) is None:
                raise KnowledgeChatValidationError('invalid evidence source ID')
            kind = evidence.get('source_kind', 'chunk')
            if kind == 'page':
                return self._validate_page_evidence(session, snapshot, evidence)
            if kind != 'chunk' or evidence.get('page_id') is not None:
                raise KnowledgeChatValidationError('invalid evidence source kind')
            chunk = parents[evidence['chunk_id']] if parents is not None else self._chunk(
                session, snapshot, evidence['chunk_id'])
            if any(evidence[key] != chunk[key] for key in ('document_id', 'version_id', 'source_sha256')):
                raise KnowledgeChatValidationError('evidence source identity mismatch')
            body = evidence['evidence_text']
            if not isinstance(body, str) or not body or hashlib.sha256(body.encode('utf-8')).hexdigest() != evidence['evidence_text_sha256']:
                raise KnowledgeChatValidationError('evidence text hash mismatch')
            spans = evidence['source_spans']
            if not isinstance(spans, list) or not spans:
                raise KnowledgeChatValidationError('evidence requires source spans')
            excerpts, locations = [], []
            for span in spans:
                parent = parents[span['chunk_id']] if parents is not None else self._chunk(
                    session, snapshot, span['chunk_id'])
                if parent['document_id'] != chunk['document_id'] or parent['version_id'] != chunk['version_id']:
                    raise KnowledgeChatValidationError('evidence span source mismatch')
                start, end = span['start'], span['end']
                if (span['offset_unit'] != 'unicode_codepoint' or isinstance(start, bool) or isinstance(end, bool)
                        or not isinstance(start, int) or not isinstance(end, int)
                        or not 0 <= start < end <= len(parent['text'])):
                    raise KnowledgeChatValidationError('invalid evidence source span')
                excerpts.append(parent['text'][start:end])
                locations.extend(parent['locations'])
            if body not in (''.join(excerpts), '\n'.join(excerpts)):
                raise KnowledgeChatValidationError('evidence text does not match original spans')
            if not isinstance(evidence['locations'], list) or any(location not in locations for location in evidence['locations']):
                raise KnowledgeChatValidationError('evidence location outside original source')
            result = dict(evidence)
            result.update(title=chunk['title'], filename=chunk['filename'])
            if 'formula_transcriptions' in result:
                validator=getattr(self,'formula_validator',None)
                if validator is None:
                    raise KnowledgeChatValidationError('formula validation unavailable')
                result['formula_transcriptions']=validator(snapshot,result,result['formula_transcriptions'],
                    session=session,source_checks=formula_sources)
            return result
        except (KeyError, TypeError, UnicodeError) as error:
            raise KnowledgeChatValidationError('invalid evidence structure') from error

    def save_trace(self, run_id, *, queries, candidates, evidence, outbound_messages, budget, timings, mode):
        if not isinstance(evidence, list) or not isinstance(outbound_messages, list):
            raise KnowledgeChatValidationError('invalid retrieval trace')
        _string(mode, 'retrieval mode', 32)
        with self.sessions.begin() as session:
            self._begin(session)
            _, _, trace = self._owned(session, run_id)
            snapshot = self._revalidate(session, json.loads(trace.snapshot_json))
            formula_sources=set()
            validated = self._validate_evidence_list(session, snapshot, evidence, formula_sources=formula_sources)
            if len({item['source_id'] for item in validated}) != len(validated):
                raise KnowledgeChatValidationError('duplicate evidence source ID')
            trace.queries_json, trace.candidates_json = _json(queries), _json(candidates)
            trace.evidence_json, trace.outbound_messages_json = _json(validated), _json(outbound_messages)
            trace.budget_json, trace.timings_json, trace.mode = _json(budget), _json(timings), mode

    def complete_turn(self, run_id, *, answer, source_ids, timings, answerable=True, conversation_title=None,
                      web_sources=()):
        _string(answer, 'answer', 100000)
        if not isinstance(source_ids, list) or any(not isinstance(source, str) for source in source_ids):
            raise KnowledgeChatValidationError('invalid cited source IDs')
        with self.sessions.begin() as session:
            self._begin(session)
            run, conversation, trace = self._owned(session, run_id)
            snapshot = self._revalidate(session, json.loads(trace.snapshot_json))
            if not self._zotero_available(session, trace):
                raise KnowledgeChatScopeChanged('zotero scope changed')
            formula_sources=set()
            evidence = self._validate_evidence_list(session, snapshot, json.loads(trace.evidence_json),
                                                     formula_sources=formula_sources)
            by_source = {item['source_id']: item for item in evidence}
            web_blocks = []
            external = snapshot.get('web_search') or snapshot.get('academic_search')
            if external:
                if any(not snapshot.get('academic_search' if s.source_id.startswith('A') else 'web_search')
                       for s in web_sources):
                    raise KnowledgeChatValidationError('search provider not requested')
                try:
                    web_blocks = cited_web_blocks(answer, source_ids, answerable, web_sources, by_source)
                except ValueError:
                    raise KnowledgeChatValidationError('invalid search citations') from None
                source_ids = [source for source in source_ids if source in by_source]
            elif web_sources or re.search(r'\[[WA]\d+\]', answer):
                raise KnowledgeChatValidationError('external citations require a search turn')
            if len(by_source) != len(evidence) or any(source not in by_source for source in source_ids):
                raise KnowledgeChatValidationError('unknown or duplicate evidence source ID')
            # General chat has no bound papers. Server-recorded read-only tool
            # output is also a valid non-paper result, never an S citation.
            tool_result=(timings.get('response_kind')=='tool_result'
                         and isinstance(timings.get('zotero_tool_calls'),list)
                         and bool(timings['zotero_tool_calls']))
            if answerable and not evidence and not web_blocks and snapshot['document_versions'] and not tool_result:
                raise KnowledgeChatValidationError('an answer requires evidence or an explicit insufficient-evidence result')
            labels = re.findall(r'\[(S[0-9]+)\]', answer)
            if any(source not in source_ids for source in labels):
                raise KnowledgeChatValidationError('answer contains unverified citation label')
            message_id = str(uuid4())
            blocks = [{'type': 'text', 'text': answer}, *web_blocks]
            if external and (timings.get('search_queries') or timings.get('search_notices')):
                blocks[0]['search_info'] = {'queries': timings.get('search_queries', {}),
                                            'notices': timings.get('search_notices', [])}
            citations = []
            for source_id in dict.fromkeys(source_ids):
                item = by_source[source_id]
                citation = Citation(id=str(uuid4()), message_id=message_id, run_id=run.id, source_id=source_id,
                    document_id=item['document_id'], version_id=item['version_id'], chunk_id=item['chunk_id'],
                    source_kind=item.get('source_kind', 'chunk'), page_id=item.get('page_id'),
                    source_sha256=item['source_sha256'], evidence_text=item['evidence_text'],
                    evidence_text_sha256=item['evidence_text_sha256'], source_spans_json=_json(item['source_spans']),
                    locations_json=_json(item['locations']), quality_flags_json=_json(item.get('quality_flags', [])),
                    title=item['title'], filename=item['filename'])
                # Citation rows must follow their message FK, flushed below.
                blocks.append({'type': 'citation', **item, 'conversation_id': conversation.id,
                               'run_id': run.id, 'message_id': message_id, 'available': True})
                citations.append(citation)
            assistant = Message(id=message_id, conversation_id=conversation.id, run_id=run.id, role='assistant',
                                status='completed', blocks_json=_json(blocks), request_id=run.request_id)
            session.add(assistant)
            session.flush()
            session.add_all(citations)
            user = session.scalar(select(Message).where(Message.run_id == run.id, Message.role == 'user'))
            title = normalize_title(conversation_title)
            if snapshot.get('generate_title') and conversation.title == DEFAULT_TITLE and title:
                conversation.title = title
            trace.stage, trace.timings_json = 'completed', _json(timings)
            response = {'conversation_id': conversation.id, 'run_id': run.id, 'request_id': run.request_id,
                        'conversation_title': conversation.title,
                        'status': 'completed', 'user_message': self.conversations.serialize(user),
                        'assistant_message': self.conversations.serialize(assistant), 'timings': timings,
                        'answerable': bool(answerable),'retrieval_summary':self._trace_summary(session,trace)}
            run.status, run.response_json = 'completed', _json(response)
            conversation.active_run_id = None
            self._event(session, run, 'completed', {'mode': trace.mode,'retrieval':self._trace_summary(session,trace)})
            return response

    def fail_turn(self, run_id, status='failed', category='provider'):
        if status not in ('failed', 'interrupted'):
            raise KnowledgeChatValidationError('invalid failure status')
        _string(category, 'error category', 24)
        with self.sessions.begin() as session:
            self._begin(session)
            run = self._require(session, run_type(session), run_id)
            conversation, _ = self._conversation(session, run.conversation_id)
            if run.status != 'started' or conversation.active_run_id != run.id:
                return
            run.status, run.error_category = status, category
            conversation.active_run_id = None
            trace = session.get(Trace, run.id)
            if trace:
                trace.stage = status
            message = '文献对话未完成，请重新发送。'
            if status == 'interrupted':
                message = '文献对话已中断，可重新发送。'
            elif category == 'retrieval_timeout':
                # Keep the same safe explanation when the conversation is reopened.
                message = MODEL_ERROR_MESSAGES[category]
            self.conversations.message(session, run, 'assistant', status, [{'type': 'text', 'text': message}])
            self._event(session, run, status, {'category': category})

    def _citation(self, session, conversation, citation, *, formula_sources=None):
        result = _serialize(citation)
        result.update(type='citation', conversation_id=conversation.id, available=True)
        trace = session.get(Trace, citation.run_id)
        try:
            if trace is None:
                raise KnowledgeChatScopeChanged('source trace unavailable')
            snapshot = json.loads(trace.snapshot_json)
            snapshot['document_versions'] = [source for source in snapshot['document_versions']
                                              if source['document_id'] == citation.document_id]
            self._revalidate(session, snapshot)
            stored=next((item for item in json.loads(trace.evidence_json)
                if item.get('source_id')==citation.source_id and item.get('chunk_id')==citation.chunk_id
                and item.get('page_id')==citation.page_id),None)
            if stored is not None and 'formula_transcriptions' in stored:
                result['formula_transcriptions']=stored['formula_transcriptions']
            self._validate_evidence(session, snapshot, result,formula_sources=formula_sources)
        except (KnowledgeChatValidationError, KnowledgeChatNotFound):
            result.pop('formula_transcriptions',None)
            result.update(available=False, unavailable_reason='source_unavailable_or_scope_revoked')
        return result

    def get_citation(self, conversation_id, message_id, source_id):
        with self.sessions() as session:
            conversation, _ = self._conversation(session, conversation_id)
            message = session.scalar(select(Message).where(Message.id == str(message_id), Message.conversation_id == conversation.id))
            if message is None:
                raise KnowledgeChatNotFound('unknown citation message')
            citation = session.scalar(select(Citation).where(Citation.message_id == message.id, Citation.source_id == str(source_id)))
            if citation is None:
                raise KnowledgeChatNotFound('unknown citation')
            return self._citation(session, conversation, citation)

    def _visible_completed_run_ids(self, session, conversation, snapshot):
        """One authorization rule for model history and factual run-status lookup."""
        if snapshot.get('conversation_id') != conversation.id:
            raise KnowledgeChatValidationError('history conversation mismatch')
        self._revalidate(session, snapshot)
        current_ids = {source['document_id'] for source in snapshot['document_versions']}
        runs = session.scalars(select(run_type(session)).where(run_type(session).conversation_id == conversation.id, run_type(session).status == 'completed'))
        allowed = set()
        formula_sources=set()
        for run in runs:
            trace = session.get(Trace, run.id)
            if trace is None:
                continue
            if not self._zotero_available(session, trace):
                continue
            evidence = json.loads(trace.evidence_json)
            if any(item.get('document_id') not in current_ids for item in evidence):
                continue
            previous = json.loads(trace.snapshot_json)
            used_ids = {item.get('document_id') for item in evidence}
            previous['document_versions'] = [source for source in previous['document_versions'] if source['document_id'] in used_ids]
            try:
                self._revalidate(session, previous)
                self._validate_evidence_list(session, previous, evidence, formula_sources=formula_sources)
            except (KnowledgeChatValidationError, KnowledgeChatNotFound):
                continue
            allowed.add(run.id)
        return allowed

    def latest_visible_model_response(self, conversation_id, snapshot):
        """Return only a currently authorized model response, excluding status replies."""
        with self.sessions() as session:
            conversation, _ = self._conversation(session, conversation_id)
            allowed = self._visible_completed_run_ids(session, conversation, snapshot)
            responses = session.scalars(select(run_type(session).response_json).join(Message, Message.run_id == run_type(session).id)
                .where(run_type(session).id.in_(allowed), Message.role == 'assistant', Message.status == 'completed')
                .order_by(Message.sequence.desc()))
            for raw in responses:
                response = json.loads(raw)
                if isinstance(response, dict) and response.get('timings', {}).get('question_kind') != 'skill_status':
                    return response
        return None

    def safe_history(self, conversation_id, snapshot, limit=40, *, before_run_id=None):
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise KnowledgeChatValidationError('invalid history limit')
        with self.sessions() as session:
            conversation, _ = self._conversation(session, conversation_id)
            if snapshot.get('conversation_id') != conversation.id:
                raise KnowledgeChatValidationError('history conversation mismatch')
            cutoff = None
            if before_run_id is not None:
                cutoff = session.scalar(select(Message.sequence).where(
                    Message.conversation_id == conversation.id, Message.run_id == str(before_run_id),
                    Message.role == 'user'))
                if cutoff is None:
                    raise KnowledgeChatValidationError('unknown history boundary')
            allowed = self._visible_completed_run_ids(session, conversation, snapshot)
            query = select(Message).where(Message.conversation_id == conversation.id,
                Message.run_id.in_(allowed), Message.status == 'completed')
            if cutoff is not None:
                query = query.where(Message.sequence < cutoff)
            rows = session.scalars(query.order_by(Message.sequence))
            history = [{'role': row.role, 'text': '\n'.join(block['text'] for block in json.loads(row.blocks_json)
                       if block.get('type') == 'text')} for row in rows if row.role in ('user', 'assistant')]
            return history[-limit:]

    def events(self, conversation_id, after=0):
        if isinstance(after, bool) or not isinstance(after, int) or after < 0:
            raise KnowledgeChatValidationError('invalid event cursor')
        with self._read_conversation(conversation_id) as (session, conversation, _):
            events = session.scalars(select(Event).where(Event.conversation_id == conversation.id, Event.id > after)
                .order_by(Event.id).limit(500))
            result=[]
            stream_access = {}
            public_fields={'base_id','base_name','scope_mode','document_count','mode','available',
                           'queries','documents','hit_count','evidence_count','action',
                           'run_id','request_id','document_coverage','zotero_research','semantic_coverage',
                           'channel_hit_counts','retrieval_rounds','max_retrieval_rounds',
                           'physical_model_requests','max_model_requests','retrieval_stop_reason'}
            for event in events:
                data=json.loads(event.payload_json)
                if event.kind == 'model_stream':
                    key = (event.run_id, data.get('history_fingerprint'))
                    if key not in stream_access:
                        available = False
                        trace = session.get(Trace, event.run_id)
                        if trace is not None:
                            try:
                                snapshot = json.loads(trace.snapshot_json)
                                self._revalidate(session, snapshot)
                                expected = data.get('history_fingerprint')
                                available = expected is None or expected == self.history_fingerprint(
                                    self.safe_history(conversation.id, snapshot, before_run_id=event.run_id))
                            except (KnowledgeChatValidationError, KnowledgeChatNotFound):
                                pass
                        stream_access[key] = available
                    if not stream_access[key]:
                        # Keep the cursor, but never replay material that is no longer readable.
                        data = {'run_id': event.run_id, 'request_id': data.get('request_id'),
                                'status': 'model_stream', 'redacted': True}
                if isinstance(data.get('retrieval'),dict):
                    trace=session.get(Trace,event.run_id)
                    current=self._trace_summary(session,trace) if trace else {
                        'available':False,'queries':[],'documents':[],'hit_count':0,'evidence_count':0}
                    historical=data['retrieval'] if current.get('available') else current
                    data['retrieval']={key:value for key,value in historical.items() if key in public_fields}
                result.append({'id':event.id,'kind':event.kind,'data':data})
            return result
