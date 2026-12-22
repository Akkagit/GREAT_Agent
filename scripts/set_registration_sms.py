"""Offline credential entry for the Windows account running the GREAT API."""
from pathlib import Path
import sys
import tkinter as tk
from tkinter import messagebox, ttk

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))
from great_agent.sms_provider import credential_path, load_credentials, save_credentials


def main():
    title = "GREAT Assistant · 注册短信"
    root = tk.Tk()
    root.title(title)
    panel = ttk.Frame(root, padding=22)
    panel.grid()
    ttk.Label(panel, text="阿里云号码认证（PNVS）", font=("Microsoft YaHei UI", 13, "bold")).grid(
        row=0, column=0, columnspan=2, sticky="w")
    ttk.Label(panel, text="请在运行 GREAT API 的 Windows 账号下保存。仅在本机加密配置，不发送短信。").grid(
        row=1, column=0, columnspan=2, sticky="w", pady=(8, 15))
    existing = credential_path(ROOT).exists()
    defaults = {"template": "100001"}
    if existing:
        try:
            previous = load_credentials(ROOT)
            defaults = {name: previous[name] for name in ("signature", "template", "scheme")}
        except Exception:
            messagebox.showerror(title, "无法读取原凭据，已保留原文件。请使用原 Windows 账号或恢复备份。", parent=root)
            root.destroy()
            return
    fields = {}
    for index, (label, name) in enumerate((
            ("AccessKey ID", "access_id"), ("AccessKey Secret", "access_secret"),
            ("正式签名名称", "signature"), ("登录/注册模板编号", "template"), ("方案名称（选填）", "scheme")), 2):
        ttk.Label(panel, text=label).grid(row=index, column=0, sticky="w", padx=(0, 12), pady=7)
        entry = ttk.Entry(panel, width=42, show="*" if name.startswith("access_") else "")
        entry.insert(0, defaults.get(name, ""))
        entry.grid(row=index, column=1, sticky="ew", pady=7)
        fields[name] = entry

    def save():
        values = {name: widget.get().strip() for name, widget in fields.items()}
        if existing and not messagebox.askyesno(title, "更新短信服务凭据并沿用原号码查重密钥？", parent=root):
            return
        try:
            save_credentials(ROOT, **values)
        except ValueError:
            messagebox.showerror(title, "请核对密钥、正式签名和模板编号。方案名称最多 20 个字符。", parent=root)
            return
        except Exception:
            messagebox.showerror(title, "无法加密或保存，请检查部署账号和目录权限。", parent=root)
            return
        messagebox.showinfo(title, "凭据已加密保存。未联网验证，未切换注册方式。请在计划维护时启用。", parent=root)
        root.destroy()

    ttk.Label(panel, text="签名与模板请以正式短信认证参数配置为准。").grid(
        row=7, column=0, columnspan=2, sticky="w", pady=(7, 18))
    ttk.Button(panel, text="取消", command=root.destroy).grid(row=8, column=0, sticky="w")
    ttk.Button(panel, text="加密保存", command=save).grid(row=8, column=1, sticky="e")
    root.bind("<Escape>", lambda _: root.destroy())
    fields["access_id"].focus_set()
    root.mainloop()


if __name__ == "__main__":
    main()
