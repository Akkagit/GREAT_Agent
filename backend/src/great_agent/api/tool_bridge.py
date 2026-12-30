"""Device routes authenticate their own scoped Bearer token, never website cookies."""
from great_agent.pg import runtime as pg
import hashlib
import json
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from great_agent.api.skills import identity
from great_agent.tools.bridge import BridgeStore, MAX_PDF
from great_agent.tools.zotero import ToolError

router=APIRouter(prefix='/api/v1/tool-bridge',tags=['tool-bridge'])

def store(request:Request):
    settings=request.app.state.settings
    return BridgeStore(getattr(settings,'store',None) or settings.database_path)

class PairConfig(BaseModel):
    model_config=ConfigDict(extra='forbid')
    name:str=Field(min_length=1,max_length=100)
    library_type:str=Field(default='users',pattern=r'^(users|groups)$')
    library_id:str=Field(default='0',pattern=r'^\d{1,20}$')
    collection_key:str=Field(default='',pattern=r'^([A-Z0-9]{8})?$')

class PairDevice(BaseModel):
    model_config=ConfigDict(extra='forbid')
    code:str=Field(min_length=16,max_length=100)
    library_type:str=Field(pattern=r'^(users|groups)$')
    library_id:str=Field(pattern=r'^\d{1,20}$')
    collection_key:str=Field(default='',pattern=r'^([A-Z0-9]{8})?$')

class DesktopDownload(BaseModel):
    model_config=ConfigDict(extra='forbid')
    pairing_id:UUID
    code:str=Field(min_length=16,max_length=100)


DESKTOP_NAME='GREAT-Zotero-Connector.exe'


def desktop_artifact(request):
    """Only publish the fixed executable when its locally built manifest matches."""
    directory=Path(request.app.state.settings.project_root)/'data/distributions/zotero-connector'
    executable=directory/DESKTOP_NAME; manifest_path=directory/'manifest.json'
    try:
        if executable.is_symlink() or manifest_path.is_symlink() or not executable.is_file():return None
        if manifest_path.stat().st_size>65536:return None
        manifest=json.loads(manifest_path.read_text(encoding='utf-8'))
        if not isinstance(manifest,dict):return None
        size=executable.stat().st_size
        if not 2<=size<=150*1024*1024 or manifest.get('filename')!=DESKTOP_NAME or manifest.get('size_bytes')!=size:return None
        value=hashlib.sha256()
        with executable.open('rb') as stream:
            if stream.read(2)!=b'MZ':return None
            stream.seek(0)
            for block in iter(lambda:stream.read(1024*1024),b''):value.update(block)
        digest=value.hexdigest()
        if manifest.get('sha256')!=digest:return None
        return executable,{'available':True,'platform':'windows','sha256':digest,'size_bytes':size}
    except (OSError,ValueError,TypeError):return None


def desktop_origin(request):
    settings=request.app.state.settings
    port=getattr(settings,'port',8765)
    allowed={f'127.0.0.1:{port}':f'http://127.0.0.1:{port}',f'localhost:{port}':f'http://localhost:{port}'}
    if settings.web_auth_enabled:allowed['great-assistant.com']='https://great-assistant.com'
    origin=request.headers.get('origin','')
    if not origin or allowed.get(request.headers.get('host',''))!=origin:
        raise ToolError('连接包只能从当前网站下载。',403)
    return origin


@router.get('/client/windows/status')
def desktop_status(request:Request,response:Response,account=Depends(identity)):
    response.headers['Cache-Control']='no-store'
    artifact=desktop_artifact(request)
    return artifact[1] if artifact else {'available':False,'platform':'windows'}


