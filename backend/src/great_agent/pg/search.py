"""Shared body, local evidence. Rank only inside the revalidated version set."""

import asyncio
import hashlib
import json
import math
import re
import unicodedata

import psycopg
from psycopg.rows import dict_row
from sqlalchemy import text

from .lexical_terms import (
    _DOMAIN_PHRASES,
    _FUNCTION_WORDS,
    _FAMILIES,
    normalize,
    query_weights,
    tokens,
)
from .migrate import require


def vector(values):
    require(
        len(values) == 384
        and all(map(math.isfinite, values))
        and math.hypot(*values) > 0,
        "embedding",
    )
    return json.dumps(values, allow_nan=False)


INDEX = """INSERT INTO app.knowledge_terms VALUES (1,%s,
    setweight(to_tsvector('simple',%s),'A') || setweight(to_tsvector('simple',%s),'B') ||
    setweight(to_tsvector('simple',%s),'C') || setweight(to_tsvector('simple',%s),'D'))
    ON CONFLICT (generation,chunk_id) DO UPDATE SET terms=excluded.terms"""


def index_record(chunk):
    exact, words, pairs = tokens(chunk["text"])
    return chunk["id"], exact, " ".join(tokens(chunk["section"])), words, pairs


def rebuild(model, database, site, batch):
    def connect():
        db = psycopg.connect(row_factory=dict_row)
        require(db.info.dbname == database, "wrong database")
        require(
            db.execute(
                "SELECT 1 FROM ops.site WHERE site=%s AND batch=%s AND NOT writable FOR SHARE",
                (site, batch),
            ).fetchone(),
            "site unavailable",
        )
        return db

    with connect() as db:
        chunks = {
            r["id"]: r
            for r in db.execute("SELECT * FROM app.knowledge_chunks WHERE text<>''")
        }
        generations = list(
            db.execute(
                "SELECT * FROM app.knowledge_index_generations WHERE status='ready'"
            )
        )
        segments = list(
            db.execute("SELECT * FROM app.knowledge_index_segments ORDER BY ordinal")
        )
    total = 0
    for g in generations:
        require(
            (
                g["dimensions"],
                g["embedding_fingerprint"],
                g["tokenizer_fingerprint"],
                g["config_fingerprint"],
            )
            == (
                384,
                model.fingerprint,
                model.tokenizer_fingerprint,
                model.config_fingerprint,
            ),
            "fingerprint",
        )
        group = [s for s in segments if s["generation_id"] == g["id"]]
        require(len(group) == g["point_count"] > 0, "count")
        expected = {k for k, c in chunks.items() if c["version_id"] == g["version_id"]}
        seen, vectors = set(), []
        for s in group:
            parent = s["parent_chunk_id"]
            require(
                parent in expected and (parent, s["ordinal"]) not in seen, "coverage"
            )
            seen.add((parent, s["ordinal"]))
            (span,) = json.loads(s["source_spans_json"])
            lo, hi = span["start"], span["end"]
            body = chunks[parent]["text"]
            require(
                span["chunk_id"] == parent
                and span["offset_unit"] == "unicode_codepoint"
                and 0 <= lo < hi <= len(body)
                and body[lo:hi] == s["embedding_text"],
                "spans",
            )
            require(
                hashlib.sha256(("passage: " + body[lo:hi]).encode()).hexdigest()
                == s["embedding_text_hash"],
                "hash",
            )
            vectors.append((s["id"], vector(model.embed_passage(body[lo:hi]))))
        require({k for k, _ in seen} == expected, "missing parents")
        with connect() as db, db.cursor() as cur:
            cur.executemany(
                """INSERT INTO app.knowledge_segment_vectors VALUES (%s,%s::public.vector)
                ON CONFLICT (segment_id) DO UPDATE SET embedding=excluded.embedding""",
                vectors,
            )
            cur.execute(
                """INSERT INTO app.knowledge_publications(version_id,generation_id) VALUES (%s,%s)
                ON CONFLICT (version_id) DO UPDATE SET generation_id=excluded.generation_id,published_at=now()""",
                (g["version_id"], g["id"]),
            )
        total += len(vectors)
    return {"published": len(generations), "vectors": total, "lexical": len(chunks)}


