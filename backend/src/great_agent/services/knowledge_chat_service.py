"""Read-only knowledge turns; all evidence and model requests remain auditable."""
from __future__ import annotations
from great_agent.pg import runtime as pg

import asyncio
from contextlib import suppress
from copy import copy
import hashlib
import json
import logging
import re
import time

import httpx
from sqlalchemy import func, select

from great_agent.cloud_models import CloudModelError, CloudModelRegistry, PublicModelTransport
from great_agent.runtime.turn_skills import TurnSkills
from great_agent.adapters.model_provider import (ModelContextBudgetError, ModelProposalError, ModelTimeout,
    ModelAnswerValidationError, ModelOutputTruncatedError)
from great_agent.adapters.model_streaming import model_preview
from great_agent.db.conversation_models import ConversationRunModel
from great_agent.db.knowledge_chat_repository import (
    KnowledgeChatConflict, KnowledgeChatScopeChanged, KnowledgeChatValidationError,
)
from great_agent.knowledge.formula_recognition import FormulaRecognitionError, is_formula_question
from great_agent.knowledge.conversation_preferences import analysis_budget
from great_agent.knowledge.turn_intent import (
    full_document_requested, continue_full_document, skill_status_requested, skill_status_text,
    document_overview_requested, paper_section_role,
)
from great_agent.knowledge.full_document_context import build_full_document_context
from great_agent.knowledge.academic_search import retrieve
from great_agent.services.desktop_translation import (
    CloudModelsPausedError, TranslationParser, parse_translation, stream_translation, translation_payload,
)
from great_agent.services.knowledge_translation_service import KnowledgeTranslationError
from great_agent.knowledge.retrieval_profile import use_v3
from great_agent.services.knowledge_evidence import Requirement, bound_sentence, choose_evidence, plan_question

logger = logging.getLogger("uvicorn.error.great_agent.chat")
OVERVIEW_KEYWORDS = 'Abstract Introduction Conclusion Conclusions 摘要 引言 结论'
_TABLE_NUMBER = re.compile(
    r'(?:\btable|\btab\.|表)[ \t]*(\d+(?:[ \t]*[.‐‑‒–—−-][ \t]*\d+)*|[IVXLCDM]+\b)', re.I)


def _table_number(match):
    return re.sub(r'[‐‑‒–—−]', '-', re.sub(r'\s+', '', match[1])).upper()


def _table_columns(lines):
    return {len(line.strip().strip('|').split('|')) for line in lines if '|' in line.strip().strip('|')}


def _matching_rows(header, body, *, same_page, repeated, explicit):
    """Allow blank captions on continuations only when the column signatures agree."""
    lines = body['text'].strip().splitlines()
    if not lines or re.match(r'^(?:\d+(?:\.\d+)*[.)]?\s+)?(?:discussion|conclusion|references|appendix|讨论|结论|参考文献)\b',
                             lines[0], re.I):
        return False
    rows = lines[1:] if repeated else lines
    expected, actual = _table_columns(header), _table_columns(rows)
    if len(expected) > 1 or len(actual) > 1:
        return False
    if actual and not repeated and '|' not in lines[0]:
        # An intervening heading or paragraph starts a new context, even
        # when an unrelated table below happens to have the same width.
        return False
    if expected:
        return expected == actual and (same_page or repeated or body.get('kind') == 'table'
                                       or sum('|' in line for line in rows) >= 2)
    if not same_page:
        return False
    if repeated:
        return bool(actual or (rows and body.get('kind') == 'table'))
    # On unruled tables pdfplumber can emit two header labels and a
    # whitespace-separated measurement instead of a pipe-delimited row.
    return bool(explicit and header and len(header[0].split()) == 2 and re.match(
        r'^[^\d.;。]{1,60}\s[+−-]?\d+(?:\.\d+)?\s*(?:[cmk]?m|ms|s|Hz|%|秒|米)(?!\w)', rows[0], re.I))


_SAFE_FAILURE_CODES={
    'knowledge evidence budget exceeded; narrow the question':'evidence_budget',
    'knowledge context budget exceeded; narrow the question':'context_budget',
    'knowledge token budget exceeded; narrow the question':'context_tokens',
    'knowledge skill prompt budget exceeded; select fewer skills':'skill_prompt_budget',
    'knowledge skill token budget exceeded; select fewer skills':'skill_token_budget',
    'model request limit exceeded':'request_budget',
    'knowledge model returned an invalid or ungrounded answer':'answer_schema',
    'knowledge answer or citations failed validation':'answer_schema',
    'knowledge model response was refused or incomplete':'refused_or_truncated',
    'knowledge model request failed':'model_exception',
    'tool call limit exceeded':'tool_budget',
    'knowledge model provider request failed':'provider_http',
    'knowledge evidence could not be read':'evidence_read',
    'knowledge scope validation failed before model request':'scope_check',
}


def _numeric_companion(query, items):
    if not items:
        return None
    first = items[0]
    if ('clipped_quantity_unverified' not in first.get('quality_flags', [])
            and bound_sentence(query, first.get('text', ''))):
        return None
    for other in items[1:5]:
        if (other.get('document_id') == first.get('document_id')
                and other.get('version_id') == first.get('version_id')
                and 'clipped_quantity_unverified' not in other.get('quality_flags', [])
                and bound_sentence(query, other.get('text', ''))):
            return other
    return None


def _comparison_followup(message):
    """Use one shared retrieval for all independent questions after the comparison."""
    parts = re.split(r'[，；。？?;]|,(?!\d)', message.rstrip('。？? \t'))
    marker = next((i for i, part in enumerate(parts[:-1]) if re.search(
        r'何差异|有什么不同|有何区别|如何比较|\bcompare\b|\bdifference\b', part, re.I)), None)
    if marker is None:
        return None
    tails = [part.strip() for part in parts[marker+1:] if len(part.strip()) >= 5
             and re.search(r'多少|多久|多快|如何|怎样|几[个次秒分天]|\bhow\b', part, re.I)]
    return ' '.join(Requirement.parse(t).query() for t in tails[:4])[:2000] or None


