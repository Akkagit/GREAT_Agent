"""Shared FTS DDL for migrations and disposable create_all databases."""
from __future__ import annotations

import re


TABLE_NAMES = frozenset({"knowledge_bases", "knowledge_blobs", "knowledge_documents", "knowledge_versions",
                         "knowledge_jobs", "knowledge_pages", "knowledge_elements", "knowledge_chunks"})
FTS_TABLE = "knowledge_chunks_fts"
ARTIFACT_TABLE_ORDER = ("knowledge_artifacts", "knowledge_artifact_bindings", "knowledge_extraction_claims",
                        "knowledge_extraction_heads", "knowledge_lexical_generation")
ARTIFACT_TABLES = frozenset(ARTIFACT_TABLE_ORDER)
_FTS_SQL = """CREATE VIRTUAL TABLE knowledge_chunks_fts USING fts5(
    text, section, content='knowledge_chunks', content_rowid='rowid', tokenize='unicode61')"""
_TRIGGERS = {
    "knowledge_chunks_ai": """CREATE TRIGGER knowledge_chunks_ai AFTER INSERT ON knowledge_chunks BEGIN
        INSERT INTO knowledge_chunks_fts(rowid, text, section) VALUES (new.rowid, new.text, new.section);
    END""",
    "knowledge_chunks_ad": """CREATE TRIGGER knowledge_chunks_ad AFTER DELETE ON knowledge_chunks BEGIN
        INSERT INTO knowledge_chunks_fts(knowledge_chunks_fts, rowid, text, section)
        VALUES ('delete', old.rowid, old.text, old.section);
    END""",
    "knowledge_chunks_au": """CREATE TRIGGER knowledge_chunks_au AFTER UPDATE ON knowledge_chunks BEGIN
        INSERT INTO knowledge_chunks_fts(knowledge_chunks_fts, rowid, text, section)
        VALUES ('delete', old.rowid, old.text, old.section);
        INSERT INTO knowledge_chunks_fts(rowid, text, section) VALUES (new.rowid, new.text, new.section);
    END""",
}
_SHADOWS = {f"{FTS_TABLE}_{suffix}" for suffix in ("data", "idx", "docsize", "config")}
_OLD_TRIGGERS = _TRIGGERS
_TRIGGERS = {
    "knowledge_chunks_ai": """CREATE TRIGGER knowledge_chunks_ai AFTER INSERT ON knowledge_chunks
        WHEN new.text != '' BEGIN INSERT INTO knowledge_chunks_fts(rowid,text,section)
        VALUES (new.rowid,new.text,new.section); END""",
    "knowledge_chunks_ad": """CREATE TRIGGER knowledge_chunks_ad AFTER DELETE ON knowledge_chunks
        WHEN old.text != '' BEGIN INSERT INTO knowledge_chunks_fts(knowledge_chunks_fts,rowid,text,section)
        VALUES ('delete',old.rowid,old.text,old.section); END""",
    "knowledge_chunks_au": """CREATE TRIGGER knowledge_chunks_au AFTER UPDATE ON knowledge_chunks BEGIN
        INSERT INTO knowledge_chunks_fts(knowledge_chunks_fts,rowid,text,section)
        SELECT 'delete',old.rowid,old.text,old.section WHERE old.text != '';
        INSERT INTO knowledge_chunks_fts(rowid,text,section)
        SELECT new.rowid,new.text,new.section WHERE new.text != ''; END""",
}
_SHADOW_LAYOUTS = {
    "data": (("id", 1), ("block", 0)),
    "idx": (("segid", 1), ("term", 2), ("pgno", 0)),
    "docsize": (("id", 1), ("sz", 0)),
    "config": (("k", 1), ("v", 0)),
}


def _normalize(sql):
    return re.sub(r"\s+", "", sql or "").rstrip(";").casefold()


