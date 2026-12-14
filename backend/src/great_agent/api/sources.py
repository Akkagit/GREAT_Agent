"""Structured source browsing and explicit private/shared import semantics."""
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, Request
from pydantic import Field

from great_agent.api.connectors import repository, no_store
from great_agent.api.skills import identity
from great_agent.api.dependencies import get_services
from great_agent.api.knowledge import service as knowledge_service, parser_registry
from great_agent.api.tool_services import Attachment, import_pdf
from great_agent.connectors.models import ConnectorError
from great_agent.connectors.operations import SourceImports

router = APIRouter(prefix='/api/v1/sources', tags=['sources'], dependencies=[Depends(no_store)])
imports_router = APIRouter(prefix='/api/v1/source-imports', tags=['source-imports'], dependencies=[Depends(no_store)])


def source(repo, owner, source_id):
    for value in repo.list_services(owner):
        if value['source_id'] == source_id:
            return value
    raise ConnectorError('SOURCE_NOT_FOUND', '文献来源不存在。', 404)


@router.get('')
def sources(account=Depends(identity), repo=Depends(repository)):
    return {'items': [{**s, 'adapter': 'literature.v1'} for s in repo.list_services(account.key)]}


@router.get('/{source_id}/{operation}')
def browse(source_id: UUID, operation: str, request: Request, start: int = 0, cursor: str | None = None,
           query: str = '', tag: str = '', collection: str = '', item_key: str | None = None,
           request_id: UUID | None = None, account=Depends(identity), repo=Depends(repository)):
    """Return a job immediately; the job result is the validated literature DTO."""
    from fastapi.responses import JSONResponse
    instance = source(repo, account.key, str(source_id))
    mapping = {'collections': 'zotero_list_collections', 'items': 'zotero_list_items',
               'attachments': 'zotero_list_attachments', 'notes': 'zotero_list_notes'}
    if operation not in mapping:
        raise ConnectorError('SOURCE_OPERATION_UNKNOWN', '不支持的文献操作。', 404)
    arguments = {'start': start}
    if cursor is not None:
        arguments['cursor'] = cursor
    if operation == 'items':
        arguments.update(query=query, tag=tag, collection=collection)
    if operation in ('attachments', 'notes'):
        arguments['item_key'] = item_key
    job = repo.enqueue(account.key, instance['id'], mapping[operation], arguments, str(request_id or uuid4()))
    return JSONResponse(job, status_code=202, headers={'Cache-Control': 'no-store'})


class SourceImport(Attachment):
    request_id: UUID | None = None
    base_id: UUID
    publish_to_shared_library: bool = False
    expected_sha256: str | None = Field(default=None, pattern=r'^[a-f0-9]{64}$')


@router.post('/{source_id}/imports', status_code=202)
def import_source(source_id: UUID, body: SourceImport, request: Request, account=Depends(identity),
                  repo=Depends(repository), knowledge=Depends(knowledge_service), services=Depends(get_services)):
    instance = source(repo, account.key, str(source_id))
    base = knowledge.repository.get_base(str(body.base_id), manage=True)
    if base.get('visibility', 'shared') == 'shared' and not body.publish_to_shared_library:
        raise ConnectorError('SHARING_CONFIRMATION_REQUIRED', '导入共享库前需要明确确认共享。', 409)
    parser_registry(knowledge, services).validate_selection(body.parser)
    if body.request_id is None:
        # 0.1.x open browser tabs expect KnowledgeAccepted. New clients always
        # send an idempotency ID and use the durable, nonblocking operation.
        return import_pdf(UUID(instance['legacy_connection_id']), body, request,
            s=request.app.state.tool_store, account=account, knowledge=knowledge, services=services)
    return SourceImports(repo).create(account.key, instance, body.model_dump(mode='json', exclude={'request_id'}), str(body.request_id))


@imports_router.get('/{operation_id}')
def import_status(operation_id: UUID, account=Depends(identity), repo=Depends(repository), knowledge=Depends(knowledge_service)):
    value = SourceImports(repo).get(account.key, str(operation_id))
    with repo.db() as db:
        import json
        payload = json.loads(db.execute('SELECT payload FROM source_import_operations WHERE id=?', (str(operation_id),)).fetchone()[0])
    knowledge.repository.get_base(payload['base_id'], manage=True)
    return value


@imports_router.post('/{operation_id}/cancel')
def cancel_import(operation_id: UUID, account=Depends(identity), repo=Depends(repository)):
    return SourceImports(repo).cancel(account.key, str(operation_id))
