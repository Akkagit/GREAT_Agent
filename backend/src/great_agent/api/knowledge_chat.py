"""Server-scoped document conversations, immutable sources and lifecycle events."""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import sqlite3
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from great_agent.api.dependencies import get_services
from great_agent.api.knowledge import service as ingestion_service
from great_agent.api.title_models import RenamedTitle, RenameTitleRequest
from great_agent.db import knowledge_artifacts as artifacts
from great_agent.db.knowledge_chat_repository import (
    KnowledgeChatNotFound,KnowledgeChatConflict,KnowledgeChatValidationError,
)
from great_agent.db.knowledge_repository import KnowledgeNotFound
from great_agent.db.knowledge_models import KnowledgeDocumentModel,KnowledgeVersionModel
from great_agent.services.desktop_translation import CloudModelsPausedError, FAILURE_MESSAGE, PAUSED_MESSAGE
from great_agent.services.knowledge_translation_service import KnowledgeTranslationError

router=APIRouter(prefix='/api/v1/knowledge',tags=['knowledge-chat'])
DB_BUSY_RETRY_SECONDS = 2


class Input(BaseModel):
    model_config=ConfigDict(extra='forbid')


class BindingInput(Input):
    scope_mode: Literal['selected','all_enabled']='selected'
    document_ids: list[UUID]=Field(default_factory=list,max_length=200)
    model_profile_id: str=Field(default='default',min_length=1,max_length=100)


class CreateInput(BindingInput):
    base_id: UUID | None = None


class UpdateInput(BindingInput):
    expected_revision: int=Field(ge=1,strict=True)


class DesktopSearchOptions(Input):
    web_query: str = Field(default='', max_length=120)
    academic_query: str = Field(default='', max_length=150)


class SearchInput(DesktopSearchOptions):
    # A desktop-only search asks for sources, never transmits local document excerpts.
    message: str = Field(min_length=1, max_length=150)
    web_search: bool = Field(default=False, strict=True)
    academic_search: bool = Field(default=False, strict=True)


class DesktopPassage(Input):
    title: str = Field(min_length=1, max_length=500)
    location: str = Field(max_length=150)
    text: str = Field(min_length=1, max_length=2500)
    section: str = Field(default='', max_length=60)
    source_kind: str = Field(default='', max_length=40)


class DesktopHistory(Input):
    role: Literal['user', 'assistant']
    text: str = Field(min_length=1, max_length=1000)


class DesktopTranslateInput(Input):
    title: str = Field(default='', max_length=500)
    abstract: str = Field(default='', max_length=14000)
    target_language: Literal['zh-CN', 'en'] = 'zh-CN'
    model_profile_id: str = Field(default='default', min_length=1, max_length=100)


class DesktopQuestion(DesktopSearchOptions):
    message: str = Field(min_length=1, max_length=2000)
    model_profile_id: str = Field(min_length=1, max_length=100)
    skill_ids: list[str] = Field(default_factory=list, max_length=5)
    analysis_depth: Literal['quick', 'deep']
    web_search: bool = Field(default=False, strict=True)
    academic_search: bool = Field(default=False, strict=True)
    passages: list[DesktopPassage] = Field(default_factory=list, max_length=24)
    reading_mode: Literal['standard', 'single_paper_structured'] = 'standard'
    history: list[DesktopHistory] = Field(default_factory=list, max_length=6)


class DoiLookup(Input):
    doi: str = Field(max_length=512, pattern=r'^10\.\d{4,9}/[^\s?#\\]+$')


class TurnInput(Input):
    academic_search: bool = Field(default=False, strict=True)
    web_search: bool = Field(default=False, strict=True)
    skill_ids: list[str] | None = Field(default=None, max_length=5)
    message: str=Field(min_length=1,max_length=2000)
    request_id: UUID
    analysis_depth: Literal['quick','deep'] | None = None


class CancelInput(Input):
    request_id: UUID


def chat_service(services=Depends(get_services)):
    result=getattr(services,'knowledge_chat_service',None)
    if result is None: raise HTTPException(503,detail='文献对话未启用。')
    return result


