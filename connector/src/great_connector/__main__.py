from __future__ import annotations
import argparse
import importlib.metadata
import json
import os
from pathlib import Path
import sys
from . import __version__


def main(argv=None):
    parser = argparse.ArgumentParser(description='GREAT local connector')
    parser.add_argument('uri', nargs='?')
    parser.add_argument('--background', action='store_true')
    parser.add_argument('--self-check', action='store_true')
    parser.add_argument('--ui-smoke', action='store_true')
    parser.add_argument('--mcp-zotero', action='store_true')
    parser.add_argument('--result', type=Path)
    args = parser.parse_args(argv)
    if args.mcp_zotero:
        from great_agent.connectors.providers import main as provider_main
        provider_main()
        return 0
    if args.self_check:
        import tkinter
        import mcp
        from . import mcp_runtime, updates, platform, state
        from .worker import DeviceWorker
        result = {'status': 'ok', 'version': __version__, 'mcp': importlib.metadata.version('mcp'),
                  'frozen': bool(getattr(sys, 'frozen', False)), 'network_access': False, 'build_id': DeviceWorker.build_id()}
        if args.result:
            args.result.write_text(json.dumps(result), encoding='utf-8')
        if sys.stdout:
            print(json.dumps(result))
        return 0
    import tkinter as tk
    from tkinter import messagebox
    from .ui import ConnectorWindow
    root = tk.Tk()
    if args.ui_smoke:
        root.withdraw()
        window = ConnectorWindow(root, smoke=True)
        def done():
            if args.result:
                args.result.write_text(json.dumps({'status': 'ok', 'gui': True, 'network_access': False}), encoding='utf-8')
            window.exit()
        root.after(1200, done)
        root.mainloop()
        return 0
    if os.name != 'nt':
        root.destroy()
        raise SystemExit('The installed connector currently requires Windows.')
    from .platform import SingleInstance, parse_activation
    from .state import ConfigStore, default_root
    window, instance = None, None
    try:
        request = parse_activation(args.uri) if args.uri else None
        pending = []
        def activation(value):
            if window is None:
                pending.append(value)
            else:
                window.activation(value)
        instance = SingleInstance(activation)
        if not instance.start():
            instance.forward(args.uri or 'great-assistant://connector/open')
            root.destroy()
            return 0
        window = ConnectorWindow(root, ConfigStore(default_root()))
        for value in pending:
            window.activation(value)
        if args.uri:
            window.activation(request)
        if args.background and window.tray:
            root.withdraw()
        root.mainloop()
        return 0
    except Exception:
        root.withdraw()
        messagebox.showerror('GREAT 连接助手', '助手未能启动。请确认使用当前 Windows 账号安装，并检查连接资料。', parent=root)
        root.destroy()
        return 1
    finally:
        if instance:
            instance.close()


if __name__ == '__main__':
    raise SystemExit(main())
