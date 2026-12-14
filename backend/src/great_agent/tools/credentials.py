"""Windows per-user DPAPI. No plaintext fallback or copied Codex credentials."""
import base64
import ctypes
from ctypes import wintypes
import os

from .zotero import ToolError


def _crypt(data, decrypt=False):
    if os.name != 'nt':
        raise ToolError('此部署尚未配置安全凭据存储，云端连接不可用。', 503)
    class Blob(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]
    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    result = Blob()
    crypt32 = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    function = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
    function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    function.restype = wintypes.BOOL
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ToolError('凭据无法解密或保存，请使用当前服务账号重新配置密钥。', 503)
    try: return ctypes.string_at(result.data, result.size)
    finally: kernel32.LocalFree(ctypes.cast(result.data, ctypes.c_void_p))


def protect(value): return base64.b64encode(_crypt(value.encode('utf-8'))).decode('ascii')
def unprotect(value): return _crypt(base64.b64decode(value), True).decode('utf-8')
