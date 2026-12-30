"""Backup metadata and safe extraction. No DSN, credentials, rows or user file names in logs."""

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
from contextlib import nullcontext
from pathlib import Path


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def artifacts():
    release = Path(os.environ["RELEASE"])
    model = Path(os.environ["MODEL"])
    return {
        "release_sha256": digest(release / "release.sha256"),
        "embedding_sha256": digest(model / "model_qint8_avx512_vnni.onnx"),
        "tokenizer_sha256": digest(model / "tokenizer.json"),
    }


def metadata(db=None):
    query = """SELECT json_build_object('site',site,'batch',batch,'writable',writable,
        'revision',(SELECT version_num FROM ops.alembic_version),
        'lexical_generation',(SELECT generation FROM app.lexical_state WHERE singleton),
        'lexical_analyzer',(SELECT analyzer FROM app.lexical_state
                            JOIN app.lexical_generations USING(generation) WHERE singleton),
        'lexical_generations',(SELECT count(*) FROM app.lexical_generations),
        'lexical_versions',(SELECT count(*) FROM app.lexical_versions),
        'lexical_chunks',(SELECT count(*) FROM app.lexical_chunks),
        'lexical_postings',(SELECT count(*) FROM app.lexical_postings),
        'lexical_df',(SELECT count(*) FROM app.lexical_df),
        'phrase_vectors',(SELECT count(*) FROM app.knowledge_terms),
        'pg',current_setting('server_version_num')::int,
        'vector',(SELECT extversion FROM pg_extension WHERE extname='vector'),
        'usage',(SELECT count(*) FROM app.model_usage_calls),
        'citations',(SELECT count(*) FROM app.knowledge_message_citations),
        'vectors',(SELECT count(*) FROM app.knowledge_segment_vectors),
        'publications',(SELECT count(*) FROM app.knowledge_publications),
        'sources',(SELECT count(*) FROM ops.source_digest))
        FROM ops.site"""
    if db is None:
        data = json.loads(subprocess.check_output(
            ["psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-c", query], text=True
        ))
    else:
        data = db.execute(query).fetchone()[0]
    if (
        data["writable"]
        or data["revision"] != "pg_0002"
        or not data["lexical_generation"]
        or data["lexical_analyzer"] not in {"bm25-v2", "bm25-v3", "bm25-v4"}
        or data["pg"] // 10000 != 18
        or not data["vector"]
    ):
        raise RuntimeError("invalid offline batch")
    return data


AREAS = ("runs", "data/knowledge", "data/skills", "data/releases", "data/distributions")


def check_name(key):
    name = Path(key)
    if (
        not name.parts
        or name.is_absolute()
        or ".." in name.parts
        or name.as_posix() != key
        or "\\" in key
        or ":" in key
        or any(ord(ch) < 32 for ch in key)
        or name.suffix.lower() in {".db", ".sqlite", ".sqlite3"}
    ):
        raise ValueError("unsafe instance path")
    return name


def references(db=None):
    query = """SELECT json_build_array(area,rel,bytes,sha) FROM (
        SELECT 'data/knowledge' AS area,original_relpath AS rel,size_bytes AS bytes,sha256 AS sha
        FROM app.knowledge_blobs
        UNION ALL SELECT 'runs',path,size_bytes,NULL FROM app.result_files
        UNION ALL SELECT 'runs',log_path,NULL,NULL FROM app.task_attempts WHERE log_path IS NOT NULL
        UNION ALL SELECT 'data/skills','versions/'||sha||'.zip',NULL,sha FROM skill.versions
    ) AS refs"""
    if db is None:
        output = subprocess.check_output(
            ["psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-c", query], text=True
        )
        rows = (json.loads(line) for line in output.split("\n") if line)
    else:
        rows = (row[0] for row in db.execute(query))
    expected = {}
    for area, rel, size, sha in rows:
        if sha is not None and not re.fullmatch("[0-9a-f]{64}", sha):
            raise ValueError("invalid database digest")
        name = f"{area}/{check_name(rel)}"
        if area not in AREAS or (size is not None and size < 0):
            raise ValueError("invalid database reference")
        expected.setdefault(name, set()).add((size, sha))
    return expected


def inventory(root, *, refs=None, destination=None):
    """Read every area and fail on any unreadable entry, including subdirectories."""
    if not root.is_absolute() or root == Path("/") or root.resolve(strict=True) != root:
        raise ValueError("dedicated instance root required")
    result = {}
    if destination is not None:
        destination.mkdir(mode=0o700)

    def visit(fd, relative):
        if destination is not None:
            (destination / relative).mkdir(mode=0o700, parents=True, exist_ok=True)
        for name in sorted(os.listdir(fd)):
            key = (relative / check_name(name)).as_posix()
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                child = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    visit(child, Path(key))
                finally:
                    os.close(child)
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("non-regular or hardlinked instance file")
            handle = os.open(
                name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd
            )
            with os.fdopen(handle, "rb") as src:
                before = os.fstat(src.fileno())
                if not os.path.samestat(info, before) or before.st_nlink != 1:
                    raise ValueError("instance changed during inventory")
                h = hashlib.sha256()
                with (
                    nullcontext()
                    if destination is None
                    else (destination / key).open("xb")
                ) as dst:
                    while chunk := src.read(1024 * 1024):
                        h.update(chunk)
                        if dst is not None:
                            dst.write(chunk)
                if before.st_ctime_ns != os.fstat(src.fileno()).st_ctime_ns:
                    raise ValueError("instance changed during copy")
            result[key] = h.hexdigest()
            for size, sha in (refs or {}).get(key, ()):
                if (size is not None and size != before.st_size) or (
                    sha is not None and sha != result[key]
                ):
                    raise ValueError("database size or digest differs from file")

    for area in AREAS:
        folder = root / area
        if folder.resolve(strict=True) != folder:
            raise ValueError("redirected area")
        fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            visit(fd, Path(area))
        finally:
            os.close(fd)
    if refs and refs.keys() - result.keys():
        raise ValueError("missing database-referenced files")
    return result