@router.post('/client/windows')
def desktop_client(body:DesktopDownload,request:Request,s=Depends(store),account=Depends(identity)):
    import io
    import zipfile
    origin=desktop_origin(request)
    config=s.desktop_bootstrap(str(body.pairing_id),body.code,account.key)
    artifact=desktop_artifact(request)
    if not artifact:raise ToolError('Windows 连接助手暂未准备好，请稍后重试。',503)
    executable,manifest=artifact
    try:contents=executable.read_bytes()
    except OSError:raise ToolError('连接助手正在更新，请稍后重试。',503) from None
    if hashlib.sha256(contents).hexdigest()!=manifest['sha256']:
        raise ToolError('连接助手正在更新，请稍后重试。',503)
    config['server']=origin
    if origin.startswith('http://'):config['allow_loopback_http']=True
    buffer=io.BytesIO()
    with zipfile.ZipFile(buffer,'w',zipfile.ZIP_STORED) as archive:
        archive.writestr(DESKTOP_NAME,contents)
        archive.writestr('great-zotero-connect.json',json.dumps(config,ensure_ascii=False))
        archive.writestr('README.txt','GREAT Zotero 连接助手\n\n1. 将整个 ZIP 解压到一个文件夹。\n'
            '2. 双击 GREAT-Zotero-Connector.exe。\n3. 确认 Zotero 文献目录后点击“连接”。\n\n'
            '无需安装 Python，也无需复制命令。首次连接包五分钟有效；过期请回网页重新下载。\n'
            '以后双击助手即可恢复连接，使用时保持助手和 Zotero 打开。\n'
            '连接包只包含短期一次性授权，不含设备令牌；请仅在自己的电脑打开。\n')
    return Response(buffer.getvalue(),media_type='application/zip',headers={'Cache-Control':'no-store',
        'Content-Disposition':'attachment; filename="GREAT-Zotero-Connect.zip"'})

def device(request:Request,authorization:str=Header(default=''),s=Depends(store)):
    if not authorization.startswith('Bearer '):raise ToolError('设备认证失败。',401)
    # A browser's ambient cookies must never authorize device operations.
    value=s.device(authorization[7:])
    if request.app.state.settings.web_auth_enabled:
        import sqlite3
        owner=value['owner']
        if not owner.startswith('account:') or not owner[8:].isdigit():raise ToolError('设备所属账号不可用。',401)
        auth_path=s.path
        try:
            with pg.account_reader(auth_path) as db:
                row=db.execute('SELECT enabled FROM account WHERE id=?',(int(owner[8:]),)).fetchone()
        except sqlite3.Error:raise ToolError('设备所属账号不可用。',401) from None
        if not row or not row[0]:raise ToolError('设备所属账号已停用。',401)
    return value

@router.get('/devices')
def devices(response:Response,s=Depends(store),account=Depends(identity)):
    response.headers['Cache-Control']='no-store'
    return {'items':s.list(account.key)}

@router.post('/pairings')
def create_pair(body:PairConfig,response:Response,s=Depends(store),account=Depends(identity)):
    response.headers['Cache-Control']='no-store'
    return s.create_pair(account.key,body.name,body.library_type,body.library_id,body.collection_key)

@router.get('/pairings/{pairing_id}')
def pairing_status(pairing_id:UUID,response:Response,s=Depends(store),account=Depends(identity)):
    response.headers['Cache-Control']='no-store'
    return s.pairing_status(str(pairing_id),account.key)

@router.delete('/devices/{connection_id}')
def revoke(connection_id:UUID,s=Depends(store),account=Depends(identity)):
    s.revoke(str(connection_id),account.key);return {'revoked':True}

