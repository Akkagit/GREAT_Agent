"""Cache versioned bundles and public images, keeping application data uncached."""
import re

from starlette.datastructures import Headers
from starlette.middleware.gzip import GZipMiddleware
from starlette.staticfiles import StaticFiles
from great_agent.public_site import VERSIONED_HOME_IMAGES, is_home_request


IMMUTABLE_CACHE = 'private, max-age=31536000, immutable'
_HOME_IMAGES = {'/home/' + name: media for name, media in VERSIONED_HOME_IMAGES.items()}
_BUNDLE = re.compile(r'/assets/[A-Za-z0-9_.-]+-[A-Za-z0-9_-]{8,}\.(?:js|mjs|css|woff2?|ttf|eot|svg|png|jpe?g|webp|avif)\Z')


def cache_control(path, status):
    if status in (200, 304) and path in _HOME_IMAGES:
        return 'public, max-age=31536000, immutable'
    # A successful hashed build asset contains no account or document data.
    # Do not cache HTML, errors, API responses, or arbitrary static documents.
    return IMMUTABLE_CACHE if status in (200, 304) and _BUNDLE.fullmatch(path) else 'no-store'


class FrontendStaticFiles(StaticFiles):
    def __init__(self, *, home=False, **kwargs):
        super().__init__(**kwargs)
        self.home = home
        self.compressed = GZipMiddleware(super().__call__, minimum_size=1000, compresslevel=6)

    async def __call__(self, scope, receive, send):
        # Preserve byte-range and HEAD semantics. Only the static mount is
        # compressed; API streams and PDF download routes never pass here.
        if scope['type'] == 'http' and scope['method'] == 'GET' and not Headers(scope=scope).get('range'):
            # GZip needs the body rather than a server-specific sendfile path.
            scope = {**scope, 'extensions': {k:v for k,v in scope.get('extensions', {}).items() if k != 'http.response.pathsend'}}
            await self.compressed(scope, receive, send)
        else:
            await super().__call__(scope, receive, send)

    async def get_response(self, path, scope):
        if self.home and is_home_request(scope):
            path = 'home.html'
        response = await super().get_response(path, scope)
        if scope['path'] in _HOME_IMAGES and response.status_code in (200, 206):
            response.headers['Content-Type'] = _HOME_IMAGES[scope['path']]
        response.headers['Cache-Control'] = cache_control(scope['path'], response.status_code)
        return response
