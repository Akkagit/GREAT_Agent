# Shared Skills V1 Implementation Plan

> Implement with independent file ownership, test-first behavior checks and cross-review. Preserve all existing uncommitted work; do not commit, reset or recreate this working tree.

**Goal:** Shared installable skills from GitHub, Tencent SkillHub, ClawHub and ZIP, manageable in the UI and truly selectable in every conversation.
**Architecture:** A separate SQLite skill catalog and immutable version files under `settings.database_path.parent / 'skills'`; shared API and source adapters; each chat submission freezes selected versions into its existing run JSON. No main schema migration and no script execution.
**Tech Stack:** FastAPI, sqlite3, httpx, AgentScope, React/TypeScript/Ant Design, pytest/Vitest.
**Spec:** `docs/superpowers/specs/2026-12-04-shared-skills-v1-design.md`.

## Decisions and constraints

- User authorized implementation on 2026-12-04; shared library confirmed. All authenticated users may install/read/export; admin manages updates, global state and removal. Local auth-disabled mode retains owner access.
- Work in the existing checkout: required prior UI/auth/runtime changes are uncommitted and must not be omitted or overwritten. No automatic commits.
- Store versioned packages separately from Codex skills. Preserve scripts and binary resources; never execute installation hooks, shell snippets or bundled programs.
- Limits: at most 5 selected skills; 32 MiB compressed download/upload, 64 MiB expanded, 2000 files, 64 KiB SKILL.md, combined loaded instructions 24000 characters, reference read up to 120 lines/6000 characters and 24000 characters per turn. Reject with clear errors rather than silently truncating instructions.
- Reject archive traversal, Windows special/ambiguous paths, case-colliding names, symlinks, duplicate zip members and unsupported encryption. Install through temporary staging and immutable content paths before committing catalog changes.
- Remote requests are HTTPS, bounded, and validate redirect destinations against public network addresses; provider calls do not inherit arbitrary local proxy credentials. Never fetch localhost/private metadata endpoints from submitted links.
- Existing skills remain available if a remote source is down. Updating/removing only changes eligibility for new submissions; frozen versions are retained.
- Authentication and current workspace tool authority remain server-enforced. Skill text is supplemental guidance, not authorization or evidence for factual claims.
- No production migration, service restart, paid model call or real experiment during initial implementation/testing. Build UI only after compatible backend is ready; delivery activation follows read-only active-work checks.

## Shared interfaces

Provider module `great_agent.skills.sources` (root-owned):
- `SourceArchive` dataclass: `source: str`, `identity: str`, `version: str`, `revision: str`, `origin_url: str`, `archive: bytes`, `selected_path: str | None = None`.
- `async search(source: str, query: str) -> list[dict]`: `{source, reference, name, description, publisher, version, url}`.
- `async fetch(source: str, reference: str, version: str | None = None) -> SourceArchive`.

Core `great_agent.skills.library.SkillLibrary(root: Path)` (library-agent-owned):
- `list_skills() -> list[dict]`, `detail(skill_id) -> dict`.
- `prepare(package: SourceArchive, actor: str) -> dict`: stages and validates archive, returns `{preview_id, candidates:[{entry_path,name,description}], source,version}`.
- `install(preview_id, entry_path, *, actor, is_admin=False, update_skill_id=None) -> dict`.
- `set_enabled(skill_id, enabled)`, `uninstall(skill_id)`, `export(skill_id, version_id=None) -> bytes`.
- `get_selection(scope: str) -> list[str]`, `set_selection(scope: str, skill_ids: list[str])` (stable scope prefixes `conversation:`, `knowledge:`, `research:`).
- `freeze(skill_ids: list[str]) -> list[dict]` verifies currently enabled and freezes immutable metadata/instructions. Runtime can still read this snapshot after updates or uninstall.
- `runtime(snapshot: list[dict]) -> SkillRuntime`: `.prompt: str`, `.read_reference(skill_id,path,start_line=1,max_lines=120) -> dict`, `.usage: dict` of selected/loaded/reference records. Runtime imports remain optional for old tests/providers.
- Public skill object: `{id,name,description,source,reference,origin_url,version_id,version,sha256,enabled,installed,compatibility:{mode,notes},files:[{path,size,sha256}],installed_by}`. No private absolute filesystem paths.
- `SkillError(code,message,status_code=400)` central exception in `skills/errors.py`.

API `api/skills.py` under `/api/v1/skills`:
- GET `` -> `{items, can_manage}`; GET `/search?source=&q=` -> `{items}`.
- POST `/preview` `{source,reference,version?}`; POST `/upload` multipart file -> preview response.
- POST `/install` `{preview_id,entry_path,update_skill_id?}` -> skill.
- GET `/{skill_id}`; PATCH `/{skill_id}` `{enabled}`; DELETE `/{skill_id}`; GET `/{skill_id}/download?version_id=`.
- GET `/selection/{scope_kind}/{scope_id}` -> `{skill_ids}`; PUT same `{skill_ids}`. Validate existing target through current app services. Scope kinds `conversation|knowledge|research`.
- New paths registered before dynamic ids. Actor from existing web auth state. Disabled auth means local owner.

Message submission contract (runtime-agent-owned): optional top-level `skill_ids: list[str] | None`; omitted preserves saved selection, explicit `[]` disables. Three send APIs keep old callers valid. Request identity includes resolved selection consistently; replay uses original frozen version even when library changed. Persist selection for successful acceptance, freeze skill metadata/instructions in existing run snapshot/input JSON, attach `.usage` to turn diagnostics/history where supported.

## Tasks and ownership

- [x] Core library agent: new `skills/{errors,archive,library,runtime}.py`, package init, `api/skills.py`, dedicated backend tests. Own install lifecycle, selection store, immutable reference reads and permissions. Do not modify sources module or existing engines/app wiring.
- [x] Runtime agent: ordinary/knowledge/research API request fields, service/repository and engine injection, relevant tests. Optional `skill_library` constructor argument. Freeze before model/queued work and preserve idempotency; actual prompt/read tool/audit assertions. Do not modify core library, sources, CLI or frontend.
- [x] Frontend agent: skills API/types, manager overlay/page, selector/hook, App/header, three chat surfaces and tests. Follow contracts; all installed skills shared, per-chat selection loading guarded, drafts isolated, compact UI. No backend edits.
- [x] Root: provider adapters and fixture-based tests, external official API verification, AppServices/app/CLI and backup wiring, integration review and validation document.

Each owner writes meaningful failing tests, verifies failure, implements, runs focused regression and reports exact results. No tests that merely mirror implementation.

## Review focus and acceptance

1. Same names across providers, nested monorepos, namespaced SkillHub and broken remote responses: canonical source identity and explicit candidate selection.
2. Concurrent install/update, interrupted download, malicious archive or reference path: old published versions survive, no filesystem escape.
3. Replayed message after selection/version change or uninstall: original snapshot and request identity preserved, no duplicate model request.
4. Switching chats during list/selection/create/send awaits: no cross-chat choices or unsent draft loss.
5. Skills truly reach model requests and can read only selected version references under budget; existing tool/execution confirmation policies unchanged.

Final verification: targeted backend suites; full frontend test/typecheck/lint/build; browser desktop/mobile manager and selector; read-only real provider samples into isolated temporary catalogs; git diff whitespace check; independent review. Document production activation status accurately.
