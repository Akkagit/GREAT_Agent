# Zotero Reliable Topic Search Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal:** Ship reliable live-library topic discovery and inventory inside literature chat, with bounded retrieval, abstract evidence, deduplication, honest counts and resumable progress.

**Architecture:** A dedicated ZoteroResearchService orchestrates owner-scoped read operations, structured model planning/screening and deterministic result rendering. Persist checkpoints separately from public chat timings; reuse chat run ownership/events and cancellation. Keep document RAG, vector indexing and PDF ingestion separate.

**Tech Stack:** Existing Python / SQLite / httpx / Pydantic / FastAPI / React / Vitest; no new dependencies.

**Spec:** F:/GREAT_Agent/docs/superpowers/specs/2026-12-07-zotero-topic-search-design.md

## Global Constraints

- User approved phase one on 2026-12-07. Implement directly in the existing codex branch; preserve unrelated uncommitted changes and do not stage/commit them.
- Zotero reads only; no automatic PDF uploads or writes; no embedding/index implementation in this phase.
- Private account scope and connection approval apply before/after every external read and model request.
- Metadata is untrusted data. Validate model schemas and quoted evidence; program computes all counts.
- Incomplete scans, missing abstracts, unresolved duplicates and changing versions cannot produce exact library totals.
- Phase one includes cancellable/resumable checkpoints and progress after HTTP/SSE disconnects.

## Review Focus

- API totals missing, duplicate pages, attachments included in top results, and versions changing during pagination must not imply complete paper counts.
- Two unrelated studies mention the same GNSS frequency; model classification must provide actual source excerpts and preserve uncertain cases.
- An old Bridge client cannot silently ignore new query parameters or claim abstract capabilities it lacks.
- Restart/retry, permission revocation and cancellation must not reuse results outside the original authorized scope.
- Markdown titles/reasons and model malformed/truncated replies must not inject fake citations or erase pending items.

## Task 1: Metadata and Bridge contract

**Files:** tools/zotero.py, tools/live_zotero.py, tools/bridge.py, tools/bridge_client.py; tests/test_zotero_topic_transport.py.

**Interfaces:** ZoteroAPI.items(..., qmode='titleCreatorYear') returns bounded abstract/parent metadata and pagination/version facts. test() advertises topic_metadata_v1. LiveZotero exposes capability-aware topic_page() and metadata(). Old Bridge retains original items arguments unless negotiated.

- [x] Write transport tests for abstract access, invalid modes, missing total, Unicode, parent references and legacy negotiation; run failing tests.
- [x] Implement bounded projection and capability-aware read contract; no scope widening.
- [x] Run new and existing Zotero/Bridge/live-chat tests.

## Task 2: Topic workflow and persisted checkpoints

**Files:** new tools/zotero_research.py, tools/zotero_research_store.py, runtime/zotero_topic_model.py; tests/test_zotero_research.py, tests/test_zotero_topic_model.py.

**Interfaces:** ZoteroResearchService(live, model, checkpoint, progress, guard).run(question, state=None) returns state and public result. Model.plan(question,catalog) and Model.screen(question,plan,papers) return schema-validated objects. Store saves/loads by owner, conversation and run; public output omits raw checkpoints.

- [x] Add failing fixture tests: hidden-in-abstract positives, DOI duplicates, frequency/service confounders, partial pagination, changed snapshot, invalid quotes, missing abstracts, old Bridge, source errors and resume.
- [x] Implement query planning, generic fallback, owner-scoped paging, parent normalization, conservative deduplication, bounded screening and deterministic Markdown.
- [x] Persist every successful page and screening batch; resume without repeating validated model judgments, revalidate source versions/scope.
- [x] Verify all core tests with fake external HTTP/model boundaries and real normalization/state logic.

## Task 3: Literature-chat lifecycle integration

**Files:** services/knowledge_chat_service.py, db/knowledge_chat_repository.py, runtime/knowledge_chat_engine.py (guard if needed); tests/test_zotero_research_chat.py.

**Interfaces:** topic_requested()/resume_requested() route explicit live library topic requests. Existing send_message response remains compatible. retrieval_summary.zotero_research contains sanitized progress, counts and can_resume.

- [x] Add failing private/shared access, completion, disconnect, explicit cancellation, partial resume and scope-change tests.
- [x] Keep topic tasks alive across caller disconnect; retain explicit cancel and shutdown ownership, bounded run leases and per-request idempotency.
- [x] Invoke topic service with usage tracking, persist public summaries and publish progress; route resume to the prior same-owner checkpoint.
- [x] Run chat lifecycle and permission regression tests.

## Task 4: Progress and continuation UI

**Files:** frontend/src/api/knowledgeChat.ts, monitoring/knowledgeProgress.ts, components/KnowledgeChat.tsx; corresponding tests.

- [x] Write failing tests for Zotero-specific labels, incomplete vs complete counts, and a continuation action.
- [x] Validate public fields, hide old knowledge-base title for Zotero mode, show scan/screen counts and continuation only when resumable.
- [x] Run affected Vitest tests and TypeScript/build checks.

## Task 5: Verification and documentation

- [x] Run broader backend/frontend regression commands; report any existing failures explicitly.
- [x] Exercise the local read-only connection where available; distinguish real connector evidence from synthetic model fixtures.
- [x] Independent final review, address material findings with regression tests.
- [x] Record validation and operational limits; update design phase-one status. No claim that semantic or PDF phase is implemented.

## Execution ledger

- 2026-12-07: Spec approved for phase one; inspected current adapters, chat ownership/events and UI recovery. Existing worktree is codex/agentscope-p0-p1 with substantial prior changes; edits remain in place without unrelated staging.

- 2026-12-07: Completed all five tasks. Final backend regression: 1374 passed / 4 skipped; subsequent boundary and chat regression: 82 passed. Frontend: 475 passed; production build passed. Independent review findings fixed with regressions. Real Zotero metadata read locally and fictional data validated with the configured model. Services and Bridge refreshed while idle and health verified. See docs/validation/2026-12-07-zotero-topic-phase-one.md for evidence and remaining phase boundaries.
