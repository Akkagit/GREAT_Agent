"""Small, consent-based Windows desktop client for the existing read-only bridge.

The executable contains its own runtime. It never registers a service, edits
Zotero settings, opens an incoming port, or runs a command supplied by a server.
"""
from __future__ import annotations

import argparse
import configparser
from contextlib import contextmanager
from dataclasses import dataclass
import importlib
import json
import math
import os
from pathlib import Path
import queue
import re
import sys
import tempfile
from threading import Event, Thread
import time
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx

from great_agent.tools.bridge_client import execute, server_url
from great_agent.tools.http_logging import private_http

BOOTSTRAP_NAME = 'great-zotero-connect.json'
MAX_CONFIG_BYTES = 64 * 1024
MAX_PREF_BYTES = 1024 * 1024
MAX_RESULT_BYTES = 4 * 1024 * 1024
MAX_PDF = 50 * 1024 * 1024


class ConnectorError(Exception):
    """Messages in this exception are safe for the GUI; never raw remote errors."""


def _read_json(path, maximum=MAX_CONFIG_BYTES):
    try:
        if path.is_symlink():
            raise ValueError('linked config')
        with path.open('rb') as stream:
            data = stream.read(maximum + 1)
        if len(data) > maximum:
            raise ValueError('oversized config')
        value = json.loads(data.decode('utf-8-sig'))
        if not isinstance(value, dict):
            raise ValueError('invalid config')
        return value
    except (OSError, ValueError, UnicodeError):
        raise ConnectorError('连接资料无法读取，请在网页重新下载连接包。') from None


def _uuid(value):
    if not isinstance(value, str):
        raise ValueError('invalid id')
    return str(UUID(value))


def _origin(value, allow_local=False):
    if not isinstance(value, str) or not 1 <= len(value) <= 300:
        raise ValueError('invalid origin')
    parsed = urlsplit(value)
    if not parsed.hostname or parsed.port == 0 or any(char.isspace() for char in value):
        raise ValueError('invalid origin')
    return server_url(value, allow_local)


def _scope(value):
    if value.get('library_type') not in ('users', 'groups'):
        raise ValueError('invalid library type')
    if not isinstance(value.get('library_id'), str) or not re.fullmatch(r'\d{1,20}', value['library_id']):
        raise ValueError('invalid library id')
    if not isinstance(value.get('collection_key'), str) or not re.fullmatch(r'(?:[A-Z0-9]{8})?', value['collection_key']):
        raise ValueError('invalid collection')


def validate_bootstrap(value, *, now=None):
    try:
        allowed = {'version', 'server', 'code', 'library_type', 'library_id', 'collection_key',
                   'pairing_id', 'expires_at', 'allow_loopback_http'}
        if not isinstance(value, dict) or set(value) - allowed or type(value.get('version')) is not int or value['version'] != 1:
            raise ValueError('invalid version')
        _scope(value)
        result = dict(value)
        if type(value.get('allow_loopback_http', False)) is not bool:
            raise ValueError('invalid loopback flag')
        result['allow_loopback_http'] = value.get('allow_loopback_http', False)
        result['server'] = _origin(value.get('server'), result['allow_loopback_http'])
        result['pairing_id'] = _uuid(value.get('pairing_id'))
        if not isinstance(value.get('code'), str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,100}', value['code']):
            raise ValueError('invalid one-time code')
        expires = value.get('expires_at')
        if expires is not None and (isinstance(expires, bool) or not isinstance(expires, (float, int)) or not math.isfinite(expires)):
            raise ValueError('invalid expiry')
        if expires is not None and expires <= (time.time() if now is None else now):
            raise ConnectorError('连接包已过期，请回网页重新点击“下载连接包”。')
        return result
    except (ValueError, TypeError, KeyError):
        raise ConnectorError('连接包格式无效，请从正在登录的网站重新下载。') from None


def read_bootstrap(executable_directory, *, now=None):
    path = Path(executable_directory) / BOOTSTRAP_NAME
    if not path.exists():
        return None
    return validate_bootstrap(_read_json(path), now=now)


def _bounded_text(path, maximum):
    try:
        if path.is_symlink():
            return ''
        with path.open('rb') as stream:
            data = stream.read(maximum + 1)
        return data.decode('utf-8-sig') if len(data) <= maximum else ''
    except (OSError, UnicodeError):
        return ''


