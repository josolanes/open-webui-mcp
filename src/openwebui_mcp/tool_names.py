"""Short, deterministic MCP tool names for the Open WebUI surface.

Why this module exists
----------------------
FastMCP names every generated tool after the OpenAPI ``operationId``. Open
WebUI's operationIds embed the entire request path, for example
``generate_follow_ups_api_v1_tasks_follow_up_completions_post``.

A long name is legal MCP on its own, but a chat client namespaces each tool
before handing the list to a model API, and that API caps a function name at 64
printable characters. One over-long name makes the API reject the **whole**
request, so the conversation fails on every message rather than only on the
tool call.

Measured against this deployment (Open WebUI tracking ``:main``, FastMCP
3.4.11, 408 tool-eligible routes after the RouteMap filter): 60 names land at
exactly 56 characters, because FastMCP truncates there, so any prefix of nine
characters or more breaks them; with a 20-character prefix 154 of the 408 are
over the limit.

The scheme here keeps the same information at roughly one third the length:
``<group>_<action>``, where ``group`` is the operation's first tag and
``action`` is the operationId with its trailing path and HTTP-method segments
removed. It is deterministic - an operationId always maps to the same name -
so a tool call survives a pod restart, and it never exceeds the configured
budget: a name that would, keeps its head and gains a short digest of the
whole name instead of being silently truncated into a collision.

Environment
-----------
``OPENWEBUI_TOOL_NAME_SCHEME``
    ``short`` (default) applies this scheme. ``upstream`` passes no names at
    all, restoring FastMCP's operationId-derived behaviour.
``OPENWEBUI_TOOL_NAME_MAX_LENGTH``
    Budget for a generated name, default 36. Clamped to 16..64. 36 leaves room
    for a 28-character client prefix under the model API's 64-character cap.
"""

from __future__ import annotations

import hashlib
import os
import re
from typing import Any, Iterable

# Budget for one generated name. 36 + a 28-character client prefix = 64, the
# cap the model API enforces. See the module docstring for the measurements.
DEFAULT_MAX_LENGTH = 36

_MIN_LENGTH = 16
_MAX_LENGTH_LIMIT = 64

# Length of the digest tail kept on a name that had to be cut, "_" included.
_DIGEST_SUFFIX = 9

# HTTP methods that may appear as the trailing operationId segment.
_METHODS = ("get", "post", "put", "patch", "delete", "head", "options")


def _slug(text: str) -> str:
    """Identifier-safe lower-case form of arbitrary text (a path, a tag)."""
    return re.sub(r"_{2,}", "_", re.sub(r"[^0-9a-zA-Z]+", "_", text)).strip("_").lower()


def _normalise(text: str) -> str:
    """Lower-case an operationId and collapse repeated underscores."""
    return re.sub(r"_{2,}", "_", text.lower())


def scheme() -> str:
    """Naming scheme in effect: ``short`` or ``upstream``."""
    return (os.getenv("OPENWEBUI_TOOL_NAME_SCHEME") or "short").strip().lower()


def max_length() -> int:
    """Length budget for a generated name, clamped to a usable range."""
    raw = (os.getenv("OPENWEBUI_TOOL_NAME_MAX_LENGTH") or "").strip()
    try:
        value = int(raw) if raw else DEFAULT_MAX_LENGTH
    except ValueError:
        value = DEFAULT_MAX_LENGTH
    return max(_MIN_LENGTH, min(value, _MAX_LENGTH_LIMIT))


def short_name(
    method: str,
    path: str,
    operation_id: str | None,
    tags: Iterable[str] = (),
    limit: int = DEFAULT_MAX_LENGTH,
) -> str:
    """Return a short ``<group>_<action>`` name for one operation.

    Args:
        method: HTTP method of the route, any case.
        path: Route path as written in the OpenAPI spec (``/chats/{id}``).
        operation_id: The spec's operationId; the source of the action text.
        tags: The operation's tags; the first one becomes the group prefix.
        limit: Maximum length of the returned name.

    The trailing path and method are cut from the operationId rather than being
    carried over, because the group prefix already says which part of the API
    the tool belongs to and the path is recoverable from the action's own words
    and the tool's description.

    A route with no ``operationId`` keeps its path instead: there is nothing to
    strip redundancy from, and cutting it would collapse every such route onto
    something like ``misc_get``.
    """
    has_id = bool(operation_id)
    action = _normalise(operation_id) if has_id else _slug(f"{method} {path}")
    fallback = action

    slug_path = _slug(path or "")
    lower_method = (method or "").lower()

    # Longest suffix first: "_<path>_<method>" before "_<path>" before "_<method>",
    # so the whole trailing route is removed in one step when it is present.
    if has_id:
        for suffix in (f"_{slug_path}_{lower_method}", f"_{slug_path}", f"_{lower_method}"):
            if suffix and action.endswith(suffix) and len(action) > len(suffix):
                action = action[: -len(suffix)]
                break

    tag_list = [t for t in (tags or []) if t]
    group = _slug(tag_list[0]) if tag_list else "misc"

    if not action:
        name = f"{group}_{slug_path or lower_method}"
    elif action == group or action.startswith(f"{group}_"):
        name = action
    else:
        name = f"{group}_{action}"

    name = re.sub(r"_{2,}", "_", name).strip("_")
    if not name:
        name = fallback or "misc_unnamed"

    if len(name) > limit:
        # Deterministic digest of the full name: two operations that share a
        # head stay distinguishable instead of colliding as FastMCP truncates.
        digest = hashlib.sha1(name.encode()).hexdigest()[: _DIGEST_SUFFIX - 1]
        name = f"{name[: max(1, limit - _DIGEST_SUFFIX)].rstrip('_')}_{digest}"

    return name


def build_mcp_names(
    routes: Iterable[Any],
    limit: int | None = None,
) -> dict[str, str]:
    """Map every operationId in ``routes`` to a short name.

    Args:
        routes: Objects with ``method``, ``path``, ``operation_id`` and ``tags``
            attributes - FastMCP's ``HTTPRoute`` fits, as does anything shaped
            the same.
        limit: Length budget; defaults to :func:`max_length`.

    Returns:
        ``{operation_id: name}``, ready for FastMCP's ``mcp_names`` argument.
        Routes without an operationId are skipped, since that is the only key
        FastMCP looks up.
    """
    budget = max_length() if limit is None else limit
    names: dict[str, str] = {}
    for route in routes:
        operation_id = getattr(route, "operation_id", None)
        if not operation_id:
            continue
        names[operation_id] = short_name(
            getattr(route, "method", "") or "",
            getattr(route, "path", "") or "",
            operation_id,
            list(getattr(route, "tags", None) or []),
            budget,
        )
    return names