def verify_knowledge_fts(connection, *, allow_missing=False, allow_legacy=False):
    """Reject collisions instead of silently adopting unrelated reserved objects."""
    objects = {row[0]: (row[1], row[2]) for row in connection.exec_driver_sql(
        "SELECT name, type, sql FROM sqlite_master WHERE name GLOB 'knowledge_chunks_fts*' "
        "OR name IN ('knowledge_chunks_ai','knowledge_chunks_ad','knowledge_chunks_au')")}
    if not objects and allow_missing:
        return
    expected_names = {FTS_TABLE, *_SHADOWS, *_TRIGGERS}
    if set(objects) != expected_names:
        raise RuntimeError("Incompatible reserved knowledge FTS schema: missing or unexpected objects")
    legacy = all(_normalize(objects[n][1]) == _normalize(s) for n, s in _OLD_TRIGGERS.items())
    triggers = _OLD_TRIGGERS if legacy and allow_legacy else _TRIGGERS
    for name, ddl in {FTS_TABLE: _FTS_SQL, **triggers}.items():
        expected_type = "table" if name == FTS_TABLE else "trigger"
        if objects[name][0] != expected_type or _normalize(objects[name][1]) != _normalize(ddl):
            raise RuntimeError(f"Incompatible reserved knowledge FTS schema: {name}")
    if any(objects[name][0] != "table" for name in _SHADOWS):
        raise RuntimeError("Incompatible reserved knowledge FTS shadow schema")
    for suffix, expected in _SHADOW_LAYOUTS.items():
        # SQLite versions vary in the declared types of these internal columns;
        # their names, order and primary-key positions define the required shape.
        name = f"{FTS_TABLE}_{suffix}"
        actual = tuple((row[1], row[5]) for row in connection.exec_driver_sql(f"PRAGMA table_info({name})"))
        if actual != expected:
            raise RuntimeError(f"Incompatible reserved knowledge FTS shadow schema: {name}")


def create_knowledge_fts(connection):
    verify_knowledge_fts(connection, allow_missing=True, allow_legacy=True)
    exists = connection.exec_driver_sql(
        "SELECT 1 FROM sqlite_master WHERE name='knowledge_chunks_fts'").first()
    if exists:
        current = connection.exec_driver_sql("SELECT sql FROM sqlite_master WHERE name='knowledge_chunks_ai'").scalar()
        if _normalize(current) == _normalize(_OLD_TRIGGERS["knowledge_chunks_ai"]):
            for name, ddl in _TRIGGERS.items():
                connection.exec_driver_sql(f"DROP TRIGGER {name}")
                connection.exec_driver_sql(ddl)
        verify_knowledge_fts(connection)
    else:
        connection.exec_driver_sql(_FTS_SQL)
        for ddl in _TRIGGERS.values():
            connection.exec_driver_sql(ddl)
        connection.exec_driver_sql("INSERT INTO knowledge_chunks_fts(rowid,text,section) "
                                   "SELECT rowid,text,section FROM knowledge_chunks WHERE text != ''")
        verify_knowledge_fts(connection)
    if connection.exec_driver_sql("SELECT 1 FROM sqlite_master WHERE type='table' "
                                  "AND name='knowledge_lexical_generation'").first():
        ensure_lexical_generation(connection, bootstrap=True)


def ensure_lexical_generation(connection, *, bootstrap=False):
    """Refresh a verified database-wide FTS generation atomically inside the caller's transaction."""
    if connection.dialect.name == "postgresql":
        return
    from great_agent.db.knowledge_artifacts import FTS_VERSION, digest
    generation = digest([FTS_VERSION, _normalize(_FTS_SQL), [_normalize(sql) for sql in _TRIGGERS.values()]])
    lookup = "SELECT fingerprint FROM knowledge_lexical_generation WHERE id=1"
    if connection.exec_driver_sql(lookup).scalar() == generation:
        return
    if not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    previous = connection.exec_driver_sql(lookup).scalar()
    if previous == generation:
        return
    verify_knowledge_fts(connection)
    has_artifacts = connection.exec_driver_sql("SELECT 1 FROM knowledge_artifacts LIMIT 1").first()
    if previous is not None or not bootstrap or has_artifacts:
        connection.exec_driver_sql("INSERT INTO knowledge_chunks_fts(knowledge_chunks_fts) VALUES('delete-all')")
        connection.exec_driver_sql("INSERT INTO knowledge_chunks_fts(rowid,text,section) "
                                   "SELECT rowid,text,section FROM knowledge_chunks WHERE text != ''")
        connection.exec_driver_sql("INSERT INTO knowledge_chunks_fts(knowledge_chunks_fts) VALUES('integrity-check')")
    for chunk_key, in connection.exec_driver_sql("SELECT DISTINCT chunk_key FROM knowledge_artifacts").all():
        connection.exec_driver_sql("UPDATE knowledge_artifacts SET fts_key=? WHERE chunk_key=?",
                                   (digest([chunk_key, FTS_VERSION]), chunk_key))
    connection.exec_driver_sql("INSERT INTO knowledge_lexical_generation(id,fingerprint) VALUES(1,?) "
                               "ON CONFLICT(id) DO UPDATE SET fingerprint=excluded.fingerprint", (generation,))


