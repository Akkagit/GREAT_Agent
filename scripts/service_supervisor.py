"""Windows service guardian. Run via manage-service-supervisor.ps1, not a terminal job."""
from __future__ import annotations

import argparse
from contextlib import AbstractContextManager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.service_supervisor_core import Supervisor

STATE = ROOT / 'data/service-supervisor'
POWERSHELL = r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name(path.name + f'.{os.getpid()}.tmp')
    with pending.open('w', encoding='utf-8') as file:
        json.dump(value, file, ensure_ascii=False, indent=2)
        file.flush()
        os.fsync(file.fileno())
    for attempt in range(20):
        try:
            os.replace(pending, path)
            break
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(.05)  # A Windows status reader may briefly deny delete sharing.


def read_json(path, default):
    try:
        result = json.loads(path.read_text(encoding='utf-8'))
        return result if isinstance(result, dict) else default
    except (OSError, ValueError):
        return default


def read_control(path):
    result = read_json(path, {})
    if type(result.get('enabled')) is not bool or not isinstance(result.get('revision'), str):
        return dict(enabled=False, revision='invalid', reason='missing_or_invalid_control')
    return result


class FileLock(AbstractContextManager):
    """Separate OS locks for singleton lifetime and control/action transactions."""
    def __init__(self, path, timeout=120):
        self.path, self.timeout = path, timeout

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open('a+b')
        if self.file.tell() == 0:
            self.file.write(b'0')
            self.file.flush()
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                self.file.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.monotonic() >= deadline:
                    self.file.close()
                    raise TimeoutError('Another supervisor operation holds the lock') from None
                time.sleep(.1)

    def __exit__(self, *args):
        self.file.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
        self.file.close()


def powershell(script, *arguments, timeout=45):
    result = subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', '-ExecutionPolicy',
                             'Bypass', '-WindowStyle', 'Hidden', '-File', str(script), *arguments],
                            cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=timeout)
    if result.returncode:
        # Scripts may eventually include sensitive diagnostics; do not expose their output on the status page.
        raise RuntimeError(f'{script.name} failed (exit {result.returncode}); inspect service logs')