def public_error(error):
    if isinstance(error, CloudModelsPausedError):
        return HTTPException(error.status_code, detail={'code': error.code, 'message': error.message})
    from great_agent.pg.runtime import failure
    if failure(error) in ("busy","timeout","retry_transaction","unknown_commit"):
        return HTTPException(503,detail={"code":"knowledge_db_busy","message":"暂时无法确认结果，请先刷新。"},
                             headers={"Retry-After":str(DB_BUSY_RETRY_SECONDS)})
    database_error = error.orig if isinstance(error, OperationalError) else error
    if isinstance(database_error, sqlite3.OperationalError):
        # Extended SQLite codes such as BUSY_SNAPSHOT share the low byte.
        code = getattr(database_error, 'sqlite_errorcode', 0)
        if (code & 0xFF) == sqlite3.SQLITE_BUSY:
            return HTTPException(
                status_code=503,
                detail={'code': 'knowledge_db_busy', 'message': '文献数据库正忙，请稍后重新发送。'},
                headers={'Retry-After': str(DB_BUSY_RETRY_SECONDS)},
            )
    if isinstance(error,(KnowledgeChatNotFound,KnowledgeNotFound)): return HTTPException(404,detail='文献或会话不可用。')
    if isinstance(error,KnowledgeChatConflict): return HTTPException(409,detail='会话状态已变化，请刷新后重试。')
    if isinstance(error,(KnowledgeChatValidationError,ValueError)): return HTTPException(422,detail='文献范围或请求参数无效。')
    return None


async def call(fn,*args,**kwargs):
    try: return await asyncio.to_thread(fn,*args,**kwargs)
    except Exception as error:
        mapped=public_error(error)
        if mapped: raise mapped from None
        raise


@router.post('/search')
async def search_sources(body: SearchInput, s=Depends(chat_service)):
    if not body.message.strip() or not (body.web_search or body.academic_search):
        raise HTTPException(422, detail='请提供检索词并启用至少一种来源。')
    batch = await s.external_sources(body.message, body.web_search, body.academic_search,
                                     web_query=body.web_query, academic_query=body.academic_query)
    return batch.desktop()


@router.post('/doi-lookup')
async def doi_lookup(body: DoiLookup, s=Depends(chat_service)):
    from great_agent.knowledge.academic_search import OpenAlexSearch
    provider = s.academic_search
    if not isinstance(provider, OpenAlexSearch):
        provider = OpenAlexSearch()
    return await provider.lookup_doi(body.doi)


async def _wait_for_disconnect(request):
    while (await request.receive())['type'] != 'http.disconnect':
        pass


@router.post('/desktop-translate')
async def desktop_translate(body: DesktopTranslateInput, request: Request, s=Depends(chat_service)):
    if not (body.title.strip() or body.abstract.strip()):
        raise HTTPException(422, detail='请输入标题或摘要。')

    generation = asyncio.create_task(s.desktop_translate(**body.model_dump()))
    monitor = asyncio.create_task(_wait_for_disconnect(request))
    try:
        await asyncio.wait((generation, monitor), return_when=asyncio.FIRST_COMPLETED)
        if generation.done():
            return await generation
        raise HTTPException(499, detail='翻译请求已取消。')
    except (KnowledgeChatValidationError, CloudModelsPausedError) as exc:
        raise public_error(exc) from None
    except (TimeoutError, KnowledgeTranslationError):
        raise HTTPException(502, detail=FAILURE_MESSAGE) from None
    finally:
        for task in (generation, monitor):
            task.cancel()
        await asyncio.gather(generation, monitor, return_exceptions=True)


@router.post('/desktop-translate/stream')
async def desktop_translate_stream(body: DesktopTranslateInput, request: Request, s=Depends(chat_service)):
    if not (body.title.strip() or body.abstract.strip()):
        raise HTTPException(422, detail='请输入标题或摘要。')
    # Resolve once before committing SSE headers so paused service returns HTTP 503.
    settings = await call(s.desktop_translation_profile, body.model_profile_id)
    queue = asyncio.Queue(maxsize=8)

    async def emit(piece):
        await queue.put(('delta', piece))

    async def produce():
        try:
            result = await s.desktop_translate_stream(
                settings=settings, emit=emit, **body.model_dump(exclude={'model_profile_id'}))
        except CloudModelsPausedError:
            await queue.put(('error', {'code': 'CLOUD_PAUSED', 'message': PAUSED_MESSAGE}))
        except Exception:
            await queue.put(('error', {'code': 'TRANSLATION', 'message': FAILURE_MESSAGE}))
        else:
            await queue.put(('done', result))

    async def stream():
        generation = asyncio.create_task(produce())
        tasks = [generation]

        async def disconnect():
            await _wait_for_disconnect(request)
            generation.cancel()
            await queue.put((None, None))

        # Starlette already listens for http.disconnect on ASGI < 2.4.
        # Newer versions otherwise detect it only on the next write.
        if tuple(map(int, request.scope.get('asgi', {}).get('spec_version', '2.0').split('.'))) >= (2, 4):
            tasks.append(asyncio.create_task(disconnect()))
        try:
            while True:
                event, data = await queue.get()
                if event is None:
                    break
                yield f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
                if event != 'delta':
                    break
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    return StreamingResponse(stream(), media_type='text/event-stream',
                             headers={'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'})