def instance():
    return Path(os.environ["INSTANCE"])


def checked_dump(stage):
    """Keep the exact audited MVCC snapshot alive until pg_dump has finished."""
    import psycopg
    from great_agent.pg.lexical_index import require_grants, verify_lexical

    try:
        with psycopg.connect() as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            allowed = db.execute("""SELECT current_user='great_backup'
                AND inet_server_addr() IS NULL AND current_database()=%s
                AND pg_try_advisory_xact_lock(18765,3)
                AND NOT EXISTS (SELECT FROM pg_stat_activity
                  WHERE datname=current_database() AND pid<>pg_backend_pid()
                    AND (backend_type='client backend' OR backend_type IS NULL))""",
                (os.environ["PGDATABASE"],),
            ).fetchone()[0]
            if not allowed:
                raise RuntimeError("backup requires an isolated local read-only connection")
            with db.cursor() as cur:
                require_grants(cur)
            initial = metadata(db)
            verify_lexical(db, retained=True)
            expected = inventory(instance(), refs=references(db), destination=stage / "files")
            snapshot = db.execute("SELECT pg_export_snapshot()").fetchone()[0]
            subprocess.run(
                ["pg_dump", "--format=custom", "--no-owner", "--no-privileges",
                 "--snapshot", snapshot, "-f", str(stage / "database.dump")],
                check=True,
            )
            (stage / "expected.json").write_text(
                json.dumps([initial, expected]), encoding="utf-8"
            )
    except psycopg.Error as exc:
        raise RuntimeError("database snapshot or dump failed") from exc
    # Also re-read the live inventory after the export transaction closes.
    write_manifest(stage)


def files(stage):
    return inventory(stage / "files")


def write_manifest(stage):
    initial, expected = json.loads((stage / "expected.json").read_text("utf-8"))
    actual = metadata()
    if (
        initial != actual
        or files(stage) != expected
        or inventory(instance(), refs=references()) != expected
    ):
        raise ValueError("database or files changed during backup")
    info = {
        "format": 3,
        "database": actual,
        "artifacts": artifacts(),
        "app_key_version": os.environ["APP_KEY_VERSION"],
        "backup_key_version": os.environ["BACKUP_KEY_VERSION"],
        "dump": digest(stage / "database.dump"),
        "files": expected,
    }
    (stage / "manifest.json").write_text(
        json.dumps(info, sort_keys=True), encoding="utf-8"
    )
    print(f"verified {len(expected)} instance files")


def unpack(stage):
    with tarfile.open(stage / "backup.tar", mode="r:") as archive:
        for member in archive:
            path = Path(member.name)
            if (
                not path.parts
                or path.is_absolute()
                or ".." in path.parts
                or (
                    path.parts[0] == "files"
                    and path.as_posix() not in {"files", "files/data"}
                    and not any(
                        (
                            path == Path("files") / a
                            or path.is_relative_to(Path("files") / a)
                        )
                        for a in AREAS
                    )
                )
                or (
                    path.parts[0] != "files"
                    and member.name not in {"manifest.json", "database.dump"}
                )
            ):
                raise ValueError("unexpected archive entry")
            target = stage / path
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as src, target.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
            else:
                raise ValueError("non-regular archive entry")
    info = json.loads((stage / "manifest.json").read_text("utf-8"))
    if (
        info["format"] != 3
        or info["database"]["writable"]
        or info["database"]["site"] != os.environ["EXPECTED_SITE"]
        or info["database"]["batch"] != os.environ["EXPECTED_BATCH"]
        or info["artifacts"] != artifacts()
        or info["app_key_version"] != os.environ["APP_KEY_VERSION"]
        or info["backup_key_version"] != os.environ["BACKUP_KEY_VERSION"]
        or digest(stage / "database.dump") != info["dump"]
        or files(stage) != info["files"]
    ):
        raise ValueError("wrong release, model, key reference, site, batch or checksum")


def compare(stage):
    info = json.loads((stage / "manifest.json").read_text("utf-8"))
    if info["files"] != inventory(instance(), refs=references()):
        raise ValueError("restored instance files differ")
    expected = info["database"]
    actual = metadata()
    for data in (expected, actual):
        data["pg"] //= 10000
    if actual != expected:
        raise ValueError("restored database summary differs")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = {
        "backup": checked_dump,
        "unpack": unpack,
        "compare": compare,
    }
    parser.add_argument("mode", choices=actions)
    parser.add_argument("stage", type=Path)
    args = parser.parse_args()
    try:
        actions[args.mode](args.stage)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        tarfile.TarError,
        subprocess.CalledProcessError,
    ) as exc:
        raise SystemExit(f"{args.mode} rejected ({type(exc).__name__})") from None
