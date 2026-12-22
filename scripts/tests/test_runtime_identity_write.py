import runpy
from pathlib import Path
import json
import pytest


pytestmark = pytest.mark.skipif(
    not all((Path(__file__).parents[2] / 'deploy/local' / script).is_file()
            for script in ('research-task-runtime.py', 'research-tunnel-runtime.py')),
    reason='Requires the private Windows deployment scripts on the service host',
)


@pytest.mark.parametrize('filename', ['research-task-runtime.py', 'research-tunnel-runtime.py'])
def test_identity_writes_do_not_share_temporary_path_with_exiting_wrapper(tmp_path, filename):
    namespace = runpy.run_path(str(Path(__file__).parents[2]/'deploy/local'/filename))
    target = tmp_path/'identity.json'
    # Another writer may still hold the old common .new path on Windows.
    target.with_suffix('.json.new').mkdir()
    store = namespace['store']
    if filename == 'research-tunnel-runtime.py':
        store.__globals__['IDENTITY_FILE'] = target
        store(dict(child_pid=123))
    else:
        store(target, dict(child_pid=123))
    assert json.loads(target.read_text())['child_pid'] == 123


@pytest.mark.parametrize('filename', ['research-task-runtime.py', 'research-tunnel-runtime.py'])
def test_identity_replace_retries_a_windows_reader_sharing_violation(tmp_path, filename, monkeypatch):
    namespace = runpy.run_path(str(Path(__file__).parents[2]/'deploy/local'/filename))
    target = tmp_path/'identity.json'
    replace = Path.replace
    calls = []
    def transient(source, destination):
        calls.append(source)
        if len(calls) == 1:
            raise PermissionError('Windows reader has not closed yet')
        return replace(source, destination)
    monkeypatch.setattr(Path, 'replace', transient)
    store = namespace['store']
    if filename == 'research-tunnel-runtime.py':
        store.__globals__['IDENTITY_FILE'] = target
        store(dict(child_pid=456))
    else:
        store(target, dict(child_pid=456))
    assert json.loads(target.read_text())['child_pid'] == 456
    assert len(calls) == 2


@pytest.mark.parametrize('filename', ['research-task-runtime.py', 'research-tunnel-runtime.py'])
def test_failed_identity_persistence_does_not_leave_an_unowned_child(tmp_path, filename):
    from types import SimpleNamespace
    namespace = runpy.run_path(str(Path(__file__).parents[2]/'deploy/local'/filename))
    run = namespace['run']
    state = run.__globals__
    state.update(ROOT=tmp_path, PRIVATE=tmp_path/'private', PID_FILE=tmp_path/'child.pid')
    child_state = {'terminated': False}
    def terminate():
        child_state['terminated'] = True
    child = SimpleNamespace(pid=123, poll=lambda: None, terminate=terminate, wait=lambda **kwargs: 0)
    state['subprocess'] = SimpleNamespace(Popen=lambda *a, **k: child, DEVNULL=-3, STDOUT=-2, CREATE_NO_WINDOW=0)
    state['psutil'] = SimpleNamespace(Process=lambda pid: SimpleNamespace(create_time=lambda: 1), pid_exists=lambda pid: False)
    def fail_store(*args):
        raise PermissionError('persistent filesystem failure')
    state['store'] = fail_store
    if filename == 'research-task-runtime.py':
        state.update(database_gate=lambda role: {}, existing_identity=lambda role: {'live': False}, child_environment=lambda: {})
        result = run('research-worker')
    else:
        result = run()
    assert result == 1
    assert child_state['terminated'] is True
