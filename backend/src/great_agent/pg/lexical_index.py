"""Transactional BM25 statistics for immutable, canonical PostgreSQL chunks.

Callers own the psycopg transaction. Search reads one generation per snapshot.
The publication lock is held until the document transaction commits, so a swap
can collect every publication that finished during a long backfill.
"""

import json
import logging
import threading
from collections import Counter
from time import monotonic

from psycopg.pq import TransactionStatus
from psycopg.rows import tuple_row

import os

from . import lexical_audit as audit

REVISION = "pg_0002"
ANALYZER_V2 = "bm25-v2"
ANALYZER_V3 = "bm25-v3"
ANALYZER_V4 = "bm25-v4"
COMPATIBLE = frozenset({ANALYZER_V2, ANALYZER_V3, ANALYZER_V4})
TABLES = {
    "app.lexical_generations",
    "app.lexical_state",
    "app.lexical_versions",
    "app.lexical_chunks",
    "app.lexical_postings",
    "app.lexical_df",
}


def _new_analyzer() -> str:
    """Only new generations use the server profile. Existing ones own their analyzer."""
    analyzer = os.getenv("GREAT_AGENT_LEXICAL_ANALYZER", ANALYZER_V4)
    if analyzer not in COMPATIBLE:
        raise ValueError("unsupported lexical analyzer")
    return analyzer


def _transaction(db):
    if db.autocommit and db.info.transaction_status == TransactionStatus.IDLE:
        raise RuntimeError("lexical writes require a transaction")


def _active(cur):
    cur.execute("""SELECT generation, analyzer FROM app.lexical_state
        JOIN app.lexical_generations USING (generation) WHERE singleton""")
    row = cur.fetchone()
    if not row or row[1] not in COMPATIBLE:
        raise RuntimeError("missing or incompatible lexical generation")
    return row


def _analyzer(analyzer):
    from .lexical_terms import analyze, analyze_v2, analyze_v4

    if analyzer not in COMPATIBLE:
        raise RuntimeError("incompatible lexical generation")
    return {ANALYZER_V2: analyze_v2, ANALYZER_V3: analyze, ANALYZER_V4: analyze_v4}[
        analyzer
    ]


def _write(cur, generation, version_id, analyzer, *, rows=None, publish=False):
    from .lexical_terms import tokens

    tokenize = _analyzer(analyzer)
    if rows is None:
        cur.execute(
            """SELECT id,text,section FROM app.knowledge_chunks
               WHERE version_id=%s AND text<>'' ORDER BY ordinal""",
            (version_id,),
        )
        rows = cur
    chunks, records = [], []
    for key, body, section in rows:
        if not body:
            continue
        if publish:
            raw, heading = tokens(body), tokens(section)
            records.append(audit.phrase_record(key, raw, heading))
            dl, terms = tokenize(body, section, raw_tokens=raw, section_tokens=heading)
        else:
            dl, terms = tokenize(body, section)
        chunks.append((key, dl, terms))
    if not chunks:
        # Bound copies have evidence IDs but no body of their own.
        return 0
    cur.execute(
        """INSERT INTO app.lexical_versions(generation, version_id, n, sum_dl)
           VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING n""",
        (generation, version_id, len(chunks), sum(dl for _, dl, _ in chunks)),
    )
    if not cur.fetchone():
        # Retries may only acknowledge an intact, immutable publication.
        audit.check_version(cur, generation, version_id, tokenize)
        return len(chunks)
    if records:
        from .search import INDEX

        cur.executemany(INDEX, records)
    with cur.copy(
        "COPY app.lexical_chunks (generation, version_id, chunk_id, dl) FROM STDIN"
    ) as copy:
        for key, dl, _ in chunks:
            copy.write_row((generation, version_id, key, dl))
    df = Counter()
    with cur.copy(
        "COPY app.lexical_postings (generation, version_id, chunk_id, term, tf) FROM STDIN"
    ) as copy:
        for key, _, terms in chunks:
            df.update(terms.keys())
            for term, tf in terms.items():
                copy.write_row((generation, version_id, key, term, tf))
    with cur.copy(
        "COPY app.lexical_df (generation, version_id, term, df) FROM STDIN"
    ) as copy:
        for term, count in df.items():
            copy.write_row((generation, version_id, term, count))
    return len(chunks)


