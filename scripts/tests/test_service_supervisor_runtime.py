import json
import pytest
from scripts.service_supervisor import Service, atomic_json, read_control, FileLock
from scripts.tests.test_service_supervisor import snapshot


class Adapter:
    def __init__(self):
        self.calls = []
        self.observations = snapshot()
        self.fail_notification = False

    def observe(self):
        return self.observations

    def act(self, action, role):
        self.calls.append((action, role))

    def notify(self, kind, role):
        if self.fail_notification:
            raise RuntimeError('notification unavailable')
        self.calls.append((kind, role))


def test_missing_or_corrupt_control_fails_closed(tmp_path):
    path = tmp_path / 'control.json'
    assert not read_control(path)['enabled']
    path.write_text('{bad')
    assert not read_control(path)['enabled']
    path.write_text('{"enabled": "false"}')
    assert not read_control(path)['enabled']


def test_stop_persists_before_stopping_and_does_not_revive_after_restart(tmp_path):
    adapter = Adapter()
    service = Service(tmp_path, adapter)
    service.control('start')
    def stop(action, role):
        assert read_control(tmp_path / 'control.json')['enabled'] is False
        adapter.calls.append((action, role))
    adapter.act = stop
    service.control('stop')
    assert adapter.calls == [('stop', r) for r in reversed(service.core.ROLES)]
    adapter.observations = snapshot(api=dict(running=False, healthy=False))
    Service(tmp_path, adapter).step(500)
    assert len(adapter.calls) == 3


def test_process_restart_keeps_alert_dedup_and_backoff(tmp_path):
    adapter = Adapter()
    adapter.observations = snapshot(api=dict(running=False, healthy=False))
    service = Service(tmp_path, adapter)
    service.control('start')
    service.step(0)
    service.step(60)
    service = Service(tmp_path, adapter)
    service.step(61)
    assert adapter.calls.count(('outage', 'api')) == 1
    assert adapter.calls.count(('start', 'api')) == 1


def test_accepted_launch_waits_for_real_child_before_retrying(tmp_path):
    adapter = Adapter()
    adapter.observations = snapshot(api=dict(running=False, healthy=False))
    service = Service(tmp_path, adapter)
    service.control('start')
    for now in (0, 10, 30, 60, 119):
        service.step(now)
    assert adapter.calls.count(('start', 'api')) == 1
    service.step(120)
    assert adapter.calls.count(('start', 'api')) == 2


def test_status_server_is_readonly_and_rejects_rebinding(tmp_path):
    from scripts.service_supervisor import status_server
    from urllib.request import build_opener, ProxyHandler, Request
    from urllib.error import HTTPError
    import threading
    server = status_server(tmp_path, port=0)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(base + '/status.json') as response:
            assert json.load(response)['stale'] is True
        with pytest.raises(HTTPError) as error:
            opener.open(Request(base + '/status.json', headers={'Host': 'attacker.example'}))
        assert error.value.code == 403
        error.value.close()
        with pytest.raises(HTTPError) as error:
            opener.open(Request(base + '/', data=b'enable=true'))
        assert error.value.code == 501
        error.value.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_failed_notification_is_visible_and_retried(tmp_path):
    adapter = Adapter()
    adapter.fail_notification = True
    adapter.observations = snapshot(api=dict(running=False, healthy=False))
    service = Service(tmp_path, adapter)
    service.control('start')
    service.step(0)
    status = service.step(61)
    assert status['notification_error'] == 'RuntimeError'
    adapter.fail_notification = False
    service.step(122)
    assert ('outage', 'api') in adapter.calls


def test_file_lock_excludes_competing_controller(tmp_path):
    with FileLock(tmp_path / 'lock', timeout=0):
        with pytest.raises(TimeoutError):
            with FileLock(tmp_path / 'lock', timeout=0):
                pass


def test_failed_stop_still_stops_other_roles_and_leaves_maintenance(tmp_path):
    adapter = Adapter()
    service = Service(tmp_path, adapter)
    service.control('start')
    def stop(action, role):
        adapter.calls.append((action, role))
        if role == 'research-tunnel':
            raise RuntimeError('identity conflict')
    adapter.act = stop
    with pytest.raises(RuntimeError):
        service.control('restart')
    assert len(adapter.calls) == 3
    assert read_control(tmp_path / 'control.json')['enabled'] is False


@pytest.mark.parametrize('table,active_status', [('knowledge_jobs','parsing'), ('knowledge_jobs','indexing'), ('conversation_runs','started')])
def test_active_ingestion_prevents_api_restart(tmp_path, table, active_status):
    import sqlite3
    from scripts.service_supervisor import WindowsAdapter
    path = tmp_path/'app.db'
    with sqlite3.connect(path) as db:
        for name in ('conversation_runs','knowledge_jobs','task_attempts'):
            db.execute(f'CREATE TABLE {name}(status TEXT)')
        db.execute(f'INSERT INTO {table} VALUES (?)', (active_status,))
    adapter = WindowsAdapter.__new__(WindowsAdapter)
    adapter.runtime = {'DATABASE': path}
    assert adapter.api_idle() is False


@pytest.mark.parametrize('database_idle', [False, True])
def test_live_api_requires_explicit_restart_even_if_database_is_idle(monkeypatch, database_idle):
    from scripts import service_supervisor as m
    adapter = m.WindowsAdapter.__new__(m.WindowsAdapter)
    adapter.runtime = {'database_gate': lambda role: dict(active_research_runs=[], unknown_model_calls=[])}
    monkeypatch.setattr(adapter, 'api_idle', lambda: database_idle)
    calls = []
    monkeypatch.setattr(m, 'powershell', lambda *args: calls.append(args))
    with pytest.raises(RuntimeError, match='active work'):
        adapter.act('restart', 'api')
    assert calls == []


def test_busy_control_lock_does_not_exit_supervisor_loop():
    from scripts.service_supervisor import run_loop
    calls = []
    class BusyService:
        def step(self):
            calls.append('tick')
            if len(calls) == 1:
                raise TimeoutError('maintenance holds lock')
    run_loop(BusyService(), sleep=lambda _: None, should_stop=lambda: len(calls) >= 2)
    assert len(calls) == 2


def test_status_replace_retries_windows_readers(tmp_path, monkeypatch):
    from scripts import service_supervisor as m
    replace = m.os.replace
    calls = []
    def transient(source, destination):
        calls.append(source)
        if len(calls) == 1:
            raise PermissionError('Status page holds a reader')
        return replace(source, destination)
    monkeypatch.setattr(m.os, 'replace', transient)
    m.atomic_json(tmp_path/'status.json', {'healthy': True})
    assert json.loads((tmp_path/'status.json').read_text())['healthy'] is True
