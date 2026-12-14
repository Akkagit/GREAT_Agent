# All-tab model streaming validation

## Scope

Global conversation, every experiment workbench sub-tab, knowledge chat, and research chat now consume actual model SSE previews. The shared transport preserves complete envelopes for the existing domain validators. Preview text does not create proposals, execution receipts, citations or research state. Existing POST completion and research polling remain authoritative.

GLM thinking is enabled in the local configuration with an 8192-token output budget. Explicit disabled settings are respected, including research inheritance. The formatter retains reasoning during the current tool-call chain; normal saved conversation history remains text-only. Providers that do not return reasoning simply have no thinking section. Usage is retained when supplied; research continues to label missing usage as estimated, without fabricating provider token totals.

## Checks

- Transport and three actual engines: 21 tests passed. Coverage includes incremental UTF-8/SSE, reasoning/content separation, tool argument assembly, timed preview before completion, incomplete/refused/truncated output, cancellation cleanup, task isolation, structured knowledge answers and research replay without a new physical model request.
- Adapter and engine regression selection: 136 tests passed (overlaps the above; counts are not additive).
- Repository/service/API regression selection: 170 tests passed, including 13 new event/lifecycle/authorization/configuration checks.
- Full backend suite: `python -m pytest backend/tests -q --disable-warnings --maxfail=5` completed with **1079 passed, 4 skipped**, in 339.88 seconds. Full output: `.tmp/model-streaming-backend-suite.log`.
- After the full-suite snapshot, full event pages were changed to drain immediately instead of sleeping between every page. Four new paging tests plus the three API regression files passed: **24 passed**. Research `once` still returns one page.
- Four real frontend surface integration checks: 4 tests passed using ReadableStream SSE while final POST responses or research completion were pending.
- Shared UI component and affected surface regressions: 107 tests passed after integration fixes.
- Full frontend suite: `npm test -- --run` completed with **29 files / 396 tests passed**, in 113.20 seconds. Full output: `.tmp/model-stream-frontend-suite.log`.
- After that full run, knowledge retries that reuse the same request ID received a new subscription-attempt key. A new regression reproduced the missing subscription before the fix; the final affected selection (`KnowledgeReading`, `ModelStream`, `ModelStreamIntegration`) passed **3 files / 45 tests**, including all four real chat surfaces. The final suite now contains one additional test; a second full run was not needed for this local change.
- TypeScript checking and frontend lint passed again after the final change; the final production build passed in 17.66 seconds. The build reported the existing large-bundle size advisory. `git diff --check` passed.
- Independent review found no blocking issue in the new transport, engine integration, shared component or four entry points.

## Delivery boundaries

No real provider requests or live GREAT solver runs were used for validation. No database migration is needed. Reasoning is retained in scoped event records; the UI retains the latest subscribed turn's thinking. Global/experiment history does not automatically replay older reasoning after a full page reload. Knowledge/research can replay the latest run with current material authorization.

SSE delivery reuses the existing polling intervals (250 ms ordinary conversations; 500 ms knowledge/research), while full event pages drain immediately during replay. Provider fragments are coalesced before persistence. An explicit stop retains the existing service cancellation behavior; closing a research subscriber alone does not cancel its durable worker job.

The source changes do not restart an already-running application. The backend must load the updated Python files and the browser must load the new frontend build.
