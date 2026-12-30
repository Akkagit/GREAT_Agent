"""Offline source capture. Reads WAL through SQLite, never follows exported paths."""

import argparse
import hashlib
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

SOURCES = {
    "app": "great_agent.db",
    "authn": "web_auth.db",
    "skill": "skills/catalog.sqlite3",
}


def readonly(path, *, frozen=False):
    db = sqlite3.connect(
        path.resolve(strict=True).as_uri()
        + "?mode=ro"
        + ("&immutable=1" if frozen else ""),
        uri=True,
        timeout=10,
    )
    db.execute("PRAGMA query_only=ON")
    return db


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def capture(source, out):
    if out.resolve().is_relative_to(source.resolve()):
        raise ValueError("destination must be separate")
    out.mkdir(mode=0o700, parents=False, exist_ok=False)
    inventory = {}

    def copy(src, base, prefix, expected=None):
        file = src.resolve(strict=True)
        relative = file.relative_to(base.resolve(strict=True))
        if not file.is_file() or src.is_symlink():
            raise ValueError("unsafe file")
        dst = out / prefix / relative
        dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not dst.exists():
            shutil.copyfile(file, dst)
        sha = digest(dst)
        if sha != (expected or digest(file)):
            raise ValueError("file changed or corrupt")
        inventory[dst.relative_to(out).as_posix()] = sha

    data = source / "data"
    for schema, path in SOURCES.items():
        target = out / (schema + ".db")
        with (
            closing(readonly(data / path)) as src,
            closing(sqlite3.connect(target)) as dst,
        ):
            src.backup(dst, pages=512)
            dst.execute("PRAGMA journal_mode=DELETE")
            if (
                dst.execute("PRAGMA quick_check").fetchall() != [("ok",)]
                or dst.execute("PRAGMA foreign_key_check").fetchone()
            ):
                raise ValueError("invalid " + schema)
        inventory[target.name] = digest(target)

    with closing(readonly(out / "app.db", frozen=True)) as db:
        for rel, size, sha in db.execute(
            "SELECT original_relpath,size_bytes,sha256 FROM knowledge_blobs"
        ):
            base = data / "knowledge"
            if (base / rel).stat().st_size != size:
                raise ValueError("original size mismatch")
            copy(base / rel, base, "knowledge", sha)
        for (path,) in db.execute(
            "SELECT path FROM result_files UNION SELECT log_path FROM task_attempts WHERE log_path IS NOT NULL"
        ):
            copy(Path(path), source / "runs", "runs")
    for path in (data / "skills").rglob("*.zip"):
        copy(path, data / "skills", "skills")
    (out / "files.json").write_text(
        json.dumps(inventory, sort_keys=True), encoding="utf-8"
    )
    return len(inventory)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    print("verified files", capture(args.source, args.out))
