"""Small connection window; research and document work stay in the website."""
from __future__ import annotations
import asyncio
import configparser
import json
import os
from pathlib import Path
import queue
import re
import sys
import threading
import webbrowser
from uuid import uuid4
from .api import DeviceAPI, APIError, DEFAULT_ORIGIN
from .worker import DeviceWorker
from .platform import set_autostart, autostart_enabled


def update_confirmation(manifest):
    from .updates import installer_trust_profile
    if installer_trust_profile(manifest) == 'project-key':
        verification = ('安装包已通过 GREAT 项目发布签名和文件摘要校验。'
                        'Windows 发布者身份未经验证，系统可能提示或阻止安装。')
    else:
        verification = '安装包已通过 GREAT 发布签名、文件摘要和 Windows 发布者校验。'
    return verification + '\n\n先等待当前任务完成，再请求 Windows 安装更新并重启助手？系统提示需要你确认。'


def discover_storage():
    candidates = [Path.home() / 'Zotero/storage']
    appdata = os.environ.get('APPDATA')
    if appdata:
        root = Path(appdata) / 'Zotero/Zotero'
        ini = root / 'profiles.ini'
        if ini.is_file() and ini.stat().st_size <= 65536:
            parser = configparser.ConfigParser(interpolation=None)
            try:
                parser.read(ini, encoding='utf-8-sig')
                for section in parser.sections()[:8]:
                    raw = parser.get(section, 'Path', fallback='')
                    if not raw:
                        continue
                    profile = Path(raw)
                    if parser.get(section, 'IsRelative', fallback='1') == '1':
                        profile = root / profile
                        if not profile.resolve().is_relative_to(root.resolve()):
                            continue
                    prefs = profile / 'prefs.js'
                    if prefs.is_file() and prefs.stat().st_size < 1024 * 1024:
                        text = prefs.read_text(encoding='utf-8-sig')
                        if re.search(r'user_pref\("extensions\.zotero\.useDataDir",\s*false\)', text):
                            continue
                        match = re.search(r'user_pref\("extensions\.zotero\.dataDir",\s*("(?:[^"\\]|\\.)*")\)', text)
                        if match:
                            location = Path(json.loads(match[1]))
                            if location.is_absolute():
                                candidates.append(location / 'storage')
            except (ValueError, OSError, configparser.Error):
                pass
    return list(dict.fromkeys(str(value.resolve()) for value in candidates if value.is_dir()))