def discover_storage(*, home=None, appdata=None):
    """Read a bounded set of user-owned Zotero preferences, never scan disks."""
    home = Path.home() if home is None else Path(home)
    appdata = Path(os.environ.get('APPDATA', '')) if appdata is None else Path(appdata)
    candidates = []
    if str(appdata) not in ('', '.'):
        profile_root = appdata / 'Zotero/Zotero'
        parser = configparser.ConfigParser(interpolation=None)
        try:
            parser.read_string(_bounded_text(profile_root/'profiles.ini', MAX_CONFIG_BYTES))
        except configparser.Error:
            pass
        for section in parser.sections()[:8]:
            if not section.startswith('Profile'):
                continue
            raw = parser.get(section, 'Path', fallback='')
            if not raw:
                continue
            profile = Path(raw)
            if parser.get(section, 'IsRelative', fallback='1') == '1':
                profile = profile_root / profile
                try:
                    if not profile.resolve().is_relative_to(profile_root.resolve()):
                        continue
                except OSError:
                    continue
            preferences = {}
            for match in re.finditer(r'user_pref\(\s*"(extensions\.zotero\.(?:dataDir|useDataDir))"\s*,\s*("(?:[^"\\]|\\.)*"|true|false)\s*\)\s*;',
                                     _bounded_text(profile/'prefs.js', MAX_PREF_BYTES)):
                try:
                    preferences[match[1]] = json.loads(match[2])
                except ValueError:
                    pass
            if preferences.get('extensions.zotero.useDataDir') is False:
                continue
            location = preferences.get('extensions.zotero.dataDir')
            if isinstance(location, str) and location and '\0' not in location:
                custom = Path(location).expanduser()
                if custom.is_absolute():
                    candidates.append(custom/'storage')
    candidates.append(home/'Zotero/storage')
    results = []
    for candidate in candidates:
        try:
            if candidate.is_dir() and candidate.resolve() not in results:
                results.append(candidate.resolve())
        except OSError:
            pass
    return results


def approved_roots(values):
    if not isinstance(values, (list, tuple)) or not 1 <= len(values) <= 10:
        raise ConnectorError('请选择这台电脑的 Zotero/storage 文件夹。')
    result = []
    for value in values:
        try:
            root = Path(value).expanduser()
            if not root.is_absolute() or not root.is_dir():
                raise ValueError('invalid folder')
            root = root.resolve()
            if root == Path(root.anchor):
                raise ValueError('drive root')
            if str(root) not in result:
                result.append(str(root))
        except (OSError, TypeError, ValueError):
            raise ConnectorError('所选文件夹不存在。请用“选择文件夹”重新选择 Zotero/storage。') from None
    return result


def validate_connection(value):
    try:
        if not isinstance(value, dict) or set(value) != {'connection_id', 'pairing_id', 'server', 'token', 'roots',
                'library_type', 'library_id', 'collection_key', 'allow_loopback_http'}:
            raise ValueError('invalid saved fields')
        _scope(value)
        result = dict(value)
        result['connection_id'] = _uuid(value['connection_id'])
        result['pairing_id'] = _uuid(value['pairing_id'])
        if type(value['allow_loopback_http']) is not bool:
            raise ValueError('invalid local flag')
        result['server'] = _origin(value['server'], value['allow_loopback_http'])
        if not isinstance(value['token'], str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,256}', value['token']):
            raise ValueError('invalid token')
        result['roots'] = approved_roots(value['roots'])
        return result
    except (KeyError, TypeError, ValueError):
        raise ConnectorError('已保存的连接资料无效，请回网页重新下载连接包。') from None


def default_store_root():
    local = os.environ.get('LOCALAPPDATA', '')
    if os.name != 'nt' or not local or not Path(local).is_absolute():
        raise ConnectorError('当前仅提供 Windows 连接助手。')
    return Path(local)/'GREATAgent/ZoteroConnector'


class UserVault:
    def protect(self, value):
        from great_agent.tools.credentials import protect
        return protect(value)

    def unprotect(self, value):
        from great_agent.tools.credentials import unprotect
        return unprotect(value)


def _safe_private_path(path):
    for candidate in (path, *path.parents):
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if candidate.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ConnectorError('连接资料目录不可使用链接文件夹，请使用当前 Windows 账号重新下载助手。')


