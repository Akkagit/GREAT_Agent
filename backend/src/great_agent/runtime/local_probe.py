"""Short-lived local authentication for maintenance HTTP probes."""
from contextlib import contextmanager
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@contextmanager
def probe_requests(base_url, project_root=None, *, auth_database=None):
    if project_root is None:
        yield lambda path: base_url + path
        return

    url = urlsplit(base_url)
    if (url.scheme != "http" or url.hostname != "127.0.0.1" or url.username is not None
            or url.path or url.query or url.fragment):
        raise RuntimeError("Authenticated maintenance probes require a loopback HTTP origin.")

    from great_agent.web_auth import AuthStore, COOKIE

    try:
        store = AuthStore(project_root, database_path=auth_database)
        token = store.create_probe_session()
    except Exception:
        raise RuntimeError("Could not create a local authentication probe session.") from None
    try:
        # Build an absolute loopback request without joining a supplied URL.
        yield lambda path: Request(base_url + path, headers={"Cookie": f"{COOKIE}={token}"})
    finally:
        try:
            store.logout(token)
        except Exception:
            raise RuntimeError("Could not revoke the local probe session. It expires within 60 seconds.") from None
