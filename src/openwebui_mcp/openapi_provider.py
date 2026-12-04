"""OpenAPI-based MCP provider for Open WebUI.

Wraps OpenWebUI's OpenAPI specification with FastMCP's OpenAPIProvider,
injecting per-request authentication and curating which endpoints become tools.
"""

import json
import os
import re
import sys
import time
from pathlib import Path

import httpx
from fastmcp import FastMCP
from fastmcp.server.providers.openapi import MCPType, RouteMap
from fastmcp.utilities.openapi import HTTPRoute, parse_openapi_to_http_routes

from openwebui_mcp.auth import get_user_token
from openwebui_mcp.tool_names import build_mcp_names, max_length, scheme

SPECS_DIR = Path(__file__).parent / "specs"

# Endpoints that destroy more than the caller can reconstruct, and that accept
# no parameter at all: an empty argument object is enough to fire them, so
# nothing slows down a model that reaches for one by mistake. Each was checked
# against the live spec for required parameters and a request body.
#
# Matched on method AND path. Method matters: GET /api/v1/chats/ is the
# read-only "list my chats" and must stay, while DELETE on the same path wipes
# the history. Trailing slashes matter the same way - FastMCP hands over the
# path as the spec writes it, and Open WebUI declares the chats collection as
# "/api/v1/chats/", so a pattern ending in "chats$" matches nothing at all.
# Verified against a running server, not assumed: the first version of this
# list silently withheld zero chats until that slash was made optional.
#
# The scoped equivalents stay available (delete one chat by id, delete one
# file, reset one memory), so the targeted version of each job still works.
# Reversible mass operations are deliberately absent - archive/unarchive all
# chats and unshare all chats can be undone - to keep this list short enough to
# reason about.
DANGEROUS_ROUTES: tuple[tuple[str, str], ...] = (
    ("DELETE", r"^/api/v1/chats/?$"),  # every chat of the API key's user
    ("DELETE", r"^/api/v1/files/all$"),  # every uploaded file
    ("DELETE", r"^/api/v1/memories/delete/user$"),  # every stored memory
    ("POST", r"^/api/v1/memories/reset$"),  # reset memory from the vector db
    ("POST", r"^/api/v1/retrieval/reset/db$"),  # drop and rebuild the vector db
    ("POST", r"^/api/v1/retrieval/reset/uploads$"),  # delete the upload directory
    ("DELETE", r"^/api/v1/models/delete/all$"),  # every custom model
)

_DANGEROUS = [(m, re.compile(p)) for m, p in DANGEROUS_ROUTES]


def _load_bundled_spec() -> dict:
    spec_path = SPECS_DIR / "open-webui.openapi.json"
    with open(spec_path) as f:
        return json.load(f)


def _fetch_live_spec(url: str, wait: float) -> dict | None:
    """Fetch the running Open WebUI's spec, retrying while it starts up."""
    deadline = time.monotonic() + wait
    last_error: Exception | None = None
    while True:
        try:
            resp = httpx.get(url, timeout=15.0)
            resp.raise_for_status()
            spec = resp.json()
            if spec.get("paths"):
                return spec
            last_error = ValueError("spec has no paths")
        except (httpx.HTTPError, ValueError) as e:
            last_error = e
        if time.monotonic() >= deadline:
            print(f"WARNING: live OpenAPI spec unavailable at {url}: {last_error}", file=sys.stderr)
            return None
        time.sleep(3)


def _load_openapi_spec() -> dict:
    """Return the spec the tools are generated from.

    TETRA change: by default the spec is fetched from the running Open WebUI
    at startup, so the tools always match the deployed version (Open WebUI
    tracks `:main`, and a bundled snapshot drifted within days). The bundled
    snapshot is only a fallback, e.g. when Open WebUI is unreachable.
    OPENWEBUI_SPEC_SOURCE=bundled restores the upstream behaviour.
    """
    if os.getenv("OPENWEBUI_SPEC_SOURCE", "live").lower() == "live":
        webui_url = os.getenv("WEBUI_URL", "http://localhost:3000").rstrip("/")
        url = os.getenv("OPENWEBUI_SPEC_URL", f"{webui_url}/openapi.json")
        wait = float(os.getenv("OPENWEBUI_SPEC_WAIT_SECONDS", "120"))
        spec = _fetch_live_spec(url, wait)
        if spec is not None:
            paths = len(spec["paths"])
            print(f"OpenAPI spec: live from {url} ({paths} paths)", file=sys.stderr)
            return spec
        print(
            "WARNING: falling back to the BUNDLED OpenAPI snapshot; tools may not match Open WebUI",
            file=sys.stderr,
        )
    spec = _load_bundled_spec()
    print(f"OpenAPI spec: bundled snapshot ({len(spec['paths'])} paths)", file=sys.stderr)
    return spec


