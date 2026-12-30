"""Read-only reconstruction using the stored analyzer and canonical chunk bodies."""

from collections import Counter
from itertools import islice

from .lexical_terms import tokens


def phrase_record(key, body_tokens, heading_tokens):
    exact, words, pairs = body_tokens
    return key, exact, " ".join(heading_tokens), words, pairs


def check_mappings(cur):
    """Check the two directions of each local ordinal-to-parent binding."""
    cur.execute("""WITH counts AS (
            SELECT version_id,count(*) n,count(*) FILTER (WHERE text<>'') AS populated
            FROM app.knowledge_chunks GROUP BY version_id
        )
        SELECT EXISTS (
            SELECT FROM app.knowledge_chunks c
            JOIN app.knowledge_versions v ON v.id=c.version_id
            WHERE c.document_id<>v.document_id
        ) OR EXISTS (
            SELECT FROM counts c LEFT JOIN app.knowledge_artifact_bindings ab
                ON ab.version_id=c.version_id
            WHERE c.populated=0 AND ab.version_id IS NULL
        ) OR EXISTS (
            SELECT FROM app.knowledge_artifacts a
            LEFT JOIN counts src ON src.version_id=a.chunk_version_id
            LEFT JOIN app.knowledge_artifact_bindings ab
                ON ab.version_id=a.chunk_version_id AND ab.artifact_id=a.id
            WHERE ab.version_id IS NULL OR src.n IS DISTINCT FROM a.chunk_count
                OR src.populated<>src.n
        ) OR EXISTS (
            SELECT FROM app.knowledge_artifact_bindings ab
            JOIN app.knowledge_artifacts a ON a.id=ab.artifact_id
            JOIN app.knowledge_versions v ON v.id=ab.version_id
            JOIN app.knowledge_documents d ON d.id=v.document_id
            LEFT JOIN counts c ON c.version_id=ab.version_id
            WHERE c.n IS DISTINCT FROM a.chunk_count OR d.blob_id<>a.blob_id
        ) OR EXISTS (
            SELECT FROM app.knowledge_artifact_bindings ab
            JOIN app.knowledge_artifacts a ON a.id=ab.artifact_id
            JOIN app.knowledge_chunks c ON c.version_id=ab.version_id
            LEFT JOIN app.knowledge_chunks src
                ON src.version_id=a.chunk_version_id AND src.ordinal=c.ordinal
            WHERE ab.version_id<>a.chunk_version_id AND (src.id IS NULL OR c.text<>'')
        ), (SELECT count(*) FROM app.knowledge_chunks WHERE text='')""")
    invalid, empty = cur.fetchone()
    if invalid:
        raise RuntimeError("invalid local evidence mapping")
    return empty


def check_phrase_coverage(cur):
    cur.execute("""SELECT EXISTS (
        SELECT FROM app.knowledge_terms t FULL JOIN app.knowledge_chunks c ON c.id=t.chunk_id
        WHERE (t.chunk_id IS NOT NULL AND (t.generation<>1 OR c.text=''))
           OR (c.text<>'' AND t.chunk_id IS NULL))""")
    if cur.fetchone()[0]:
        raise RuntimeError("invalid lexical phrase coverage")


def _check_phrases(cur, records):
    # Let PostgreSQL compare the weighted positional vectors, including positions
    # and empty vectors. Never cast them through a lossy Python tokenizer.
    cur.execute(
        """WITH expected AS (
             SELECT id, setweight(to_tsvector('simple',a),'A') ||
                        setweight(to_tsvector('simple',b),'B') ||
                        setweight(to_tsvector('simple',c),'C') ||
                        setweight(to_tsvector('simple',d),'D') AS terms
             FROM unnest(%s::text[],%s::text[],%s::text[],%s::text[],%s::text[])
                  AS p(id,a,b,c,d)
           )
           SELECT 1 FROM expected e LEFT JOIN app.knowledge_terms t
           ON t.generation=1 AND t.chunk_id=e.id
           WHERE t.terms IS DISTINCT FROM e.terms LIMIT 1""",
        tuple(map(list, zip(*records))),
    )
    if cur.fetchone() is not None:
        raise RuntimeError("invalid lexical phrase record")


def check_version(cur, generation, version_id, tokenize, *, phrases=True):
    """Bound reconstruction to a chunk batch plus the current version's DF map."""
    df = Counter()
    n = total = zero = postings = 0
    key = generation, version_id
    last = None
    while True:
        cur.execute(
            """SELECT c.id,c.ordinal,c.text,c.section,l.dl
               FROM app.knowledge_chunks c LEFT JOIN app.lexical_chunks l
                 ON l.chunk_id=c.id AND l.version_id=c.version_id AND l.generation=%s
               WHERE c.version_id=%s AND c.text<>'' AND (%s::bigint IS NULL OR c.ordinal>%s)
               ORDER BY c.ordinal LIMIT 96""",
            (*key, last, last),
        )
        rows = cur.fetchall()
        if not rows:
            break
        last = rows[-1][1]
        expected = {}
        records = []
        for chunk, _, body, section, stored_dl in rows:
            # Independent from the publication fast path and its precomputed tokens.
            dl, terms = tokenize(body, section)
            if stored_dl != dl:
                raise RuntimeError("invalid lexical document length")
            n += 1
            total += dl
            zero += not terms
            postings += len(terms)
            expected[chunk] = terms
            df.update(terms.keys())
            if phrases:
                records.append(phrase_record(chunk, tokens(body), tokens(section)))
        if records:
            _check_phrases(cur, records)
        cur.execute(
            """SELECT chunk_id,term,tf FROM app.lexical_postings
               WHERE generation=%s AND version_id=%s AND chunk_id=ANY(%s)""",
            (*key, list(expected)),
        )
        for chunk, term, tf in cur:
            if expected[chunk].pop(term, None) != tf:
                raise RuntimeError("invalid lexical posting or term frequency")
        if any(expected.values()):
            raise RuntimeError("missing lexical postings")
    cur.execute(
        """SELECT n,sum_dl,(SELECT count(*) FROM app.lexical_chunks
                WHERE generation=%s AND version_id=%s)
           FROM app.lexical_versions WHERE generation=%s AND version_id=%s""",
        (*key, *key),
    )
    if not n or cur.fetchone() != (n, total, n):
        raise RuntimeError("invalid lexical version totals")
    cur.execute(
        "SELECT term,df FROM app.lexical_df WHERE generation=%s AND version_id=%s", key
    )
    for term, frequency in cur:
        if df.pop(term, None) != frequency:
            raise RuntimeError("invalid lexical document frequencies")
    if df:
        raise RuntimeError("missing lexical document frequencies")
    return postings, zero


def rewrite_phrases(cur):
    """Rebuild the shared generation-1 positional vectors without an E5 model."""
    from .search import INDEX, index_record

    check_mappings(cur)
    cur.execute("DELETE FROM app.knowledge_terms")
    count = 0
    with cur.connection.cursor(
        name="phrase_body_stream", row_factory=cur.row_factory
    ) as stream:
        stream.execute("""SELECT id,text,section FROM app.knowledge_chunks
                          WHERE text<>'' ORDER BY version_id,ordinal""")
        while batch := list(islice(stream, 256)):
            cur.executemany(
                INDEX,
                [index_record(dict(id=k, text=t, section=s)) for k, t, s in batch],
            )
            _check_phrases(
                cur, [phrase_record(k, tokens(t), tokens(s)) for k, t, s in batch]
            )
            count += len(batch)
    check_phrase_coverage(cur)
    return count