def _atomic_json(path, data):
    _safe_private_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_name('.'+uuid4().hex+'.tmp')
    try:
        descriptor = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, allow_nan=False)
            stream.flush(); os.fsync(stream.fileno())
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


class ConfigStore:
    def __init__(self, root, *, vault=None):
        self.root = Path(root)
        self.vault = vault or UserVault()

    def save(self, connection):
        connection = validate_connection(connection)
        try:
            encrypted = self.vault.protect(json.dumps(connection, ensure_ascii=False, allow_nan=False))
            _atomic_json(self.root/'configs'/f"{connection['connection_id']}.json", {'version':1, 'ciphertext':encrypted})
            _atomic_json(self.root/'latest.json', {'version':1, 'connection_id':connection['connection_id']})
        except ConnectorError:
            raise
        except Exception:
            raise ConnectorError('无法安全保存连接。请在当前 Windows 账号重新下载连接包，不要复制其他账号的配置。') from None

    def latest(self):
        pointer = self.root/'latest.json'
        _safe_private_path(pointer)
        if not pointer.exists():
            return None
        try:
            index = _read_json(pointer)
            if set(index) != {'version','connection_id'} or type(index['version']) is not int or index['version'] != 1:
                raise ValueError('invalid pointer')
            identifier = _uuid(index['connection_id'])
            path = self.root/'configs'/f'{identifier}.json'
            _safe_private_path(path)
            saved = _read_json(path)
            if set(saved) != {'version','ciphertext'} or type(saved['version']) is not int or saved['version'] != 1:
                raise ValueError('invalid encrypted record')
            connection = validate_connection(json.loads(self.vault.unprotect(saved['ciphertext'])))
            if connection['connection_id'] != identifier:
                raise ValueError('identity differs')
            return connection
        except ConnectorError:
            raise
        except Exception:
            raise ConnectorError('无法读取当前 Windows 账号的连接。请回网页重新下载连接包。') from None


@dataclass
class LaunchState:
    bootstrap: dict | None = None
    connection: dict | None = None
    error: str = ''


def launch_state(directory, store, *, now=None):
    try:
        connection = store.latest()
        saved_error = ''
    except ConnectorError as error:
        connection = None
        saved_error = str(error)
    path = Path(directory)/BOOTSTRAP_NAME
    if not path.exists():
        return LaunchState(connection=connection, error=saved_error)
    raw = _read_json(path)
    # A consumed bundle may remain beside the EXE. Only its exact stored attempt
    # may resume; a new bundle always requires a new explicit confirmation.
    if connection and raw.get('pairing_id') == connection['pairing_id'] and raw.get('server', '').rstrip('/') == connection['server']:
        return LaunchState(connection=connection)
    try:
        return LaunchState(bootstrap=validate_bootstrap(raw, now=now))
    except ConnectorError as error:
        return LaunchState(error=str(error))


class SingleInstance:
    def __init__(self, path):
        self.path, self.stream = Path(path), None

    def __enter__(self):
        _safe_private_path(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.stream = self.path.open('a+b')
        try:
            if self.path.stat().st_size == 0:
                self.stream.write(b'0'); self.stream.flush()
            self.stream.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.stream.close(); self.stream = None
            raise ConnectorError('连接助手已在运行，请使用已经打开的窗口。') from None
        return self

    def __exit__(self, *args):
        if self.stream:
            self.stream.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream.fileno(), fcntl.LOCK_UN)
            self.stream.close(); self.stream = None


def check_local_zotero(config):
    from great_agent.tools.zotero import ZoteroAPI, ToolError
    try:
        with ZoteroAPI({**config, 'backend':'local', 'api_key':''}) as api:
            result = api.test()
        if result.get('status') != 'connected':
            raise ConnectorError('本机 Zotero 尚未准备好，请打开 Zotero 后再试。')
    except ToolError as error:
        if error.status == 403:
            raise ConnectorError('请在 Zotero“设置 → 高级”启用“允许其他应用程序与 Zotero 通信”，然后重试。') from None
        raise ConnectorError('无法连接本机 Zotero。请先打开 Zotero，并在设置中允许其他应用程序通信。') from None
    except (httpx.HTTPError, ValueError, OSError):
        raise ConnectorError('无法连接本机 Zotero。请先打开 Zotero，并在设置中允许其他应用程序通信。') from None