class KnowledgeChatService:
    def __init__(self, repository, retriever, engine, model_settings, *, timeout_seconds=90, formula_service=None,
                 skill_library=None, web_search=None, academic_search=None, model_registry: CloudModelRegistry | None = None):
        self.model_registry = model_registry
        self.skill_library = skill_library
        self.web_search = web_search
        self.academic_search = academic_search
        self.repository, self.retriever, self.engine = repository, retriever, engine
        self.model_settings = model_settings
        self.formula_service = formula_service
        if formula_service is not None:
            if getattr(formula_service, 'allow_remote', False):
                raise ValueError('knowledge chat formula helper must remain local')
            self.repository.formula_validator = formula_service.validate_transcriptions
        self.timeout_seconds = min(timeout_seconds, 90)
        self._active = {}
        self._pending = set()
        self._closed = False
        self._probe_lock = asyncio.Lock()
        self._topic_tasks = {}
        self.zotero_research_seconds = 240

    def start_indexing(self):
        start = getattr(self.retriever, 'start_indexing', None)
        if start is not None:
            start()

    async def external_sources(self, message, web_search, academic_search, *, web_query='', academic_query=''):
        return await retrieve(message, web=self.web_search, academic=self.academic_search,
                              web_search=web_search, academic_search=academic_search,
                              web_query_override=web_query, academic_query_override=academic_query)

    def model_profiles(self):
        profiles = (self.model_registry.list_public_profiles('knowledge') if self.model_registry
                    else self.model_settings.public_profiles())
        return [{**profile, 'desktop_answer':1, 'desktop_answer_version':2, 'desktop_translate':1,
                 'desktop_translate_stream':1,
                 'capabilities':['tool_calling','citations'] + (
                     ['web_search', 'joint_search'] if self.web_search and self.web_search.configured else []) + (
                     ['academic_search'] if self.academic_search else [])}
                for profile in profiles]

    async def desktop_answer(self, *, message, passages, history, skill_ids, analysis_depth, model_profile_id,
                             web_search, academic_search, reading_mode='standard', web_query='', academic_query=''):
        from great_agent.monitoring.usage import usage_scope
        from great_agent.runtime.turn_skills import runtime_options
        from great_agent.skills.errors import SkillError
        if skill_ids and self.skill_library is None:
            raise SkillError('skills_unavailable', '共享技能库尚未配置。', 503)
        skills = await asyncio.to_thread(self.skill_library.freeze, skill_ids) if skill_ids else []
        evidence = [{**{k: v for k, v in row.items() if v or k not in ('section', 'source_kind')},
                     'source_id': f'S{i}'} for i, row in enumerate(passages, 1)]
        limits = ({'evidence_char_limit': 32000, 'evidence_token_limit': 16000}
                  if reading_mode == 'single_paper_structured' else {})
        # Only use confirmed queries or the legacy question prefix, never evidence or history.
        overrides = dict(web_query=web_query, academic_query=academic_query) if web_query or academic_query else {}
        batch = (await self.external_sources(message[:70], web_search, academic_search, **overrides)
                 if web_search or academic_search else None)
        search = batch.desktop() if batch else {}
        if batch and not batch.sources and not evidence:
            return {'answer': '未找到可引用的检索结果。', **search}
        with usage_scope(skills=[{k: s[k] for k in ('id', 'name', 'version_id')} for s in skills]):
            # The preloaded evidence path disables document readers and live connectors.
            result = await self._engine_for(model_profile_id).reply(
                message, history=history, search_knowledge=None, read_evidence=None,
                initial_evidence=evidence, ready_to_answer=True, analysis_depth=analysis_depth, **limits,
                search_turn=bool(batch or evidence), allow_general=not (batch or evidence),
                web_sources=batch.sources if batch else (), search_notices=batch.notices if batch else (),
                **runtime_options(self.skill_library, skills))
        return {'answer': result['text'], **search}

    def desktop_translation_profile(self, model_profile_id):
        registry = self.model_registry
        if registry is not None and (not registry.service_enabled() or not registry.list_public_profiles('knowledge')):
            raise CloudModelsPausedError()
        try:
            return self.validate_profile(model_profile_id)
        except CloudModelError as error:
            # The administrator may pause the service between lookup and resolution.
            if error.code in ('cloud_models_paused', 'cloud_models_unavailable'):
                raise CloudModelsPausedError() from None
            raise

    async def desktop_translate(self, *, title, abstract, target_language, model_profile_id):
        settings = await asyncio.to_thread(self.desktop_translation_profile, model_profile_id)
        return await self._translate_metadata(settings, title, abstract, target_language)

    async def desktop_translate_stream(self, *, settings, title, abstract, target_language, emit):
        return await self._translate_metadata(settings, title, abstract, target_language, emit)

    async def _translate_metadata(self, settings, title, abstract, target_language, emit=None):
        """Single stateless request with no conversation, citation store or tool access."""
        from great_agent.monitoring.usage import monitored_post
        stream = emit is not None
        timeout = 35 if stream else 30
        key = settings.api_key.get_secret_value().strip()
        if not key or (stream and key in settings.name):
            raise KnowledgeTranslationError()
        source = {'title': title.strip(), 'abstract': abstract.strip()}
        payload = translation_payload(settings, source, target_language, stream=stream)
        url = str(settings.base_url).rstrip('/') + '/chat/completions'
        headers = {'Authorization': 'Bearer ' + key}
        try:
            transport = self.model_transport()
            async with asyncio.timeout(timeout), httpx.AsyncClient(
                    **({'transport': transport} if transport is not None else {}),
                    timeout=httpx.Timeout(timeout, connect=min(15, settings.connect_timeout_seconds)),
                    follow_redirects=False) as client:
                if stream:
                    request = client.build_request('POST', url, headers=headers, json=payload)
                    result = await stream_translation(client, request, TranslationParser(source, key), emit)
                    return {**result, 'model_name': settings.name}
                response = await monitored_post(client, url, headers=headers, json=payload)
                try:
                    await response.aread()
                    return parse_translation(response, source, key)
                finally:
                    await response.aclose()
        except CloudModelsPausedError:
            raise
        except Exception:
            raise KnowledgeTranslationError() from None

    def model_transport(self):
        transport = getattr(self.engine, 'transport', None)
        return transport or (PublicModelTransport() if self.model_registry else None)

    def validate_profile(self, identifier):
        if self.model_registry:
            return self.model_registry.resolve(identifier, 'knowledge')
        if identifier not in self.model_settings.profile_names():
            raise KnowledgeChatValidationError('unknown server model profile')
        return self.model_settings.profile(identifier)

    def _engine_for(self, identifier):
        if identifier == 'default' and not self.model_registry:
            return self.engine
        # A concurrent turn must never observe another user's model selection.
        engine = copy(self.engine)
        engine.settings = self.validate_profile(identifier)
        engine.transport = self.model_transport()
        return engine

    async def _table_context(self, snapshot, query, items, *, continuations=False):
        """Match adjacent table bodies and broken sentences in one snapshot lookup."""
        lookup = getattr(self.repository, 'following_snapshot_chunks', None)
        if lookup is None:
            return items, []
        table_marker = _TABLE_NUMBER
        requested = {_table_number(m) for m in table_marker.finditer(query)}
        explicit = requested or re.search(r'\btables?\b|表格', query, re.I)
        anchors = []
        for rank, item in enumerate(items[:12] if continuations else items[:5]):
            if 'id' not in item or 'ordinal' not in item:
                continue
            body = item.get('text', '').strip()
            lines = [line.strip() for line in body.splitlines() if line.strip()]
            caption = None
            header = []
            for index in reversed(range(len(lines))):
                caption = table_marker.match(lines[index])
                if caption:
                    header = lines[index+1:]
                    break
            pages = [p['page_index'] for p in item.get('locations', []) if p.get('page_index') is not None]
            if caption and pages and (not requested or _table_number(caption) in requested):
                anchors.append((rank, item, _table_number(caption), pages[-1], header))
            elif (continuations and pages and item.get('kind') == 'text'
                  and len(body) > 45 and re.search(r'[a-zA-Z\u3400-\u9fff,，、\-]$', body)):
                anchors.append((rank, item, None, pages[-1], []))
        if not anchors:
            return items, []
        following = await asyncio.to_thread(lookup, snapshot, [a[1] for a in anchors])
        positions = {item.get('chunk_id', item.get('id')): index for index, item in enumerate(items)}
        pairs = {}
        traces = []
        for rank, header, number, page, columns in anchors:
            body = following.get(header['id'])
            if (not body or body['document_id'] != header['document_id']
                    or body['version_id'] != header['version_id'] or body['ordinal'] != header['ordinal'] + 1
                    or not body.get('locations')):
                continue
            if (body.get('section') and header.get('section') and body['section'] != header['section']
                    or paper_section_role(body.get('section')) == 'back_matter'
                    and paper_section_role(header.get('section')) != 'back_matter'):
                continue
            text = body['text'].lstrip()
            caption = table_marker.match(text)
            body_page = body['locations'][0].get('page_index')
            if number is None:
                if (body_page != page + 1 or body.get('kind') != 'text' or caption
                        or not re.match(r'[a-z\u3400-\u9fff]', text)):
                    continue
            else:
                if body_page not in (page, page + 1) or (caption and _table_number(caption) != number):
                    continue
                if not _matching_rows(columns, body, same_page=body_page == page, repeated=bool(caption),
                                      explicit=explicit or header.get('kind') == 'table'):
                    continue
            index = positions.get(body['id'], len(items))
            if index <= rank:
                continue
            trace = {'channel': 'structure', 'section_role': 'table_body' if number else 'page_continuation',
                     'page_index': body_page, 'related_chunk_id': header['id'], 'chunk_id': body['id'],
                     'document_id': body['document_id'], 'version_id': body['version_id']}
            if number:
                trace['table_number'] = number
            traces.append(trace)
            # Keep matched spans and scores if the body was already retrieved.
            pairs[header['id']] = items[index] if index < len(items) else body
        ordered = {}
        for item in items:
            ident = item.get('chunk_id', item.get('id'))
            ordered.setdefault(ident, item)
            if ident in pairs:
                following = pairs[ident]
                ordered.setdefault(following['id'], following)
        return list(ordered.values()), traces

    def _formula_region_context(self, snapshot, question):
        """Resolve explicit, unique equation numbers using scoped layout metadata."""
        if self.formula_service is None or not is_formula_question(question):
            return [], []
        numbers=list(dict.fromkeys(re.findall(r'[（(]\s*([1-9][0-9]{0,2})\s*[）)]',question)))
        numbers.extend(number for number in re.findall(
            r'(?:equations?|formulas?|公式|方程|式)\s*([1-9][0-9]{0,2})(?!\d)',question,re.I) if number not in numbers)
        if not numbers:
            return [], []
        sources={source['version_id']:source for source in snapshot['document_versions']}
        matches={number:[] for number in numbers}
        selected=[]; followups=[]
        from great_agent.db.knowledge_models import KnowledgeVersionModel
        with self.repository.sessions() as session:
            self.repository._revalidate(session,snapshot)
            # Read layout metadata only. Chunk text is read only after one
            # overlapping parent has been selected on the requested page.
            from great_agent.db.knowledge_artifacts import CHUNKS, extraction_version
            versions=session.scalars(select(KnowledgeVersionModel).where(KnowledgeVersionModel.id.in_(sources)))
            for version in versions:
                version_id = version.id
                try:
                    metadata=json.loads(extraction_version(session, version).metadata_json)
                    regions=metadata.get('equation_regions',[])
                    if not isinstance(regions,list):
                        raise ValueError('invalid formula metadata')
                except (ValueError,TypeError,AttributeError):
                    raise KnowledgeChatValidationError('formula metadata unavailable') from None
                for region in regions:
                    if self.formula_service._valid_region(region) and region['equation_number'] in matches:
                        matches[region['equation_number']].append((sources[version_id],region))
            for number in numbers:
                if len(matches[number]) != 1:
                    continue
                source,region=matches[number][0]
                if pg.postgres(session):
                    from sqlalchemy import cast
                    from sqlalchemy.dialects.postgresql import JSONB
                    on_page = cast(CHUNKS.c.locations_json, JSONB).contains([{"page_index":region["page_index"]}])
                else:
                    locations = func.json_each(CHUNKS.c.locations_json).table_valued('value')
                    on_page = select(1).select_from(locations).where(
                        func.json_extract(locations.c.value, '$.page_index') == region['page_index']
                    ).correlate(CHUNKS).exists()
                rows=session.execute(select(CHUNKS.c.id, CHUNKS.c.locations_json, CHUNKS.c.ordinal)
                    .where(CHUNKS.c.document_id==source['document_id'], CHUNKS.c.version_id==source['version_id'], on_page)
                    .order_by(CHUNKS.c.ordinal, CHUNKS.c.id))
                best=None; best_area=0; following=[]
                a,b,c,d=region['bbox']
                for identifier,locations_json,ordinal in rows:
                    for location in json.loads(locations_json):
                        if location.get('page_index') != region['page_index'] or not location.get('bbox'):
                            continue
                        x0,y0,x1,y1=location['bbox']
                        horizontal=max(0,min(c,x1)-max(a,x0))
                        area=horizontal*max(0,min(d,y1)-max(b,y0))
                        if area>best_area:
                            best,best_area=identifier,area
                        # Definitions often start beside the equation and
                        # continue below its crop. Prefer a same-column parent
                        # crossing the lower edge over the next ordinal, which
                        # may contain only one short formula line.
                        if horizontal>(c-a)/2:
                            if y0<=d<=y1:
                                following.append((0,d-y0,-horizontal,ordinal,identifier))
                            elif d<y0<=d+60:
                                following.append((1,y0-d,-horizontal,ordinal,identifier))
                if best is not None:
                    selected.append((best,source,region))
                    next_parent=next((entry[-1] for entry in sorted(following) if entry[-1]!=best),None)
                    if next_parent is not None:
                        followups.append((next_parent,source,region))
                if len(selected)>=2:
                    break
        for following in followups:
            if len(selected)>=2:
                break
            if following[0] not in {entry[0] for entry in selected}:
                selected.append(following)
        parents=[]; candidates=[]; seen=set()
        for identifier,source,region in selected:
            if identifier not in seen:
                parents.append(self.repository.read_snapshot_chunk(snapshot,identifier))
                seen.add(identifier)
            candidates.append({'document_id':source['document_id'],'version_id':source['version_id'],
                'chunk_id':identifier,'parent_chunk_id':identifier,'channel':'formula_region',
                'page_index':region['page_index'],'equation_number':region['equation_number']})
        return parents,candidates

    async def test_model(self, identifier):
        selected = self.validate_profile(identifier)
        if not selected.configured:
            return {'ok':False,'message':'服务端尚未配置模型 API Key。'}
        if self._probe_lock.locked():
            raise KnowledgeChatConflict('model connectivity test is already running')
        # A synthetic probe never reads corpus content or echoes credentials/errors.
        from great_agent.monitoring.usage import monitored_post
        async with self._probe_lock:
            try:
                payload = {'model':selected.name, 'messages':[{'role':'user','content':'Reply OK.'}],
                           'max_tokens':16, 'stream':False}
                if selected.is_deepseek:
                    payload['thinking'] = {'type':'disabled'}
                async with httpx.AsyncClient(timeout=15, follow_redirects=False,
                        transport=self.model_transport()) as client:
                    response = await monitored_post(client, str(selected.base_url).rstrip('/')+'/chat/completions',
                        headers={'Authorization':'Bearer '+selected.api_key.get_secret_value()}, json=payload)
                    try:
                        await response.aread()
                        ok = response.is_success and bool(response.json()['choices'][0]['message']['content'].strip())
                    finally:
                        await response.aclose()
            except Exception:
                ok=False
            return {'ok':ok,'message':'模型连接成功。' if ok else '模型连接失败，请检查服务端凭据、地址和模型名称。'}

    async def send_message(self, conversation_id, message, request_id, *, analysis_depth=None, skill_ids=None,
                           web_search=False, academic_search=False):
        from great_agent.tools.zotero_research import topic_requested
        if web_search or academic_search or not topic_requested(message):
            return await self._send_message(conversation_id, message, request_id,
                analysis_depth=analysis_depth, skill_ids=skill_ids, web_search=web_search, academic_search=academic_search)
        if self._closed:
            raise KnowledgeChatConflict('knowledge service is closing')
        # Validate the subscriber before attaching to an already-running task.
        await asyncio.to_thread(self.repository.get_conversation, str(conversation_id))
        from great_agent.knowledge.access import principal
        key = (principal.get() or 'local', str(conversation_id), str(request_id))
        signature = (message, analysis_depth, tuple(skill_ids) if skill_ids is not None else None)
        existing = self._topic_tasks.get(key)
        if existing:
            if existing[1] != signature:
                raise KnowledgeChatConflict('request ID already used with different content')
            task = existing[0]
        else:
            task = asyncio.create_task(self._send_message(conversation_id, message, request_id,
                analysis_depth=analysis_depth, skill_ids=skill_ids))
            self._topic_tasks[key] = (task, signature)
            def finished(done):
                self._topic_tasks.pop(key, None)
                if not done.cancelled():
                    done.exception()  # Consume errors even when every subscriber disconnected.
            task.add_done_callback(finished)
        return await asyncio.shield(task)

    async def zotero_results(self, conversation_id, *, run_id=None, offset=0, limit=20):
        from .zotero_chat import result_page
        return await result_page(self, conversation_id, run_id=run_id, offset=offset, limit=limit)

    async def _send_message(self, conversation_id, message, request_id, *, analysis_depth=None, skill_ids=None,
                            web_search=False, academic_search=False):
        if self._closed:
            raise KnowledgeChatConflict('knowledge service is closing')
        try:
            selected = analysis_budget(analysis_depth)
        except ValueError as error:
            raise KnowledgeChatValidationError(str(error)) from None
        external = web_search or academic_search
        full_document = not external and full_document_requested(message)
        timeout_seconds = min(self.timeout_seconds, 90 if full_document else selected.seconds)
        cid, rid = str(conversation_id), str(request_id)
        task=asyncio.current_task()
        self._pending.add(task)
        # Finish the short claim if its caller disconnects, then revoke its owner.
        turn_skills = TurnSkills(self.skill_library, f'knowledge:{cid}', skill_ids)
        # The fixed snapshot is known only after claiming. Reserve enough lease
        # for a full-reading follow-up, while the actual engine retains its budget.
        from great_agent.tools.zotero_research import topic_requested
        topic_turn = not external and topic_requested(message)
        lease_seconds = self.zotero_research_seconds + 75 if topic_turn else self.timeout_seconds + 5
        claim=asyncio.create_task(asyncio.to_thread(self.repository.claim_turn,cid,message,rid,lease_seconds,
            analysis_depth=analysis_depth, turn_skills=turn_skills, **({'web_search': True} if web_search else {}),
            **({'academic_search': True} if academic_search else {})))
        try:
            run,replay,snapshot=await asyncio.shield(claim)
        except asyncio.CancelledError:
            with suppress(Exception):
                run,replay,_=await claim
                if replay is None and run.status=='started':
                    await asyncio.to_thread(self.repository.fail_turn,run.id,'interrupted','interrupted')
            raise
        finally:
            self._pending.discard(task)
        if replay is not None:
            return replay
        if run.status != 'started':
            raise ModelProposalError(category=run.error_category or 'provider',request_id=rid)
        if self._closed:
            await asyncio.to_thread(self.repository.fail_turn,run.id,'interrupted','interrupted')
            raise KnowledgeChatConflict('knowledge service is closing')
        self._active[(cid,rid)]=(run.id,task)
        started=time.monotonic()
        generation=None
        retrieval_step = None
        evidence=[]; by_chunk={}; queries=[]; candidates=[]; outbound=[]
        formula_run=self.formula_service.start_run(snapshot) if self.formula_service else None
        formula_by_chunk={}
        mode='lexical'; timings={}; last_budget={}
        retrieval_passes = []
        searched_sources = {}
        overview_roles = set()
        sources = snapshot['document_versions']
        overview = (snapshot.get('scope_mode') == 'selected' and len(sources) == 1
                    and document_overview_requested(message))
        comparison = (snapshot.get('analysis_depth') == 'deep' and snapshot['scope_mode'] == 'selected'
                      and len(sources) > 1 and bool(re.search(r'对比|比较|区别|差异|异同|\bcompare\b|\bversus\b', message, re.I)))
        requirements = (plan_question(message) if use_v3() and not external and not overview
                        and snapshot.get('analysis_depth') in ('quick', 'deep') else ())
        pending_items = []
        followup = (_comparison_followup(message) if not requirements and not external and len(sources) > 1
                    and snapshot.get('analysis_depth') in ('quick', 'deep') else None)
        back_matter_requested = bool(re.search(r'参考文献|作者贡献|作者分工|致谢|\breferences\b|author contributions', message, re.I))
        timings.update(retrieval_rounds=0, max_retrieval_rounds=selected.retrieval_rounds)

        def remaining_time():
            seconds = timeout_seconds - (time.monotonic() - started)
            if seconds <= 0:
                raise ModelTimeout('knowledge turn timeout')
            return seconds

        async def persist():
            nonlocal retrieval_step
            saving_retrieval = generation is None and retrieval_step is not None
            if saving_retrieval:
                retrieval_step = 'save_trace'
            await asyncio.to_thread(self.repository.save_trace,run.id,queries=queries,candidates=candidates,
                evidence=evidence,outbound_messages=outbound,budget=last_budget,timings=timings,mode=mode)
            if saving_retrieval:
                retrieval_step = 'preparing_answer'

        async def progress(stage,action):
            summary=await asyncio.to_thread(self.repository.get_retrieval_summary,run.id)
            await asyncio.to_thread(self.repository.stage,run.id,stage,{'retrieval':{**summary,'action':action}})

        def public(item):
            result={k:item[k] for k in ('source_id','evidence_text','title','quality_flags')}
            pages=[]; seen=set()
            for location in item['locations']:
                identity=(location.get('page_index'),location.get('page_label'))
                if identity not in seen and any(value is not None for value in identity):
                    seen.add(identity)
                    pages.append({key:location[key] for key in ('page_index','page_label') if key in location})
            # Bounding boxes remain local in the registry/trace/citation; the
            # answer model only needs unique page identities and source labels.
            public_result={**result,'pages':pages}
            if item.get('formula_transcriptions'):
                public_result['formula_transcriptions']=[{key:formula[key] for key in (
                    'equation_number','page_index','status')} for formula in item['formula_transcriptions']]
            return public_result

        def wire_size(value):
            # This is the same compact, Unicode JSON representation counted by
            # KnowledgeChatEngine for every tool result, including its metadata.
            return len(json.dumps(value,ensure_ascii=False,separators=(',',':')))

        tool_characters=0

        def tool_result(items,existing_source_ids,warning=None):
            nonlocal tool_characters
            request_limit=last_budget.get('max_model_requests',selected.model_requests)
            remaining_requests=max(0,request_limit-last_budget.get('physical_model_requests',0))
            result={'items':items,'existing_source_ids':list(dict.fromkeys(existing_source_ids)),
                    'mode':mode,'remaining_model_requests':remaining_requests,
                    'budget_remaining':{'tool_characters':0,
                        'registry_characters':max(0,5200-wire_size([public(e) for e in evidence])),
                        'retrieval_rounds':selected.retrieval_rounds-len(retrieval_passes)}}
            if warning:
                result['warning']=warning
            if remaining_requests<=1:
                result['guidance']='Use the final model request to answer from existing evidence or state insufficiency. Do not request more tools.'
            # Account for the report itself. A few iterations settle the digit
            # count of the remaining-budget number without undercounting bytes.
            for _ in range(4):
                size=wire_size(result)
                remaining=max(0,12000-tool_characters-size)
                if result['budget_remaining']['tool_characters']==remaining:
                    break
                result['budget_remaining']['tool_characters']=remaining
            size=wire_size(result)
            if tool_characters+size>12000:
                raise KnowledgeChatValidationError('knowledge evidence budget exhausted; narrow the question')
            tool_characters+=size
            return result

        def boundaries(body):
            import re
            # A decimal point is never a sentence boundary. Formula chunks are
            # kept whole below; plain text may end at complete lines/sentences.
            ends={m.end() for m in re.finditer(r'\n+|\.(?=\s|$)|[。！？]|[!?](?=\s|$)',body)}
            return sorted({0,len(body),*ends})

        def uncovered(item):
            ident=item.get('chunk_id',item.get('id'))
            spans=sorted((value['source_spans'][0]['start'],value['source_spans'][0]['end'])
                         for value in by_chunk.get(ident,[]))
            cursor=0; gaps=[]
            for start,end in spans:
                if cursor<start: gaps.append((cursor,start))
                cursor=max(cursor,end)
            if cursor<len(item['text']): gaps.append((cursor,len(item['text'])))
            # Continue the current passage before going back to earlier context.
            return sorted(gaps,key=lambda gap:(gap[0]<cursor,gap[0]))

        def register(item, *, expand=False, registry_limit=5200, focus=None, preview=False, compact=False):
            ident=item.get('chunk_id',item.get('id'))
            previous=by_chunk.get(ident,[])
            if (previous and not expand) or len(evidence)>=8:
                return None
            body=item['text']
            if not body.strip(): return None

            def make(start,end):
                text=body[start:end]
                flags=list(item.get('quality_flags',[]))
                if start or end<len(body): flags.append('evidence_excerpt')
                value={'source_id':f'S{len(evidence)+1}','document_id':item['document_id'],
                    'version_id':item['version_id'],'chunk_id':ident,'title':item['title'],'filename':item['filename'],
                    'source_sha256':item['source_sha256'],'evidence_text':text,
                    'evidence_text_sha256':hashlib.sha256(text.encode('utf-8')).hexdigest(),
                    'source_spans':[{'chunk_id':ident,'start':start,'end':end,'offset_unit':'unicode_codepoint'}],
                    'locations':item.get('locations',[]),'quality_flags':flags}
                if formula_by_chunk.get(ident):
                    value['formula_transcriptions']=formula_by_chunk[ident]
                return value

            def fits(value):
                return wire_size([public(x) for x in evidence]+[public(value)])<=registry_limit

            def accept(value):
                if not preview:
                    evidence.append(value)
                    by_chunk.setdefault(ident,[]).append(value)
                return value

            # Prefer the complete immutable parent whenever the round's registry
            # has room. No arbitrary 1400-character cut may alter a number/unit.
            atomic = item.get('kind') in ('formula', 'equation')
            if not previous and (not compact or atomic) and len(body)<=registry_limit:
                full=make(0,len(body))
                if fits(full): return accept(full)
            if atomic:
                return None
            if not previous and '_evidence_range' in item:
                start, end = item['_evidence_range']
                excerpt = make(start, end)
                if fits(excerpt):
                    return accept(excerpt)
                return None
            breaks=boundaries(body)
            ranges=uncovered(item) if previous else [(0,len(body))]
            if focus is not None and not previous:
                ranges=[(focus[0],len(body))]
            elif not previous and item.get('matched_source_spans') and item.get('kind')!='table':
                target=item['matched_source_spans'][0]['start']
                ranges=[(max(point for point in breaks if point<=target),len(body))]
            for start,stop in ranges:
                if not body[start:stop].strip(): continue
                ends=[point for point in breaks if start<point<=stop
                      and (focus is None or point>=focus[1])]
                preferred=sorted((point for point in ends if point-start<=1400),reverse=True)
                # If one complete paragraph/row is longer, try it whole rather
                # than cutting its scientific content in the middle.
                longer=[point for point in ends if point-start>1400]
                for end in (ends[:1] if compact else preferred+longer[:1]):
                    if not body[start:end].strip(): continue
                    value=make(start,end)
                    if fits(value): return accept(value)
            return None

        async def search(query, *, purpose='model'):
            nonlocal mode, followup
            prefetched = purpose != 'model'
            query = query.strip()
            key = ' '.join(query.casefold().split())
            if key in searched_sources:
                return tool_result([], searched_sources[key], 'This query was already searched.')
            if len(retrieval_passes) >= selected.retrieval_rounds:
                return tool_result([], [item['source_id'] for item in evidence],
                                   'The full-text search budget is exhausted for this turn.')
            semantic_query = message.strip()
            if purpose == 'comparison_followup':
                semantic_query = query
            elif purpose != 'initial' and key != ' '.join(semantic_query.casefold().split()):
                semantic_query = f'{semantic_query[:1000]}\n{query[:999]}'
            searched_sources[key] = []
            search_pass = {'purpose': purpose, 'keyword_query': query, 'semantic_query': semantic_query}
            retrieval_passes.append(search_pass)
            timings['retrieval_rounds'] = len(retrieval_passes)
            timings['retrieval_passes'] = retrieval_passes
            await progress('retrieving','searching')
            search_with_queries = getattr(self.retriever, 'search_with_queries', None)
            planning = bool(requirements) and purpose in ('initial', 'comparison_followup', 'automatic_retry')
            if planning:
                search_with_queries = getattr(self.retriever, 'search_for_evidence', search_with_queries)
            candidate_limit = 12 if comparison else 8
            if search_with_queries is None:
                result = await self.retriever.search(snapshot, query, limit=candidate_limit)
            else:
                result = await search_with_queries(snapshot, query, semantic_query, limit=candidate_limit)
            if mode != 'hybrid':
                mode = result['mode']
            queries.extend(result.get('queries', [query]))
            candidates.extend(result.get('candidates', []))
            for name, elapsed in result.get('timings', {}).items():
                timings[name] = round(timings.get(name, 0) + elapsed, 2)
            semantic_coverage = result.get('semantic_coverage')
            if semantic_coverage is not None:
                search_pass['semantic_coverage'] = semantic_coverage
                previous_coverage = timings.get('semantic_coverage', {})
                if semantic_coverage['searched_count'] >= previous_coverage.get('searched_count', 0):
                    timings['semantic_coverage'] = semantic_coverage

            ranked_items = list(result['items'])
            search_pass['retrieval_top5'] = [item.get('chunk_id', item.get('id')) for item in ranked_items[:5]]
            if purpose == 'initial' and followup and not planning and len(retrieval_passes) < selected.retrieval_rounds:
                if ' '.join(followup.casefold().split()) not in searched_sources:
                    # Price both rounds together. No evidence slot has been spent
                    # if the second retrieval is empty or only repeats a parent.
                    pending_items.extend(ranked_items)
                    search_pass['pending_requirement'] = followup
                    search_pass['evidence_source_ids'] = []
                    return None
            if purpose == 'comparison_followup' and pending_items and not planning:
                first_ids = {i.get('chunk_id', i.get('id')) for i in pending_items}
                extra = [i for i in ranked_items if i.get('chunk_id', i.get('id')) not in first_ids]
                ranked_items = pending_items[:1] + extra[:1] + pending_items[1:] + extra[1:]
            if planning:
                pool = result.get('evidence_pool', ranked_items)
                merged = {}
                for item in [*pending_items, *pool]:
                    ident = item.get('chunk_id', item.get('id'))
                    if ident:
                        merged.setdefault(ident, {**item, 'chunk_id': ident})
                ranked_items = list(merged.values())
                search_pass['requirements'] = [need.text for need in requirements]
            overview_chunks = getattr(self.repository, 'overview_snapshot_chunks', None)
            if overview and overview_chunks is not None and len(retrieval_passes) == 1:
                structural = await asyncio.to_thread(overview_chunks, snapshot)
                priority_ids = {item['chunk_id'] for _, item in structural}
                candidates.extend({'channel': 'structure', 'section_role': role, 'chunk_id': item['chunk_id'],
                                   'document_id': item['document_id'], 'version_id': item['version_id']}
                                  for role, item in structural)
                ranked_items = [item for _, item in structural] + [
                    item for item in ranked_items if item.get('chunk_id', item.get('id')) not in priority_ids]
            if not back_matter_requested and (overview or snapshot.get('analysis_depth') is not None):
                ranked_items = [item for item in ranked_items if paper_section_role(item.get('section')) != 'back_matter']
            ranked_items, table_candidates = await self._table_context(
                snapshot, message if planning or purpose == 'comparison_followup' else query,
                ranked_items, continuations=bool(planning))
            chosen = []
            if planning:
                chosen, gap = choose_evidence(requirements, ranked_items, table_candidates)
                if (purpose == 'initial' and gap and len(retrieval_passes) < selected.retrieval_rounds
                        and ' '.join(gap.casefold().split()) not in searched_sources):
                    # Pool both rounds before spending any source IDs. An empty
                    # follow-up leaves the entire first-round pool available.
                    pending_items.extend(ranked_items)
                    followup = gap
                    search_pass['pending_requirement'] = gap
                    search_pass['evidence_source_ids'] = []
                    return None
                if gap:
                    search_pass['unresolved_query'] = gap
                if chosen:
                    priority_ids = {item['chunk_id'] for item in chosen}
                    ranked_items = chosen + [item for item in ranked_items[:candidate_limit]
                                             if item['chunk_id'] not in priority_ids]
                    search_pass['priority_chunk_ids'] = [item['chunk_id'] for item in chosen]
                else:
                    ranked_items = ranked_items[:candidate_limit]
            candidates.extend(table_candidates)
            if comparison and not chosen:
                covered = {item['document_id'] for item in evidence}
                priority, other = [], []
                for item in ranked_items:
                    if item['document_id'] in covered:
                        other.append(item)
                    else:
                        priority.append(item)
                        covered.add(item['document_id'])
                ranked_items = priority + other
            if formula_run is not None and is_formula_question(message):
                formula_parents,formula_candidates=await asyncio.to_thread(self._formula_region_context,snapshot,message)
                candidates.extend(formula_candidates)
                parent_ids={parent.get('chunk_id',parent.get('id')) for parent in formula_parents}
                ranked_items=formula_parents+[item for item in ranked_items
                    if item.get('chunk_id',item.get('id')) not in parent_ids]
            if formula_run is not None and (is_formula_question(message) or is_formula_question(query)):
                try:
                    formula_by_chunk.update(await formula_run.enrich(
                        message if is_formula_question(message) else query,ranked_items))
                except FormulaRecognitionError:
                    pass
                # Give the verified formula's parent an evidence slot before
                # lower-ranked passages consume the round's text budget.
                ranked_items.sort(key=lambda item: item.get('chunk_id',item.get('id')) not in formula_by_chunk)
            # Keep room for evidence from later deep passes.
            reserve = snapshot.get('analysis_depth') == 'deep' and len(retrieval_passes) < selected.retrieval_rounds
            source_limit, registry_limit = 8, 5200
            if reserve:
                source_limit, registry_limit = (3, 3200) if prefetched else (6, 4400)
            paired = purpose == 'comparison_followup' or (planning and len(requirements) > 1)
            if paired:
                # Spend the deep reserve only if the paired excerpts require it.
                prices = [register(item, preview=True, compact=True)
                          for item in ranked_items[:min(source_limit, max(2, len(requirements)))]]
                minimum = wire_size([public(value) for value in prices if value])
                registry_limit = min(5200, max(registry_limit, minimum))
            companion = None
            focus = None
            if not evidence and not (overview or table_candidates or comparison or followup or chosen):
                companion = _numeric_companion(query, ranked_items)
                if companion is not None:
                    focus = bound_sentence(query, companion['text'])
                    support = register(companion, registry_limit=registry_limit, focus=focus, preview=True, compact=True)
                    available = registry_limit - wire_size(public(support)) - 1 if support else 0
                    primary = register(ranked_items[0], registry_limit=available, preview=True) if available > 0 else None
                    if primary and support:
                        ranked_items = [ranked_items[0], companion] + [
                            item for item in ranked_items[1:] if item is not companion]
                    else:
                        companion = None
            # Price the actual public representation, including titles, escaped
            # characters, page lists and flags. All eight possible labels are
            # two characters long, so previewing with the next ID is exact.
            reserved = {}
            if companion is not None:
                reserved[companion.get('chunk_id', companion.get('id'))] = wire_size(public(support)) + 1
            if chosen or paired:
                available = registry_limit - wire_size([public(x) for x in evidence])
                # Protect a representative passage per independent request.
                # Pricing every lower-ranked alternative first can evict the
                # conclusion from a high-ranked parent that fits in full.
                required = min(len(requirements) if chosen else 2, source_limit)
                for item in ranked_items[:required]:
                    preview = register(item, registry_limit=registry_limit, preview=True, compact=True)
                    if preview is None:
                        continue
                    cost = wire_size(public(preview)) + int(bool(evidence or reserved))
                    if cost <= available:
                        reserved[preview['chunk_id']] = cost
                        available -= cost
                search_pass['reserved_chunk_ids'] = list(reserved)
                if chosen and not reserved:
                    # Nothing selected fits as an intact quotation. Allow the
                    # established sentence/row fallback on the original ranking.
                    ranked_items = list(merged.values())[:candidate_limit]
                    if not back_matter_requested:
                        ranked_items = [item for item in ranked_items
                                        if paper_section_role(item.get('section')) != 'back_matter']
                    search_pass['selection_fallback'] = 'registry_limit'
            items=[]; existing=[]; omitted=False
            for candidate in ranked_items:
                ident=candidate.get('chunk_id',candidate.get('id'))
                if ident in by_chunk:
                    existing.extend(value['source_id'] for value in by_chunk[ident])
                    continue
                if len(evidence) >= source_limit:
                    omitted = True
                    break
                reserved.pop(ident, None)
                limit = registry_limit - sum(reserved.values())
                value = register(candidate, registry_limit=limit, focus=focus if candidate is companion else None)
                if value is not None:
                    if planning:
                        span = value['source_spans'][0]
                        search_pass.setdefault('registered_ranges', []).append({
                            'source_id': value['source_id'], 'start': span['start'], 'end': span['end'],
                            'selection': 'coverage' if '_evidence_range' in candidate else 'context',
                            'excerpt': span['start'] > 0 or span['end'] < len(candidate['text'])})
                    if candidate is companion:
                        search_pass['constraint_chunk_id'] = ident
                    items.append(public(value))
                    role = paper_section_role(candidate.get('section'))
                    if role:
                        overview_roles.add(role)
                    omitted=omitted or 'evidence_excerpt' in value['quality_flags']
                else:
                    omitted=True
            channel_ids = {channel: set() for channel in ('lexical', 'dense', 'structure')}
            for candidate in candidates:
                channel = candidate.get('channel')
                ident = candidate.get('chunk_id') or candidate.get('parent_chunk_id') or candidate.get('page_id')
                if channel and ident:
                    channel_ids.setdefault(channel, set()).add(ident)
            timings['channel_hit_counts'] = {channel: len(ids) for channel, ids in channel_ids.items()}
            searched_sources[key] = existing + [item['source_id'] for item in items]
            search_pass['evidence_source_ids'] = list(dict.fromkeys(searched_sources[key]))
            if purpose == 'comparison_followup' and pending_items:
                original_ids = {item.get('chunk_id', item.get('id')) for item in pending_items}
                retrieval_passes[0]['evidence_source_ids'] = [
                    value['source_id'] for value in evidence if value['chunk_id'] in original_ids]
                first_key = ' '.join(retrieval_passes[0]['keyword_query'].casefold().split())
                searched_sources[first_key] = retrieval_passes[0]['evidence_source_ids']
            await persist()
            await progress('generating','answering')
            if prefetched:
                return None
            warnings=[str(result['warning'])[:512]] if result.get('warning') else []
            if omitted:
                warnings.append('Some source content was omitted or excerpted at complete boundaries to fit the evidence budget. Narrow the question for more context.')
            return tool_result(items,existing,' '.join(warnings) or None)

        async def prefetch(query, purpose):
            nonlocal retrieval_step
            retrieval_step = purpose
            # Check the shared deadline before creating any retrieval coroutine.
            async with asyncio.timeout(remaining_time()):
                await search(query, purpose=purpose)

        async def read(source_ids):
            if not isinstance(source_ids,list) or not source_ids or len(source_ids)>8 or any(
                    not isinstance(s,str) or s not in {e['source_id'] for e in evidence} for s in source_ids):
                raise KnowledgeChatValidationError('unknown evidence ID')
            timings['evidence_reads'] = timings.get('evidence_reads', 0) + 1
            await asyncio.to_thread(self.repository.revalidate_snapshot,snapshot)
            await progress('generating','reading_evidence')
            selected_evidence = [e for e in evidence if e['source_id'] in source_ids]
            reserve = snapshot.get('analysis_depth') == 'deep' and len(retrieval_passes) < selected.retrieval_rounds
            registry_limit = 4400 if reserve else 5200
            items=[]; existing=list(source_ids); seen=set(); omitted=False
            for source in selected_evidence:
                if source.get('source_kind') == 'page':
                    items.append(public(source))
                    continue
                if reserve and len(evidence) >= 6:
                    omitted = True
                    continue
                ident=source['chunk_id']
                if ident in seen: continue
                seen.add(ident)
                parent=await asyncio.to_thread(self.repository.read_snapshot_chunk,snapshot,ident)
                gaps=uncovered(parent)
                if gaps:
                    value = register(parent, expand=True, registry_limit=registry_limit)
                    if value is not None: items.append(public(value))
                    else: omitted=True
                    continue
                # Query only adjacent IDs; never materialize an entire library's
                # text. Each resulting chunk is authorized against the same
                # fixed snapshot before its text can enter this registry.
                def neighbors():
                    from great_agent.db.knowledge_models import KnowledgeChunkModel
                    with self.repository.sessions() as session:
                        return list(session.scalars(select(KnowledgeChunkModel.id).where(
                            KnowledgeChunkModel.document_id==parent['document_id'],
                            KnowledgeChunkModel.version_id==parent['version_id'],
                            KnowledgeChunkModel.ordinal.in_([parent['ordinal']-1,parent['ordinal']+1]))
                            .order_by(KnowledgeChunkModel.ordinal)))
                for neighbor_id in await asyncio.to_thread(neighbors):
                    if neighbor_id in by_chunk:
                        existing.extend(value['source_id'] for value in by_chunk[neighbor_id])
                        continue
                    if reserve and len(evidence) >= 6:
                        omitted = True
                        break
                    neighbor=await asyncio.to_thread(self.repository.read_snapshot_chunk,snapshot,neighbor_id)
                    value = register(neighbor, registry_limit=registry_limit)
                    if value is not None: items.append(public(value))
                    else: omitted=True
            await persist()
            warning=('Further complete source passages do not fit the evidence budget. Narrow the question.'
                     if omitted else None)
            return tool_result(items,existing,warning)

        async def on_request(messages,budget):
            nonlocal last_budget
            # Revalidate persisted prior history too: a scope may shrink mid-turn.
            await asyncio.to_thread(self.repository.revalidate_snapshot,snapshot)
            current=await asyncio.to_thread(self.repository.safe_history,cid,snapshot,before_run_id=run.id)
            if current != history:
                raise KnowledgeChatScopeChanged('knowledge history scope changed')
            last_budget=budget
            for key in ('physical_model_requests', 'max_model_requests'):
                if key in budget:
                    timings[key] = budget[key]
            outbound.append({'messages':messages,'budget':budget})
            await persist()

        async def emit_model_stream(payload):
            current = await asyncio.to_thread(self.repository.safe_history, cid, snapshot, before_run_id=run.id)
            if current != history:
                raise KnowledgeChatScopeChanged('knowledge history scope changed')
            await asyncio.to_thread(self.repository.model_stream, run.id,
                {**payload, 'history_fingerprint': history_fingerprint})

        try:
            tool_store=getattr(self,'tool_store',None)
            from great_agent.tools.live_zotero import LiveZotero, directory_requested, metadata_requested
            from great_agent.knowledge.access import principal
            actor=principal.get() or 'local'
            private_chat=snapshot.get('visibility')=='private' and snapshot.get('owner')==actor
            live_zotero=LiveZotero(tool_store,actor) if tool_store and private_chat and not external else None
            if not external and directory_requested(message):
                # Publish the tool mode before the potentially slow directory read.
                mode='zotero_tools'
                await persist()
                if live_zotero:
                    await progress('retrieving','zotero_collections')
                    try:
                        result=await asyncio.wait_for(asyncio.to_thread(live_zotero.directory_report),
                                                      timeout=min(30,self.timeout_seconds))
                    except asyncio.TimeoutError:
                        result={'text':'Zotero 目录查询超时。请确认本机 Zotero 与配对设备正在运行，或在“文档与解析 → Zotero”中选择单个连接重试。',
                                'metrics':{'response_kind':'tool_result','zotero_tool_calls':[{'tool':'list_zotero_collections','status':'timeout'}],
                                           'physical_model_requests':0,'model_requests':0}}
                else:
                    result={'text':'当前是团队共享历史对话。请点击“新建对话”，不选择文献，开启仅自己可见的对话后再查询个人 Zotero 目录。',
                            'metrics':{'response_kind':'tool_result','zotero_tool_calls':[{'tool':'privacy_boundary'}], 'physical_model_requests':0}}
                timings.update(result['metrics'])
                await persist()
                return await asyncio.to_thread(self.repository.complete_turn,run.id,answer=result['text'],source_ids=[],
                    timings=timings,answerable=True,conversation_title='Zotero文献库目录' if snapshot.get('generate_title') else None)
            self.validate_profile(snapshot['model_profile_id'])
            if not snapshot['document_versions']:mode='general'
            history=await asyncio.to_thread(self.repository.safe_history,cid,snapshot,before_run_id=run.id)
            history_fingerprint = self.repository.history_fingerprint(history)
            web_sources = ()
            if not external and skill_status_requested(message):
                previous = await asyncio.to_thread(self.repository.latest_visible_model_response, cid, snapshot)
                mode = 'skill_status'
                timings.update(question_kind='skill_status', physical_model_requests=0, tool_calls=0)
                await persist()
                return await asyncio.to_thread(self.repository.complete_turn, run.id,
                    answer=skill_status_text(snapshot.get('skills', []), previous), source_ids=[],
                    timings=timings, answerable=False)
            if topic_turn:
                from .zotero_chat import run_topic_turn
                mode = 'zotero_research'
                await persist()
                await progress('retrieving', 'zotero_planning')
                result = await run_topic_turn(self, live_zotero, cid, run, snapshot, message,
                    on_request=on_request, persist=persist, progress=progress, timings=timings)
                timings.update(total_ms=round((time.monotonic()-started)*1000, 2), retrieval_mode=mode)
                await persist()
                return await asyncio.to_thread(self.repository.complete_turn, run.id, answer=result['text'],
                    source_ids=[], timings=timings, answerable=result['answerable'],
                    conversation_title=result.get('conversation_title'))
            document_context = None
            initial_evidence = []
            ready_to_answer = False
            paper_scope = None
            if not external and not full_document:
                previous = await asyncio.to_thread(self.repository.latest_visible_model_response, cid, snapshot)
                full_document = continue_full_document(message, previous, snapshot)
                if full_document:
                    timeout_seconds = min(self.timeout_seconds, 90)
            if full_document and snapshot['document_versions']:
                retrieval_step = 'reading_document'
                await progress('retrieving', 'reading_document')
                async with asyncio.timeout(remaining_time()):
                    document_context = await asyncio.to_thread(build_full_document_context, self.repository, snapshot)
                evidence.extend(document_context['evidence'])
                for item in evidence:
                    if item.get('chunk_id'):
                        by_chunk.setdefault(item['chunk_id'], []).append(item)
                mode = 'full_document'
                timings['document_coverage'] = document_context['coverage']
                await persist()
            elif sources and (external or (snapshot.get('analysis_depth') in ('quick', 'deep') and not metadata_requested(message))):
                paper_scope = {'scope_mode': snapshot['scope_mode'], 'document_count': len(sources)}
                if snapshot['scope_mode'] == 'selected' and len(sources) <= 8:
                    paper_scope['selected_titles'] = [item['title'][:180] for item in sources]
                initial_query = f'{OVERVIEW_KEYWORDS} {message}'[:2000] if overview else message
                await prefetch(initial_query, 'initial')
                quick = snapshot['analysis_depth'] == 'quick'
                if followup and len(retrieval_passes) < selected.retrieval_rounds:
                    if quick and not pending_items and not evidence:
                        # On an empty first retrieval, retry explicit identifiers
                        # alongside the outstanding question in the one slot left.
                        tokens = dict.fromkeys(re.findall(r'[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*|\d+', message))
                        missing = [t for t in tokens if t.casefold() not in followup.casefold()]
                        retry = ' '.join([followup, *missing])[:2000]
                        await prefetch(retry, 'automatic_retry')
                    else:
                        await prefetch(followup, 'comparison_followup')
                expected_overview = {'abstract', 'conclusion'}
                if (quick and len(retrieval_passes) < selected.retrieval_rounds
                        and (not evidence or (overview and not expected_overview.issubset(overview_roles)))):
                    if overview:
                        retry_query = 'Summary Discussion Results 总结 讨论 结果'
                    elif len(sources) == 1:
                        retry_query = sources[0]['title'].strip()[:2000]
                    else:
                        retry_query = ' '.join(re.findall(r'[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*|\d+', message))
                    if retry_query and ' '.join(retry_query.casefold().split()) not in searched_sources:
                        await prefetch(retry_query, 'automatic_retry')
                initial_evidence = [public(item) for item in evidence]
                notes_requested = bool(re.search(r'zotero|个人笔记|批注|个人标注|personal notes?|annotations?', message, re.I))
                limit_reached = len(retrieval_passes) >= selected.retrieval_rounds
                if not external and quick and limit_reached and not initial_evidence and not notes_requested:
                    timings.update(retrieval_stop_reason='insufficient_evidence', physical_model_requests=0,
                                   model_requests=0, max_model_requests=selected.model_requests,
                                   retrieval_mode=mode, total_ms=round((time.monotonic()-started)*1000, 2))
                    await persist()
                    return await asyncio.to_thread(self.repository.complete_turn,run.id,
                        answer='已检索当前文献，但尚未找到足以支持回答的原文。可切换深入模式继续补查。',
                        source_ids=[], timings=timings, answerable=False, conversation_title='文献证据不足')
                if initial_evidence:
                    tool_characters = wire_size({'items': initial_evidence})
                    overview_ready = overview and expected_overview.issubset(overview_roles) and not is_formula_question(message)
                    ready_to_answer = quick and not notes_requested and (limit_reached or overview_ready)
            if external:
                mode = 'joint_search' if sources else 'web_search' if web_search else 'academic_search'
                await persist()
                await progress('retrieving', mode)
                notices = []
                if web_search:
                    timings['web_search_calls'] = 0
                if academic_search:
                    timings['academic_search_calls'] = 0
                model_ready = self.validate_profile(snapshot['model_profile_id']).configured
                if not model_ready:
                    notices.append('服务器尚未配置回答模型，本轮未调用搜索。')
                else:
                    async with asyncio.timeout(remaining_time()):
                        batch = await self.external_sources(message, web_search, academic_search)
                    web_sources = batch.sources
                    notices.extend(batch.notices)
                    timings.update(batch.metrics)
                    if sources and not initial_evidence:
                        notices.append('所选文献未命中相关段落，本轮仅使用外部资料。')
                timings.update(search_notices=notices, retrieval_mode=mode)
                if not web_sources and (not initial_evidence or not model_ready):
                    timings.update(physical_model_requests=0, model_requests=0,
                                   total_ms=round((time.monotonic()-started)*1000, 2))
                    await persist()
                    return await asyncio.to_thread(self.repository.complete_turn, run.id,
                        answer=''.join(notices) or '未找到可引用的检索结果。', source_ids=[], timings=timings,
                        answerable=False, conversation_title=message[:15] if snapshot.get('generate_title') else None)
                await persist()
            await progress('generating','preparing')
            tool_store=getattr(self,'tool_store',None)
            zotero_snapshots=await asyncio.to_thread(tool_store.shared_notes,
                [item['document_id'] for item in snapshot['document_versions']]) if tool_store and not external else []
            # The bounded immutable snapshot is retained in the turn trace for audit.
            if zotero_snapshots:
                zotero_snapshots=zotero_snapshots[:3]
                timings['zotero_note_snapshots']=zotero_snapshots
            from great_agent.monitoring.usage import usage_scope
            # An exhausted retrieval budget must never start a model request.
            generation_timeout = remaining_time()
            with usage_scope(run_id=run.id, skills=[{k:s[k] for k in ('id','name','version_id')} for s in snapshot.get('skills', [])]), model_preview(emit_model_stream, format='json'):
                engine = self._engine_for(snapshot['model_profile_id'])
                generation=asyncio.create_task(engine.reply(message,history=history,
                    search_knowledge=search,read_evidence=read,on_request=on_request,
                    analysis_depth=snapshot.get('analysis_depth'),generate_title=snapshot.get('generate_title',False),
                    **({'full_document_context': document_context} if document_context else {}),
                    **({'initial_evidence': initial_evidence, 'ready_to_answer': ready_to_answer} if initial_evidence else {}),
                    **({'paper_scope': paper_scope} if paper_scope else {}),
                    **({'zotero_snapshots':zotero_snapshots} if zotero_snapshots else {}),
                    **({'allow_general':True} if not snapshot['document_versions'] else {}),
                    **({'web_sources': web_sources, 'search_turn': True,
                        'search_notices': timings['search_notices']} if external else {}),
                    **({'live_zotero':live_zotero} if live_zotero else {}),
                    **turn_skills.engine_options()))
            done,_=await asyncio.wait((generation,),timeout=generation_timeout)
            if not done: raise ModelTimeout('knowledge model timeout')
            try:
                result=await generation
            except ModelAnswerValidationError:
                if not external:
                    raise
                # Never save the model's invalid draft or repeat a billed search.
                ids = [s.source_id for s in web_sources] + [s['source_id'] for s in initial_evidence]
                result = {'answerable': False, 'source_ids': ids,
                          'text': '模型回答未通过引用校验。以下仅列出本轮搜索结果，供核对。'
                                  + ''.join(f'[{key}]' for key in ids),
                          'metrics': {'web_answer_status': 'invalid_citations'}}
            await persist()
            timings.update(result.get('metrics',{}))
            if sources and not full_document:
                if not result['answerable']:
                    timings['retrieval_stop_reason'] = 'insufficient_evidence'
                elif len(retrieval_passes) >= selected.retrieval_rounds:
                    timings['retrieval_stop_reason'] = 'round_limit_reached'
                else:
                    timings['retrieval_stop_reason'] = 'answered'
            timings.update(total_ms=round((time.monotonic()-started)*1000,2),retrieval_mode=mode)
            return await asyncio.to_thread(self.repository.complete_turn,run.id,answer=result['text'],
                source_ids=result['source_ids'],timings=timings,answerable=result['answerable'],
                **({'web_sources': web_sources} if external else {}),
                conversation_title=result.get('conversation_title'))
        except asyncio.CancelledError:
            await asyncio.to_thread(self.repository.fail_turn,run.id,'interrupted','interrupted')
            raise
        except CloudModelError:
            await asyncio.to_thread(self.repository.fail_turn, run.id, 'failed', 'provider')
            raise
        except Exception as error:
            elapsed_ms = round((time.monotonic() - started) * 1000)
            scope=isinstance(error,KnowledgeChatScopeChanged)
            # Engine intentionally sanitizes callback errors; independently check scope.
            if not scope:
                try: await asyncio.to_thread(self.repository.revalidate_snapshot,snapshot)
                except KnowledgeChatScopeChanged: scope=True
            category=('scope_changed' if scope else 'timeout' if isinstance(error,(TimeoutError,ModelTimeout))
                      else 'answer_validation' if isinstance(error,ModelAnswerValidationError)
                      else 'output_truncated' if isinstance(error,ModelOutputTruncatedError)
                      else 'context_budget' if isinstance(error,ModelContextBudgetError) else 'provider')
            # Model tool calls can also search. Only classify pre-generation failures here.
            if category == 'timeout' and generation is None and retrieval_step is not None:
                category = 'retrieval_timeout'
            stage = 'generating' if generation is not None else retrieval_step or 'preparing'
            logger.warning('knowledge_turn_failed run_id=%s category=%s stage=%s elapsed_ms=%d diagnostic=%s exception_type=%s',
                run.id, category, stage, elapsed_ms, _SAFE_FAILURE_CODES.get(str(error),'unclassified'), type(error).__name__)
            await asyncio.to_thread(self.repository.fail_turn,run.id,'interrupted' if scope else 'failed',category)
            raise ModelProposalError(category=category,request_id=rid) from None
        finally:
            self._active.pop((cid,rid),None)
            if generation is not None and not generation.done():
                generation.cancel()
                generation.add_done_callback(lambda t: None if t.cancelled() else t.exception())

    async def cancel(self, conversation_id, request_id):
        cid,rid=str(conversation_id),str(request_id)
        await asyncio.to_thread(self.repository.get_conversation,cid)
        def find():
            with self.repository.sessions() as session:
                return session.scalar(select(ConversationRunModel.id).where(
                    ConversationRunModel.conversation_id==cid,ConversationRunModel.request_id==rid,
                    ConversationRunModel.status=='started'))
        run_id=await asyncio.to_thread(find)
        if not run_id: return {'status':'inactive','request_id':rid}
        await asyncio.to_thread(self.repository.fail_turn,run_id,'interrupted','interrupted')
        active=self._active.get((cid,rid))
        if active and active[1] is not asyncio.current_task(): active[1].cancel()
        return {'status':'interrupted','request_id':rid}

    async def close(self):
        self._closed=True
        tasks=list(({task for _,task in self._active.values()} | self._pending |
                    {entry[0] for entry in self._topic_tasks.values()})-{asyncio.current_task()})
        for task in tasks: task.cancel()
        if tasks: await asyncio.gather(*tasks,return_exceptions=True)
        await self.retriever.close()
        if self.formula_service is not None:
            await self.formula_service.close()
