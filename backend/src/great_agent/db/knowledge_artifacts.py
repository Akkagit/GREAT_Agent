"""Internal content addressing. Callers authorize the local version before resolving it."""
from __future__ import annotations
from great_agent.pg import runtime as pg

import hashlib
import json
from uuid import uuid4

from sqlalchemy import and_, func, insert, select

from great_agent.db.knowledge_models import (
    KnowledgeArtifactBindingModel as Binding, KnowledgeArtifactModel as Artifact,
    KnowledgeChunkModel as Chunk, KnowledgeElementModel as Element,
    KnowledgePageModel as Page, KnowledgeVersionModel as Version,
)
from great_agent.knowledge.parsers import CHUNKER_VERSION, TARGET_TOKENS, OVERLAP_TOKENS
from great_agent.knowledge.structured_chunks import STRUCTURED_CHUNKER_VERSION

CHUNK_OPTIONS = ("chunker_version", "target_estimated_tokens", "overlap_estimated_tokens")
FTS_VERSION = "fts5-unicode61-text-section-v1"


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def processing_keys(blob_sha, descriptor):
    config = dict(descriptor["config"])
    chunker = {key: config.pop(key, default) for key, default in
               zip(CHUNK_OPTIONS, (CHUNKER_VERSION, TARGET_TOKENS, OVERLAP_TOKENS))}
    if chunker["chunker_version"] == STRUCTURED_CHUNKER_VERSION:
        # V3 stores chunk offsets on immutable elements. A different window
        # cannot share the old extraction without retaining stale offsets.
        config["chunk_spans"] = chunker
    parse_key = digest([blob_sha, {**descriptor, "config": config}])
    chunk_key = digest([parse_key, chunker])
    return parse_key, chunk_key, digest([chunk_key, FTS_VERSION])


def result_hashes(parsed):
    # Parser config can include chunk settings; extraction identity already covers its own config.
    pages = [{"page_index": p["page_index"], "page_label": p["page_label"], "role": p["role"],
              "width": float(p["width"]) if p.get("width") is not None else None,
              "height": float(p["height"]) if p.get("height") is not None else None, "raw_text": p["raw_text"]}
             for p in sorted(parsed["pages"], key=lambda page: page["page_index"])]
    def block(item):
        return {"kind": item["kind"], "text": item["text"], "section": item.get("section") or "",
                "locations": item["locations"], "quality_flags": item["quality_flags"]}
    elements = [{**block(e), "id": e["id"], "structure": e.get("structure")} for e in parsed["elements"]]
    chunks = [{**block(c), "ordinal": c["ordinal"], "element_ids": c["element_ids"]}
              for c in sorted(parsed["chunks"], key=lambda chunk: chunk["ordinal"])]
    extraction_hash = digest([parsed["metadata"], parsed["warnings"], parsed.get("raw_document"), pages, elements])
    return extraction_hash, digest([extraction_hash, chunks])


def rechunk(parsed, config):
    from great_agent.knowledge.parsers import chunk_elements
    from great_agent.knowledge.structured_chunks import chunk_pdf_elements
    from great_agent.knowledge.types import Element as ParsedElement
    version = config.get("chunker_version", CHUNKER_VERSION)
    if version not in (CHUNKER_VERSION, STRUCTURED_CHUNKER_VERSION):
        raise ValueError("unsupported chunking version")
    if parsed["parser"]["config"].get("chunker_version", CHUNKER_VERSION) != version:
        raise ValueError("changing PDF pipeline requires a fresh extraction")
    target = config.get("target_estimated_tokens", TARGET_TOKENS)
    overlap = config.get("overlap_estimated_tokens", OVERLAP_TOKENS)
    if type(target) is not int or type(overlap) is not int or target < 1 or overlap < 0:
        raise ValueError("invalid chunking configuration")
    elements = [ParsedElement.model_validate(e) for e in parsed["elements"]]
    if version == STRUCTURED_CHUNKER_VERSION:
        chunks = chunk_pdf_elements(elements, target, overlap)
        parsed = {**parsed, "elements": [e.model_dump(mode="json") for e in elements]}
    else:
        chunks = chunk_elements(elements, target, overlap)
    parser = {**parsed["parser"], "config": {**parsed["parser"]["config"],
              **{key: config[key] for key in CHUNK_OPTIONS if key in config}}}
    return {**parsed, "parser": parser, "chunks": [chunk.model_dump(mode="json") for chunk in chunks]}


def artifact_for(session, version_id):
    return session.scalar(select(Artifact).join(Binding, Binding.artifact_id == Artifact.id)
                          .where(Binding.version_id == version_id))


def resolved_rows(model, key, local_fields):
    """Join a local FK shell to physical immutable data, falling back to a legacy row."""
    local = model.__table__
    body = local.alias("body")
    binding, artifact = Binding.__table__, Artifact.__table__
    owner = artifact.c.chunk_version_id if model is Chunk else artifact.c.parse_version_id
    tables = (local.outerjoin(binding, binding.c.version_id == local.c.version_id)
              .outerjoin(artifact, artifact.c.id == binding.c.artifact_id)
              .join(body, and_(body.c.version_id == func.coalesce(owner, local.c.version_id),
                               body.c[key] == local.c[key])))
    query = select(*[(local.c[c.name] if c.name in local_fields else body.c[c.name]).label(c.name)
                     for c in local.columns]).select_from(tables)
    if model is Chunk:
        query = query.where(body.c.text != "")
    elif model is Page:
        query = query.where(body.c.role != "")
    else:
        query = query.where(body.c.kind != "")
    return query.subquery()