def pair_device(bundle, roots, *, approved, store, client_factory=httpx.Client, local_check=check_local_zotero, stop=None):
    if approved is not True:
        raise ConnectorError('请先确认允许网站读取所选 Zotero 目录。')
    if stop is not None and stop.is_set():
        raise ConnectorError('连接已取消。')
    bundle = validate_bootstrap(bundle)
    scope = {key:bundle[key] for key in ('library_type','library_id','collection_key')}
    roots = approved_roots(roots)
    local_check({**scope, 'roots':roots})
    if stop is not None and stop.is_set():
        raise ConnectorError('连接已取消。')
    try:
        with private_http(), client_factory(timeout=15, trust_env=False, follow_redirects=False) as client:
            response = client.post(bundle['server']+'/api/v1/tool-bridge/device/pair',
                                   json={**scope, 'code':bundle['code']})
            if response.status_code == 401:
                raise ConnectorError('连接包已过期或已经使用，请回网页重新下载连接包。')
            if response.status_code == 403:
                raise ConnectorError('网站拒绝此文献库范围，请回网页重新选择并下载连接包。')
            if response.is_redirect or not response.is_success or len(response.content) > MAX_CONFIG_BYTES:
                raise ConnectorError('网站暂时无法完成配对，请稍后重试。')
            data = response.json()
        if not isinstance(data, dict) or any(data.get(key) != value for key, value in scope.items()):
            raise ConnectorError('网站返回的文献库范围与本次授权不一致，请重新下载连接包。')
        result = validate_connection({'connection_id':data.get('connection_id'), 'pairing_id':bundle['pairing_id'],
            'token':data.get('token'), 'server':bundle['server'], 'roots':roots, **scope,
            'allow_loopback_http':bundle['allow_loopback_http']})
        store.save(result)
        return result
    except ConnectorError:
        raise
    except (httpx.HTTPError, ValueError, TypeError, OSError):
        raise ConnectorError('配对没有完成，请检查网络后重试；如果网页显示已经配对，请重新下载连接包。') from None


def _response(response):
    if response.is_redirect or not response.is_success or len(response.content) > MAX_RESULT_BYTES:
        raise ValueError('invalid bridge response')
    value = response.json()
    if not isinstance(value, dict):
        raise ValueError('invalid bridge response')
    return value


def run_bridge(config, stop, notify, *, client_factory=httpx.Client, executor=execute):
    """One scoped consumer. Closing the GUI sets stop; all waits are bounded."""
    if stop.is_set():
        notify('stopped'); return
    config = validate_connection(config)
    notify('connecting')
    zotero_failed = False
    try:
        with private_http(), client_factory(timeout=httpx.Timeout(15, connect=5), follow_redirects=False,
                trust_env=False, headers={'Authorization':'Bearer '+config['token']}) as client:
            while not stop.is_set():
                try:
                    response = client.post(config['server']+'/api/v1/tool-bridge/device/claim')
                    if response.status_code in (401,403):
                        notify('revoked'); return
                    payload = _response(response)
                    notify('zotero_unavailable' if zotero_failed else 'online')
                    job = payload.get('job')
                    if job is None:
                        stop.wait(2); continue
                    if not isinstance(job, dict):
                        raise ValueError('invalid job')
                    identifier = _uuid(job.get('id'))
                    base = config['server']+'/api/v1/tool-bridge/device/jobs/'+identifier
                    if stop.is_set():
                        return
                    with tempfile.TemporaryDirectory(prefix='great-zotero-desktop-') as directory:
                        try:
                            result, file = executor(job, config, directory)
                            if stop.is_set():
                                return
                            if file:
                                path = Path(file)
                                if not path.resolve().is_relative_to(Path(directory).resolve()) or not path.is_file() or path.stat().st_size > MAX_PDF:
                                    raise ValueError('invalid download')
                                with path.open('rb') as stream:
                                    _response(client.post(base+'/file', content=stream))
                            _response(client.post(base+'/result', json={'result':result}))
                            zotero_failed = False
                            notify('online')
                        except Exception:
                            if not stop.is_set():
                                _response(client.post(base+'/result', json={'failed':True}))
                            zotero_failed = True
                            notify('zotero_unavailable')
                except (httpx.HTTPError, ValueError, TypeError, KeyError, OSError):
                    notify('reconnecting')
                    stop.wait(3)
    finally:
        if stop.is_set():
            notify('stopped')