@router.post('/desktop-answer')
async def desktop_answer(body: DesktopQuestion, s=Depends(chat_service)):
    """Approved local excerpts never become a server conversation or library."""
    from great_agent.adapters.model_provider import ModelProviderError, ModelContextBudgetError
    if not body.message.strip():
        raise HTTPException(422, detail='请输入文献问题。')
    limit = 32000 if body.reading_mode == 'single_paper_structured' else 12000
    if sum(len(p.text) for p in body.passages) > limit:
        raise HTTPException(422, detail=f'文献摘录合计不能超过 {limit} 字。')
    await call(s.validate_profile, body.model_profile_id)
    try:
        return await s.desktop_answer(**body.model_dump())
    except ModelContextBudgetError:
        raise HTTPException(422, detail='文献或技能超出模型上下文，请减少所选内容。') from None
    except (TimeoutError, ModelProviderError):
        raise HTTPException(502, detail='文献模型超时或回答未通过核验。') from None


@router.get('/model-profiles')
async def profiles(s=Depends(chat_service)):
    return {'items': s.model_profiles(), 'service_enabled': s.model_registry is None or s.model_registry.service_enabled()}


@router.post('/model-profiles/{profile_id}/test')
async def test_model(profile_id:str,body:Input,s=Depends(chat_service)):
    try: return await s.test_model(profile_id)
    except (KnowledgeChatValidationError,KnowledgeChatConflict) as error: raise public_error(error) from None


@router.get('/conversations')
async def conversations(base_id:UUID|None=None,unbound:bool=False,s=Depends(chat_service)):
    return {'items':await call(s.repository.list_conversations,str(base_id) if base_id else None,unbound=unbound)}


@router.post('/conversations',status_code=201)
async def create(body:CreateInput,s=Depends(chat_service)):
    await call(s.validate_profile,body.model_profile_id)
    return await call(s.repository.create_conversation,base_id=str(body.base_id) if body.base_id else None,scope_mode=body.scope_mode,
        document_ids=[str(i) for i in body.document_ids],model_profile_id=body.model_profile_id)


@router.get('/conversations/{conversation_id}')
async def detail(conversation_id:UUID,s=Depends(chat_service)):
    return await call(s.repository.get_conversation,str(conversation_id))


@router.patch('/conversations/{conversation_id}/title', response_model=RenamedTitle)
async def rename_conversation(conversation_id: UUID, body: RenameTitleRequest, s=Depends(chat_service)):
    return await call(s.repository.rename_conversation, str(conversation_id), title=body.title)


@router.patch('/conversations/{conversation_id}/messages/{message_id}/title', response_model=RenamedTitle)
async def rename_result(conversation_id: UUID, message_id: UUID, body: RenameTitleRequest, s=Depends(chat_service)):
    return await call(s.repository.rename_result, str(conversation_id), str(message_id), title=body.title)


@router.get('/conversations/{conversation_id}/zotero-results')
async def zotero_results(conversation_id:UUID,run_id:UUID|None=None,offset:int=0,limit:int=20,s=Depends(chat_service)):
    return await s.zotero_results(str(conversation_id),run_id=str(run_id) if run_id else None,offset=offset,limit=limit)


@router.patch('/conversations/{conversation_id}/binding')
async def binding(conversation_id:UUID,body:UpdateInput,s=Depends(chat_service)):
    await call(s.validate_profile,body.model_profile_id)
    return await call(s.repository.update_binding,str(conversation_id),expected_revision=body.expected_revision,
        scope_mode=body.scope_mode,document_ids=[str(i) for i in body.document_ids],model_profile_id=body.model_profile_id)


@router.post('/conversations/{conversation_id}/messages')
async def send(conversation_id:UUID,body:TurnInput,request:Request,s=Depends(chat_service)):
    async def disconnected():
        while True:
            event=await request.receive()
            if event['type']=='http.disconnect': return
    generation=asyncio.create_task(s.send_message(str(conversation_id),body.message,str(body.request_id),
        **({'web_search': True} if body.web_search else {}),
        **({'academic_search': True} if body.academic_search else {}),
        analysis_depth=body.analysis_depth, **({"skill_ids": body.skill_ids} if body.skill_ids is not None else {})))
    monitor=asyncio.create_task(disconnected())
    try:
        await asyncio.wait((generation,monitor),return_when=asyncio.FIRST_COMPLETED)
        if generation.done(): return await generation
        raise HTTPException(499,detail='文献对话请求已取消。')
    except Exception as error:
        mapped=public_error(error)
        if mapped: raise mapped from None
        raise
    finally:
        for task in (generation,monitor):
            if not task.done(): task.cancel()
        await asyncio.gather(generation,monitor,return_exceptions=True)