def index_version(db, version_id: str, *, rows=None) -> int:
    """Publish the whole canonical version in the same transaction as its chunks."""
    _transaction(db)
    with db.cursor(row_factory=tuple_row) as cur:
        cur.execute(
            "SELECT pg_advisory_xact_lock_shared(18765, 2), current_setting('transaction_isolation')"
        )
        if cur.fetchone()[1] != "read committed":
            raise RuntimeError("lexical publication requires READ COMMITTED")
        generation, analyzer = _active(cur)
        return _write(cur, generation, version_id, analyzer, rows=rows, publish=True)


def _fill_missing(cur, generation, analyzer):
    cur.execute(
        """SELECT DISTINCT c.version_id FROM app.knowledge_chunks c
           WHERE c.text<>'' AND NOT EXISTS (
             SELECT FROM app.lexical_versions v
             WHERE v.generation=%s AND v.version_id=c.version_id)
           ORDER BY c.version_id""",
        (generation,),
    )
    for (version_id,) in cur.fetchall():
        _write(cur, generation, version_id, analyzer)


def _validate(cur, generation, analyzer, *, full):
    # Test both directions. A local evidence ID must never acquire its own statistics.
    cur.execute(
        """WITH bodies AS (
              SELECT version_id, id AS chunk_id FROM app.knowledge_chunks WHERE text<>''
           ), indexed AS (
              SELECT version_id, chunk_id, dl FROM app.lexical_chunks WHERE generation=%s
           ), totals AS (
              SELECT version_id, count(*) AS n, sum(dl) AS sum_dl
              FROM indexed GROUP BY version_id
           ), versions AS (
              SELECT version_id, n, sum_dl FROM app.lexical_versions WHERE generation=%s
           )
           SELECT (SELECT count(*) FROM versions), (SELECT count(*) FROM indexed),
             EXISTS (SELECT FROM bodies b FULL JOIN indexed i USING (version_id, chunk_id)
                     WHERE b.chunk_id IS NULL OR i.chunk_id IS NULL),
             EXISTS (SELECT FROM versions v FULL JOIN totals t USING (version_id)
                     WHERE (v.n,v.sum_dl) IS DISTINCT FROM (t.n,t.sum_dl))""",
        (generation, generation),
    )
    versions, chunks, missing, inconsistent = cur.fetchone()
    if missing or inconsistent:
        raise RuntimeError("invalid lexical coverage or length totals")
    result = {"generation": generation, "versions": versions, "chunks": chunks}
    audit.check_phrase_coverage(cur)
    if full:
        result["empty_chunks"] = audit.check_mappings(cur)
        result.update(_reconstruct(cur, generation, analyzer))
    return result


def _reconstruct(cur, generation, analyzer, *, phrases=True):
    tokenize = _analyzer(analyzer)
    postings = zero = 0
    # A retained inactive generation can legitimately predate later publications.
    # Verify all of its existing versions. Activation also fills the missing ones.
    with cur.connection.cursor(
        name="audit_version_stream", row_factory=tuple_row
    ) as stream:
        stream.execute(
            "SELECT version_id FROM app.lexical_versions WHERE generation=%s ORDER BY version_id",
            (generation,),
        )
        for (version_id,) in stream:
            count, empty = audit.check_version(
                cur, generation, version_id, tokenize, phrases=phrases
            )
            postings += count
            zero += empty
    return {"postings": postings, "zero_term_chunks": zero}


def _permissions(cur, api_user):
    cur.execute(
        """SELECT bool_and(
             has_table_privilege(r.oid, t.name, 'SELECT')
             AND (has_table_privilege(r.oid, t.name, 'INSERT')
                  = (t.name NOT IN ('app.lexical_generations', 'app.lexical_state')))
             AND NOT has_table_privilege(r.oid, t.name, 'UPDATE,DELETE,TRUNCATE,TRIGGER')
             AND NOT has_sequence_privilege(
                 r.oid, 'app.lexical_generations_generation_seq', 'USAGE,UPDATE')
             AND has_table_privilege(r.oid,'ops.site','SELECT')
             AND NOT has_table_privilege(r.oid,'ops.site','INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')
             AND has_table_privilege(r.oid,'app.knowledge_chunks','SELECT')
             AND has_table_privilege(r.oid,'app.knowledge_terms','SELECT')
             AND has_table_privilege(r.oid,'app.knowledge_terms','INSERT')
             AND has_table_privilege(r.oid,'app.knowledge_terms','UPDATE')
             AND has_schema_privilege(r.oid,'app','USAGE')
             AND has_schema_privilege(r.oid,'ops','USAGE')
             AND r.rolcanlogin AND NOT (r.rolsuper OR r.rolcreaterole OR r.rolcreatedb
                                         OR r.rolreplication OR r.rolbypassrls))
           FROM unnest(%(tables)s::text[]) t(name) CROSS JOIN pg_roles r
           WHERE r.rolname=%(role)s""",
        {"role": api_user, "tables": sorted(TABLES)},
    )
    if not cur.fetchone()[0]:
        raise RuntimeError("invalid lexical API grants")