class Controller:
    def __init__(self, store, events):
        self.store, self.events = store, events
        from .diagnostics import Diagnostics
        self.diagnostics = Diagnostics(store.root, DeviceWorker.build_id())
        self.loop = None
        self.api = self.worker = self.worker_task = self.pair_task = None
        self.update_task = None
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._thread, daemon=True, name='great-runtime')
        self.thread.start()
        self.ready.wait(5)

    def emit(self, value):
        if getattr(self, 'diagnostics', None):
            self.diagnostics.record(value)
        self.events.put(value)

    def _thread(self):
        try:
            asyncio.run(self._main())
        except Exception:
            self.emit({'type': 'status', 'status': 'local_state_unavailable'})
        finally:
            self.ready.set()
            self.diagnostics.close()

    async def _main(self):
        self.loop = asyncio.get_running_loop()
        self.exit_event = asyncio.Event()
        state = self.store.read(default={})
        binding = state.get('binding')
        self.api = DeviceAPI(binding['origin'] if binding else DEFAULT_ORIGIN, binding['token'] if binding else '')
        self.ready.set()
        try:
            if binding:
                await self._start_worker()
            elif state.get('pending'):
                if state['pending'].get('user_code'):
                    self.emit({'type': 'pairing', 'pending': state['pending']})
                self.pair_task = asyncio.create_task(self._poll())
            await self.exit_event.wait()
        except Exception:
            self.emit({'type': 'status', 'status': 'local_state_unavailable'})
        finally:
            if self.update_task:
                self.update_task.cancel()
            if self.pair_task:
                self.pair_task.cancel()
            if self.worker:
                await self.worker.stop()
            if self.worker_task:
                self.worker_task.cancel()
            await asyncio.gather(*(task for task in (self.update_task, self.pair_task, self.worker_task) if task), return_exceptions=True)
            await self.api.close()

    def submit(self, coroutine):
        if self.loop is None:
            coroutine.close()
            self.emit({'type': 'status', 'status': 'runtime_starting'})
            return
        future = asyncio.run_coroutine_threadsafe(coroutine, self.loop)
        def done(result):
            try:
                result.result()
            except Exception as error:
                self.emit({'type': 'status', 'status': error.code if isinstance(error, APIError) else 'operation_failed'})
        future.add_done_callback(done)

    async def pair(self, request_id=None):
        if self.update_task:
            return
        if self.store.read(default={}).get('binding'):
            try:
                await self.api.request('GET', '/self')
            except APIError as error:
                if error.code not in ('DEVICE_REVOKED', 'DEVICE_UNAUTHORIZED', 'DEVICE_NOT_FOUND'):
                    raise
                if self.worker:
                    await self.worker.stop()
                if self.worker_task:
                    self.worker_task.cancel()
                    await asyncio.gather(self.worker_task, return_exceptions=True)
                self.store.update(binding=None)
                self.api.token = ''
            else:
                if request_id:
                    self.store.update(launch_pending={'request_id': request_id})
                    await self.api.request('POST', f'/requests/{request_id}/ack', body={'boot_id': str(uuid4())})
                    self.store.update(launch_pending=None)
                self.emit({'type': 'status', 'status': 'already_bound'})
                await self._start_worker()
                return
        if self.pair_task and not self.pair_task.done():
            self.pair_task.cancel()
            await asyncio.gather(self.pair_task, return_exceptions=True)
        previous = self.store.read(default={}).get('pending') or {}
        resume = previous.get('phase') == 'bootstrap_created' and previous.get('launch_request_id') == request_id
        try:
            pending = await self.api.begin(self.store, request_id, resume=resume)
        except APIError:
            self.pair_task = asyncio.create_task(self._poll())
            raise
        self.emit({'type': 'pairing', 'pending': pending})
        webbrowser.open(self.api.verification_url(pending))
        self.pair_task = asyncio.create_task(self._poll())

    async def _poll(self):
        while True:
            try:
                result = await self.api.poll_authorization(self.store)
                status = result['status']
                if status == 'pending' and result.get('pending', {}).get('user_code'):
                    self.emit({'type': 'pairing', 'pending': result['pending']})
                self.emit({'type': 'status', 'status': status})
                if status == 'activated':
                    await self._start_worker()
                    return
                if status in ('expired', 'rejected'):
                    return
            except APIError as error:
                self.emit({'type': 'status', 'status': error.code})
            await asyncio.sleep(5)

    async def _start_worker(self):
        if self.worker_task and not self.worker_task.done():
            return
        self.worker = DeviceWorker(self.api, self.store, notify=self.emit)
        async def run():
            while not self.exit_event.is_set():
                try:
                    await self.worker.run()
                    return
                except APIError as error:
                    self.emit({'type': 'status', 'status': error.code})
                    if error.status in (401, 403):
                        return
                    await asyncio.sleep(5)
        self.worker_task = asyncio.create_task(run())
        self.emit({'type': 'status', 'status': 'bound'})

    async def approve(self, instance, roots):
        if self.worker and not self.update_task:
            await self.worker.approve(instance, roots)

    async def check_update(self):
        if self.update_task:
            return
        from .updates import download_installer, bundled_keys, UpdateError
        try:
            result = await download_installer(self.api, self.store.root / 'updates', bundled_keys())
            self.emit({'type': 'update', 'prepared': result})
        except UpdateError as error:
            # Locally authored messages contain no remote response body.
            self.emit({'type': 'update_error', 'message': str(error)})

    async def install_update(self, prepared, *, timeout=180):
        """Drain on the runtime loop; keep Tk responsive and existing jobs alive."""
        from .updates import launch_installer, bundled_keys
        if self.update_task:
            return
        self.update_task = asyncio.current_task()
        worker = self.worker
        launched = False
        self.emit({'type': 'update_waiting', 'active_jobs': len(worker.active) if worker else 0})
        try:
            if worker and not await worker.quiesce(timeout):
                self.emit({'type': 'update_cancelled', 'reason': 'timeout'})
                return
            if self.exit_event.is_set():
                return
            self.emit({'type': 'update_installing'})
            # This rechecks the staged package/signatures immediately before
            # launching it. There are no active leases left to cancel on exit.
            launch_installer(prepared, bundled_keys())
            launched = True
            self.emit({'type': 'update_installed'})
        except asyncio.CancelledError:
            self.emit({'type': 'update_cancelled', 'reason': 'cancelled'})
        except Exception:
            self.emit({'type': 'update_error', 'message': '更新校验或启动未完成，已恢复接收任务。'})
        finally:
            if not launched and worker:
                worker.resume()
            self.update_task = None

    async def cancel_update(self):
        if self.update_task:
            self.update_task.cancel()

    async def migrate(self, record):
        if self.update_task:
            return
        from .migration import migrate
        if not self.worker:
            raise APIError('device_not_bound')
        service = await migrate(self.api, self.store, record, approved=True)
        service = service.get('service', service)
        await self.worker.approve(service, record['roots'])
        self.emit({'type': 'status', 'status': 'migration_prepared'})

    async def pause_service(self, identifier):
        if self.worker and identifier in self.worker.supervisor.actors:
            await self.worker.supervisor.actors[identifier].close()
            self.emit({'type': 'status', 'status': 'service_stopped'})

    async def retry_service(self, identifier):
        if self.worker and not self.update_task:
            actor = self.worker.supervisor.actors.get(identifier)
            if actor is not None:
                await actor.retry()
                self.worker.health.pop(identifier, None)
                self.emit({'type': 'status', 'status': 'service_retry_requested'})

    def close(self):
        if self.loop:
            self.loop.call_soon_threadsafe(self.exit_event.set)
        self.thread.join(timeout=5)


