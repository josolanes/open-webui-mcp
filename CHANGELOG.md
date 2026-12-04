# Changelog

All notable changes to this fork are documented here. Entries describe changes on top of the vendored upstream source; see [NOTICE](NOTICE) for the attribution and the current divergence list.

## [Unreleased]

Tool names are generated as `<group>_<action>` instead of FastMCP's `operationId`-derived names, and seven irreversible mass-delete routes are withheld from the tool list. Both are env-switchable back to the previous behaviour.

### Why the names had to change

FastMCP names a generated tool after the OpenAPI `operationId`, and Open WebUI's `operationId`s embed the entire request path (`generate_follow_ups_api_v1_tasks_follow_up_completions_post`). FastMCP then truncates the slugified result at 56 characters — which is exactly where 60 of this deployment's 408 tools landed, a tell that the truncation was binding rather than coincidental.

A chat client namespaces each tool name with its server name before sending the list to a model API, and that API caps a function name at 64 printable characters:

> `function names require 1-64 printable ASCII characters other than spaces, '<', '>', '"' and '\'`

A name longer than the cap makes the API reject the **whole request**, so the conversation fails on every message, not only on the tool call, and the error names neither the tool nor the server. Measured against the real length histogram on this deployment: 93 of 408 names break under a 14-character prefix (`openwebui-mcp_`), 154 under a 20-character one (`mcp__openwebui-mcp__`). Since a name at 56 breaks under any prefix of nine characters or more, most clients were affected.

### Added
- `src/openwebui_mcp/tool_names.py` — `short_name()` builds `<group>_<action>`: the operation's first tag, plus the `operationId` with its trailing `_<path>_<method>`, `_<path>`, or `_<method>` segment removed. Deterministic, so a recorded tool call survives a pod restart. A name over budget keeps its head plus a short sha1 digest of the whole name rather than being truncated into a collision. `build_mcp_names()` maps every `operationId` for FastMCP's `mcp_names` argument.
- `scripts/check-tool-surface.py` — stdlib-only CI check against a running server: every name within `64 - prefix`, printable and unique; none of the seven mass deletes present; the scoped per-id equivalents still present. Verified to fail against the pre-change deployment (281 names over budget, longest 56) and pass against the patched one (401 tools, longest 36).

### Changed
- `src/openwebui_mcp/openapi_provider.py` — passes `mcp_names` and a `route_map_fn` to `FastMCP.from_openapi`. All 408 tool-eligible routes carry unique `operationId`s, so `mcp_names` gives complete control over the advertised names without forking FastMCP.

  Result on the live spec: 401 tools, longest name 36 characters, mean 27.1, zero duplicates, zero over the limit even with a 28-character client prefix.

### Security
- Seven routes are mapped to `MCPType.EXCLUDE`. Each destroys more than the caller can reconstruct **and takes no parameter**, so an empty argument object is enough to fire it, and nothing in the schema gives a model pause: `DELETE /api/v1/chats/`, `DELETE /api/v1/files/all`, `DELETE /api/v1/memories/delete/user`, `POST /api/v1/memories/reset`, `POST /api/v1/retrieval/reset/db`, `POST /api/v1/retrieval/reset/uploads`, `DELETE /api/v1/models/delete/all`.
- Matching is on HTTP method *and* path, so `GET /api/v1/chats/` (list my chats) is unaffected while `DELETE` on the same path is withheld. The scoped equivalents stay available: `chats_delete_chat_by_id`, `files_delete_file_by_id`, `memories_delete_memory_by_id`.
- Reversible mass operations are deliberately **not** withheld — archive/unarchive all chats, unshare all chats, and the `reindex` endpoints — because they can be undone, and a longer list is harder to reason about. A wider scan found 20 destructive routes taking no required parameter and no request body; these seven are the irreversible subset.

### Environment
| Variable | Default | Effect |
|---|---|---|
| `OPENWEBUI_TOOL_NAME_SCHEME` | `short` | `upstream` restores `operationId`-derived names. |
| `OPENWEBUI_TOOL_NAME_MAX_LENGTH` | `36` | Name budget, clamped to 16..64. |
| `OPENWEBUI_EXCLUDE_DANGEROUS_ROUTES` | `true` | `false` re-exposes the seven withheld routes. |