def _backup_grants(cur):
    cur.execute("""SELECT EXISTS (
        SELECT FROM pg_roles r WHERE rolname='great_backup' AND rolcanlogin
        AND NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
        AND NOT EXISTS (
            SELECT FROM pg_namespace n JOIN pg_class c ON c.relnamespace=n.oid
            WHERE n.nspname IN ('app','ops','authn','skill') AND (
               NOT has_schema_privilege(r.oid,n.oid,'USAGE')
               OR CASE WHEN c.relkind IN ('r','p') THEN
                  NOT has_table_privilege(r.oid,c.oid,'SELECT') OR
                  has_table_privilege(r.oid,c.oid,'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')
               WHEN c.relkind='S' THEN
                  NOT has_sequence_privilege(r.oid,c.oid,'SELECT') OR
                  has_sequence_privilege(r.oid,c.oid,'USAGE,UPDATE')
               ELSE FALSE END)))""")
    return cur.fetchone()[0]


def require_grants(cur):
    _permissions(cur, "great_api")
    if not _backup_grants(cur):
        raise RuntimeError("invalid backup grants")


class ProbeCache:
    """Per database context. Failed or interrupted scans never mark a generation ready."""

    def __init__(self):
        self._lock = threading.Lock()
        self._checked = None
        self._backup_check_due = 0.0

    def check(self, identity, scan):
        with self._lock:
            if self._checked != identity:
                scan()
                self._checked = identity
                self._backup_check_due = 0.0

    def warn_backup_drift(self, cur):
        # Report drift independently from API readiness, at most once a minute.
        with self._lock:
            now = monotonic()
            if now >= self._backup_check_due:
                if not _backup_grants(cur):
                    logging.getLogger(__name__).warning("pg_backup_grants_invalid")
                self._backup_check_due = now + 60


def check_lexical(db, api_user: str, checked_generation=None, *, cache=None) -> int:
    """Lightweight schema checks per request. Single flight on cold coverage."""
    with db.cursor(row_factory=tuple_row) as cur:
        _permissions(cur, api_user)
        generation, analyzer = _active(cur)

        def scan():
            _validate(cur, generation, analyzer, full=False)

        if cache is not None:
            cache.check((db.info.dbname, generation, analyzer), scan)
            cache.warn_backup_drift(cur)
        elif generation != checked_generation:
            scan()
        return generation


def _check_archive_jobs(cur):
    # A parsed retry is bound to the original parser descriptor and a local
    # checkpoint. Neither the file inventory nor a PG dump proves replayability.
    # Only gate archive/restore, never normal probes, reindexing or frozen jobs.
    cur.execute("""SELECT error_message FROM app.knowledge_jobs
                   WHERE status IN ('queued','parsing','indexing')
                     AND error_code='ingestion_retry'""")
    for (payload,) in cur:
        try:
            metadata = json.loads(payload)
        except (ValueError, TypeError):
            raise RuntimeError("invalid pending ingestion retry metadata") from None
        if not isinstance(metadata, dict):
            raise RuntimeError("invalid pending ingestion retry metadata")
        if metadata.get("checkpoint") not in (None, ""):
            raise RuntimeError(
                "pending ingestion checkpoint must be settled before archive"
            )


def verify_lexical(db, *, full=True, retained=False) -> dict[str, int]:
    """Reconstruct derived data independently, including positional phrase vectors."""
    with db.cursor(row_factory=tuple_row) as cur:
        if retained:
            _check_archive_jobs(cur)
        generation, analyzer = _active(cur)
        result = _validate(cur, generation, analyzer, full=full)
        if retained:
            cur.execute(
                "SELECT generation,analyzer FROM app.lexical_generations WHERE generation<>%s",
                (generation,),
            )
            for other, profile in cur.fetchall():
                _reconstruct(cur, other, profile, phrases=False)
        return result


def _begin_maintenance(cur):
    cur.execute("SHOW transaction_isolation")
    if cur.fetchone() != ("read committed",):
        raise RuntimeError("lexical backfill requires READ COMMITTED")
    cur.execute("SELECT pg_advisory_xact_lock(18765, 3)")


