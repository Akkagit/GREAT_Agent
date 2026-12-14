import os
from pathlib import Path
import sys
import threading
import time
from uuid import uuid4
import pytest
from great_connector.platform import ManagedProcess, minimal_environment, SingleInstance

pytestmark = pytest.mark.skipif(os.name != 'nt', reason='Windows native lifecycle')


def test_named_pipe_forwards_only_valid_activation_to_existing_instance():
    namespace = 'test-' + uuid4().hex
    received, event = [], threading.Event()
    def on_activation(value):
        received.append(value)
        event.set()
    first = SingleInstance(on_activation, namespace=namespace)
    second = None
    try:
        assert first.start()
        second = SingleInstance(lambda value: None, namespace=namespace)
        assert not second.start()
        identifier = str(uuid4())
        second.forward('great-assistant://connector/open?request_id=' + identifier)
        assert event.wait(3)
        assert received == [identifier]
        with pytest.raises(ValueError):
            second.forward('great-assistant://connector/open?command=calc')
    finally:
        if second:
            second.close()
        first.close()


def test_job_object_reaps_grandchild_even_after_parent_exit(tmp_path):
    import win32api, win32con, win32process
    script = tmp_path / 'spawn.py'
    script.write_text('''import subprocess,sys
child=subprocess.Popen([sys.executable,"-c","import time;time.sleep(60)"],creationflags=subprocess.CREATE_NO_WINDOW)
print(child.pid,flush=True)
''')
    process = ManagedProcess([sys.executable, str(script)], env=minimal_environment(), cwd=tmp_path)
    child_pid = int(process.stdout.readline())
    child = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION | win32con.SYNCHRONIZE, False, child_pid)
    try:
        process.close()
        deadline = time.monotonic() + 3
        while win32process.GetExitCodeProcess(child) == 259 and time.monotonic() < deadline:
            time.sleep(.02)
        assert win32process.GetExitCodeProcess(child) != 259
    finally:
        child.Close()