SCOPE = """ FROM app.knowledge_documents d
    JOIN app.knowledge_versions v ON v.document_id=d.id
    JOIN app.knowledge_base_access acl ON acl.base_id=d.base_id
    LEFT JOIN app.knowledge_artifact_bindings ab ON ab.version_id=v.id
    LEFT JOIN app.knowledge_artifacts a ON a.id=ab.artifact_id """
FILTER = """ WHERE d.base_id=:base AND d.enabled AND v.status IN ('ready','completed_with_warnings')
 AND (acl.owner=:actor OR (acl.visibility='shared' AND acl.publication_status='published')
 OR (:managed AND acl.visibility='shared') OR :internal)
 AND ((:active AND d.active_version_id=v.id) OR (NOT :active AND v.id=ANY(:versions)))
 AND d.id=ANY(:docs) """
PUBLISHED = """ JOIN app.knowledge_publications p ON p.version_id=coalesce(a.chunk_version_id,v.id)
 JOIN app.knowledge_index_generations g ON g.id=p.generation_id AND g.version_id=p.version_id
 AND g.status='ready' AND g.embedding_fingerprint=:fp AND g.tokenizer_fingerprint=:tk AND g.config_fingerprint=:cfg """


def scope(base, docs, versions=None):
    from great_agent.knowledge.access import admin_role, principal

    actor = principal.get()
    return dict(
        base=str(base),
        actor=actor or "",
        internal=actor is None,
        managed=admin_role.get(),
        active=versions is None,
        versions=versions or [],
        docs=docs,
    )


def query_parts(query, expanded=None):
    """Only lexer-produced tokens enter tsquery. Keep multiword aliases as phrases."""
    if expanded is None:
        from great_agent.db.knowledge_repository import _lexical_terms

        expanded = _lexical_terms(query)
    exact, words, pairs = tokens(query)
    terms = dict.fromkeys((exact + " " + words + " " + pairs).split())
    if len(terms) > 1:
        terms = {word: None for word in terms if word not in _FUNCTION_WORDS} or terms
    domain = [
        term
        for key, aliases in _DOMAIN_PHRASES.items()
        if key in query
        for term in aliases
    ]
    for alias in (*expanded, *domain):
        if (
            alias.casefold() in query.casefold()
            and " " not in alias
            and "-" not in alias
        ):
            continue
        ids, parts, chinese = tokens(alias)
        terms.update(dict.fromkeys(ids.split()))
        for phrase in (parts, chinese):
            if phrase:
                terms["(" + " <-> ".join(phrase.split()) + ")"] = None
    # Short CJK queries cannot be served by the bigram index. Keep the fallback
    # inside the exact same ACL and fixed-version predicate, without a rebuild.
    singles = list(
        dict.fromkeys(
            re.findall(
                r"(?<![\u3400-\u9fff])[\u3400-\u9fff](?![\u3400-\u9fff])",
                unicodedata.normalize("NFKC", query),
            )
        )
    )[:4]
    return " | ".join(list(terms)[:128]), singles


