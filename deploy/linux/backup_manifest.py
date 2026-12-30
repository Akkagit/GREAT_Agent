"""Backup metadata and safe extraction. No DSN, credentials, rows or user file names in logs."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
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


def metadata():
    query = """SELECT json_build_object('site',site,'batch',batch,'writable',writable,
        'revision',(SELECT version_num FROM ops.alembic_version),
        'pg',current_setting('server_version_num')::int,
        'vector',(SELECT extversion FROM pg_extension WHERE extname='vector'),
        'usage',(SELECT count(*) FROM app.model_usage_calls),
        'citations',(SELECT count(*) FROM app.knowledge_message_citations),
        'vectors',(SELECT count(*) FROM app.knowledge_segment_vectors),
        'publications',(SELECT count(*) FROM app.knowledge_publications),
        'sources',(SELECT count(*) FROM ops.source_digest))
        FROM ops.site"""
    response = subprocess.check_output(
        ["psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-c", query], text=True
    )
    data = json.loads(response)
    if (
        data["writable"]
        or data["revision"] != "pg_0001"
        or data["pg"] // 10000 != 18
        or not data["vector"]
    ):
        raise RuntimeError("invalid offline batch")
    return data


def files(stage):
    tree = stage / "files"
    return {
        str(p.relative_to(tree)): digest(p)
        for p in sorted(tree.rglob("*"))
        if p.is_file()
    }


def write_manifest(stage):
    info = {
        "format": 1,
        "database": metadata(),
        "artifacts": artifacts(),
        "app_key_version": os.environ["APP_KEY_VERSION"],
        "backup_key_version": os.environ["BACKUP_KEY_VERSION"],
        "dump": digest(stage / "database.dump"),
        "files": files(stage),
    }
    (stage / "manifest.json").write_text(
        json.dumps(info, sort_keys=True), encoding="utf-8"
    )


def unpack(stage):
    with tarfile.open(stage / "backup.tar", mode="r:") as archive:
        for member in archive:
            path = Path(member.name)
            if (
                not path.parts
                or path.is_absolute()
                or ".." in path.parts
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
        info["format"] != 1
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
    expected = json.loads((stage / "manifest.json").read_text("utf-8"))["database"]
    actual = metadata()
    for data in (expected, actual):
        data["pg"] //= 10000
    if actual != expected:
        raise ValueError("restored database summary differs")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = {"write": write_manifest, "unpack": unpack, "compare": compare}
    parser.add_argument("mode", choices=actions)
    parser.add_argument("stage", type=Path)
    args = parser.parse_args()
    actions[args.mode](args.stage)