def verify_artifact_manifest(db):
    """Offline SQLite backup/restore check, including the local-to-physical locator chain."""
    from great_agent.db.knowledge_artifacts import result_hashes, stored_chunks, stored_extraction
    bindings = """FROM knowledge_artifact_bindings b JOIN knowledge_artifacts a ON a.id=b.artifact_id
        JOIN knowledge_versions v ON v.id=b.version_id JOIN knowledge_documents d ON d.id=v.document_id"""
    if db.execute(f"SELECT 1 {bindings} WHERE d.blob_id != a.blob_id LIMIT 1").fetchone():
        raise RuntimeError("Knowledge artifact references a different original")
    # These fields are nonblank for physical rows (including empty PDF pages).
    for table, discriminator, owner in (("knowledge_chunks", "text", "chunk_version_id"),
                                        ("knowledge_pages", "role", "parse_version_id"),
                                        ("knowledge_elements", "kind", "parse_version_id")):
        invalid = f"""SELECT 1 FROM {table} l LEFT JOIN knowledge_artifact_bindings b ON b.version_id=l.version_id
            LEFT JOIN knowledge_artifacts a ON a.id=b.artifact_id
            WHERE (l.{discriminator}='') != (l.version_id != coalesce(a.{owner},l.version_id)) LIMIT 1"""
        if db.execute(invalid).fetchone():
            raise RuntimeError("Knowledge artifact binding is missing or points to the wrong body")
    if db.execute("""SELECT 1 FROM knowledge_artifacts a
        LEFT JOIN knowledge_artifact_bindings b ON b.version_id=a.chunk_version_id
        LEFT JOIN knowledge_artifact_bindings p ON p.version_id=a.parse_version_id
        LEFT JOIN knowledge_artifacts physical ON physical.id=p.artifact_id
        LEFT JOIN knowledge_extraction_heads h ON h.parse_key=a.parse_key
        LEFT JOIN knowledge_artifacts current ON current.id=h.artifact_id
        WHERE b.artifact_id IS NOT a.id OR current.parse_key IS NOT a.parse_key
        OR physical.parse_version_id IS NOT a.parse_version_id OR physical.parse_key IS NOT a.parse_key
        OR physical.blob_id IS NOT a.blob_id OR physical.extraction_hash IS NOT a.extraction_hash LIMIT 1""").fetchone():
        raise RuntimeError("Knowledge artifact canonical binding or extraction head is inconsistent")
    for table, key, owner, expected in (
        ("knowledge_pages", "page_index", "parse_version_id", "page_count"),
        ("knowledge_elements", "source_id", "parse_version_id", "element_count"),
        ("knowledge_chunks", "ordinal", "chunk_version_id", "chunk_count"),
    ):
        check = f"""SELECT 1 {bindings} WHERE
            (SELECT count(*) FROM {table} l WHERE l.version_id=b.version_id) != a.{expected}
            OR (SELECT count(*) FROM {table} l JOIN {table} source ON source.version_id=a.{owner}
                AND source.{key}=l.{key} WHERE l.version_id=b.version_id) != a.{expected}
            LIMIT 1"""
        if db.execute(check).fetchone():
            raise RuntimeError("Knowledge artifact locator count differs from its manifest")
    if db.execute("""SELECT 1 FROM knowledge_artifacts a JOIN knowledge_chunks c ON c.version_id=a.chunk_version_id
        LEFT JOIN knowledge_chunks_fts_docsize f ON f.id=c.rowid WHERE f.id IS NULL OR c.text='' LIMIT 1""").fetchone():
        raise RuntimeError("Knowledge artifact lexical index is incomplete")
    for identifier, parse_version, chunk_version, extraction_hash, content_hash in db.execute(
            "SELECT id,parse_version_id,chunk_version_id,extraction_hash,content_hash FROM knowledge_artifacts"):
        try:
            parsed = stored_extraction(db, parse_version)
            parsed["chunks"] = stored_chunks(db, chunk_version)
            if result_hashes(parsed) != (extraction_hash, content_hash):
                raise RuntimeError("Knowledge artifact content hash differs from its manifest")
            expected = {chunk["ordinal"]: chunk["element_ids"] for chunk in parsed["chunks"]}
            versions = db.execute("SELECT version_id FROM knowledge_artifact_bindings WHERE artifact_id=? "
                                  "AND version_id!=?", (identifier, chunk_version))
            for version_id, in versions:
                local_refs = {chunk["ordinal"]: chunk["element_ids"] for chunk in stored_chunks(db, version_id)}
                if local_refs != expected:
                    raise RuntimeError("Knowledge artifact chunk-to-element provenance is inconsistent")
        except (KeyError, ValueError, TypeError, StopIteration) as error:
            raise RuntimeError("Knowledge artifact content or provenance is unreadable") from error
