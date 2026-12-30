"""One account-independent installer; no pairing code or token is embedded."""
import re

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from great_agent.api.connectors import no_store, device
from great_agent.api.skills import identity
from great_agent.connectors.models import ConnectorError
from great_agent.connectors.releases import installer_artifact

router = APIRouter(prefix='/api/v1/connectors/client/windows', tags=['connector-distribution'],
                   dependencies=[Depends(no_store)])
device_router = APIRouter(prefix='/api/v1/connectors/device/updates/windows', tags=['connector-updates'],
                          dependencies=[Depends(no_store)])


def artifact(request):
    import json
    root = request.app.state.settings.project_root
    # Trust is provisioned independently of downloaded distribution artifacts.
    # Replacing a package or its manifest must never introduce a new publisher.
    keys = (getattr(request.app.state.settings, 'release_root', None) or root) / 'config/connector-release-keys.json'
    try:
        if keys.is_symlink() or keys.stat().st_size > 65536:
            return None
        public = json.loads(keys.read_text('utf-8'))
        if not isinstance(public, dict):
            return None
    except (OSError, ValueError):
        return None
    return installer_artifact(root / 'data/distributions/great-connector', public_keys=public)


@router.get('/status')
def status(request: Request, account=Depends(identity)):
    value = artifact(request)
    if value is None:
        return {'available': False, 'platform': 'windows-x64', 'reason': '安装程序尚未完成发布校验。'}
    manifest = value['manifest']
    return {'available': True, 'platform': 'windows-x64', 'version': manifest['version'],
            'size_bytes': manifest['size_bytes'], 'download_url': '/api/v1/connectors/client/windows',
            'trust_profile': value['trust_profile'], 'authenticode_verified': manifest['authenticode_verified'],
            'sha256': manifest['sha256'],
            'publisher_notice': ('安装包已通过项目发布签名、SHA-256 和 Windows 发布者签名校验。'
                                 if manifest['authenticode_verified'] else
                                 '安装包已通过项目发布签名和 SHA-256 校验；Windows 发布者身份未验证，首次安装或运行时可能出现安全提示。')}


def package_response(request: Request, value):
    # Serve the immutable bytes that passed signature/hash validation. Reopening
    # a path with FileResponse could race a release replacement after validation.
    contents = value['contents']
    size = len(contents)
    etag = '"' + value['manifest']['sha256'] + '"'
    headers = {'Cache-Control': 'no-store', 'Accept-Ranges': 'bytes', 'ETag': etag,
               'Content-Disposition': 'attachment; filename="GREAT-Connector-Setup.exe"'}
    code = 200
    requested = request.headers.get('range', '')
    # Only honor a strong validator for this exact release. A changed installer
    # must restart as a full 200 response, never append bytes from another build.
    if (request.method == 'GET' and len(requested) <= 128
            and request.headers.get('if-range', etag) == etag):
        match = re.fullmatch(r'bytes=([0-9]*)-([0-9]*)', requested.strip())
        # Unsupported units, malformed ranges and multipart ranges are ignored.
        # Browser resume uses one byte range; a full 200 is the safe fallback.
        if match and any(match.groups()):
            first, last = match.groups()
            start = int(first) if first else max(0, size - int(last))
            end = min(int(last), size - 1) if first and last else size - 1
            if start >= size or start > end:
                headers['Content-Range'] = f'bytes */{size}'
                return Response(b'', status_code=416, headers=headers)
            contents = contents[start:end + 1]
            headers['Content-Range'] = f'bytes {start}-{end}/{size}'
            code = 206
    headers['Content-Length'] = str(len(contents))
    return Response(b'' if request.method == 'HEAD' else contents, status_code=code,
                    media_type='application/vnd.microsoft.portable-executable', headers=headers)


@router.api_route('', methods=['GET', 'HEAD'])
def download(request: Request, account=Depends(identity)):
    value = artifact(request)
    if value is None:
        raise ConnectorError('INSTALLER_UNAVAILABLE', '安装程序尚未完成发布校验，请稍后再试。', 503)
    return package_response(request, value)


@device_router.get('/manifest')
def update_manifest(request: Request, d=Depends(device)):
    value = artifact(request)
    if value is None:
        raise ConnectorError('UPDATE_UNAVAILABLE', '尚无通过发布校验的更新。', 503)
    return value['envelope']


@device_router.api_route('/package', methods=['GET', 'HEAD'])
def update_package(request: Request, d=Depends(device)):
    # The device dependency is the authority; browser cookies cannot download
    # from this route. Both paths refer to the same verified immutable release.
    return download(request, account=None)
