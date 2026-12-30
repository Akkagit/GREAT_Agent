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

from .migrate import require


def tokens(value):
    value = unicodedata.normalize("NFKC", value or "").lower()
    words, terms, pairs = [], [], []
    for word in re.findall(r"[a-z0-9]+(?:[-‐‑–][a-z0-9]+)*|[\u3400-\u9fff]+", value):
        if "\u3400" <= word[0] <= "\u9fff":
            pairs.extend(word[i : i + 2] for i in range(min(len(word) - 1, 1024)))
        else:
            parts = re.split("[-‐‑–]", word)
            words.extend(parts)
            if len(parts) > 1 or any(c.isdigit() for c in word):
                terms.append("".join(parts))
    return [" ".join(group[:2048]) for group in (terms, words, pairs)]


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
        with db.cursor() as cur:
            cur.executemany(INDEX, [index_record(c) for c in chunks.values()])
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
    LEFT JOIN app.knowledge_artifacts a ON a.id=ab.artifact_id
    JOIN app.knowledge_chunks body ON body.version_id=coalesce(a.chunk_version_id,v.id)
    JOIN app.knowledge_chunks c ON c.version_id=v.id AND c.document_id=d.id AND c.ordinal=body.ordinal """
FILTER = """ WHERE d.base_id=:base AND d.enabled AND v.status IN ('ready','completed_with_warnings')
 AND (acl.owner=:actor OR (acl.visibility='shared' AND acl.publication_status='published')
 OR (:managed AND acl.visibility='shared') OR :internal)
 AND ((:active AND d.active_version_id=v.id) OR (NOT :active AND v.id=ANY(:versions)))
 AND d.id=ANY(:docs) """
PUBLISHED = """ JOIN app.knowledge_publications p ON p.version_id=body.version_id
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


# Additional Chinese technical expressions for cross-language search. Keep
# English multiword expansions adjacent, e.g. "reference satellite" is one hit.
_DOMAIN_PHRASES = {
    "模糊度": ("ambiguity", "ambiguities"),
    "宽巷": ("wide lane", "wl"),
    "窄巷": ("narrow lane", "nl"),
    "多频": ("multi frequency", "multifrequency"),
    "多路径": ("multipath",),
    "周跳": ("cycle slip", "cycle slips"),
    "参考站": ("reference station", "reference stations"),
    "参考卫星": ("reference satellite",),
    "流动站": ("rover", "rovers"),
    "收敛": ("convergence",),
    "静态": ("static",),
    "动态": ("kinematic", "dynamic"),
    "水平": ("horizontal",),
    "伪距": ("pseudorange", "pseudoranges"),
    "单差": ("single difference", "sd"),
    "时变": ("time varying",),
    "时间变化": ("time varying",),
    "整数性": ("integer property",),
    "整数特性": ("integer property",),
    "实时": ("real time",),
    "历元": ("epoch", "epochs"),
    "观测方程": ("observation equation", "observation equations"),
    "斜距": ("slant range",),
    "载波相位": ("carrier phase",),
}


