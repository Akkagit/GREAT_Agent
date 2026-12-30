"""The public site has a fixed set of files, separate from the signed-in SPA."""
from base64 import b64decode
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlencode

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_der_public_key
from starlette.datastructures import QueryParams
from starlette.responses import FileResponse, PlainTextResponse, RedirectResponse, Response


# These public filenames include the first eight hex digits of their SHA-256.
# Pin the media types as Windows may have an empty WebP registry entry.
VERSIONED_HOME_IMAGES = {
    'gnss-960-7c82376d.avif': 'image/avif',
    'gnss-1942-3dbd4da2.avif': 'image/avif',
    'gnss-1600-38fb40ab.webp': 'image/webp',
    'great-320-d650dcfa.webp': 'image/webp',
}
HOME_ASSETS = ('site.css', 'site.js', 'great.jpg', 'gnss.png', 'enu.png', 'comparison.png', 'cdf.png',
               *VERSIONED_HOME_IMAGES)
_WORKSPACE_KEYS = (
    'workspace', 'research_session', 'knowledge_base', 'knowledge_chat', 'experiment',
    'configuration', 'admin', 'connector_request', 'connector_authorization', 'authorization_id', 'request_id',
)
_RELEASES = 'https://github.com/Akkagit/GREAT-Assistant-Releases/releases/download'


UPDATE_FILE = 'desktop-stable-win-x64.json'
_UPDATE_KEYS = {'stable-1': 'MCowBQYDK2VwAyEARa7dM+loXiDtWTGwDMtfIKQDI50jkvX/TX2jWmojw2A='}


def _signed_update(path: Path, release: dict) -> bytes | None:
    """Never expose unsigned build metadata. Removing the signed file revokes the offer."""
    if release.get('prerelease') is not False:
        return None
    try:
        if not path.is_file() or path.is_symlink():
            return None
        with path.open('rb') as stream:
            data = stream.read(65537)
        if len(data) > 65536:
            return None
        envelope = json.loads(data)
        if set(envelope) != {'keyId', 'payload', 'signature'}:
            return None
        public = load_der_public_key(b64decode(_UPDATE_KEYS[envelope['keyId']], validate=True))
        if not isinstance(public, Ed25519PublicKey):
            return None
        payload = b64decode(envelope['payload'], validate=True)
        public.verify(b64decode(envelope['signature'], validate=True), payload)
        info = json.loads(payload)
        if (info.get('schema') != 1 or info.get('appId') != 'com.greatassistant.desktop'
                or info.get('arch') != 'x64' or info.get('platform') != 'win32'
                or info.get('channel') != 'stable' or info.get('prerelease') is not False
                or not isinstance(info.get('notes'), list) or not info['notes']
                or any(info.get(k) != release[k] for k in ('version', 'bytes', 'sha256'))):
            return None
        return data
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, InvalidSignature):
        return None


def is_home_request(scope):
    if scope['path'] != '/':
        return False
    query = QueryParams(scope.get('query_string', b''))
    return not any(key in query for key in (*_WORKSPACE_KEYS, 'connector_code'))


def workspace_query(query):
    """Preserve internal bookmarks across login without accepting a redirect URL."""
    return urlencode({
        key: query[key] for key in _WORKSPACE_KEYS
        if key in query and re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', query[key])
    })


def _verified_file(path: Path, size: int, digest: str):
    try:
        info = path.stat()
        if info.st_size != size or not path.is_file() or path.is_symlink():
            return None
        with path.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() == digest:
                return info
    except OSError:
        pass
    return None


def install_public_site(app, dist: Path, downloads: Path, *, direct_only=False):
    # Old application-only builds must never publish their private index.html.
    if not (dist / 'home.html').is_file():
        return frozenset()
    paths = {'/', *('/home/' + asset for asset in HOME_ASSETS)}
    manifest = dist / 'home/release.json'
    if not manifest.is_file():
        return frozenset(paths)
    release = json.loads(manifest.read_text(encoding='utf-8'))
    version, digest, size = release['version'], release['sha256'], release['bytes']
    if not (re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version)
            and re.fullmatch(r'[0-9a-f]{64}', digest) and isinstance(size, int) and size > 0):
        raise ValueError('Invalid desktop release manifest')
    filename = f'GREAT-Assistant-Setup-{version}-x64.exe'
    installer = downloads / filename
    verified = _verified_file(installer, size, digest)
    download_url = '/downloads/' + filename
    checksum_url = '/downloads/SHA256SUMS.txt'

    update_url = '/downloads/' + UPDATE_FILE

    @app.api_route(update_url, methods=['GET', 'HEAD'], include_in_schema=False)
    def desktop_update():
        # Only offer the exact installer checked at startup. The release file may be
        # withdrawn or atomically replaced independently of the web deployment.
        headers = {'Cache-Control': 'no-store'}
        if verified is not None:
            try:
                current = installer.lstat()
                if (current.st_ino, current.st_size, current.st_mtime_ns) == (
                        verified.st_ino, size, verified.st_mtime_ns):
                    signed = _signed_update(downloads / UPDATE_FILE, release)
                    if signed is not None:
                        return Response(signed, media_type='application/json', headers=headers)
            except OSError:
                pass
        return Response(status_code=503, headers=headers)

    @app.api_route(download_url, methods=['GET', 'HEAD'], include_in_schema=False)
    async def windows_installer():
        # Hash once per deployment. If the file changes, use the pinned public
        # release until the replacement is verified at the next startup.
        if verified is not None:
            try:
                current = installer.stat()
                if (current.st_ino, current.st_size, current.st_mtime_ns) == (
                        verified.st_ino, size, verified.st_mtime_ns):
                    return FileResponse(installer, filename=filename, media_type='application/octet-stream',
                                        stat_result=current)
            except OSError:
                pass
        if direct_only:
            return Response(status_code=503, headers={"Cache-Control":"no-store","Retry-After":"60"})
        return RedirectResponse(f'{_RELEASES}/v{version}/{filename}', status_code=307)

    @app.api_route(checksum_url, methods=['GET', 'HEAD'], include_in_schema=False)
    async def installer_checksum():
        return PlainTextResponse(f'{digest}  {filename}\n', headers={
            'Content-Disposition': 'attachment; filename="SHA256SUMS.txt"',
        })

    return frozenset(paths | {download_url, checksum_url, update_url})