STATUS = {'pending': '等待网页确认账号', 'approved': '正在完成绑定', 'activated': '设备绑定完成',
    'bound': '设备已绑定，正在同步服务', 'already_bound': '此助手已绑定账号，请在网页添加服务',
    'expired': '短码已过期，点击“绑定账号”重新申请', 'rejected': '本次授权已拒绝',
    'network_unavailable': '网络暂时不可用，正在重试', 'device_revoked': '设备授权已撤销，请重新绑定',
    'ready': '已连接', 'waiting_zotero': '等待 Zotero', 'permission_required': '请在 Zotero 高级设置启用本地通信',
    'pending_local': '需要本机确认', 'stopped': '已停止', 'error': '服务暂时不可用',
    'service_stopped': '服务进程已停止；下次获准任务会按需启动',
    'crash_paused': '连续崩溃已暂停，请选中服务后重试',
    'service_retry_requested': '已恢复服务重试，将在下一次检测或任务时启动',
    'DEVICE_REVOKED': '设备授权已撤销，点击“绑定账号”重新授权',
    'DEVICE_UNAUTHORIZED': '设备凭据已失效，请重新绑定账号',
    'DEVICE_PAUSED': '设备已在网页暂停，恢复启用后会自动连接',
    'ACCOUNT_DISABLED': '账号已停用，请联系网站管理员',
    'migration_prepared': '旧连接范围已确认，请回网页测试新服务；成功后自动切换，旧引用保留',
    'migration_committed': '旧连接已迁移，原有文献引用已保留'}