CHUNKS = resolved_rows(Chunk, "ordinal", {"id", "document_id", "version_id", "element_ids_json"})
PAGES = resolved_rows(Page, "page_index", {"id", "version_id"})
ELEMENTS = resolved_rows(Element, "source_id", {"id", "version_id"})

# Start with library-local shells, then score their canonical FTS row. All SQL
# supplied by callers is constant except their bound snapshot/selection placeholders.
FTS_FROM = """
    FROM knowledge_chunks c
    JOIN knowledge_documents d ON d.id=c.document_id
    JOIN knowledge_versions v ON v.id=c.version_id AND v.document_id=d.id
    LEFT JOIN knowledge_artifact_bindings ab ON ab.version_id=c.version_id
    LEFT JOIN knowledge_artifacts a ON a.id=ab.artifact_id
    JOIN knowledge_chunks body ON body.version_id=coalesce(a.chunk_version_id,c.version_id)
        AND body.ordinal=c.ordinal
    JOIN knowledge_chunks_fts ON knowledge_chunks_fts.rowid=body.rowid
"""


def read_chunk(session, local_id):
    return session.execute(select(CHUNKS).where(CHUNKS.c.id == local_id)).one_or_none()


def extraction_version(session, version):
    artifact = artifact_for(session, version.id)
    if artifact and version.id != artifact.parse_version_id:
        return session.get(Version, artifact.parse_version_id)
    return version


def add_shells(session, version, parse_version, chunk_version=None):
    """Insert only locator keys. Chunk element references always use local IDs."""
    def add(model, rows):
        if rows:
            session.execute(insert(model), rows)

    pages = session.scalars(select(Page.page_index).where(Page.version_id == parse_version))
    add(Page, [dict(id=str(uuid4()), version_id=version.id, page_index=i, page_label="",
                    role="", raw_text="") for i in pages])
    elements = session.execute(select(Element.id, Element.source_id).where(Element.version_id == parse_version))
    local_ids = {}
    rows = []
    for _, source_id in elements:
        identifier = local_ids[source_id] = str(uuid4())
        rows.append(dict(id=identifier, version_id=version.id, source_id=source_id, kind="", text="", section="",
                         locations_json="[]", quality_flags_json="[]", structure_json="null"))
    add(Element, rows)
    if chunk_version:
        source_ids = dict(session.execute(select(Element.id, Element.source_id)
                                          .where(Element.version_id == chunk_version)).all())
        chunks = session.execute(select(Chunk.ordinal, Chunk.element_ids_json).where(Chunk.version_id == chunk_version))
        add(Chunk, [dict(id=str(uuid4()), version_id=version.id, document_id=version.document_id,
                         ordinal=ordinal, kind="", text="", section="", locations_json="[]", quality_flags_json="[]",
                         element_ids_json=json.dumps([local_ids[source_ids[i]] for i in json.loads(ids)]))
                    for ordinal, ids in chunks])
    return local_ids


def stored_rows(db, query, version_id):
    cursor = db.execute(query, (version_id,))
    names = [column[0] for column in cursor.description]
    for row in cursor:
        yield {name.removesuffix("_json"): json.loads(value) if name.endswith("_json") else value
               for name, value in zip(names, row)}


def stored_extraction(db, version_id):
    """Read the same immutable representation for rechunking and offline hash verification."""
    data = next(stored_rows(db, """SELECT parser_name,parser_version,parser_config_json,metadata_json,
        warnings_json,raw_document_json FROM knowledge_versions WHERE id=?""", version_id))
    config = data.pop("parser_config")
    config.pop("ingestion_adapter", None)
    data["parser"] = {"name": data.pop("parser_name"), "version": data.pop("parser_version"), "config": config}
    data["pages"] = list(stored_rows(db, """SELECT page_index,page_label,width,height,role,raw_text
        FROM knowledge_pages WHERE version_id=? ORDER BY page_index""", version_id))
    data["elements"] = list(stored_rows(db, f"""SELECT source_id AS id,kind,text,section,locations_json,
        quality_flags_json,structure_json FROM knowledge_elements WHERE version_id=? ORDER BY {pg.creation_order(db)}""", version_id))
    return data


def stored_chunks(db, version_id):
    source_ids = dict(db.execute("SELECT id,source_id FROM knowledge_elements WHERE version_id=?", (version_id,)))
    chunks = list(stored_rows(db, """SELECT ordinal,kind,section,text,locations_json,element_ids_json,
        quality_flags_json FROM knowledge_chunks WHERE version_id=? ORDER BY ordinal""", version_id))
    for chunk in chunks:
        chunk["element_ids"] = [source_ids[i] for i in chunk["element_ids"]]
    return chunks
