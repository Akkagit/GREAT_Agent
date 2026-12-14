"""Local, scoped knowledge management. Upload bytes never authorize execution."""
from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from great_agent.api.dependencies import get_services
from great_agent.api.title_models import RenamedTitle, RenameTitleRequest
from great_agent.db.knowledge_repository import KnowledgeConflict, KnowledgeNotFound, KnowledgeValidationError

router = APIRouter(prefix='/api/v1/knowledge', tags=['knowledge'])


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid')


class BaseInput(Input):
    name: str = Field(min_length=1, max_length=200)
    visibility: str = Field(default='private',pattern=r'^(shared|private)$')


class EnabledInput(Input):
    enabled: bool


class ReparseInput(Input):
    parser: str = Field(default='pdfplumber', pattern=r'^(pdfplumber|docling|skill:[a-f0-9]{32})$')
    request_id: UUID


class SearchInput(Input):
    query: str = Field(min_length=1,max_length=2000)
    document_ids: list[UUID] | None = Field(default=None,max_length=100)
    limit: int = Field(default=8,ge=1,le=50)


def service(services=Depends(get_services)):
    result = services.knowledge_service
    if result is None:
        raise HTTPException(503,detail='知识库未启用。')
    return result


async def call(fn, *args, **kwargs):
    try:
        return await asyncio.to_thread(fn,*args,**kwargs)
    except KnowledgeNotFound as error:
        raise HTTPException(404,detail=str(error)) from error
    except KnowledgeConflict as error:
        raise HTTPException(409,detail=str(error)) from error
    except (KnowledgeValidationError,ValueError) as error:
        raise HTTPException(422,detail=str(error)) from error


@router.get('/bases')
async def bases(s=Depends(service)):
    from great_agent.knowledge.access import can_create_shared
    return {'items':await call(s.repository.list_bases), 'can_create_shared':can_create_shared()}


def parser_registry(s, services):
    from great_agent.skills.parser_registry import SkillParserRegistry
    return SkillParserRegistry(services.skill_library, artifacts_path=s.docling_artifacts)


@router.get('/parsers')
async def parsers(s=Depends(service), services=Depends(get_services)):
    return {'items': await call(parser_registry(s, services).list_parsers)}


@router.post('/bases',status_code=201)
async def create_base(body:BaseInput,s=Depends(service)):
    return await call(s.repository.create_base,body.name,visibility=body.visibility)


class PublishInput(Input):
    allow_partial: bool = False


@router.post('/bases/{base_id}/publish')
async def publish_base(base_id:UUID, body:PublishInput, s=Depends(service)):
    return await call(s.repository.publish_base,str(base_id),body.allow_partial)


@router.get('/bases/{base_id}/documents')
async def documents(base_id: UUID, response: Response, s=Depends(service)):
    response.headers['Cache-Control'] = 'private, no-store'
    return {'items': await call(s.repository.list_documents, str(base_id))}


@router.post('/bases/{base_id}/documents',status_code=202)
async def upload(base_id:UUID,request:Request,filename:Annotated[str,Query(min_length=1,max_length=255)],s=Depends(service)):
    await call(s.repository.get_base,str(base_id),manage=True)
    return await receive_file(request,s,filename,lambda path:call(s.register_staged_upload,str(base_id),filename,path))


async def receive_file(request,s,filename,accept,*,staging_dir='staging'):
    try:
        s.storage._filename_type(filename)
    except ValueError as error:
        raise HTTPException(422,detail=str(error)) from error
    size_header=request.headers.get('content-length')
    if size_header and (not size_header.isdecimal() or int(size_header)>s.storage.max_upload_bytes):
        raise HTTPException(413,detail='上传文件超过大小限制。')
    staging=s.storage.original_path(staging_dir)
    await asyncio.to_thread(staging.mkdir,parents=True,exist_ok=True)
    path=s.storage.original_path(f'{staging_dir}/upload-{uuid4()}.part')
    total=0
    stream=await asyncio.to_thread(path.open,'xb')
    try:
        async for data in request.stream():
            total+=len(data)
            if total>s.storage.max_upload_bytes:
                raise HTTPException(413,detail='上传文件超过大小限制。')
            await asyncio.to_thread(stream.write,data)
        await asyncio.to_thread(stream.close)
        return await accept(path)
    finally:
        if not stream.closed:
            await asyncio.to_thread(stream.close)
        with suppress(OSError):
            await asyncio.to_thread(path.unlink,missing_ok=True)


