# All-tab model streaming

Approved in the Codex conversation on 2026-12-03. The user authorized direct implementation of the previously supplied design and future GREAT Agent application changes after an explanation of the approach.

All four chat surfaces (global, experiment sub-tabs, knowledge, research) display provider-supplied reasoning and answer text while generation is in progress. The model HTTP transport requests SSE, emits bounded/coalesced incremental previews, and reconstructs the full ChatCompletion for the existing AgentScope and domain validation. SDK stream=False remains intentional. Structured replies preview only the top-level answer string. Formal messages, citations, proposals and execution receipts remain authoritative after validation.

Reuse existing database events with model_stream payload {call_id, format, reasoning, content}, plus repository-owned run/request identity. Events contain deltas, not cumulative snapshots. ContextVar bindings isolate turns. Respect cancellation, leases, research fencing, request budgets, refusal/truncation and material visibility on replay. No database migration or real model call is required for validation.

GLM thinking follows model configuration; enable it in the local configuration, retain within-turn reasoning with a compatible formatter, and preserve cross-turn text-only history semantics. Existing unrelated changes and external GREAT solver source remain untouched.

Approaches: selected transport streaming with JSON aggregation to preserve domain validation and research replay. Native SDK streaming would require rewriting all current response-envelope boundaries. Browser-only simulated typing does not meet the requirement.