def _finish(cur, generation, analyzer, *, initial=False):
    # Two separate statements are essential: the catch-up sees commits made while
    # waiting for all earlier publishers. Later publishers read the new state.
    cur.execute("SELECT pg_advisory_xact_lock(18765, 2)")
    target = _new_analyzer() if initial else analyzer
    if target != analyzer:
        # Bootstrap SQL is frozen at pg_0002. Only an entirely empty initial
        # generation can adopt the current analyzer; never relabel old postings.
        cur.execute(
            """UPDATE app.lexical_generations g SET analyzer=%s
               WHERE generation=%s AND NOT EXISTS (
                   SELECT FROM app.lexical_versions v WHERE v.generation=g.generation)
                 AND NOT EXISTS (SELECT FROM app.lexical_generations WHERE generation<>%s)
               RETURNING analyzer""",
            (target, generation, generation),
        )
        if cur.fetchone():
            analyzer = target
    _fill_missing(cur, generation, analyzer)
    if initial:
        audit.rewrite_phrases(cur)
    else:
        require_grants(cur)
    result = _validate(cur, generation, analyzer, full=True)
    cur.execute(
        "UPDATE app.lexical_state SET generation=%s WHERE singleton", (generation,)
    )
    if cur.rowcount != 1:
        raise RuntimeError("missing lexical state")
    return result


def bootstrap_lexical(db):
    """Only migrations can populate a fresh, as-yet ungranted schema."""
    _transaction(db)
    with db.cursor(row_factory=tuple_row) as cur:
        _begin_maintenance(cur)
        generation, analyzer = _active(cur)
        cur.execute("""SELECT (SELECT count(*) FROM app.lexical_generations)=1
                       AND NOT EXISTS (SELECT FROM app.lexical_versions)
                       AND NOT EXISTS (SELECT FROM pg_roles WHERE rolname='great_api'
                          AND has_table_privilege(oid,'app.lexical_state','SELECT'))""")
        if not cur.fetchone()[0]:
            raise RuntimeError("lexical bootstrap requires a new schema")
        return _finish(cur, generation, analyzer, initial=True)


def _retained(cur, generation):
    cur.execute(
        "SELECT analyzer FROM app.lexical_generations WHERE generation=%s FOR NO KEY UPDATE",
        (generation,),
    )
    row = cur.fetchone()
    if not row or row[0] not in COMPATIBLE:
        raise RuntimeError("unknown or incompatible lexical generation")
    return row[0]


def activate_lexical(db, generation: int | None = None) -> dict[str, int]:
    """Recheck deployment grants even when revalidating the current generation."""
    _transaction(db)
    with db.cursor(row_factory=tuple_row) as cur:
        _begin_maintenance(cur)
        require_grants(cur)
        if generation is None:
            generation, analyzer = _active(cur)
        else:
            analyzer = _retained(cur, generation)
        return _finish(cur, generation, analyzer)


def rebuild_phrases(db):
    """Repair only the positional representation of the canonical bodies."""
    _transaction(db)
    with db.cursor(row_factory=tuple_row) as cur:
        _begin_maintenance(cur)
        require_grants(cur)
        cur.execute("SELECT pg_advisory_xact_lock(18765, 2)")
        generation, _ = _active(cur)
        return {"generation": generation, "phrases": audit.rewrite_phrases(cur)}


def prune_lexical(db, rollback: int):
    """Explicitly retain only the current and a named, fully checked fallback."""
    _transaction(db)
    with db.cursor(row_factory=tuple_row) as cur:
        _begin_maintenance(cur)
        require_grants(cur)
        cur.execute("SELECT pg_advisory_xact_lock(18765, 2)")
        generation, analyzer = _active(cur)
        if generation == rollback:
            raise RuntimeError("a distinct rollback generation is required")
        previous = _retained(cur, rollback)
        _validate(cur, generation, analyzer, full=True)
        _fill_missing(cur, rollback, previous)
        _validate(cur, rollback, previous, full=True)
        cur.execute(
            "DELETE FROM app.lexical_generations WHERE generation NOT IN (%s,%s)",
            (generation, rollback),
        )
        return {"generation": generation, "rollback": rollback, "retired": cur.rowcount}


def rebuild_lexical(db) -> dict[str, int]:
    """Backfill independently of E5, then atomically switch the active generation."""
    _transaction(db)
    with db.cursor(row_factory=tuple_row) as cur:
        _begin_maintenance(cur)
        require_grants(cur)
        analyzer = _new_analyzer()
        cur.execute(
            "INSERT INTO app.lexical_generations(analyzer) VALUES (%s) RETURNING generation",
            (analyzer,),
        )
        generation = cur.fetchone()[0]
        _fill_missing(cur, generation, analyzer)
        return _finish(cur, generation, analyzer)