@router.post('/conversations/{conversation_id}/cancel')
async def cancel(conversation_id:UUID,body:CancelInput,s=Depends(chat_service)):
    try: return await s.cancel(str(conversation_id),str(body.request_id))
    except Exception as error:
        mapped=public_error(error)
        if mapped: raise mapped from None
        raise


@router.get('/conversations/{conversation_id}/events')
async def events(conversation_id:UUID,request:Request,last_event_id:str|None=Header(default=None),s=Depends(chat_service)):
    await call(s.repository.get_conversation,str(conversation_id))
    try: after=int(last_event_id or '0')
    except ValueError: raise HTTPException(400,detail='事件游标无效。') from None
    if after<0: raise HTTPException(400,detail='事件游标无效。')
    async def stream():
        nonlocal after
        while not await request.is_disconnected():
            try:
                rows = await call(s.repository.events, str(conversation_id), after)
            except HTTPException as error:
                # Headers have already been sent. Keep the cursor for the next poll.
                if error.status_code != 503:
                    return
                yield ': keepalive\n\n'
                await asyncio.sleep(DB_BUSY_RETRY_SECONDS)
                continue
            for row in rows:
                after=row['id']
                yield f"id: {after}\nevent: {row['kind']}\ndata: {json.dumps(row['data'],ensure_ascii=False)}\n\n"
            if not rows: yield ': keepalive\n\n'
            if len(rows) < 500:
                await asyncio.sleep(.5)
    return StreamingResponse(stream(),media_type='text/event-stream',headers={'Cache-Control':'no-cache','X-Accel-Buffering':'no'})


@router.get('/conversations/{conversation_id}/messages/{message_id}/citations/{source_id}')
async def citation(conversation_id:UUID,message_id:UUID,source_id:str,s=Depends(chat_service),ingestion=Depends(ingestion_service)):
    result=await call(s.repository.get_citation,str(conversation_id),str(message_id),source_id)
    if result['available']:
        def verify():
            try:
                path,document=ingestion.original(result['document_id'])
                if document['blob']['sha256']!=result['source_sha256']: return False
                digest=hashlib.sha256()
                with path.open('rb') as stream:
                    while block:=stream.read(1024*1024): digest.update(block)
                return digest.hexdigest()==result['source_sha256']
            except (OSError,ValueError,KnowledgeNotFound): return False
        if not await asyncio.to_thread(verify):
            result.update(available=False,unavailable_reason='original_missing_or_corrupt')
    return result


@router.get('/documents/{document_id}/versions/{version_id}/pages/{page_index}')
async def page(document_id:UUID,version_id:UUID,page_index:int=Path(ge=0),ingestion=Depends(ingestion_service)):
    def read():
        with ingestion.repository.sessions() as session:
            from great_agent.knowledge.access import require_document
            require_document(session,str(document_id))
            document=session.get(KnowledgeDocumentModel,str(document_id))
            version=session.get(KnowledgeVersionModel,str(version_id))
            if (not document or not document.enabled or not version or version.document_id!=document.id
                    or version.status not in ('ready','completed_with_warnings')):
                raise KnowledgeChatNotFound()
            row=session.execute(select(artifacts.PAGES).where(artifacts.PAGES.c.version_id==version.id,
                artifacts.PAGES.c.page_index==page_index)).one_or_none()
            if row is None: raise KnowledgeChatNotFound()
            result={k:getattr(row,k) for k in ('page_index','page_label','width','height','role','raw_text')}
            geometries=json.loads(artifacts.extraction_version(session, version).metadata_json).get('page_geometry',{})
            geometry=geometries.get(str(page_index),{}) if isinstance(geometries,dict) else {}
            transform=geometry.get('to_pdf_transform') if isinstance(geometry,dict) else None
            if (isinstance(transform,list) and len(transform)==6
                    and all(type(v) in (int,float) and math.isfinite(v) for v in transform)
                    and geometry.get('coordinate_space')=='rotated_media_top_left'):
                result.update(coordinate_space='rotated_media_top_left',to_pdf_transform=transform,
                              rotation=geometry.get('rotation'))
            else:
                result['coordinate_space']='unverified_top_left'
            return result
    return await call(read)
