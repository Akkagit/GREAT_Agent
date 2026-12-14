# All-tab Model Streaming Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans to implement and verify the assigned file ownership. User has already authorized implementation; no further design approval gate is needed.

**Goal:** Stream provider reasoning and answers in every existing application chat surface.

**Architecture:** HTTP SSE previews with complete JSON aggregation for existing AgentScope validators; durable delta events; shared browser SSE component using the existing parser and auth fetch wrapper.

**Tech Stack:** Python / httpx / FastAPI / SQLAlchemy / AgentScope 2.0.11; React / TypeScript / Vitest.

**Spec:** ../specs/2026-12-03-model-streaming-design.md

## Global Constraints
- Preserve unrelated uncommitted work and external GREAT solver code.
- No real provider traffic or secret disclosure during checks.
- Incremental previews never authorize execution or become validated answers by themselves.

## Review Focus
- Split UTF-8 and tool argument fragments, malformed/truncated streams and cancellation cleanup.
- Concurrent turns and late writes after cancellation/lease loss.
- Material visibility changes before event replay.
- SSE replay deduplication, terminal cleanup and fresh chat identity.
- Partial structured JSON, new model calls, and replacement by authoritative results.

## Tasks
- [x] Transport: tests in backend/tests/test_model_streaming.py; implement adapters/model_streaming.py with model_preview(emit, format='text') and send_with_preview(client, request), wire _ClientTransport, update three engine GLM settings/formatters. Run focused adapter/engine regressions.
- [x] Backend events: add ownership-checked model_stream repository methods, bind callbacks in three services, authorize event replay and move conversation SSE database reads off event loop. Add tests proving event payload and lifecycle/visibility behavior; run focused API/service/repository regressions.
- [x] Frontend: add shared ModelStream component (fetch + SseParser), partial answer projection and scoped reconnect/dedup; integrate four surfaces and ChatPanel slot. Add live-update, terminal, replay and identity tests; run relevant UI tests, typecheck, lint and build.
- [x] Integration: review diffs, run relevant combined regression suites and independent review; document actual results and remaining environment limitations.

Changes are made in the existing workspace to preserve the user's current application version. No commits or deployment are requested.

## Completion

Validation recorded in ../../validation/2026-12-03-model-streaming.md. Full backend: 1079 passed / 4 skipped; final paging/API regression: 24 passed. Full frontend: 396 passed; after the same-request retry fix, 45 affected component/integration tests passed. Final TypeScript/lint/build and diff whitespace checks passed. All model traffic in tests was simulated.

Implementation refinements: incremental rather than cumulative event storage; history fingerprints for authorized replay; full-page event draining; a fresh subscription attempt for an idempotent knowledge request retry. These preserve the approved design while covering the discovered lifecycle boundaries.
