# Shared Skills V1 progress

Plan: `docs/superpowers/plans/2026-12-04-shared-skills-v1.md`.

- User approved implementation; scope is install/manage/select, no new computation environment.
- Existing working tree contains required uncommitted UI/auth/runtime changes; preserve them and work in place with independent ownership.
- Root owns provider adapters, composition/wiring and final verification. Library, runtime integration and frontend are delegated.
- No production state or service changes performed during planning.

## Implementation and review

- Shared catalog, immutable versions, staged preview, strict ZIP checks, administrator management and stable account audit implemented.
- GitHub, Tencent SkillHub and ClawHub provider adapters implemented. HTTPS connections pin public IPs and preserve TLS hostname; redirects, content encoding and transfer budgets are checked. GitHub uses the official Git objects API because raw.githubusercontent.com times out on this host.
- Three chat services freeze instructions and expose only a read-only reference tool. Replays/retries preserve snapshots. Explicit selection and new run share a SQLite transaction; rollback/concurrent-edit tests pass. SQLite WAL across two files does not promise atomic recovery from host power loss; immutable run snapshots remain the authority.
- Shared manager drawer and compact multi-select controls integrated. Draft recovery, account logout clearing, request ownership and cross-tab/focus refresh covered.
- Offline backup format 3 retains catalog, selections and every historical package; verifies three types of historical run references and current-version ownership. Formats 1/2 remain supported.

## Verification

- Root integration: 83 passed, 1 skipped (`test_skill_sources`, `test_skills_wiring`, `test_shared_skill_library`, `test_shared_skill_routes`, `test_turn_skill_mounts`, `test_web_auth_pages`, `scripts/tests/test_backup`).
- Runtime owner regression: 362 passed, 1 skipped across affected workspace suites; new mount/backup checks also passed.
- Frontend final typecheck and lint passed. Final single-worker Vitest run: 33 files, 434 tests all passed.
- Browser preview: desktop 1440×960 and mobile 390×844; 32 measurements/assertions, 0 JavaScript exceptions, 0 horizontal overflows, 0 unmatched mock API requests. All six workspace/viewport combinations preserve drafts and selected skills. With five selected on mobile, input and send controls remain reachable; a sixth is disabled. Evidence: `outputs/skills-ui-metrics.json`, `outputs/skills-ui-preview.mjs`, and 23 screenshots.
- Public SkillHub and ClawHub search/download/install/freeze/prompt checks passed in disposable catalogs. GitHub official anthropics/skills frontend-design package passed complete installation and prompt loading (2 files; pinned commit 6e83444fface). No package was installed into production for testing.
- Google GNSS sample contains a 34,230,108-byte GIF, exceeding the 32 MiB single-file limit. It is rejected explicitly, with no partial installation.
- `git diff --check` and `uv lock --check --offline --cache-dir outputs/uv-check-cache` passed. Direct dependencies for PyYAML and python-multipart are declared without upgrading unrelated packages.
- Read-only production inspection before activation: no active experiments/conversation/research/index jobs or pending/unknown model calls.

## Activation completed

- Restarted the existing API, research worker and tunnel using the established management script after the idle check; no experiment-schema migration was needed.
- Built the final frontend into `outputs/skills-release-dist`; enabled the compatible backend first, copied static assets, then switched `frontend/dist/index.html`. Prior hashed assets remain available for already-open browsers. Previous index retained at `outputs/skills-previous-index.html`.
- Authenticated loopback GETs returned 200 for health, skill catalog, both model-profile APIs, research catalog and live SkillHub search. OpenAPI exposes all 8 skill resource routes. Served HTML and JS/CSS hashes match the final release artifact.
- Public `https://great-assistant.com/` followed through the login flow and returned HTTP 200.
- Live shared library contains zero installed skills. Tests used disposable catalogs and simulated model transports; no real model requests or experiments were triggered.
- Temporary browser and static-preview processes were stopped after validation. User's existing worktree changes remain intact; no commit or reset was performed.
