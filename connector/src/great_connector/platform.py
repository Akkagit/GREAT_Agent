"""Windows process-tree lifetime and current-user application activation."""
from __future__ import annotations
import hashlib
import io
import os
from pathlib import Path
import subprocess
import threading
import time
from urllib.parse import urlsplit, parse_qs
from uuid import UUID


def parse_activation(uri):
    parsed = urlsplit(uri)
    if parsed.scheme != 'great-assistant' or parsed.netloc != 'connector' or parsed.path != '/open' or parsed.fragment:
        raise ValueError('Unsupported activation URI.')
    values = parse_qs(parsed.query, strict_parsing=True)
    if set(values) - {'request_id'} or any(len(v) != 1 for v in values.values()):
        raise ValueError('Unsupported activation parameters.')
    return str(UUID(values['request_id'][0])) if 'request_id' in values else None


def minimal_environment(config=None):
    # Runtime DLL search uses only the Windows system directory. Provider code
    # and its runtime are located through absolute, locally selected paths.
    env = {key: os.environ[key] for key in ('SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP') if key in os.environ}
    if os.name == 'nt':
        env['PATH'] = str(Path(os.environ['SYSTEMROOT']) / 'System32')
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONNOUSERSITE'] = '1'
    if config is not None:
        import json
        env['GREAT_CONNECTOR_PROVIDER_CONFIG_JSON'] = json.dumps(config, ensure_ascii=False)
    return env


class ManagedProcess:
    """Owns a trusted executable; Windows assigns its Job before first instruction."""
    def __init__(self, command, *, env, cwd):
        if not command or not Path(command[0]).is_absolute():
            raise ValueError('An absolute trusted executable is required.')
        self.job = self.handle = self.popen = None
        if os.name != 'nt':
            self.popen = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
            self.stdin, self.stdout, self.stderr = self.popen.stdin, self.popen.stdout, self.popen.stderr
            self.pid = self.popen.pid
            return
        import win32api, win32con, win32job, win32pipe, win32process, win32security, msvcrt
        sa = win32security.SECURITY_ATTRIBUTES()
        sa.bInheritHandle = True
        in_read, in_write = win32pipe.CreatePipe(sa, 0)
        out_read, out_write = win32pipe.CreatePipe(sa, 0)
        err_read, err_write = win32pipe.CreatePipe(sa, 0)
        handles = [in_read, in_write, out_read, out_write, err_read, err_write]
        for handle in (in_write, out_read, err_read):
            win32api.SetHandleInformation(handle, win32con.HANDLE_FLAG_INHERIT, 0)
        startup = win32process.STARTUPINFO()
        startup.dwFlags = win32con.STARTF_USESTDHANDLES | win32con.STARTF_USESHOWWINDOW
        startup.wShowWindow = win32con.SW_HIDE
        startup.hStdInput, startup.hStdOutput, startup.hStdError = in_read, out_write, err_write
        self.job = win32job.CreateJobObject(None, '')
        limits = win32job.QueryInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation)
        limits['BasicLimitInformation']['LimitFlags'] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(self.job, win32job.JobObjectExtendedLimitInformation, limits)
        thread = None
        try:
            self.handle, thread, self.pid, _ = win32process.CreateProcess(command[0], subprocess.list2cmdline(command),
                None, None, True, win32process.CREATE_SUSPENDED | win32process.CREATE_NO_WINDOW, env, str(cwd), startup)
            win32job.AssignProcessToJobObject(self.job, self.handle)
            win32process.ResumeThread(thread)
            self.stdin = io.FileIO(msvcrt.open_osfhandle(in_write.Detach(), os.O_WRONLY | os.O_BINARY), 'wb')
            self.stdout = io.FileIO(msvcrt.open_osfhandle(out_read.Detach(), os.O_RDONLY | os.O_BINARY), 'rb')
            self.stderr = io.FileIO(msvcrt.open_osfhandle(err_read.Detach(), os.O_RDONLY | os.O_BINARY), 'rb')
        except BaseException:
            if self.handle:
                win32api.TerminateProcess(self.handle, 1)
                self.handle.Close()
            self.job.Close()
            raise
        finally:
            if thread:
                thread.Close()
            for handle in handles:
                try:
                    handle.Close()
                except Exception:
                    pass

    def poll(self):
        if self.popen:
            return self.popen.poll()
        import win32process
        code = win32process.GetExitCodeProcess(self.handle)
        return None if code == 259 else code

    def close(self):
        try:
            self.stdin.close()
        except OSError:
            pass
        deadline = time.monotonic() + 2
        while self.poll() is None and time.monotonic() < deadline:
            time.sleep(.02)
        if self.job:
            self.job.Close()  # Also removes grandchildren after the root exited.
            self.job = None
            if self.handle:
                self.handle.Close()
                self.handle = None
        elif self.popen:
            import signal
            try:
                os.killpg(self.popen.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.popen.wait(timeout=2)
        for stream in (self.stdout, self.stderr):
            stream.close()


def _user_sid():
    import win32api, win32security
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32security.TOKEN_QUERY)
    try:
        return win32security.GetTokenInformation(token, win32security.TokenUser)[0]
    finally:
        token.Close()


