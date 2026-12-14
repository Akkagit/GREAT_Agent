# Document reading and parser reuse implementation plan

> **For agentic workers:** Use the approved implementation workflow with independent backend/frontend tasks. Keep existing uncommitted work; do not commit unrelated changes.

**Goal:** Read complete stored paper text with verifiable citations, avoid duplicate text and parsing, and expose supported skill parser adapters.

**Architecture:** Canonical page text is sent once with immutable page-span evidence. A versioned parser descriptor drives a pre-parse cache; skill manifests bind to host-supported adapters rather than executing arbitrary installed scripts. Stable document/skill data precedes dynamic history and questions as user-level context.

**Tech Stack:** Python, FastAPI, SQLAlchemy/Alembic SQLite, React/TypeScript.

**Spec:** `docs/superpowers/specs/2026-12-04-document-cache-and-model-observability.md` (reading/parsing portion only).

## Global constraints

- No admin dashboard in this step; no new paid model verification.
- Preserve immutable document and skill versions, authorization and historical chunk citations.
- Complete text means all stored text; image-only pages and extraction limitations remain explicit.
- Cache does not imply zero input tokens or guaranteed provider cache hits.

## Review focus

- Page without indexed chunks remains readable/citable; forged offsets/hashes fail.
- Different libraries reuse parsing without reusing document IDs or exposing revoked sources.
- Parser/config/skill version changes invalidate cache; explicit reparse actually reparses.
- Disabled or unsupported skill parser cannot be newly selected; queued jobs retain their fixed version.
- Stable prompt remains low-priority data and does not reorder dynamic tool exchanges.

### Task 1: Canonical body and page citations

Files: knowledge/full_document_context.py, db/knowledge_chat_models.py, db/knowledge_chat_repository.py, db/schema.py, migration 0011, associated tests.

Interface: existing `{prompt,evidence,coverage}`; page evidence adds `source_kind=page`, real `page_id`, nullable `chunk_id`, exact Unicode `source_spans`.

- [x] Add failing tests for page evidence integrity/history/permissions and full page coverage without duplicate chunk body.
- [x] Migrate old citation schema without breaking existing histories; validate page evidence against stored immutable pages.
- [x] Run citation, repository and full context tests.

### Task 2: Parser reuse

Files: db/knowledge_repository.py, services/knowledge_service.py, parser cache tests.

Interface: parser_cache_descriptor(name, media_type, max_pages=..., artifacts_path=...) and optional service parser_resolver yielding host_parser and descriptor.

- [x] Test same-source cross-library cache hit, force reparse and descriptor invalidation.
- [x] Clone normalized artifacts transactionally into new immutable IDs; skip parser process on a valid cache hit.
- [x] Run ingestion/repository/queue tests.

### Task 3: Skill adapters and stable model context

Files: knowledge/parser_adapters.py, skills/parser_registry.py, skills/library.py, api/knowledge.py, runtime/knowledge_chat_engine.py, services/knowledge_chat_service.py, CLI wiring and new tests.

Interface: `great-assistant.json` schema_version 1, document_parser.adapter in the supported host adapter registry; immutable selector `skill:<version_id>`; GET knowledge/parsers returns {items:[{id,label,available,reason?,skill_id?,skill_version_id?}]}.

- [x] Test manifest validation, unsupported/disabled versions, frozen queued binding and stable prompt ordering.
- [x] Implement builtin parser descriptors, explicit skill adapters, API validation and host wiring.
- [x] Move stable data ahead of history/question while preserving user role and exact request budgets.
- [x] Run mocked integration including the real stored Tao text without sending it externally.

### Task 4: Frontend and release

Files: frontend knowledge API/types, KnowledgeLibrary, KnowledgeSourcePanel and tests; validation notes.

- [x] Test dynamic parser choices and nullable chunk IDs with page evidence.
- [x] Run relevant frontend tests, typecheck, lint and production build.
- [x] Review integrated changes, run migration/regression checks, deploy during idle and verify local/public health.
- [x] Record measured character reduction separately from unknown actual provider token/cache usage.

## Completion record

Implemented and deployed on 2026-12-04. Backend regression 485 passed/1 skipped; reading-order follow-up 83 passed; frontend 117 passed plus 8 browser checks. Startup gate regression 3 passed. All real-model validation used mocks (0 paid calls). See docs/validation/2026-12-04-document-reading-tools.md for evidence and extraction limitations.