# All supported filters select entire immutable versions. Deduplicate canonical
# bodies before aggregating N and df. A local evidence ID is never a posting ID.
_VISIBLE = (
    """WITH visible AS MATERIALIZED (
    SELECT DISTINCT ON (coalesce(a.chunk_version_id,v.id))
           coalesce(a.chunk_version_id,v.id) AS version_id,
           v.id AS local_version,d.id AS local_document """
    + SCOPE
    + FILTER
    + """ ORDER BY coalesce(a.chunk_version_id,v.id),v.id
) """
)
_LEXICAL_SCOPE = _VISIBLE + (
    """
, active AS MATERIALIZED (
    SELECT coalesce(CAST(:generation AS bigint),generation) AS generation
    FROM app.lexical_state WHERE singleton
), selected AS MATERIALIZED (
    SELECT v.* FROM app.lexical_versions v JOIN active USING(generation)
    WHERE v.version_id IN (SELECT version_id FROM visible)
), corpus AS MATERIALIZED (
    SELECT sum(n)::float8 AS n, sum(sum_dl)::float8 / nullif(sum(n),0) AS avgdl
    FROM selected
), df AS MATERIALIZED (
    SELECT d.term,sum(d.df)::float8 AS df FROM app.lexical_df d
    JOIN selected USING(generation,version_id)
    WHERE d.term=ANY(CAST(:terms AS text[])) GROUP BY d.term
), requested AS MATERIALIZED (
    SELECT term COLLATE "C" term, family COLLATE "C" family, w, required
    FROM unnest(CAST(:terms AS text[]),CAST(:families AS text[]),
                CAST(:weights AS float8[]),CAST(:required AS bool[]))
      AS q(term,family,w,required)
), weights AS MATERIALIZED (
    SELECT q.term,q.family,q.w*ln((n+1)/(coalesce(df.df,0)+0.5)) AS weight
    FROM requested q LEFT JOIN df ON df.term=q.term CROSS JOIN corpus
    WHERE df.df IS NOT NULL OR q.required
)
"""
)

# Only lexer output enters positional queries. GIN and literal single-character
# lookups obey the same version, authorization and generation constraints.
_EXTRA = """
, positional AS MATERIALIZED (
    SELECT k.chunk_id,part COLLATE "C" AS term, family COLLATE "C" AS family
    FROM unnest(CAST(:phrases AS text[]), CAST(:phrase_groups AS text[])) AS q(part,family)
    JOIN app.knowledge_terms k ON k.generation=1
        AND k.terms @@ to_tsquery('simple',q.part)
    JOIN app.knowledge_chunks body ON body.id=k.chunk_id
    JOIN selected v ON v.version_id=body.version_id AND body.text<>''
    UNION ALL
    SELECT body.id, ch COLLATE "C", ch COLLATE "C" FROM unnest(CAST(:singles AS text[])) AS q(ch)
    CROSS JOIN selected v JOIN app.knowledge_chunks body USING(version_id)
    WHERE body.text<>'' AND (strpos(body.text,ch)>0 OR strpos(body.section,ch)>0)
), positional_weights AS MATERIALIZED (
    SELECT term,family,0.25*ln((n+1)/(freq+0.5)) AS weight
    FROM (SELECT term,family,count(*)::float8 freq FROM positional GROUP BY term,family) f
    CROSS JOIN corpus
)
"""
_HITS = """
, hits AS (
    SELECT p.chunk_id,p.tf,w.family,w.weight
    FROM app.lexical_postings p JOIN weights w ON p.term=w.term
    JOIN selected USING(generation,version_id)
    WHERE p.term=ANY(CAST(:terms AS text[]))
    UNION ALL
    SELECT chunk_id,1,family,weight FROM positional JOIN positional_weights USING(term,family)
)
"""
_LEXICAL_ORDER = """
, contributions AS (
    SELECT h.chunk_id,h.family,max(h.weight*h.tf*2.2 /
        (h.tf+1.2*(0.25+0.75*l.dl/c.avgdl))) AS contribution
    FROM hits h JOIN app.lexical_chunks l USING(chunk_id)
    JOIN active USING(generation) CROSS JOIN corpus c
    GROUP BY h.chunk_id,h.family
), ranked AS (
    SELECT chunk_id,sum(contribution) score FROM contributions GROUP BY chunk_id
), best AS MATERIALIZED (
   SELECT body.ordinal,body.version_id,body.id,r.score
   FROM ranked r JOIN app.knowledge_chunks body ON body.id=r.chunk_id
   ORDER BY r.score DESC,body.ordinal,body.id LIMIT :lim
)
SELECT c.id,b.score,(SELECT generation FROM active)
FROM best b JOIN visible v USING(version_id)
JOIN app.knowledge_chunks c ON c.version_id=v.local_version
    AND c.document_id=v.local_document AND c.ordinal=b.ordinal
ORDER BY b.score DESC,b.ordinal,b.id
"""