def _exclude_dangerous_enabled() -> bool:
    """Whether DANGEROUS_ROUTES are withheld from the tool list."""
    raw = (os.getenv("OPENWEBUI_EXCLUDE_DANGEROUS_ROUTES") or "true").strip().lower()
    return raw not in ("false", "0", "no", "off")


def _route_map_fn(route: HTTPRoute, route_type: MCPType) -> MCPType | None:
    """Return the component type for one route, withholding mass-destructive ones.

    Runs after the RouteMap list, so it only overrides the routes it cares
    about and returns None to leave everything else exactly as mapped.
    """
    if not _exclude_dangerous_enabled():
        return None
    method = str(route.method or "").upper()
    path = route.path or ""
    for wanted, pattern in _DANGEROUS:
        if method == wanted and pattern.search(path):
            print(
                f"Withholding {method} {path} from the tool list: irreversible and takes "
                "no parameter (OPENWEBUI_EXCLUDE_DANGEROUS_ROUTES=false to expose)",
                file=sys.stderr,
            )
            return MCPType.EXCLUDE
    return None


def _build_route_maps() -> list[RouteMap]:
    return [
        RouteMap(pattern=r"^/ollama/.*", mcp_type=MCPType.EXCLUDE),
        RouteMap(pattern=r"^/openai/.*", mcp_type=MCPType.EXCLUDE),
        RouteMap(pattern=r"^/api/v1/analytics/.*", mcp_type=MCPType.EXCLUDE),
        RouteMap(pattern=r"^/api/v1/evaluations/.*", mcp_type=MCPType.EXCLUDE),
        RouteMap(pattern=r"^/api/v1/terminals/.*", mcp_type=MCPType.EXCLUDE),
        RouteMap(pattern=r"^/api/v1/pipelines/.*", mcp_type=MCPType.EXCLUDE),
        RouteMap(pattern=r"^/api/(?!v1/).*", mcp_type=MCPType.EXCLUDE),
        RouteMap(mcp_type=MCPType.TOOL, mcp_tags={"openapi", "auto-generated"}),
    ]


class AuthTransport(httpx.AsyncBaseTransport):
    """Custom transport that injects Bearer auth from context per-request."""

    def __init__(self, base_url: str):
        self._base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(timeout=60.0)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        token = get_user_token()
        if token:
            request.headers["Authorization"] = f"Bearer {token}"
        if request.url.is_relative_url:
            request.url = httpx.URL(f"{self._base_url}{request.url}")
        return await self._client.send(request)

    async def aclose(self) -> None:
        await self._client.aclose()


def create_mcp_server() -> FastMCP:
    spec = _load_openapi_spec()
    route_maps = _build_route_maps()

    # mcp_names is keyed by operationId, which FastMCP consults before deriving
    # a name itself, so supplying every operationId here gives complete control
    # over the advertised names. Parsing the spec is what the provider does
    # internally anyway, and cheap next to the HTTP round trip it replaces.
    mcp_names = None
    if scheme() == "upstream":
        print(
            "Tool names: upstream (operationId-derived; over 64 characters once a client "
            "prefixes them)",
            file=sys.stderr,
        )
    else:
        budget = max_length()
        mcp_names = build_mcp_names(parse_openapi_to_http_routes(spec), budget)
        print(
            f"Tool names: short scheme, {len(mcp_names)} operations, budget {budget} characters",
            file=sys.stderr,
        )

    webui_url = os.getenv("WEBUI_URL", "http://localhost:3000")
    transport = AuthTransport(webui_url)
    client = httpx.AsyncClient(transport=transport, base_url=webui_url)

    mcp = FastMCP.from_openapi(
        openapi_spec=spec,
        client=client,
        name="openwebui-mcp-server",
        route_maps=route_maps,
        route_map_fn=_route_map_fn,
        mcp_names=mcp_names,
        tags={"openwebui"},
    )

    return mcp
