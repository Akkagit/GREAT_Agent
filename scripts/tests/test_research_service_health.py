import importlib.util
from pathlib import Path
from types import SimpleNamespace
import json
import pytest


pytestmark = pytest.mark.skipif(
    not all((Path(__file__).parents[2] / 'deploy/local' / script).is_file()
            for script in ('research-service-health.py',)),
    reason='Requires the private Windows deployment scripts on the service host',
)


def module():
    path=Path(__file__).parents[2]/'deploy/local/research-service-health.py'
    spec=importlib.util.spec_from_file_location('service_health',path)
    result=importlib.util.module_from_spec(spec);spec.loader.exec_module(result);return result


def test_status_validates_actual_child_instead_of_scheduler_state(tmp_path,monkeypatch):
    m=module();monkeypatch.setattr(m,'PRIVATE',tmp_path)
    command=[str(m.PYTHON),'-m','great_agent.cli','api','--config',str(m.ROOT/'config/local.toml')]
    (tmp_path/'api-runtime.json').write_text(json.dumps({'role':'api','child_pid':12,'child_created_at':100,
        'executable':str(m.PYTHON),'command':command}))
    process=SimpleNamespace(is_running=lambda:True,create_time=lambda:100,exe=lambda:str(m.PYTHON),cmdline=lambda:command)
    monkeypatch.setattr(m.psutil,'Process',lambda pid:process)
    assert m.owned('api')['running'] is True
    process.create_time=lambda:101
    with pytest.raises(RuntimeError):m.owned('api')


def test_readiness_requires_two_successes_and_retries_transient_502(monkeypatch):
    m=module();clock=[0];calls=[]
    monkeypatch.setattr(m,'monotonic',lambda:clock[0]);monkeypatch.setattr(m,'sleep',lambda seconds:clock.__setitem__(0,clock[0]+seconds))
    outcomes=iter([True,False,True,True])
    def probe():calls.append(1);return next(outcomes)
    m.wait(probe,5,'public')
    assert len(calls)==4


def test_readiness_failure_is_reported_instead_of_claiming_started(monkeypatch):
    m=module();clock=[0]
    monkeypatch.setattr(m,'monotonic',lambda:clock[0]);monkeypatch.setattr(m,'sleep',lambda seconds:clock.__setitem__(0,clock[0]+seconds))
    with pytest.raises(RuntimeError,match='not ready'):m.wait(lambda:False,2,'api')


@pytest.mark.parametrize('startup_delay', [45, 75])
def test_local_cold_start_can_outlast_the_original_window_and_probe_session(
        tmp_path, monkeypatch, capsys, startup_delay):
    """A slow HTTP listener must recover even after the first 60s token expires."""
    from io import BytesIO
    import sys
    from urllib.error import HTTPError, URLError
    from great_agent import web_auth

    credentials = tmp_path / 'deploy/local/gateway-owner-credentials.json'
    credentials.parent.mkdir(parents=True)
    credentials.write_text(json.dumps({'username': 'owner', 'password': 'test-password-only'}))
    web_auth.initialize_web_auth(tmp_path)
    store = web_auth.AuthStore(tmp_path)
    m = module()
    clock = [0.0]
    monkeypatch.setattr(m, 'ROOT', tmp_path)
    monkeypatch.setattr(m, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(m, 'sleep', lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setattr(web_auth, 'time', SimpleNamespace(time=lambda: 1000 + clock[0]))
    monkeypatch.setattr(m, 'owned', lambda role: {'role': role, 'running': True})
    monkeypatch.setattr(sys, 'argv', ['research-service-health.py', '--wait-local'])

    class Listener:
        def open(self, request, *, timeout):
            if clock[0] < startup_delay:
                raise URLError('listener is still starting')
            token = request.get_header('Cookie').split('=', 1)[1]
            if store.session(token) is None:
                raise HTTPError(request.full_url, 401, 'Unauthorized', {}, None)
            response = BytesIO(b'{"ready": true}')
            response.status = 200
            return response

    monkeypatch.setattr(m.urllib.request, 'build_opener', lambda *handlers: Listener())
    m.main()

    assert json.loads(capsys.readouterr().out) == {'local_ready': True}
    assert clock[0] >= startup_delay + .5
    with store.connect() as db:
        assert db.execute('SELECT count(*) FROM session').fetchone()[0] == 0


def test_readiness_timeout_includes_the_last_probe_failure(monkeypatch):
    from urllib.error import HTTPError

    m = module()
    clock = [0.0]
    monkeypatch.setattr(m, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(m, 'sleep', lambda seconds: clock.__setitem__(0, clock[0] + seconds))

    def unavailable():
        raise HTTPError('http://127.0.0.1:8765/api/v1/readiness', 503,
                        'Service Unavailable', {}, None)

    with pytest.raises(RuntimeError, match='503'):
        m.wait(unavailable, 2, 'local API')