def _lexical_params(base, docs, versions, query, expanded=None):
    value = normalize(query).strip()
    if expanded is not None and value != query.casefold().strip():
        expanded = None
    weights = query_weights(value, expanded)
    expression, singles = query_parts(value, expanded)
    phrases = [p for p in expression.split(" | ") if "<->" in p][:32]
    # Missing identifiers must still count against coverage. A translation
    # absent from this corpus, on the other hand, is not an extra constraint.
    return dict(
        scope(base, docs, versions),
        terms=list(weights),
        families=[_FAMILIES.get(t, t) for t in weights],
        weights=list(weights.values()),
        required=[
            bool(re.fullmatch(r"(?=[a-z0-9]*[0-9])[a-z][a-z0-9]+", t))
            or t.startswith(("duration_", "range_"))
            for t in weights
        ],
        phrases=phrases,
        phrase_groups=[_FAMILIES.get(p, p) for p in phrases],
        singles=[
            ch
            for ch in singles
            if ch not in "的与和是了在及对中有为将从到或后前其用能上"
        ],
        generation=None,
    )


def lexical(
    session,
    base,
    query,
    limit,
    docs=None,
    versions=None,
    *,
    expanded=None,
    return_generation=False,
):
    empty = ([], None) if return_generation else []
    if docs is None:
        docs = list(
            session.scalars(
                text("SELECT id FROM app.knowledge_documents WHERE base_id=:b"),
                {"b": str(base)},
            )
        )
    if not docs:
        return empty
    value = normalize(query).strip(" \t\n?!.,。！？、")
    if re.fullmatch(r"[\u3400-\u9fff]", value):
        # The bigram index cannot match one character. Bound the fallback
        # by the same ACL, snapshot and canonical mapping as multi-term queries.
        rows = list(
            session.execute(
                text(
                    _VISIBLE
                    + """
            SELECT c.id,((strpos(body.text,:ch)>0)::int+
                2*(strpos(body.section,:ch)>0)::int)::float8 AS score
            FROM visible v JOIN app.knowledge_chunks body USING(version_id)
            JOIN app.knowledge_chunks c ON c.version_id=v.local_version
                AND c.document_id=v.local_document AND c.ordinal=body.ordinal
            WHERE strpos(body.text,:ch)>0 OR strpos(body.section,:ch)>0
            ORDER BY score DESC,c.ordinal,body.id LIMIT :lim"""
                ),
                dict(scope(base, docs, versions), ch=value, lim=limit),
            )
        )
        return (rows, None) if return_generation else rows
    args = _lexical_params(base, docs, versions, query, expanded)
    if not (args["terms"] or args["phrases"] or args["singles"]):
        return empty
    args["lim"] = limit
    rows = session.execute(
        text(_LEXICAL_SCOPE + _EXTRA + _HITS + _LEXICAL_ORDER), args
    ).all()
    matches = [(identifier, score) for identifier, score, _ in rows]
    return (matches, rows[0][2] if rows else None) if return_generation else matches


def lexical_coverage(
    session, base, query, chunk_ids, docs, versions, *, generation=None
):
    """Count each concept once and penalize missing explicit identifiers."""
    args = _lexical_params(base, docs, versions, query)
    if not chunk_ids or not (args["terms"] or args["phrases"]):
        return {}
    args.update(ids=chunk_ids, generation=generation)
    return dict(
        session.execute(
            text(
                _LEXICAL_SCOPE
                + _EXTRA
                + """
        , parents AS MATERIALIZED (
            SELECT c.id local_id,body.id chunk_id,v.version_id
            FROM visible v JOIN app.knowledge_chunks c ON c.version_id=v.local_version
                AND c.document_id=v.local_document AND c.id=ANY(:ids)
            JOIN app.knowledge_chunks body ON body.version_id=v.version_id
                AND body.ordinal=c.ordinal
        ), evidence AS (
            SELECT v.local_id,w.family,w.weight
            FROM parents v JOIN app.lexical_postings p USING(chunk_id,version_id)
            JOIN active USING(generation) JOIN weights w ON w.term=p.term
            WHERE p.term=ANY(CAST(:terms AS text[]))
            UNION ALL
            SELECT v.local_id,w.family,w.weight FROM parents v
            JOIN positional USING(chunk_id) JOIN positional_weights w USING(term,family)
        ), possible AS (
            SELECT family,max(weight) weight FROM (
              SELECT family,weight FROM weights UNION ALL
              SELECT family,weight FROM positional_weights
            ) candidates GROUP BY family
        )
        SELECT local_id,least(1.0,sum(matched)/(SELECT sum(weight) FROM possible))
        FROM (SELECT local_id,family,max(weight) matched FROM evidence
              GROUP BY local_id,family) matches GROUP BY local_id
    """
            ),
            args,
        ).all()
    )