@router.get('/client')
def client(account=Depends(identity)):
    from pathlib import Path
    import io
    import zipfile
    root=Path(__file__).parent.parent/'tools'
    buffer=io.BytesIO()
    with zipfile.ZipFile(buffer,'w',zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('great_agent/__init__.py','')
        archive.writestr('great_agent/tools/__init__.py','')
        for name in ('zotero.py','http_logging.py','bridge_client.py'):
            archive.writestr('great_agent/tools/'+name,(root/name).read_bytes())
        archive.writestr('great-zotero-bridge.py','from great_agent.tools.bridge_client import main\nmain()\n')
        # Keep this launcher ASCII and independent of the caller's directory.
        # It only opens CMD; no website input, credentials or commands are run.
        archive.writestr('open-client.cmd','\r\n'.join((
            '@echo off',
            'setlocal DisableDelayedExpansion',
            'pushd "%~dp0"',
            'if errorlevel 1 (',
            '  echo Cannot open the extracted client folder.',
            '  pause',
            '  exit /b 1',
            ')',
            'if not exist "great-zotero-bridge.py" (',
            '  echo Client script not found. Extract the complete ZIP before opening this file.',
            '  pause',
            '  popd',
            '  exit /b 1',
            ')',
            'echo GREAT Zotero client - Windows CMD',
            'echo Paste the Windows CMD commands from the website into this window.',
            'echo Nothing is installed or paired automatically.',
            '"%SystemRoot%\\System32\\cmd.exe" /d /v:off /k',
            'popd',
            'endlocal',
            '',
        )))
        archive.writestr('README.txt',
            'GREAT Zotero 电脑连接客户端\n\n'
            'Windows 使用步骤：\n'
            '1. 将整个 ZIP 解压到一个文件夹，不要直接在压缩包中运行。\n'
            '2. 双击 open-client.cmd，打开位于客户端文件夹中的命令提示符（CMD）。\n'
            '3. 在网页向导中选择 Windows CMD，按顺序复制“安装依赖”“配对命令”和“启动连接程序”。\n'
            '4. 配对命令出现提示时输入网页上的一次性配对码；以后使用只需启动连接程序。\n\n'
            '需要 Python 3.11 或更高版本，以及 httpx。启动器不会自动安装依赖或配对。\n'
            '安装依赖：python -m pip install httpx\n'
            '命令帮助：python great-zotero-bridge.py --help\n'
            '如使用 PowerShell，请在解压后的文件夹打开 PowerShell，并复制网页对应的 PowerShell 命令。\n\n'
            '保持 Zotero 和客户端运行；关闭窗口后电脑连接离线。\n'
            '客户端不开入站端口。配置 JSON 含设备令牌，仅保存在本人可访问的位置，不要发给他人。\n')
    return Response(buffer.getvalue(),media_type='application/zip',headers={'Cache-Control':'no-store',
        'Content-Disposition':'attachment; filename="great-zotero-bridge.zip"'})

@router.post('/device/pair')
def pair(body:PairDevice,response:Response,s=Depends(store)):
    response.headers['Cache-Control']='no-store'
    return s.pair(body.code,body.library_type,body.library_id,body.collection_key)

@router.post('/device/claim')
def claim(response:Response,d=Depends(device),s=Depends(store)):
    response.headers['Cache-Control']='no-store'
    return {'job':s.claim(d)}

@router.post('/device/jobs/{job_id}/result')
async def result(job_id:UUID,request:Request,d=Depends(device),s=Depends(store)):
    data=bytearray()
    async for chunk in request.stream():
        data.extend(chunk)
        if len(data)>4*1024*1024:raise ToolError('设备结果超过大小限制。',413)
    try:body=json.loads(data)
    except (ValueError,UnicodeError):raise ToolError('设备结果格式无效。') from None
    if not isinstance(body,dict) or set(body)-{'result','failed'} or type(body.get('failed',False)) is not bool:
        raise ToolError('设备结果格式无效。')
    row=s.leased(str(job_id),d)
    value=body.get('result')
    if body.get('failed'):
        value={'message':'Device operation failed'}  # Never echo local filesystem/errors.
    elif row['operation']=='download':
        if not isinstance(value,dict):raise ToolError('附件结果无效。')
        path=s.file(str(job_id))
        if not path.is_file():raise ToolError('尚未上传附件。',409)
        digest=hashlib.sha256(path.read_bytes()).hexdigest()
        if digest!=value.get('sha256'):path.unlink(missing_ok=True);raise ToolError('附件摘要校验失败。',409)
        value={**value,'file_job':str(job_id)}
        # Device cannot smuggle paths or arbitrary file types into ingestion.
        name=value.get('filename','')
        if not isinstance(name,str) or not name.lower().endswith('.pdf') or len(name)>255 or any(c in name for c in '/\\:\x00'):
            path.unlink(missing_ok=True);raise ToolError('附件文件名无效。')
    s.complete(str(job_id),d,value,body.get('failed',False))
    return {'accepted':True}

@router.post('/device/jobs/{job_id}/file')
async def upload(job_id:UUID,request:Request,d=Depends(device),s=Depends(store)):
    row=s.leased(str(job_id),d)
    if row['operation']!='download':raise ToolError('此任务不接受附件。',403)
    limit=min(MAX_PDF,int(json.loads(row['arguments'])['max_bytes']))
    s.files.mkdir(parents=True,exist_ok=True)
    target=s.file(str(job_id));partial=s.files/(str(uuid4())+'.part');size=0
    try:
        with partial.open('xb') as stream:
            async for chunk in request.stream():
                size+=len(chunk)
                if size>limit:raise ToolError('附件超过大小限制。',413)
                stream.write(chunk)
        with partial.open('rb') as stream:
            if not stream.read(1024).lstrip().startswith(b'%PDF-'):raise ToolError('附件不是有效 PDF。')
        s.leased(str(job_id),d)
        partial.replace(target)
        return {'uploaded':True}
    finally:partial.unlink(missing_ok=True)