_FUNCTION_WORDS = frozenset(
    "a an the and or for in of to with by at on as is are was were which how what where why does do".split()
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


def lexical(session, base, query, limit, docs=None, versions=None, *, expanded=None):
    expression, singles = query_parts(query, expanded)
    if not expression and not singles:
        return []
    if docs is None:
        docs = list(
            session.scalars(
                text("SELECT id FROM app.knowledge_documents WHERE base_id=:b"),
                {"b": str(base)},
            )
        )
    args = scope(base, docs, versions)
    # First restrict to the authorized snapshot. Statistics computed from other
    # libraries would change the ranks when a private document is added.
    args.update(lim=limit)
    if not expression:
        args["single"] = singles
        stmt = (
            """SELECT c.id, sum((strpos(body.text,ch)>0)::int+
                    2*(strpos(body.section,ch)>0)::int) AS score """
            + SCOPE
            + """
                    CROSS JOIN unnest(CAST(:single AS text[])) AS ch """
            + FILTER
            + """
                    AND (strpos(body.text,ch)>0 OR strpos(body.section,ch)>0)
                    GROUP BY c.id,c.ordinal ORDER BY score DESC,c.ordinal,c.id LIMIT :lim"""
        )
        return list(session.execute(text(stmt), args))

    args.update(expression=expression, parts=expression.split(" | "))
    # GIN is still eligible for candidate selection. Each matched term contributes
    # once per chunk, with a saturating BM25 frequency and a local rarity factor.
    # Use byte lengths as a cheap length proxy without retokenizing every chunk.
    # Repeated section labels alone get half a hit. Bound the length bonus
    # for short formula fragments. A match in both body and section keeps B.
    singles_sql = ""
    if singles:
        args["single"] = singles
        singles_sql = """ UNION ALL
            SELECT id,ordinal,dl,'single:'||ch,
                   (strpos(body_text,ch)>0)::int+2*(strpos(section,ch)>0)::int
            FROM visible CROSS JOIN unnest(CAST(:single AS text[])) AS ch
            WHERE strpos(body_text,ch)>0 OR strpos(section,ch)>0 """
    stmt = (
        """WITH visible AS NOT MATERIALIZED (
          SELECT c.id,c.ordinal,body.id AS source_id,body.text AS body_text,body.section,
                 (octet_length(body.text)+octet_length(body.section))::float8 AS dl
          """
        + SCOPE
        + FILTER
        + """
        ), corpus AS (
          SELECT count(*) AS n, greatest(1,avg(dl)) AS avgdl FROM visible
        ), queries AS MATERIALIZED (
          SELECT part,to_tsquery('simple',part) AS question
          FROM unnest(CAST(:parts AS text[])) AS part
        ), candidates AS MATERIALIZED (
          SELECT v.id,v.ordinal,v.dl,i.terms FROM visible v
          JOIN app.knowledge_terms i ON i.chunk_id=v.source_id AND i.generation=1
          WHERE i.terms @@ to_tsquery('simple',:expression)
        ), frequencies AS (
          SELECT c.id,c.ordinal,c.dl,q.part,
                 CASE WHEN ts_filter(c.terms,'{A,C,D}') @@ q.question THEN
                     ts_rank_cd(ARRAY[0.2,0.2,0.4,1.0]::real[],c.terms,q.question)*5
                 ELSE 0.5 END AS tf
          FROM candidates c JOIN queries q ON c.terms @@ q.question
          """
        + singles_sql
        + """
        ), hits AS (
          SELECT *,count(*) OVER(PARTITION BY part) AS df FROM frequencies
        )
        SELECT id,sum(ln(1+(n-df+0.5)/(df+0.5)) * tf*2.2 /
                       (tf+1.2*(0.5+0.5*greatest(0.5,dl/avgdl)))) AS score
        FROM hits CROSS JOIN corpus
        GROUP BY id,ordinal ORDER BY score DESC,ordinal,id LIMIT :lim"""
    )
    return list(session.execute(text(stmt), args))


class PgVectorIndex:
    def __init__(self, repository, embedding):
        self.repository, self.embedding = repository, embedding
        self.closed = False
        self._task = None

    def start(self):
        if self.closed:
            raise RuntimeError("index closed")

        if self._task is None:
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
            n = session.scalar(
                text("SELECT count(DISTINCT v.id)" + SCOPE + PUBLISHED + FILTER), args
            )
            hits = session.execute(
                text(
                    """SELECT s.id segment_id, g.id generation_id, c.id parent_chunk_id,
                  v.id version_id,d.id document_id,s.source_spans_json,body.id canonical,
                  1-(e.embedding <=> CAST(:q AS public.vector)) score """
                    + SCOPE
                    + PUBLISHED
                    + """
                  JOIN app.knowledge_index_segments s ON s.generation_id=g.id AND s.parent_chunk_id=body.id
                  JOIN app.knowledge_segment_vectors e ON e.segment_id=s.id """
                    + FILTER
                    + "ORDER BY e.embedding <=> CAST(:q AS public.vector),s.id,c.id LIMIT :lim"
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
            ready_count=n,
            searched_count=n,
            pending_count=len(sources) - n,
            failed_count=0,
        )
        if n < len(sources):
            coverage["reason"] = "index_building"
        return result, coverage
