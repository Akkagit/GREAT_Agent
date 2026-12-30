"""Linux owner-only preparation for GREAT's offline backup reader.

Use a named ACL for the single backup UID. A restrictive umask and mkstemp
both override inherited masks, so apply an explicit access ACL to each inode.
"""

from __future__ import annotations

import ctypes
import os
import stat
from functools import lru_cache
from pathlib import Path

AREAS = ("runs", "data/knowledge", "data/skills", "data/releases", "data/distributions")


def identities():
    import pwd

    api = pwd.getpwnam(os.environ["GREAT_API_USER"])
    reader = pwd.getpwnam(os.environ["GREAT_BACKUP_READER"])
    if not api.pw_uid or not reader.pw_uid or api.pw_uid == reader.pw_uid:
        raise ValueError("separate non-root API and backup users required")
    return api, reader


@lru_cache(maxsize=1)
def _lib():
    lib = ctypes.CDLL("libacl.so.1", use_errno=True)
    lib.acl_from_text.argtypes = [ctypes.c_char_p]
    lib.acl_from_text.restype = ctypes.c_void_p
    lib.acl_set_fd.argtypes = [ctypes.c_int, ctypes.c_void_p]
    lib.acl_free.argtypes = [ctypes.c_void_p]
    return lib


def _grant(path, api, reader, *, directory, traverse=False, restore=False):
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    mode = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if directory:
        mode |= os.O_DIRECTORY
    fd = os.open(path, mode)
    try:
        st = os.fstat(fd)
        if not expected(st.st_mode) or (not directory and st.st_nlink != 1):
            raise ValueError("unsupported file type or shared inode")
        if st.st_uid != api.pw_uid:
            if not restore or os.geteuid() != 0:
                raise PermissionError("instance ownership mismatch")
            os.fchown(fd, api.pw_uid, api.pw_gid)
        owner = "rwx" if directory else "rw-"
        access = "--x" if traverse else ("r-x" if directory else "r--")
        acl = f"user::{owner},user:{reader.pw_uid}:{access},group::---,mask::{access},other::---"
        lib = _lib()
        handle = lib.acl_from_text(acl.encode("ascii"))
        if not handle:
            raise OSError(ctypes.get_errno(), "invalid backup ACL")
        try:
            if lib.acl_set_fd(fd, handle) != 0:
                raise OSError(ctypes.get_errno(), "cannot set backup ACL")
        finally:
            lib.acl_free(handle)
    finally:
        os.close(fd)


def publish_access(root: Path, temporary: Path, target: Path):
    if not os.environ.get("GREAT_BACKUP_READER"):
        return
    api, reader = identities()
    if os.geteuid() != api.pw_uid:
        raise PermissionError("wrong file publisher")
    root = root.absolute()
    if (
        root.resolve(strict=True) != root
        or target.parent.resolve(strict=True) != target.parent.absolute()
        or temporary.resolve(strict=True) != temporary.absolute()
        or not temporary.absolute().is_relative_to(root)
    ):
        raise ValueError("unsafe publication path")
    rel = target.parent.absolute().relative_to(root)
    folder = root
    _grant(folder, api, reader, directory=True)
    for name in rel.parts:
        folder /= name
        _grant(folder, api, reader, directory=True)
    _grant(temporary, api, reader, directory=False)


def prepare(root: Path, *, restore=False, initialize=False):
    api, reader = identities()
    if os.geteuid() != api.pw_uid and not (restore and os.geteuid() == 0):
        raise PermissionError("preparation requires the API owner")
    if not root.is_absolute() or root.resolve(strict=True) != root or root == Path("/"):
        raise ValueError("dedicated absolute instance root required")
    if initialize:
        (root / "data").mkdir(mode=0o700, exist_ok=True)
    if (root / "data").resolve(strict=True) != root / "data":
        raise ValueError("redirected data root")

    def visit(path):
        info = path.lstat()
        directory = stat.S_ISDIR(info.st_mode)
        if not directory and not stat.S_ISREG(info.st_mode):
            raise ValueError("links and special files prohibited")
        if not directory and path.suffix.lower() in {".db", ".sqlite", ".sqlite3"}:
            raise ValueError("legacy database in instance files")
        if directory:
            for item in path.iterdir():
                visit(item)
        # Keep a restored tree private until all descendants are checked.
        _grant(path, api, reader, directory=directory, restore=restore)

    for name in AREAS:
        path = root / name
        if initialize:
            path.mkdir(mode=0o700, exist_ok=True)
        if not stat.S_ISDIR(path.lstat().st_mode):
            raise ValueError("missing or redirected backup area")
        visit(path)
    # Traverse only. Neither credentials nor arbitrary siblings become readable.
    for path in (root / "data", root):
        _grant(path, api, reader, directory=True, traverse=True, restore=restore)


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("initialize", "prepare", "handover"))
    args = p.parse_args()
    try:
        prepare(
            Path(os.environ["INSTANCE"]),
            restore=args.mode == "handover",
            initialize=args.mode == "initialize",
        )
    except (ValueError, KeyError, OSError) as exc:
        raise SystemExit(f"instance access rejected ({type(exc).__name__})") from None