class WindowsAdapter:
    def __init__(self):
        self.health = runpy.run_path(str(ROOT / 'deploy/local/research-service-health.py'))
        self.runtime = runpy.run_path(str(ROOT / 'deploy/local/research-task-runtime.py'))

    def observe(self):
        obs = {}
        for role in Supervisor.ROLES:
            try:
                obs[role] = self.health['owned'](role)
            except Exception:
                obs[role] = dict(running=False, blocked='identity_unverified')
            obs[role]['healthy'] = obs[role]['running']
        try:
            gate = self.runtime['database_gate']('api')
            worker_safe = not (gate['active_research_runs'] or gate['unknown_model_calls'])
            if not worker_safe and not obs['research-worker']['running']:
                obs['research-worker']['blocked'] = 'research_work_requires_review'
            api_safe = worker_safe and self.api_idle()
        except Exception:
            api_safe = False
            for role in ('api', 'research-worker'):
                obs[role].setdefault('blocked', 'database_gate_failed')
        obs['api']['restart_safe'] = api_safe
        obs['api']['healthy'] = obs['api']['running'] and self.local_ready()
        if obs['api']['running'] and not obs['api']['healthy']:
            # Some billable proposals/translations run only in memory. SQL cannot
            # establish quiescence; fail closed instead of killing a live API.
            obs['api'].setdefault('blocked', 'live_api_requires_review')
            obs['api']['restart_safe'] = False
        obs['research-tunnel']['healthy'] = obs['research-tunnel']['running'] and self.public_ready()
        if not obs['api']['healthy']:
            obs['research-tunnel'].setdefault('blocked', 'waiting_for_local_api')
        return obs

    def api_idle(self):
        # Never kill a live API while it has active conversations, parsing or solver tasks.
        with sqlite3.connect(self.runtime['DATABASE'].as_uri() + '?mode=ro', uri=True, timeout=2) as db:
            for table, states in {
                'conversation_runs': ('queued', 'running', 'pending', 'starting', 'started'),
                'knowledge_jobs': ('queued', 'running', 'pending', 'parsing', 'indexing'),
                'task_attempts': ('queued', 'running', 'pending', 'starting'),
            }.items():
                marks = ','.join('?' for _ in states)
                if db.execute(f'SELECT 1 FROM {table} WHERE status IN ({marks}) LIMIT 1', states).fetchone():
                    return False
        return True

    def local_ready(self):
        from great_agent.runtime.local_probe import NoRedirect, probe_requests
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
            with probe_requests('http://127.0.0.1:8765', ROOT) as request:
                with opener.open(request('/api/v1/readiness?require_worker=false'), timeout=3) as response:
                    return response.status == 200 and json.load(response).get('ready') is True
        except Exception:
            return False

    def public_ready(self):
        from great_agent.runtime.local_probe import NoRedirect
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
            with opener.open('https://great-assistant.com/login', timeout=5) as response:
                return response.status == 200
        except Exception:
            return False

    def act(self, action, role):
        if action == 'restart' and role == 'api':
            raise RuntimeError('Live API may have active work; use explicit maintenance restart')
        manager = ROOT / 'deploy/local/manage-research-tasks.ps1'
        if action in ('stop', 'restart'):
            powershell(manager, '-Action', 'stop-role', '-Role', role)
        if action in ('start', 'restart'):
            powershell(manager, '-Action', 'start-role', '-Role', role)

    def notify(self, kind, role):
        powershell(ROOT / 'scripts/service-notification.ps1', '-Kind', kind, '-Role', role, timeout=20)


class Service:
    def __init__(self, directory, adapter):
        self.directory, self.adapter = directory, adapter
        self.core = Supervisor()

    def control(self, action):
        with FileLock(self.directory / 'control.lock'):
            enabled = action == 'start'
            atomic_json(self.directory / 'control.json', dict(enabled=enabled, revision=uuid.uuid4().hex,
                        updated_at=time.time(), reason='user_' + action))
            if action in ('stop', 'restart'):
                errors = []
                for role in reversed(Supervisor.ROLES):
                    try:
                        self.adapter.act('stop', role)
                    except Exception:
                        errors.append(role)
                if errors:
                    raise RuntimeError('Maintenance remains enabled; could not stop: ' + ', '.join(errors))
            if action == 'restart':
                atomic_json(self.directory / 'control.json', dict(enabled=True, revision=uuid.uuid4().hex,
                            updated_at=time.time(), reason='user_restart'))

    def step(self, now=None):
        now = time.time() if now is None else now
        with FileLock(self.directory / 'control.lock'):
            control = read_control(self.directory / 'control.json')
            saved = read_json(self.directory / 'policy.json', {})
            if saved.get('revision') != control['revision']:
                saved = {}
            self.core = Supervisor(saved.get('roles'))
            observations = self.adapter.observe()
            actions, notifications = self.core.tick(now, control['enabled'], observations)
            pending = saved.get('pending', []) if control['enabled'] else []
            # A recovery supersedes an outage that could not be delivered.
            for kind, role in notifications:
                pending = [p for p in pending if p['role'] != role]
                pending.append(dict(kind=kind, role=role, next_attempt=now))
            policy = dict(revision=control['revision'], roles=self.core.export(), pending=pending)
            # Persist retry budget BEFORE external actions; a crash cannot erase an attempt.
            atomic_json(self.directory / 'policy.json', policy)
            previous = read_json(self.directory / 'status.json', {})
            events = previous.get('events', [])
            for action, role in actions:
                outcome = 'accepted'
                try:
                    self.adapter.act(action, role)
                    # Scheduler acceptance precedes child identity creation. Do not
                    # burn the retry budget while Python is still importing.
                    self.core.roles[role]['next_attempt'] = max(
                        self.core.roles[role]['next_attempt'], now + (120 if role == 'api' else 60))
                    policy['roles'] = self.core.export()
                    atomic_json(self.directory / 'policy.json', policy)
                except Exception as error:
                    outcome = type(error).__name__
                    logging.exception('Service recovery failed: %s %s', action, role)
                events.append(dict(at=now, role=role, action=action, outcome=outcome))
            notification_error = None
            for item in list(pending):
                if now < item['next_attempt']:
                    continue
                try:
                    self.adapter.notify(item['kind'], item['role'])
                    pending.remove(item)
                    events.append(dict(at=now, role=item['role'], action=item['kind'], outcome='notification_sent'))
                except Exception as error:
                    notification_error = type(error).__name__
                    item['next_attempt'] = now + 60
                    logging.exception('Desktop notification failed')
            policy['pending'] = pending
            atomic_json(self.directory / 'policy.json', policy)
            status = dict(heartbeat=now, pid=os.getpid(), control=control, components=observations,
                          policy=self.core.export(), events=events[-100:], notification_error=notification_error,
                          pending_notifications=len(pending), status_url='http://127.0.0.1:8767/')
            atomic_json(self.directory / 'status.json', status)
            return status