def _executable_directory():
    return Path(sys.executable).resolve().parent if getattr(sys,'frozen',False) else Path(__file__).resolve().parent


class ConnectorWindow:
    def __init__(self, root, state, store, roots=(), *, smoke=False):
        import tkinter as tk
        from tkinter import filedialog, ttk
        self.tk, self.root, self.store, self.state = tk, root, store, state
        self.stop = Event(); self.events = queue.Queue(); self.thread = None
        root.title('GREAT Zotero 连接助手'); root.geometry('680x500'); root.minsize(580,480)
        root.configure(background='#f5f7fb')
        style = ttk.Style(root); style.theme_use('clam')
        style.configure('TFrame',background='#f5f7fb'); style.configure('TLabel',background='#f5f7fb',font=('Microsoft YaHei UI',10))
        style.configure('Title.TLabel',font=('Microsoft YaHei UI',18,'bold'),foreground='#17243b')
        style.configure('TButton',font=('Microsoft YaHei UI',10),padding=8)
        body = ttk.Frame(root,padding=24); body.pack(fill='both',expand=True)
        current = state.bootstrap or state.connection
        title = '连接这台电脑的 Zotero' if state.bootstrap else '我的 Zotero 连接'
        ttk.Label(body,text=title,style='Title.TLabel').pack(anchor='w',pady=(0,16))
        server = current['server'] if current else '请先在网页下载连接包'
        ttk.Label(body,text='连接网站：'+server,wraplength=550).pack(anchor='w',pady=(0,8))
        if current:
            kind = '个人库' if current['library_type']=='users' else '群组库'
            ttk.Label(body,text=f"文献范围：{kind} {current['library_id']}"+(f" · 分类 {current['collection_key']}" if current['collection_key'] else '')).pack(anchor='w',pady=(0,12))
        ttk.Label(body,text='只读附件目录：').pack(anchor='w')
        selected = (state.connection['roots'][0] if state.connection else str(roots[0]) if roots else '')
        self.folder = tk.StringVar(value=selected)
        row=ttk.Frame(body); row.pack(fill='x',pady=(8,12))
        self.entry=ttk.Entry(row,textvariable=self.folder,state='readonly'); self.entry.pack(side='left',fill='x',expand=True)
        def choose():
            result=filedialog.askdirectory(parent=root,title='选择 Zotero/storage 文件夹',mustexist=True)
            if result:
                chosen=Path(result)
                if (chosen/'storage').is_dir(): chosen=chosen/'storage'
                self.folder.set(str(chosen.resolve()))
        self.choose=ttk.Button(row,text='选择文件夹',command=choose); self.choose.pack(side='right',padx=(8,0))
        if state.connection: self.choose.configure(state='disabled')
        ttk.Label(body,text='点击连接即允许以上网站通过本助手读取所选目录。不会修改 Zotero 文献。',wraplength=550).pack(anchor='w',pady=(0,14))
        self.status=tk.StringVar(value=state.error or ('已找到 Zotero 目录，请确认后连接。' if selected and state.bootstrap else '请在网页下载并解压连接包，再打开此助手。'))
        ttk.Label(body,textvariable=self.status,wraplength=550,foreground='#526582').pack(anchor='w',pady=(0,12))
        actions=ttk.Frame(body); actions.pack(side='bottom',fill='x')
        self.connect_button=ttk.Button(actions,text='允许并连接' if state.bootstrap else '恢复连接',command=self.connect)
        self.connect_button.pack(side='right')
        ttk.Button(actions,text='关闭',command=self.close).pack(side='right',padx=8)
        if not current or state.error: self.connect_button.configure(state='disabled')
        if smoke:
            # Packaging smoke must stay offline even if a tester clicks it.
            self.connect_button.configure(state='disabled'); self.choose.configure(state='disabled')
        root.protocol('WM_DELETE_WINDOW',self.close)
        root.after(100,self.consume_events)
        if state.connection and not smoke: root.after(150,self.connect)

    def connect(self):
        if self.thread and self.thread.is_alive(): return
        self.connect_button.configure(state='disabled'); self.choose.configure(state='disabled')
        self.status.set('正在连接，请稍候…')
        roots=[self.folder.get()]
        def work():
            try:
                config=self.state.connection
                if config is None:
                    config=pair_device(self.state.bootstrap,roots,approved=True,store=self.store,stop=self.stop)
                else:
                    check_local_zotero(config)
                if self.stop.is_set(): return
                self.events.put(('saved',config))
                run_bridge(config,self.stop,lambda status:self.events.put(('status',status)))
            except ConnectorError as error: self.events.put(('error',str(error)))
            except Exception: self.events.put(('error','连接暂时不可用，请关闭助手后重新打开；必要时回网页重新下载连接包。'))
        self.thread=Thread(target=work,name='zotero-connector',daemon=True); self.thread.start()

    def consume_events(self):
        statuses={'connecting':'正在建立网站连接…','online':'已连接。可以返回网页选择文献；请保持本窗口和 Zotero 打开。',
                  'reconnecting':'网络暂时中断，正在自动重连…','revoked':'此连接已停用或撤销，请回网页重新下载连接包。',
                  'zotero_unavailable':'暂时无法读取 Zotero，请确认 Zotero 已打开并允许其他应用程序通信。','stopped':'连接已停止。'}
        try:
            while True:
                kind,value=self.events.get_nowait()
                if kind=='saved': self.state=LaunchState(connection=value)
                elif kind=='status': self.status.set(statuses.get(value,'连接处理中…'))
                elif kind=='error':
                    self.status.set(value); self.connect_button.configure(state='normal')
                    if self.state.bootstrap: self.choose.configure(state='normal')
        except queue.Empty: pass
        if not self.stop.is_set(): self.root.after(100,self.consume_events)

    def close(self):
        self.stop.set(); self.root.destroy()


