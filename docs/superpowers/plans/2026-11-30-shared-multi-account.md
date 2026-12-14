# Shared Multi-account Implementation Plan

> **For agentic workers:** Use superpowers:subagent-driven-development. This extends the already authorized website implementation; no additional approval gate or commits are required.

**Goal:** The owner can create and manage multiple website accounts; all enabled accounts share existing materials and can upload files. Data isolation is explicitly deferred.

**Architecture:** Upgrade the separate SQLite auth database to persistent per-user identities and per-user revocable sessions. Preserve the existing owner credentials and promote that account to the sole administrator. Existing business APIs remain shared, with authenticated user ID/role in request state for future isolation work.

**Tech Stack:** Existing FastAPI, SQLite, standalone auth HTML/JS, React/TypeScript; no new dependencies.

**Spec:** User's current instruction: “当前是多个账户共享资料并且都可以上传文件等。后续会做数据隔离。” Existing request authorizes assistant implementation and deployment.

## Global constraints and design
- Preserve all existing work and data; reuse current checkout. No commits/pushes. Do not restore automatic service starts/retries.
- No public registration. Admin creates member accounts; members can change their own username/password. Only admin can list/manage others.
- Existing owner stays admin with unchanged password. No role-changing UI/API in this scope; admin cannot disable/reset itself from user management (use own account settings).
- Stable integer account IDs; case-sensitive unique username with current ASCII username rules. Password 12–128 characters for new/reset; preserve legacy password on migration. PBKDF2 and current secure session cookies retained.
- Disabled user cannot log in or use existing sessions. Password/username/status changes revoke only that user's sessions. All other users' sessions remain valid.
- Admin writes verify current administrator password again inside a transaction and reject stale/revoked/nonadmin sessions; do not disclose hashes, salts, tokens or passwords in list responses.
- Account management API: GET `/api/v1/auth/me` -> `{id,username,role}`; GET `/api/v1/auth/users` -> `{users:[{id,username,role,enabled,created_at}]}`; POST same path accepts `{username,password,current_password}` -> `{ok:true,user:{...}}` (201); PATCH `/api/v1/auth/users/{id}` accepts all `{username,new_password,enabled,current_password}` (new_password empty means retain) -> `{ok:true,user:{...}}`.
- Admin page `/admin/accounts` served by backend; personal `/account` gets an admin link only for admins. Workbench shows admin link only after `/api/v1/auth/me` confirms role. API authorization is authoritative.
- `render_page(mode, username='', *, is_admin=False)` remains backward compatible. New `render_admin_page(username)` in separate `web_auth_admin_page.py`.
- Explicit `upgrade_web_auth(root, *, database_path=None)` migrates legacy account/session schema transactionally, invalidates legacy sessions, retains credentials. Normal startup must fail on unmigrated legacy schema; initialization creates latest schema. Validation/backup support legacy snapshots where needed; no silent credential-file reimport.
- Local maintenance probes remain short-lived, tied to enabled administrator account, no public minting route. Backup/restore retains every account and no sessions, old backups remain usable via explicit upgrade.
- All pages have bounded requests, visible errors, safe DOM text insertion, password show/generate controls, no credentials in storage. Clear secret inputs on success. Admin UI explains current shared-data behavior.

## Review focus
- Cross-account session access/revocation and disabled-user streaming revocation.
- Concurrent admin operations with stale sessions, duplicate usernames and rollback of failed transactions.
- Existing single-account migration preserves original password and cannot accidentally recreate owner.
- Member direct HTTP access to admin APIs/page fails even if UI link is forged.
- Shared upload/read behavior works for multiple accounts while business permissions remain unchanged.

## Tasks
- [x] Backend: update `web_auth.py`; add `backend/tests/test_multi_account_auth.py`; adapt old auth tests only for intentional schema/revocation changes. Demonstrate failing regression then passing focused suite.
- [x] Pages: add `web_auth_admin_page.py`; extend `web_auth_pages.py` and page tests for admin-only links and per-account wording; use agreed API contract. Test actual JS validation, CRUD errors and secret clearing.
- [x] Operations/integration: inspect `backup_service.py` and `runtime/local_probe.py`; adapt for versioned multi-account validation/probes; extend backup tests and shared-upload integration tests. No real service mutations by subagents.
- [x] Workbench: role-aware admin entry and focused frontend tests; root owns these files.
- [x] Independent review; fix actionable findings; full repository verification plus isolated Chrome admin/member scenarios.
- [x] Back up source/config/auth DB/frontend; idle check; stop existing services; explicitly migrate production auth DB; build/start; verify original owner login and admin page without adding real users. Preserve manual-only task definitions and document user entry point.