def status(directory=STATE):
    value = read_json(directory / 'status.json', {})
    value['control'] = read_control(directory / 'control.json')
    value['stale'] = time.time() - value.get('heartbeat', 0) > 45
    return value


def status_server(directory=STATE, port=8767):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            # Reject other Host values as well as non-loopback binding (DNS rebinding).
            if self.headers.get('Host') not in (f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'):
                self.send_error(403)
                return
            if self.path == '/':
                payload = (ROOT / 'scripts/service-status.html').read_bytes()
                mime = 'text/html; charset=utf-8'
            elif self.path == '/status.json':
                payload = json.dumps(status(directory), ensure_ascii=False).encode('utf-8')
                mime = 'application/json; charset=utf-8'
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(payload)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass
    return ThreadingHTTPServer(('127.0.0.1', port), Handler)


def run_loop(service, sleep=time.sleep, should_stop=lambda: False):
    while not should_stop():
        began = time.monotonic()
        try:
            service.step()
        except TimeoutError:
            # A slow maintenance controller owns control.lock, not singleton.lock.
            logging.warning('Maintenance operation is still holding the control lock')
        sleep(max(1, 10 - (time.monotonic() - began)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('run', 'start', 'stop', 'restart', 'status', 'notify-test'))
    args = parser.parse_args()
    if args.action == 'status':
        print(json.dumps(status(), ensure_ascii=False, indent=2))
        return
    adapter = WindowsAdapter()
    service = Service(STATE, adapter)
    if args.action == 'notify-test':
        adapter.notify('test', 'supervisor')
        print('Desktop notification submitted to Windows.')
        return
    if args.action != 'run':
        service.control(args.action)
        print(json.dumps(read_control(STATE / 'control.json')))
        return
    STATE.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(STATE / 'supervisor.log', maxBytes=2_000_000, backupCount=3, encoding='utf-8')
    logging.basicConfig(level=logging.INFO, handlers=[handler], format='%(asctime)s %(levelname)s %(message)s')
    singleton = FileLock(STATE / 'singleton.lock', timeout=0)
    try:
        singleton.__enter__()
    except TimeoutError:
        logging.info('Existing supervisor owns the singleton lock')
        return
    try:
        server = status_server()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        logging.info('Supervisor started, pid=%s', os.getpid())
        try:
            run_loop(service)
        finally:
            server.shutdown()
            server.server_close()
    finally:
        singleton.__exit__()


if __name__ == '__main__':
    try:
        main()
    except Exception:
        logging.exception('Supervisor stopped unexpectedly')
        raise