class ConnectorWindow:
    def __init__(self, root, store=None, *, smoke=False):
        import tkinter as tk
        from tkinter import ttk
        self.root, self.store, self.smoke = root, store, smoke
        self.events = queue.Queue()
        self.services, self.tray = {}, None
        self.update_pending = False
        self.controller = None if smoke else Controller(store, self.events)
        root.title('GREAT 本机连接助手')
        root.geometry('740x510')
        root.minsize(650, 430)
        body = ttk.Frame(root, padding=24)
        body.pack(fill='both', expand=True)
        ttk.Label(body, text='GREAT 本机连接助手', font=('Microsoft YaHei UI', 18, 'bold')).pack(anchor='w')
        ttk.Label(body, text='连接这台电脑的资料；文献阅读和科研分析在网页中继续。').pack(anchor='w', pady=(8, 16))
        self.identity = tk.StringVar(value=DEFAULT_ORIGIN)
        ttk.Label(body, textvariable=self.identity, wraplength=660).pack(anchor='w')
        self.status = tk.StringVar(value='正在启动…' if not smoke else '离线界面检查')
        ttk.Label(body, textvariable=self.status, wraplength=660).pack(anchor='w', pady=6)
        self.code = tk.StringVar(value='')
        ttk.Label(body, textvariable=self.code, font=('Consolas', 18)).pack(anchor='w', pady=6)
        actions = ttk.Frame(body)
        actions.pack(fill='x', pady=8)
        self.pair_button = ttk.Button(actions, text='绑定账号', command=lambda: self.controller.submit(self.controller.pair()))
        self.pair_button.pack(side='left')
        ttk.Button(actions, text='打开 GREAT 网页', command=lambda: webbrowser.open(DEFAULT_ORIGIN)).pack(side='left', padx=8)
        self.update_button = ttk.Button(actions, text='检查更新', command=lambda: self.controller.submit(self.controller.check_update()))
        self.update_button.pack(side='right')
        self.cancel_update_button = ttk.Button(actions, text='取消等待',
            command=lambda: self.controller.submit(self.controller.cancel_update()))
        self.tree = ttk.Treeview(body, columns=('name', 'status'), show='headings', height=7)
        self.tree.heading('name', text='本机服务')
        self.tree.heading('status', text='状态')
        self.tree.column('name', width=360)
        self.tree.column('status', width=240)
        self.tree.pack(fill='both', expand=True, pady=8)
        bottom = ttk.Frame(body)
        bottom.pack(fill='x')
        self.approve_button = ttk.Button(bottom, text='确认选中服务的读取范围', command=self.approve)
        self.approve_button.pack(side='left')
        self.migrate_button = ttk.Button(bottom, text='迁移旧版连接', command=self.migrate_legacy)
        self.migrate_button.pack(side='left', padx=8)
        self.retry_button = ttk.Button(bottom, text='重试选中服务', command=self.retry_service)
        self.retry_button.pack(side='left')
        ttk.Button(bottom, text='退出助手', command=self.exit).pack(side='right')
        self.autostart = tk.BooleanVar(value=False if smoke else autostart_enabled())
        ttk.Checkbutton(body, text='登录 Windows 后自动连接', variable=self.autostart,
                        command=self.change_autostart).pack(anchor='w', pady=(14, 0))
        ttk.Label(body, text='关闭窗口后继续在托盘运行；退出助手会停止它管理的服务。').pack(anchor='w', pady=4)
        root.protocol('WM_DELETE_WINDOW', self.hide)
        root.after(100, self.consume)
        if smoke:
            self.pair_button.configure(state='disabled')
            self.approve_button.configure(state='disabled')
            self.update_button.configure(state='disabled')
            self.migrate_button.configure(state='disabled')
            self.retry_button.configure(state='disabled')
        else:
            self.start_tray()

    def start_tray(self):
        try:
            import pystray
            from PIL import Image, ImageDraw
            icon = Image.new('RGB', (64, 64), '#173349')
            draw = ImageDraw.Draw(icon)
            draw.rounded_rectangle((12, 12, 52, 52), radius=9, fill='#55d4b2')
            self.tray = pystray.Icon('GREAT Connector', icon, 'GREAT 本机连接助手', menu=pystray.Menu(
                pystray.MenuItem('打开连接助手', lambda: self.events.put({'type': 'show'}), default=True),
                pystray.MenuItem('打开 GREAT 网页', lambda: webbrowser.open(DEFAULT_ORIGIN)),
                pystray.MenuItem('退出', lambda: self.events.put({'type': 'exit'}))))
            self.tray.run_detached()
        except Exception:
            self.tray = None
            self.status.set('托盘不可用；请保持此窗口打开。')

    def activation(self, request_id):
        self.events.put({'type': 'activation', 'request_id': request_id})

    def consume(self):
        try:
            while True:
                event = self.events.get_nowait()
                kind = event['type']
                if kind in ('show', 'activation'):
                    self.root.deiconify()
                    self.root.lift()
                    if kind == 'activation' and self.controller:
                        self.controller.submit(self.controller.pair(event.get('request_id')))
                elif kind == 'exit':
                    self.exit()
                    return
                elif kind == 'status':
                    if not self.update_pending:
                        self.status.set(STATUS.get(event['status'], '连接状态：' + event['status']))
                    if event['status'] in ('bound', 'activated', 'already_bound'):
                        self.code.set('')
                elif kind == 'device':
                    self.identity.set(f"{DEFAULT_ORIGIN} · {event.get('account', '')} · {event.get('name', '')}")
                elif kind == 'pairing':
                    self.code.set(event['pending']['user_code'])
                    self.status.set('请在网页确认；也可输入上方短码手动绑定。短码有效期 10 分钟。')
                elif kind == 'services':
                    self.services = {service['id']: service for service in event['services']}
                    selected = self.tree.selection()
                    for item in self.tree.get_children():
                        self.tree.delete(item)
                    for key, service in self.services.items():
                        state = service.get('health', service.get('status', 'stopped'))
                        self.tree.insert('', 'end', iid=key, values=(service.get('name', 'Zotero'), STATUS.get(state, state)))
                    if selected and selected[0] in self.services:
                        self.tree.selection_set(selected[0])
                elif kind == 'update_error':
                    self.update_controls(False)
                    self.status.set('更新暂不可用：' + event['message'])
                elif kind == 'update_waiting':
                    self.update_controls(True)
                    self.status.set(f"已暂停接收新任务，等待当前任务完成（{event['active_jobs']} 项）；最多等待 3 分钟，可取消。")
                elif kind == 'update_installing':
                    self.cancel_update_button.configure(state='disabled')
                    self.status.set('任务已完成，正在再次验证并启动更新安装程序…')
                elif kind == 'update_cancelled':
                    self.update_controls(False)
                    self.status.set('等待超时，已恢复接收任务；可稍后再更新。' if event['reason'] == 'timeout'
                                    else '已取消更新等待，继续接收任务。')
                elif kind == 'update_installed':
                    self.exit()
                    return
                elif kind == 'update':
                    from tkinter import messagebox
                    prepared = event['prepared']
                    if prepared is None:
                        self.status.set('当前已是最新的已发布版本。')
                    elif messagebox.askokcancel('安装 GREAT 更新',
                            update_confirmation(prepared['manifest']), parent=self.root):
                        self.update_controls(True)
                        self.controller.submit(self.controller.install_update(prepared))
        except queue.Empty:
            pass
        self.root.after(100, self.consume)

    def update_controls(self, waiting):
        self.update_pending = waiting
        for name in ('pair_button', 'approve_button', 'migrate_button', 'update_button', 'retry_button'):
            button = getattr(self, name, None)
            if button is not None:
                button.configure(state='disabled' if waiting else 'normal')
        if waiting:
            self.cancel_update_button.configure(state='normal')
            self.cancel_update_button.pack(side='right', padx=8)
        else:
            self.cancel_update_button.pack_forget()

    def approve(self):
        from tkinter import filedialog, messagebox
        selected = self.tree.selection()
        if not selected or not self.controller:
            return
        service = self.services[selected[0]]
        attachments = messagebox.askyesnocancel('选择读取权限',
            '是否同时允许读取选定的 PDF 附件？\n\n选择“是”：选择附件目录并授权。\n选择“否”：仅授权书目、分类、笔记和批注，无需文件目录。', parent=self.root)
        if attachments is None:
            return
        roots = discover_storage()
        initial = roots[0] if roots else str(Path.home())
        folder = filedialog.askdirectory(parent=self.root, title='选择允许读取的 Zotero 附件目录', initialdir=initial, mustexist=True) if attachments else ''
        if attachments and not folder:
            return
        scope = service.get('scope', {})
        text = (f"网站：{DEFAULT_ORIGIN}\n文献库：{scope.get('library_type')} / {scope.get('library_id')}\n"
                f"分类：{scope.get('collection_key') or '整个库'}\n附件目录：{Path(folder).resolve() if folder else '未授权，仅元数据'}\n\n"
                '仅允许上述读取范围；不会修改 Zotero 文献。')
        if messagebox.askokcancel('确认此服务的读取范围', text, parent=self.root):
            self.controller.submit(self.controller.approve(service, [folder] if folder else []))

    def retry_service(self):
        selected = self.tree.selection()
        if selected and self.controller and not self.update_pending:
            self.controller.submit(self.controller.retry_service(selected[0]))

    def change_autostart(self):
        if self.smoke:
            return
        try:
            if not getattr(sys, 'frozen', False):
                raise RuntimeError('Only the installed executable can be started at login.')
            set_autostart(sys.executable, self.autostart.get())
            self.store.update(autostart=self.autostart.get())
        except Exception:
            self.autostart.set(False)
            self.status.set('无法设置登录启动，请检查安装状态。')

    def migrate_legacy(self):
        from tkinter import messagebox, simpledialog
        from .migration import discover_legacy
        if not self.controller:
            return
        records = discover_legacy(self.store.root.parent / 'ZoteroConnector', self.store.vault)
        if not records:
            self.status.set('未找到当前 Windows 账号可读取的旧版连接。')
            return
        selected = 0
        if len(records) > 1:
            labels = '\n'.join(f"{i + 1}. {row['library_type']} / {row['library_id']} / {row.get('collection_key') or '整个库'}" for i, row in enumerate(records))
            number = simpledialog.askinteger('选择旧连接', labels + '\n请输入要迁移的编号：', minvalue=1, maxvalue=len(records), parent=self.root)
            if number is None:
                return
            selected = number - 1
        record = records[selected]
        if messagebox.askokcancel('迁移旧版连接',
                f"将 {record['server']} 的 {record['library_type']} / {record['library_id']} 连接迁移到此助手。\n"
                '保留原文献范围和已批准附件目录；新服务测试成功前继续使用旧连接。', parent=self.root):
            self.controller.submit(self.controller.migrate(record))

    def hide(self):
        if self.tray:
            self.root.withdraw()
        else:
            self.exit()

    def exit(self):
        if self.tray:
            self.tray.stop()
        if self.controller:
            self.controller.close()
        self.root.destroy()

