"""Small, content-bound checkpoints for a delayed ingestion publication."""
from __future__ import annotations

from hashlib import sha256
import json
import os
import tempfile
from pathlib import Path

from great_agent.knowledge.types import PARSER_OUTPUT_MAX_BYTES, ParsedDocument


def _key(job, descriptor):
    identity = [job["id"], job["blob"]["sha256"], job["parser_name"], descriptor]
    return sha256(json.dumps(identity, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _path(storage, digest):
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("invalid retry checkpoint")
    directory = storage.original_path("staging")
    path = directory / ("publish-" + digest + ".json")
    if path.is_symlink():
        raise ValueError("invalid retry checkpoint path")
    return path


def save_checkpoint(storage, job, descriptor, parsed):
    """Write before the DB transition. A file alone never authorizes replay."""
    raw = parsed.model_dump_json().encode()
    if len(raw) > PARSER_OUTPUT_MAX_BYTES:
        raise ValueError("oversized retry checkpoint")
    identity = _key(job, descriptor)
    digest = sha256(identity.encode() + raw).hexdigest()
    path = _path(storage, digest)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix="publish-", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return digest


def load_checkpoint(storage, job, descriptor, digest):
    path = _path(storage, digest)
    with path.open("rb") as stream:
        raw = stream.read(PARSER_OUTPUT_MAX_BYTES + 1)
    if (len(raw) > PARSER_OUTPUT_MAX_BYTES
            or sha256(_key(job, descriptor).encode() + raw).hexdigest() != digest):
        raise ValueError("source, parser or retry checkpoint changed")
    return ParsedDocument.model_validate_json(raw)


def clear_checkpoint(storage, digest):
    if digest:
        _path(storage, digest).unlink(missing_ok=True)
