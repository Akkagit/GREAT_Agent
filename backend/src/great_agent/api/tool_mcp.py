"""Admin configured MCP endpoints; callers can only invoke an explicit allowlist."""
import json
from uuid import uuid4,UUID
from fastapi import APIRouter,Depends,Request
from pydantic import Field,SecretStr
from great_agent.api.skills import identity
from great_agent.api.tool_services import Input,store,require_admin
from great_agent.tools.mcp_service import MCPHTTP,validate_endpoint
from great_agent.tools.zotero import ToolError

router=APIRouter(prefix='/api/v1/tool-services/mcp',tags=['mcp'])


class Create(Input):
    name:str=Field(min_length=1,max_length=100)
    endpoint:str=Field(min_length=1,max_length=2048)
    token:SecretStr=Field(default=SecretStr(''),max_length=512)
    allow_loopback:bool=False
    allowed:list[str]=Field(default_factory=list,max_length=20)


class Call(Input):
    name:str=Field(min_length=1,max_length=128)
    arguments:dict=Field(default_factory=dict)


class Update(Input):
    allowed:list[str]=Field(max_length=20)
    enabled:bool=True


def connection(s,account,identifier):
    with s.db() as db: row=db.execute('SELECT * FROM tool_mcp_services WHERE id=? AND owner=?',(str(identifier),account.key)).fetchone()
    if not row: raise ToolError('MCP 连接不存在。',404)
    if not row['enabled']: raise ToolError('MCP 连接已停用。',409)
    return dict(row)


def client(request,s,row):
    factory=getattr(request.app.state,'mcp_factory',MCPHTTP)
    return factory(row['endpoint'],s.unprotect(row['credential']) if row['credential'] else '',bool(row['allow_loopback']))


@router.get('')
def list_services(s=Depends(store),account=Depends(identity)):
    with s.db() as db: rows=db.execute('SELECT id,name,endpoint,allow_loopback,allowed,enabled FROM tool_mcp_services WHERE owner=?',(account.key,)).fetchall()
    return {'items':[{**dict(r),'allowed':json.loads(r['allowed'])} for r in rows],'can_manage':account.can_manage}


@router.post('/preview')
def preview(body: Create, request: Request, account=Depends(identity)):
    """Check a new endpoint without saving credentials or granting tools."""
    require_admin(account)
    try:
        validate_endpoint(body.endpoint, False)
    except ValueError as error:
        raise ToolError(str(error)) from None
    factory = getattr(request.app.state, 'mcp_factory', MCPHTTP)
    with factory(body.endpoint, body.token.get_secret_value(), False) as api:
        return {'count': len(api.discover())}


@router.post('',status_code=201)
def create(body:Create,s=Depends(store),account=Depends(identity)):
    require_admin(account)
    try: validate_endpoint(body.endpoint,body.allow_loopback)
    except ValueError as error: raise ToolError(str(error)) from None
    identifier=str(uuid4());token=body.token.get_secret_value()
    if any(not name or len(name)>128 for name in body.allowed): raise ToolError('工具名称无效。')
    with s.db() as db: db.execute('INSERT INTO tool_mcp_services VALUES (?,?,?,?,?,?,?,?)',
        (identifier,account.key,body.name,body.endpoint,s.protect(token) if token else '',int(body.allow_loopback),json.dumps(body.allowed),1))
    return {'id':identifier,'name':body.name}


@router.patch('/{identifier}')
def update(identifier:UUID,body:Update,s=Depends(store),account=Depends(identity)):
    require_admin(account)
    with s.db() as db:
        row=db.execute('SELECT id FROM tool_mcp_services WHERE id=? AND owner=?',(str(identifier),account.key)).fetchone()
        if not row: raise ToolError('MCP 连接不存在。',404)
        db.execute('UPDATE tool_mcp_services SET allowed=?,enabled=? WHERE id=?',(json.dumps(body.allowed),int(body.enabled),str(identifier)))
    return {'updated':True}


@router.delete('/{identifier}')
def remove(identifier:UUID,s=Depends(store),account=Depends(identity)):
    require_admin(account)
    with s.db() as db: db.execute('DELETE FROM tool_mcp_services WHERE id=? AND owner=?',(str(identifier),account.key))
    return {'deleted':True}


@router.post('/{identifier}/discover')
def discover(identifier:UUID,request:Request,s=Depends(store),account=Depends(identity)):
    row=connection(s,account,identifier)
    with client(request,s,row) as api: tools=api.discover()
    return {'items':tools,'allowed':json.loads(row['allowed'])}


@router.post('/{identifier}/call')
def call(identifier:UUID,body:Call,request:Request,s=Depends(store),account=Depends(identity)):
    row=connection(s,account,identifier)
    try:
        with client(request,s,row) as api: return api.call(body.name,body.arguments,json.loads(row['allowed']))
    except ValueError as error: raise ToolError(str(error)) from None