def main(argv=None):
    parser=argparse.ArgumentParser(description='GREAT Zotero desktop connector')
    parser.add_argument('--self-check',action='store_true',help=argparse.SUPPRESS)
    parser.add_argument('--ui-smoke',action='store_true',help=argparse.SUPPRESS)
    parser.add_argument('--result',type=Path,help=argparse.SUPPRESS)
    args=parser.parse_args(argv)
    if args.self_check:
        for name in ('tkinter','httpx','great_agent.tools.bridge_client','great_agent.tools.zotero','great_agent.tools.credentials'):
            importlib.import_module(name)
        report={'status':'ok','python':sys.version.split()[0],'tkinter':True,'httpx':True,'frozen':bool(getattr(sys,'frozen',False)), 'network_access':False}
        if args.result: args.result.write_text(json.dumps(report),encoding='utf-8')
        if sys.stdout is not None: print(json.dumps(report))
        return 0
    # Avoid Windows bitmap scaling; it can clip the folder picker/actions at
    # common desktop DPI settings. This is UI-only, after offline self-check.
    if os.name == 'nt':
        try:
            import ctypes
            ctypes.windll.user32.SetProcessDPIAware()
        except (OSError, AttributeError):
            pass
    import tkinter as tk
    from tkinter import messagebox
    root=tk.Tk()
    if args.ui_smoke:
        fake={'version':1,'server':'https://great.example','code':'example-one-use-code','pairing_id':str(uuid4()),'library_type':'users','library_id':'0','collection_key':''}
        window=ConnectorWindow(root,LaunchState(bootstrap=fake),None,[Path('C:/Example/Zotero/storage')],smoke=True)
        def done():
            if args.result: args.result.write_text(json.dumps({'status':'ok','gui':True,'network_access':False}),encoding='utf-8')
            window.close()
        root.after(1200,done); root.mainloop(); return 0
    try:
        store_root=default_store_root()
        with SingleInstance(store_root/'assistant.lock'):
            store=ConfigStore(store_root)
            try: state=launch_state(_executable_directory(),store)
            except ConnectorError as error: state=LaunchState(error=str(error))
            roots=discover_storage() if state.bootstrap else []
            ConnectorWindow(root,state,store,roots); root.mainloop()
        return 0
    except ConnectorError as error:
        root.withdraw(); messagebox.showinfo('GREAT Zotero 连接助手',str(error),parent=root); root.destroy(); return 1


if __name__=='__main__':
    raise SystemExit(main())
