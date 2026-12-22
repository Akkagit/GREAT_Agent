"""Keep credentials, SMS codes and signed URLs out of HTTP library diagnostics.

Filters cover the actual logger names in installed httpx/httpcore. Context-local
redaction leaves unrelated model/HTTP logs untouched across worker threads.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import logging

_private = ContextVar('zotero_private_http', default=False)


class _PrivateRequestFilter(logging.Filter):
    def filter(self, record):
        if _private.get():
            record.msg = 'Private HTTP transport event (request details redacted)'
            record.args = ()
            record.exc_info = None
            record.exc_text = None
            record.stack_info = None
        return True


_filter = _PrivateRequestFilter()
for _name in ('httpx', 'httpcore.connection', 'httpcore.http11', 'httpcore.http2', 'httpcore.proxy', 'httpcore.socks',
              'darabonba-core', 'alibabacloud-tea', 'urllib3.connectionpool', 'urllib3.util.retry'):
    logging.getLogger(_name).addFilter(_filter)


@contextmanager
def private_http():
    token = _private.set(True)
    try: yield
    finally: _private.reset(token)
