"""Interactive Windows setup for the GREAT server's optional shared DeepSeek key."""
import ctypes
import sys
import tkinter as tk
import winreg
from tkinter import messagebox, simpledialog

NAME = "GREAT_AGENT_DEEPSEEK_API_KEY"
TITLE = "GREAT 服务 · DeepSeek 共享密钥"


def save(value: str | None) -> None:
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as env:
        if value is None:
            try:
                winreg.DeleteValue(env, NAME)
            except FileNotFoundError:
                return
        else:
            winreg.SetValueEx(env, NAME, 0, winreg.REG_SZ, value)
    # Notify other windows of the environment change without sending the key.
    ctypes.windll.user32.SendMessageTimeoutW(
        0xFFFF, 0x001A, 0, ctypes.c_wchar_p("Environment"), 0x0002, 1000, None
    )


def configure(parent, remove: bool) -> None:
    if remove:
        if not messagebox.askyesno(TITLE, "移除当前 Windows 用户的 DeepSeek 共享密钥？", parent=parent):
            return
        value = None
    else:
        value = simpledialog.askstring(
            TITLE,
            "请粘贴 DeepSeek API Key（Ctrl+V）\n\n"
            "获准使用模型的 GREAT 账号将共用额度。\n"
            "密钥保存在当前 Windows 用户环境变量中，同一用户的其他程序也能读取。\n"
            "取消或留空会保留原设置。",
            parent=parent, show="*",
        )
        if not value or not value.strip():
            return
        value = value.strip()
        if not value.isascii() or not value.isprintable() or " " in value:
            messagebox.showerror(TITLE, "密钥含有无效字符，请检查空格或换行。原配置未变化。", parent=parent)
            return
    try:
        save(value)
    except OSError:
        messagebox.showerror(TITLE, "无法更新当前 Windows 用户环境变量，请检查账号写入权限。", parent=parent)
        return
    status = "已移除 DeepSeek 共享密钥。" if remove else "已保存 DeepSeek 共享密钥，尚未联网验证。"
    messagebox.showinfo(TITLE, status + "\n智谱配置未变化。请在维护时重启 GREAT API 和科研工作进程。", parent=parent)


if __name__ == "__main__":
    window = tk.Tk()
    window.withdraw()
    try:
        configure(window, sys.argv[1:] == ["--remove"])
    finally:
        window.destroy()
