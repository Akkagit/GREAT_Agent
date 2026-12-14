"""Startup must wait for the mode-appropriate readiness contract."""
import importlib.util
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


def startup():
    spec = importlib.util.spec_from_file_location('startup_readiness', Path(__file__).parents[1] / 'local_startup.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def probes(monkeypatch, app, *, readiness):
    calls = []
    timer = SimpleNamespace(value=0.0)
    def sleep(seconds):
        timer.value += seconds
    monkeypatch.setattr(app, 'time', SimpleNamespace(monotonic=lambda: timer.value, sleep=sleep))
    class Response(io.BytesIO):
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.close()
    def request(url, *, timeout):
        calls.append(url)
        if '/readiness' in url:
            data = json.dumps({'ready': readiness(url)}).encode()
        elif url.endswith('/health'):
            data = b'{"status":"ok","mode":"local"}'
        else:
            data = b'published page'
        return Response(data)
    monkeypatch.setattr(app, 'build_opener', lambda *args: SimpleNamespace(open=request))
    child = SimpleNamespace(owned_processes=[], poll=lambda: None)
    return calls, child


def test_alive_worker_without_readiness_never_completes_startup(monkeypatch):
    app = startup()
    calls, child = probes(monkeypatch, app, readiness=lambda url: False)
    with pytest.raises(RuntimeError, match='timed out'):
        app.await_health({'api': child, 'worker': child}, 'http://127.0.0.1:9', b'published page', timeout=3)
    assert any(url.endswith('/readiness') for url in calls)


def test_api_only_uses_readiness_without_requiring_solver_worker(monkeypatch):
    app = startup()
    calls, child = probes(monkeypatch, app, readiness=lambda url: url.endswith('?require_worker=false'))
    app.await_health({'api': child}, 'http://127.0.0.1:9', b'published page', timeout=3)
    assert any(url.endswith('/readiness?require_worker=false') for url in calls)


def test_ready_worker_still_waits_for_stable_health_and_page(monkeypatch):
    app = startup()
    calls, child = probes(monkeypatch, app, readiness=lambda url: True)
    app.await_health({'api': child, 'worker': child}, 'http://127.0.0.1:9', b'published page', timeout=3)
    assert calls.count('http://127.0.0.1:9/api/v1/readiness') >= 2
    assert calls.count('http://127.0.0.1:9/api/v1/health') >= 2
    assert calls.count('http://127.0.0.1:9/') >= 2


def test_authenticated_probe_session_is_revoked_after_failure(tmp_path):
    from great_agent.runtime.local_probe import probe_requests
    from great_agent.web_auth import AuthStore, COOKIE, initialize_web_auth

    seed = tmp_path / 'deploy/local/gateway-owner-credentials.json'
    seed.parent.mkdir(parents=True)
    seed.write_text('{"username":"test_owner","password":"initial-test-password"}')
    initialize_web_auth(tmp_path)
    store = AuthStore(tmp_path)
    with pytest.raises(OSError, match='fixture failure'):
        with probe_requests('http://127.0.0.1:9', tmp_path) as request:
            probe = request('/api/v1/health')
            cookie, token = probe.get_header('Cookie').split('=', 1)
            assert cookie == COOKIE
            assert probe.get_method() == 'GET'
            assert store.session(token) is not None
            raise OSError('fixture failure')
    assert store.session(token) is None
    with pytest.raises(RuntimeError, match='loopback'):
        with probe_requests('http://example.com', tmp_path):
            pytest.fail('authenticated probe must be limited to the local server')


def test_authenticated_startup_can_wait_past_probe_lifetime(tmp_path, monkeypatch):
    from great_agent.web_auth import AuthStore, initialize_web_auth

    seed = tmp_path / 'deploy/local/gateway-owner-credentials.json'
    seed.parent.mkdir(parents=True)
    seed.write_text('{"username":"test_owner","password":"initial-test-password"}')
    initialize_web_auth(tmp_path)
    store = AuthStore(tmp_path)
    app = startup()
    clock = SimpleNamespace(now=0)
    tokens = []

    def sleep(seconds):
        clock.now += 15

    def open_probe(request, *, timeout):
        token = request.get_header('Cookie').split('=', 1)[1]
        if not tokens or tokens[-1] != token:
            assert not tokens or store.session(tokens[-1]) is None
            tokens.append(token)
        assert store.session(token) is not None
        if clock.now <= 60:
            raise OSError('API still starting')
        if request.full_url.endswith('/health'):
            return io.BytesIO(b'{"status":"ok","mode":"local"}')
        if '/readiness' in request.full_url:
            return io.BytesIO(b'{"ready":true}')
        return io.BytesIO(b'published page')

    monkeypatch.setattr(app, 'time', SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep))
    monkeypatch.setattr(app, 'build_opener', lambda *args: SimpleNamespace(open=open_probe))
    child = SimpleNamespace(owned_processes=[], poll=lambda: None)
    app.await_health({'api': child}, 'http://127.0.0.1:9', b'published page',
                     timeout=120, auth_root=tmp_path)

    assert clock.now > 60
    assert len(tokens) == len(set(tokens)) > 1
    assert all(store.session(token) is None for token in tokens)