class SingleInstance:
    def __init__(self, callback, *, namespace='great-connector'):
        import win32file, win32pipe, win32security
        self.callback, self.closed = callback, threading.Event()
        sid = _user_sid()
        sid_text = win32security.ConvertSidToStringSid(sid)
        self.name = r'\\.\pipe\great-connector-' + hashlib.sha256((sid_text + namespace).encode()).hexdigest()[:24]
        sa = win32security.SECURITY_ATTRIBUTES()
        sa.SECURITY_DESCRIPTOR = win32security.ConvertStringSecurityDescriptorToSecurityDescriptor(
            'D:P(A;;GA;;;' + sid_text + ')', win32security.SDDL_REVISION_1)
        try:
            self.pipe = win32pipe.CreateNamedPipe(self.name, win32pipe.PIPE_ACCESS_DUPLEX | 0x80000,
                win32pipe.PIPE_TYPE_MESSAGE | win32pipe.PIPE_READMODE_MESSAGE | win32pipe.PIPE_WAIT | 0x8,
                1, 2048, 2048, 0, sa)
        except Exception as error:
            if getattr(error, 'winerror', None) not in (5, 231):
                raise
            self.pipe = None
        self.thread = None

    def start(self):
        if self.pipe is None:
            return False
        self.thread = threading.Thread(target=self._listen, daemon=True, name='great-activation')
        self.thread.start()
        return True

    def forward(self, uri='great-assistant://connector/open'):
        import win32file, win32pipe
        parse_activation(uri)
        win32pipe.WaitNamedPipe(self.name, 2000)
        handle = win32file.CreateFile(self.name, win32file.GENERIC_WRITE, 0, None, win32file.OPEN_EXISTING, 0, None)
        try:
            win32file.WriteFile(handle, uri.encode('utf-8'))
        finally:
            handle.Close()

    def _listen(self):
        import win32file, win32pipe
        while not self.closed.is_set():
            try:
                try:
                    win32pipe.ConnectNamedPipe(self.pipe, None)
                except Exception as error:
                    if getattr(error, 'winerror', None) != 535:
                        raise
                _, data = win32file.ReadFile(self.pipe, 2048)
                uri = data.decode('utf-8')
                request_id = parse_activation(uri)
                if not self.closed.is_set():
                    self.callback(request_id)
            except Exception:
                pass
            finally:
                try:
                    win32pipe.DisconnectNamedPipe(self.pipe)
                except Exception:
                    pass

    def close(self):
        self.closed.set()
        if self.pipe:
            try:
                self.forward()
            except Exception:
                pass
            if self.thread:
                self.thread.join(timeout=3)
            self.pipe.Close()
            self.pipe = None


def set_autostart(executable, enabled):
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Run') as key:
        if enabled:
            winreg.SetValueEx(key, 'GREAT Connector', 0, winreg.REG_SZ, subprocess.list2cmdline([str(Path(executable).resolve()), '--background']))
        else:
            try:
                winreg.DeleteValue(key, 'GREAT Connector')
            except FileNotFoundError:
                pass


def autostart_enabled():
    if os.name != 'nt':
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Run') as key:
            value, kind = winreg.QueryValueEx(key, 'GREAT Connector')
        return kind == winreg.REG_SZ and bool(value)
    except FileNotFoundError:
        return False

