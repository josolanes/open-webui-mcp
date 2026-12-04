# open-webui-mcp

A vendored fork of [stephanschielke/open-webui-mcp-server](https://github.com/stephanschielke/open-webui-mcp-server) packaged for container deployment, with a SHA-pinned upstream snapshot, a published `ghcr.io` image, and a small drift-detection helper.

Vendored at upstream commit `85d88af6e3dd34183a5a0eefb85d474f3e3c2b54` (2026-04-07). See [NOTICE](NOTICE) for full attribution and the list of source-level modifications — `src/openwebui_mcp/` is **no longer** byte-identical to upstream.

## What it does

Exposes OpenWebUI's admin REST API as a Model Context Protocol (MCP) server. Tool definitions are generated from OpenWebUI's OpenAPI spec via [FastMCP](https://github.com/jlowin/fastmcp), after excluding `/ollama/*`, `/openai/*`, `/api/v1/{analytics,evaluations,terminals,pipelines}/*`, and any non-`/api/v1/` paths.

By default the spec is fetched live from the running Open WebUI at startup (`$WEBUI_URL/openapi.json`, retried while it starts), so the advertised tools match the deployed version; the bundled snapshot is the fallback. On a current Open WebUI that is **408** tool-eligible routes, **401** after the safety exclusions below. The bundled snapshot yields 317, which is why older docs quote that number.

This image is intended to run behind an authenticating MCP gateway (e.g. LiteLLM, an mTLS proxy, or anything that fronts streamable-HTTP MCP). It exposes the OpenWebUI admin surface — including mutating operations — by design. Do not expose port 7999 to untrusted networks; always front it with bearer auth or equivalent.

## Tool names

Tools are named `<group>_<action>`: the operation's first tag, plus the `operationId` with its trailing path and HTTP-method segments removed — `chats_create_new_chat`, `knowledge_create_knowledge_base`, `tasks_generate_follow_ups`.

This exists because of a hard limit upstream of this server. FastMCP derives a tool name from the `operationId`, and Open WebUI's `operationId`s embed the entire request path; FastMCP truncates the result at 56 characters, which is where 60 of this server's tools landed. A chat client namespaces every tool name with its server name (`mcp__<server>__<name>`, `mcp__<server>.<name>`, `<server>__<name>`) before handing the list to a model API that caps a function name at **64 printable characters** — and one over-long name makes that API reject the **whole request**. The conversation then fails on every message, not only on the tool call, and the error names neither the tool nor the server. Measured on the old scheme: 93 of 408 names broke under a 14-character prefix, 154 under a 20-character one. The generated names are now at most 36 characters, so a prefix of up to 28 still fits.

Names are deterministic — the same `operationId` always maps to the same name — so a tool call recorded in a transcript survives a pod restart. A name that would exceed the budget keeps its head and gains a short digest of the whole name rather than being truncated into a collision.

Set `OPENWEBUI_TOOL_NAME_SCHEME=upstream` to restore `operationId`-derived names.

## Withheld routes

Seven admin routes destroy more than the caller can reconstruct **and accept no parameter at all**, so an empty argument object fires them: `DELETE /api/v1/chats/`, `DELETE /api/v1/files/all`, `DELETE /api/v1/memories/delete/user`, `POST /api/v1/memories/reset`, `POST /api/v1/retrieval/reset/db`, `POST /api/v1/retrieval/reset/uploads`, `DELETE /api/v1/models/delete/all`. They are mapped to `MCPType.EXCLUDE` and logged at startup.

Only those routes are withheld — matching is on HTTP method *and* path, so `GET /api/v1/chats/` (list my chats) stays available while `DELETE` on the same path does not. The scoped equivalents stay available too: `chats_delete_chat_by_id`, `files_delete_file_by_id`, `memories_delete_memory_by_id`. Reversible mass operations (archive/unarchive all chats, unshare all chats, the `reindex` endpoints) are deliberately left exposed, because undoing them is possible and a longer exclusion list is harder to reason about.

Set `OPENWEBUI_EXCLUDE_DANGEROUS_ROUTES=false` to expose them again.

## Environment

| Variable | Default | Effect |
|---|---|---|
| `WEBUI_URL` | *required* | Base URL of the Open WebUI instance. |
| `WEBUI_API_KEY` | — | Admin token used when a request carries no `Authorization: Bearer`. |
| `MCP_TRANSPORT` | `stdio` | `http` for streamable-HTTP; anything else runs stdio. |
| `MCP_HTTP_HOST` | `127.0.0.1` | Bind address. Must be `0.0.0.0` in a container, or the Service forwards to nothing. |
| `MCP_HTTP_PORT` | `8000` | Listen port. The image sets `7999`. |
| `MCP_HTTP_PATH` | `/mcp` | Endpoint path. |
| `OPENWEBUI_SPEC_SOURCE` | `live` | `live` fetches `/openapi.json` at startup; `bundled` uses the snapshot in the image. |
| `OPENWEBUI_SPEC_URL` | `$WEBUI_URL/openapi.json` | Override the spec URL. |
| `OPENWEBUI_SPEC_WAIT_SECONDS` | `120` | How long to retry while Open WebUI starts. |
| `OPENWEBUI_TOOL_NAME_SCHEME` | `short` | `upstream` restores `operationId`-derived names. |
| `OPENWEBUI_TOOL_NAME_MAX_LENGTH` | `36` | Name budget, clamped to 16..64. 36 leaves room for a 28-character client prefix. |
| `OPENWEBUI_EXCLUDE_DANGEROUS_ROUTES` | `true` | `false` re-exposes the seven irreversible mass deletes. |

## Deployment

```yaml
services:
  open-webui-mcp:
    image: ghcr.io/tetra-2023/open-webui-mcp:stable
    environment:
      WEBUI_URL: http://open-webui:8080         # base URL of your OpenWebUI
      WEBUI_API_KEY: ${WEBUI_API_KEY}           # admin token sourced from your secrets store
      MCP_TRANSPORT: http
      MCP_HTTP_HOST: 0.0.0.0
      MCP_HTTP_PORT: "7999"
      MCP_HTTP_PATH: /mcp
    depends_on: [open-webui]
```

Pin to a specific tag (`:0.2.2`) or digest in production. `:stable` floats with the most recent release tag; `:latest` floats with `main`. Note that image tags carry **no leading `v`** — only the git tags do.

## Local run (debug)

```bash
docker run --rm -p 7999:7999 \
  -e WEBUI_URL=http://host.docker.internal:8080 \
  -e WEBUI_API_KEY=$WEBUI_API_KEY \
  -e MCP_TRANSPORT=http \
  -e MCP_HTTP_HOST=0.0.0.0 \
  ghcr.io/tetra-2023/open-webui-mcp:stable
```

## Checks

**Spec drift.** When upgrading OpenWebUI, run the drift check before bumping this wrapper. A mismatch between the snapshot and live OWUI causes the wrapper to advertise tool schemas that no longer match the running endpoints.

```bash
WEBUI_API_KEY=... ./scripts/check-spec-drift.sh https://owui.example.com
```

Reports added / removed / renamed operations between the bundled snapshot and the live OWUI's `/openapi.json`. See [CONTRIBUTING.md](CONTRIBUTING.md) for the full bump procedure.

**Tool surface.** `scripts/check-tool-surface.py` talks to a running server and fails unless the advertised surface is usable: every name within `64 - prefix`, printable, unique; none of the seven mass deletes present; and the scoped per-id equivalents still present. The last check is the important one — an exclusion list that silently swallows a working tool is a worse failure than the one it prevents, and a plausible tool count will not reveal it.

```bash
python3 scripts/check-tool-surface.py http http://127.0.0.1:7999/mcp
```

Stdlib only, Python >= 3.8. CI runs it against the built image.

## Tags published on ghcr.io

| Tag | When | Source |
|---|---|---|
| `:latest` | every push to `main` | CI `docker` job |
| `:stable` | every `v*.*.*` git tag | Release Image workflow |
| `:<version>` | every `v*.*.*` git tag | Release Image workflow |

## License

MIT — see [LICENSE](LICENSE) (verbatim from upstream) and [NOTICE](NOTICE) (fork attribution + modifications).

## Refs

- Upstream source: https://github.com/stephanschielke/open-webui-mcp-server
- Original fork: https://github.com/troylar/open-webui-mcp-server
- OpenWebUI upstream RFE for a first-party admin MCP: https://github.com/open-webui/open-webui/discussions/16891