### Notes for whoever bumps this
- The spec is fetched live from the running Open WebUI by default, so the tool surface changes underneath a running container with no redeploy of this wrapper. That makes the length limit a drift hazard, not a one-time fix: a future Open WebUI release can add a long route and break every chat until the next image. `scripts/check-tool-surface.py` is the guard.
- Two bugs were found in the first cut by asserting behaviour rather than patterns, both recorded in commit messages: path-only exclusion patterns also matched `GET /api/v1/chats/`, and the tightened `^/api/v1/chats$` then matched nothing at all, because FastMCP hands `route.path` over as the spec writes it and Open WebUI declares the collection as `/api/v1/chats/` **with** a trailing slash. A plausible tool count hid the second one; the paired must-be-present list in the surface check is what catches that class.
- README quoted "317 tools", which is the bundled snapshot's count, not the live one (408). Left as a note rather than silently corrected everywhere.

## [0.2.2-2] — 2026-05-10

Re-snapshot of `patches/specs/open-webui.openapi.json` from the deployed OpenWebUI's `/openapi.json` after `0.2.2-1` shipped. The earlier snapshot lagged live OWUI by a few minutes and missed: 1 removed op (`GET /api/v1/retrieval/`), 4 operationId renames on `/openai/{path}` per-method, and body-schema drift on `/api/v1/evaluations/feedback` (POST + `{id}/POST`) and `/api/v1/users/default/permissions` (GET + POST). All four classes detected by the new drift tooling shipped in `dbd40d7`. Drift report after re-snapshot: clean, 459 shared ops with no body-schema deltas.

### Updated (TETRA-side)
- `patches/specs/open-webui.openapi.json` — re-captured from the deployed OpenWebUI's `/openapi.json` on 2026-05-10. Net diff vs `-1`: -1 op, 4 operationId renames, 4 schema bodies updated.

## [0.2.2-1] — 2026-05-10

TETRA-side OpenAPI spec patch on top of unchanged upstream pin `85d88af`. Upstream's bundled snapshot (committed 2026-04-07) lags the OpenWebUI version we deploy: the deployed OpenWebUI's `/openapi.json` reports 460 operations vs. 422 bundled, with body-schema additions to `/api/v1/auths/admin/config` (new required `ENABLE_AUTOMATIONS`, `ENABLE_CALENDAR`) that block configuration writes through the wrapper. Default policy in CONTRIBUTING.md is to wait for upstream re-snapshot, but upstream has not moved since the initial pin, so this release applies the documented fallback (b): snapshot the spec ourselves.

### Added (TETRA-side)
- `patches/specs/open-webui.openapi.json` — OpenAPI snapshot captured from the deployed OpenWebUI's `/openapi.json` on 2026-05-10. 957 KB, 2-space indent, sort_keys to match upstream formatting.
- `Dockerfile` — `COPY patches/specs/open-webui.openapi.json` overwrites the upstream-bundled spec at image build, after the byte-identical `COPY src/`. Source tree under `src/openwebui_mcp/specs/` remains byte-identical to the upstream pin.

### Tag scheme
This release introduces the `-N` suffix scheme contemplated in CONTRIBUTING.md for downstream-only patches that ship without bumping the upstream SHA pin. `pyproject.toml` `project.version` stays `0.2.2` (byte-identical to upstream); the git tag is `v0.2.2-1`. Image tags published: `:stable`, `:0.2.2-1`.

## [0.2.2] — 2026-05-09

Initial TETRA fork. Image tag matches upstream `pyproject` version verbatim — by design, since this fork does not patch wrapper source. Future releases require a new upstream SHA pin (see CONTRIBUTING.md).

### Vendored
- Imported `src/openwebui_mcp/`, `Dockerfile`, `pyproject.toml`, `uv.lock`, `LICENSE`, and `tests/` from `stephanschielke/open-webui-mcp-server@85d88af6e3dd34183a5a0eefb85d474f3e3c2b54` (HEAD of upstream `main` as of 2026-05-09; upstream `pyproject` version `0.2.2`).

### Added (TETRA-side)
- `NOTICE` — fork attribution + modification log.
- `README.md` — deployment instructions, drift-check usage, image tag policy.
- `CONTRIBUTING.md` — upstream-bump procedure, drift-check workflow.
- `SECURITY.md` — disclosure policy.
- `.github/workflows/ci.yml` — gitleaks scan + Docker build validation on PR + `:latest` publish on push to `main`.
- `.github/workflows/release-image.yml` — tag-driven `:stable` + `:<version>` publish on `v*.*.*`.
- `scripts/check-spec-drift.sh` — diff bundled OpenAPI snapshot against a live OpenWebUI's `/openapi.json`.
- `.gitignore`, `.dockerignore`.

No source-level changes to the wrapper. All of `src/openwebui_mcp/` is byte-identical to the imported commit.