class PgVectorIndex:
    def __init__(self, repository, embedding):
        self.repository, self.embedding = repository, embedding
        self.closed = False
        self._task = None
        self._warming = False

    def start(self):
        if self.closed:
            raise RuntimeError("index closed")

        if self._task is None:
            self._warming = callable(getattr(self.embedding, "warmup", None))
            self._task = asyncio.create_task(self._loop(), name="pg-semantic-index")

    def _pending(self):
        with self.repository.sessions() as session:
            return session.scalar(
                text("""
                SELECT coalesce(a.chunk_version_id,v.id) AS body
                FROM app.knowledge_documents d
                JOIN app.knowledge_base_access acl ON acl.base_id=d.base_id
                JOIN app.knowledge_versions v ON v.id=d.active_version_id AND v.document_id=d.id
                LEFT JOIN app.knowledge_artifact_bindings b ON b.version_id=v.id
                LEFT JOIN app.knowledge_artifacts a ON a.id=b.artifact_id
                LEFT JOIN app.knowledge_publications p ON p.version_id=coalesce(a.chunk_version_id,v.id)
                LEFT JOIN app.knowledge_index_generations g ON g.id=p.generation_id AND g.status='ready'
                    AND g.embedding_fingerprint=:fp AND g.tokenizer_fingerprint=:tk
                    AND g.config_fingerprint=:cfg AND g.dimensions=384
                WHERE d.enabled AND v.status IN ('ready','completed_with_warnings') AND g.id IS NULL
                    AND EXISTS(SELECT 1 FROM app.knowledge_chunks c
                        WHERE c.version_id=coalesce(a.chunk_version_id,v.id) AND c.text<>'')
                ORDER BY body LIMIT 1"""),
                dict(
                    fp=self.embedding.fingerprint,
                    tk=self.embedding.tokenizer_fingerprint,
                    cfg=self.embedding.config_fingerprint,
                ),
            )

    async def _loop(self):
        import logging

        if self._warming:
            # Verify and load once, off the event loop and outside any DB session.
            try:
                await asyncio.to_thread(self.embedding.warmup)
            except Exception as error:
                logging.getLogger(__name__).warning(
                    "pg_embedding_warmup_failed reason=%s", type(error).__name__
                )
            finally:
                self._warming = False
        while not self.closed:
            try:
                version = await asyncio.to_thread(self._pending)
                if version:
                    await self.build(version)
                    continue
                await asyncio.sleep(5)
            except Exception as error:
                logging.getLogger(__name__).warning(
                    "pg_index_unavailable reason=%s", type(error).__name__
                )
                await asyncio.sleep(30)

    async def build(self, version):
        """Only publish a complete generation. Inference never occupies a pool slot."""
        from uuid import uuid4

        def parents():
            with self.repository.sessions() as session:
                previous = session.scalar(
                    text(
                        "SELECT generation_id FROM app.knowledge_publications WHERE version_id=:v"
                    ),
                    dict(v=version),
                )
                return previous, session.execute(
                    text("""SELECT id,text FROM app.knowledge_chunks
                   WHERE version_id=:v AND text<>'' ORDER BY ordinal,id"""),
                    {"v": version},
                ).all()

        previous, rows = await asyncio.to_thread(parents)
        generation = str(uuid4())
        entries = []
        for parent, body in rows:
            offset = 0
            for ordinal, span in enumerate(
                await asyncio.to_thread(self.embedding.split_passage, body)
            ):
                require(
                    span["start"] == offset and offset < span["end"] <= len(body),
                    "passage offsets",
                )
                value = body[offset : span["end"]]
                offset = span["end"]
                await asyncio.sleep(0)
                encoded = await asyncio.to_thread(self.embedding.embed_passage, value)
                entries.append(
                    dict(
                        id=str(uuid4()),
                        generation_id=generation,
                        parent_chunk_id=parent,
                        ordinal=ordinal,
                        source_spans_json=json.dumps([dict(span, chunk_id=parent)]),
                        embedding_text_hash=hashlib.sha256(
                            ("passage: " + value).encode()
                        ).hexdigest(),
                        embedding_text=value,
                        vec=vector(encoded),
                    )
                )
            require(offset == len(body), "passage coverage")
        require(entries and not self.closed, "cancelled or no passages")

        def publish():
            from .runtime import lock

            with self.repository.sessions.begin() as session:
                # Staged rows stay invisible until commit. No global writer lock
                # during vector inserts. A failure rolls back even the staging rows.
                session.execute(
                    text("""INSERT INTO app.knowledge_index_generations
                    (id,version_id,embedding_fingerprint,tokenizer_fingerprint,config_fingerprint,status,dimensions,
                     point_count,created_at) VALUES (:g,:v,:fp,:tk,:cfg,'ready',384,:n,now())"""),
                    dict(
                        g=generation,
                        v=version,
                        fp=self.embedding.fingerprint,
                        tk=self.embedding.tokenizer_fingerprint,
                        cfg=self.embedding.config_fingerprint,
                        n=len(entries),
                    ),
                )
                session.execute(
                    text("""INSERT INTO app.knowledge_index_segments
                    (id,generation_id,parent_chunk_id,ordinal,source_spans_json,embedding_text_hash,embedding_text)
                    VALUES (:id,:generation_id,:parent_chunk_id,:ordinal,:source_spans_json,:embedding_text_hash,:embedding_text)"""),
                    entries,
                )
                session.execute(
                    text("""INSERT INTO app.knowledge_segment_vectors(segment_id,embedding)
                    VALUES (:id,CAST(:vec AS public.vector))"""),
                    entries,
                )
                lock(session, version_id=version)
                current = session.execute(
                    text("""SELECT id,text FROM app.knowledge_chunks
                    WHERE version_id=:v AND text<>'' ORDER BY ordinal,id"""),
                    {"v": version},
                ).all()
                require(rows == current and not self.closed, "generation changed")
                live = session.scalar(
                    text(
                        "SELECT generation_id FROM app.knowledge_publications WHERE version_id=:v"
                    ),
                    dict(v=version),
                )
                require(previous == live, "superseded publication")
                session.execute(
                    text("""INSERT INTO app.knowledge_publications(version_id,generation_id) VALUES (:v,:g)
                    ON CONFLICT (version_id) DO UPDATE SET generation_id=excluded.generation_id,published_at=now()"""),
                    dict(v=version, g=generation),
                )

        await asyncio.to_thread(publish)
        return generation

    async def close(self):
        self.closed = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        await asyncio.to_thread(self.embedding.close)

    async def search_with_coverage(self, snapshot, query, limit=20):
        if self.closed:
            raise RuntimeError("index closed")
        await asyncio.to_thread(self.repository.revalidate_snapshot, snapshot)
        if self._warming and snapshot.get("analysis_depth") == "quick":
            count = len(snapshot["document_versions"])
            return [], dict(
                document_count=count,
                ready_count=0,
                searched_count=0,
                pending_count=count,
                failed_count=0,
                reason="model_loading",
            )
        q = vector(await asyncio.to_thread(self.embedding.embed_query, query))
        return await asyncio.to_thread(self.query, snapshot, q, limit)

    def query(self, snapshot, q, limit):
        sources = snapshot["document_versions"]
        args = scope(
            snapshot["base_id"],
            [s["document_id"] for s in sources],
            [s["version_id"] for s in sources],
        )
        args.update(
            q=q,
            lim=limit,
            fp=self.embedding.fingerprint,
            tk=self.embedding.tokenizer_fingerprint,
            cfg=self.embedding.config_fingerprint,
        )
        with self.repository.sessions() as session:
            self.repository._revalidate(session, snapshot)
            population = session.execute(
                text(
                    """
                    SELECT count(*), coalesce(sum(vectors),0)::bigint,
                           count(*) FILTER (WHERE usable > 0), coalesce(sum(actual),0)::bigint,
                           coalesce(sum(mapped),0)::bigint,coalesce(sum(expected),0)::bigint,
                           bool_or(actual<>expected) FROM (
                    SELECT v.id,g.point_count AS expected,count(s.id) AS actual,
                           count(c.id) AS mapped,count(e.segment_id) AS vectors,
                           count(c.id) FILTER (WHERE e.segment_id IS NOT NULL) AS usable
                """
                    + SCOPE
                    + PUBLISHED
                    + """
                    LEFT JOIN app.knowledge_index_segments s ON s.generation_id=g.id
                    LEFT JOIN app.knowledge_segment_vectors e ON e.segment_id=s.id
                    LEFT JOIN app.knowledge_chunks body
                      ON body.id=s.parent_chunk_id AND body.version_id=p.version_id
                    LEFT JOIN app.knowledge_chunks c ON c.version_id=v.id
                      AND c.document_id=d.id AND c.ordinal=body.ordinal
                """
                    + FILTER
                    + " GROUP BY v.id, g.point_count) counts"
                ),
                args,
            ).one()
            published, vectors, n, segments, mapped, expected, inconsistent = population
            # Exact PG search already visits the authorized segments. Rank the
            # best valid segment per parent before applying the parent limit.
            hits = session.execute(
                text(
                    """WITH visible AS MATERIALIZED (
                        SELECT DISTINCT ON (p.version_id) p.version_id AS body_version,
                               g.id AS generation_id,v.id AS version_id,d.id AS document_id """
                    + SCOPE
                    + PUBLISHED
                    + FILTER
                    + """ ORDER BY p.version_id,v.id
                    ), ranked AS (
                        SELECT s.id segment_id, v.*,s.source_spans_json,c.id AS parent_chunk_id,
                               s.parent_chunk_id canonical,
                               e.embedding <=> CAST(:q AS public.vector) AS distance,
                               row_number() OVER (PARTITION BY c.id
                                   ORDER BY e.embedding <=> CAST(:q AS public.vector),s.id) AS pos
                        FROM visible v JOIN app.knowledge_index_segments s
                          ON s.generation_id=v.generation_id
                        JOIN app.knowledge_segment_vectors e ON e.segment_id=s.id
                        JOIN app.knowledge_chunks body
                          ON body.id=s.parent_chunk_id AND body.version_id=v.body_version
                        JOIN app.knowledge_chunks c ON c.version_id=v.version_id
                          AND c.document_id=v.document_id AND c.ordinal=body.ordinal
                    )
                    SELECT segment_id,generation_id,parent_chunk_id,version_id,
                           document_id,source_spans_json,canonical,1-distance AS score
                    FROM ranked WHERE pos=1 ORDER BY distance,segment_id LIMIT :lim"""
                ),
                args,
            ).mappings()
            result = []
            for row in hits:
                item = dict(row)
                spans = json.loads(item.pop("source_spans_json"))
                canonical = item.pop("canonical")
                require(
                    all(s["chunk_id"] == canonical for s in spans), "mismatched span"
                )
                item["source_spans"] = [
                    dict(s, chunk_id=item["parent_chunk_id"]) for s in spans
                ]
                item["embedding_fingerprint"] = self.embedding.fingerprint
                result.append(item)
            self.repository._revalidate(session, snapshot)
        coverage = dict(
            document_count=len(sources),
            published_count=published,
            vector_count=vectors,
            expected_segment_count=expected,
            mapped_segment_count=mapped,
            segment_count=segments,
            parent_count=len(result),
            ready_count=n,
            searched_count=n,
            pending_count=len(sources) - n,
            failed_count=0,
        )
        if mapped < segments:
            coverage["reason"] = "mapping_missing"
        elif inconsistent or n < published or vectors < segments:
            coverage["reason"] = "vectors_missing"
        elif n < len(sources):
            coverage["reason"] = "index_building"
        return result, coverage