class CreationInput(BaseInput):
    source_type: str = Field(default='local_files',pattern=r'^(local_files|zotero_snapshot)$')
    request_id: UUID


class CommitInput(Input):
    request_id: UUID
    ready_request_ids: list[UUID] | None = None


@router.post('/creation-sessions',status_code=201)
async def create_session(body:CreationInput,s=Depends(service)):
    return await call(s.creation.create,body.name,body.visibility,body.source_type,str(body.request_id))


@router.get('/creation-sessions/{identifier}')
async def get_session(identifier:UUID,s=Depends(service)):
    return await call(s.creation.get,str(identifier))


@router.post('/creation-sessions/{identifier}/files')
async def stage_file(identifier:UUID,request_id:UUID,filename:Annotated[str,Query(min_length=1,max_length=255)],
                     request:Request,s=Depends(service)):
    session_id, item_request = str(identifier), str(request_id)
    await call(s.creation.check_upload,session_id)
    try:
        return await receive_file(request,s,filename,lambda path:call(s.creation.stage,session_id,item_request,filename,path),
                                  staging_dir='creation-receiving')
    except HTTPException as error:
        if error.status_code in (413,422):
            await call(s.creation.failure,session_id,item_request,filename,str(error.detail))
        raise


@router.delete('/creation-sessions/{identifier}/items/{item_id}')
async def remove_item(identifier:UUID,item_id:UUID,s=Depends(service)):
    return await call(s.creation.remove,str(identifier),str(item_id))


@router.delete('/creation-sessions/{identifier}')
async def cancel_session(identifier:UUID,s=Depends(service)):
    return await call(s.creation.remove,str(identifier))


@router.post('/creation-sessions/{identifier}/commit')
async def commit_session(identifier: UUID, body: CommitInput, s=Depends(service)):
    ready_ids = body.ready_request_ids
    return await call(
        s.creation.commit,
        str(identifier),
        str(body.request_id),
        ready_request_ids=None if ready_ids is None else [str(item_id) for item_id in ready_ids],
    )


@router.get('/documents/{document_id}')
async def document(document_id: UUID, response: Response, s=Depends(service)):
    response.headers['Cache-Control'] = 'private, no-store'
    return await call(s.repository.get_document, str(document_id))


@router.patch('/documents/{document_id}')
async def enabled(document_id:UUID,body:EnabledInput,s=Depends(service)):
    return await call(s.repository.set_enabled,str(document_id),body.enabled)


@router.patch('/documents/{document_id}/title', response_model=RenamedTitle)
async def rename_document(document_id: UUID, body: RenameTitleRequest, s=Depends(service)):
    return await call(s.repository.rename_document, str(document_id), body.title)



@router.post('/documents/{document_id}/reparse',status_code=202)
async def reparse(document_id:UUID,body:ReparseInput,s=Depends(service),services=Depends(get_services)):
    job=await call(s.repository.queue_reparse,str(document_id),body.parser,str(body.request_id),
                   validate_parser=parser_registry(s, services).validate_selection)
    return {'document':await call(s.repository.get_document,str(document_id)),'job':job,'duplicate':False}


@router.get('/jobs/{job_id}')
async def job(job_id:UUID,s=Depends(service)):
    return await call(s.repository.get_job,str(job_id))


@router.post('/bases/{base_id}/search')
async def search(base_id:UUID,body:SearchInput,s=Depends(service)):
    ids=None if body.document_ids is None else [str(i) for i in body.document_ids]
    return await call(s.repository.search,str(base_id),body.query,document_ids=ids,limit=body.limit)


@router.get('/documents/{document_id}/chunks')
async def chunks(document_id:UUID,version_id:UUID|None=None,offset:int=Query(default=0,ge=0),limit:int=Query(default=50,ge=1,le=100),s=Depends(service)):
    return await call(s.repository.list_chunks,str(document_id),version_id=str(version_id) if version_id else None,offset=offset,limit=limit)


@router.get('/chunks/{chunk_id}')
async def chunk(chunk_id:UUID,s=Depends(service)):
    return await call(s.repository.get_chunk,str(chunk_id))


@router.get('/documents/{document_id}/original')
async def original(document_id:UUID,s=Depends(service)):
    path,doc=await call(s.original,str(document_id))
    return FileResponse(path,media_type=doc['blob']['media_type'],filename=doc['filename'],
                        content_disposition_type='inline',headers={'X-Content-Type-Options':'nosniff'})
