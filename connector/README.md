# GREAT Connector

This independent Windows package owns device authorization, encrypted local
state, the tray window, and supervised MCP subprocesses. Users receive a signed
installer; development commands below are not part of the installed user flow.

## Development

Use Python 3.11 or 3.12 and `uv sync --frozen` in this directory. Build tooling is
separate: `uv sync --frozen --group build`. The committed `uv.lock` pins transitive
dependencies. No dependencies are installed into the GREAT backend environment.

Run `uv run python -m great_connector`. Its only configured production origin is
`https://great-assistant.com`. The application cannot accept an arbitrary site,
command, executable or filesystem path from an activation URI. The development
Zotero entry is a fixed absolute path derived from this checkout; frozen builds
use the same executable's `--mcp-zotero` branch.

`uv run pytest` uses temporary state, mock HTTP transports and disposable MCP
fixture processes. It does not contact the real website or Zotero. Windows test
hosts must permit asyncio's local wakeup sockets. `--self-check --result FILE`
and `--ui-smoke --result FILE` perform offline packaging checks; the latter keeps
the Tk window hidden.

Release builds also run `scripts/check_connector_installer.py`. It executes the
real Inno callbacks with isolated application/registry/shortcut names, covering
first install, repair, failed health-check rollback, recovery and uninstall.
The published build must contain a successful installer-check receipt; compiling
the Pascal script alone is insufficient.

## Runtime contract

The official `mcp==2.3.0` SDK performs discovery, negotiation and JSON-RPC. The
local transport imposes message bounds and launches Windows processes suspended,
assigns their Job Object, then resumes execution. An actor owns each SDK session
and serializes service calls; service instances have distinct configurations.
Modern `2026-07-28` and legacy negotiation are covered by actual subprocess tests.

Provider configuration is JSON in `GREAT_CONNECTOR_PROVIDER_CONFIG_JSON`:
`{instance_id, scope:{library_type,library_id,collection_key}, roots, staging_dir}`.
Paths are canonical absolute paths. The environment contains no device token or
other service's credentials. The first bundled provider is `great-zotero`; the
supervisor itself is independent of provider-specific tools. The installed flow
only enables reviewed bundled/catalogue providers, never arbitrary commands.

Local approval is stored using current-user DPAPI inside a directory with an
explicit current-user ACL. Scope and grant revision are checked before jobs;
changed grants close the old process. Source reads are application-controlled;
the process and its Job Object are not advertised as an OS filesystem sandbox.

Completed job results are encrypted before delivery, enabling a lost delivery to
retry without repeating the tool. Lease ownership is checked by the backend.
Opaque attachment UUIDs resolve only to the service staging directory; PDF
signature, size and SHA-256 are checked before upload. Completed local records and
their artifacts expire after one day. Source directories are never cleanup targets.

## Release trust and updates

Builds place `release-keys.json` in the frozen resource root, mapping key IDs to
base64 Ed25519 public keys. It is not downloaded from the release server. Missing
keys disable production updates. The manifest envelope is
`{manifest:{kind,filename,version,platform,sha256,size_bytes,...},key_id,signature}`;
signature input is UTF-8 sorted compact JSON with `ensure_ascii=False` and
`allow_nan=False`. Private signing keys never belong in this package.

The UI fetches the installer only from the fixed authenticated device update
routes. Both download and launch verify the pinned Ed25519 signature and full-file
hash. The signed `trust_profile=project-key` declares `authenticode_verified=false`
and no publisher thumbprint: the UI explicitly says Windows publisher identity is
unverified. The `authenticode` profile (also the legacy missing-profile default)
requires a true flag, publisher thumbprint, and Windows trust verification.
Downloads retain the Internet-zone marker and start through the normal Windows
shell with fixed arguments; system refusals are not bypassed. Identity data is
outside the application installation. The separate ZIP `UpdateManager` provides
verified package extraction and health-gated version pointers for service packages;
it does not claim to replace a running executable in place.

Legacy configuration discovery only decrypts the current Windows user's old
records. Explicit migration preserves their original scope. New service health
must succeed through the backend job flow before the old connection is fenced and
the stable source reference is switched.
