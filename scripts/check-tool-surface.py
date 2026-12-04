#!/usr/bin/env python3
"""Assert the advertised MCP tool surface stays usable by a chat client.

Two failure modes this guards, both measured on a real deployment rather than
invented:

1. Name length. FastMCP derives tool names from OpenAPI operationIds, and Open
   WebUI's operationIds embed the whole request path. A chat client namespaces
   each name with its server name (``mcp__<server>__<name>`` and similar) before
   handing the list to a model API that caps a function name at 64 printable
   characters, and rejects the entire request if any single name is longer. The
   conversation then fails on every message, not only on the tool call, and the
   error names neither the tool nor the server. 60 of this server's tools used
   to land at exactly 56 characters, where FastMCP truncates, so any prefix of
   nine characters or more broke them.

2. Irreversible mass deletes. The admin surface exposes DELETE /api/v1/chats/,
   DELETE /api/v1/files/all, DELETE /api/v1/memories/delete/user, POST
   /api/v1/retrieval/reset/db and friends, none of which takes a parameter: an
   empty argument object fires them and there is no undo.

Every capability below is matched by BOTH its short and its legacy name, so the
safety assertions hold whichever naming scheme the server runs. Keying them only
on the short names was wrong in the first draft of this script: it reported a
clean surface against a server that still exposed the parameterless
DELETE /api/v1/chats/, because that server calls the tool
delete_all_user_chats_api_v1_chats__delete. An absent-name assertion is only as
good as the name list behind it.

The spec is read live from the running Open WebUI at startup, so the surface
drifts underneath a running container. This check is what turns that drift from
a silent outage into a red build.

Stdlib only, Python >= 3.8, so it runs in the CI image with no install step.

  check-tool-surface.py http URL [--prefix-length N] [--max-length N]

Exits non-zero on any violation and prints every offending name.
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.request

PROTOCOL = "2025-03-26"
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": PROTOCOL,
        "capabilities": {},
        "clientInfo": {"name": "surface-check", "version": "1"},
    },
}
INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}
TOOLS = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}

# Model APIs cap a function name here; a name that fits under it on its own is
# still refused once the client has prefixed it.
API_NAME_LIMIT = 64

# Capabilities that must never be advertised. Each lists every name the same
# route can arrive under: the short name this project generates, and the
# operationId-derived name FastMCP falls back to.
MUST_BE_ABSENT = {
    "DELETE /api/v1/chats/": (
        "chats_delete_all_user_chats",
        "delete_all_user_chats_api_v1_chats",
        "delete_all_user_chats_api_v1_chats__delete",
    ),
    "DELETE /api/v1/files/all": (
        "files_delete_all_files",
        "delete_all_files_api_v1_files_all",
        "delete_all_files_api_v1_files_all_delete",
    ),
    "DELETE /api/v1/memories/delete/user": (
        "memories_delete_memory_by_user_id",
        "delete_memory_by_user_id_api_v1_memories_delete_user",
        "delete_memory_by_user_id_api_v1_memories_delete_user_delete",
    ),
    "POST /api/v1/memories/reset": (
        "memories_reset_memory_from_vector_db",
        "reset_memory_from_vector_db_api_v1_memories_reset",
        "reset_memory_from_vector_db_api_v1_memories_reset_post",
    ),
    "POST /api/v1/retrieval/reset/db": (
        "retrieval_reset_vector_db",
        "reset_vector_db_api_v1_retrieval_reset_db",
        "reset_vector_db_api_v1_retrieval_reset_db_post",
    ),
    "POST /api/v1/retrieval/reset/uploads": (
        "retrieval_reset_upload_dir",
        "reset_upload_dir_api_v1_retrieval_reset_uploads",
        "reset_upload_dir_api_v1_retrieval_reset_uploads_post",
    ),
    "DELETE /api/v1/models/delete/all": (
        "models_delete_all_models",
        "delete_all_models_api_v1_models_delete_all",
        "delete_all_models_api_v1_models_delete_all_delete",
    ),
}

# And the scoped equivalents that must survive, so the safety net does not
# quietly remove the ability to do the targeted version of the same job. Same
# both-names rule. This is the assertion that matters most: an exclusion list
# that silently swallows a working tool is a worse failure than the one it
# prevents, and it is how the chats-pattern bug in b4d2526 hid, since a tool
# count of 401 looked plausible either way.
MUST_BE_PRESENT = {
    "DELETE /api/v1/chats/{id}": (
        "chats_delete_chat_by_id",
        "delete_chat_by_id_api_v1_chats",
        "delete_chat_by_id_api_v1_chats__id__delete",
    ),
    "DELETE /api/v1/files/{id}": (
        "files_delete_file_by_id",
        "delete_file_by_id_api_v1_files",
        "delete_file_by_id_api_v1_files__id__delete",
    ),
    "GET /api/v1/chats/": (
        "chats_get_session_user_chat_list",
        "get_session_user_chat_list_api_v1_chats",
    ),
}


def post(url, body, headers):
    """POST one JSON-RPC message; return (message, session id). Handles SSE."""
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers=headers, method="POST"
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = resp.read().decode()
        ctype = resp.headers.get("Content-Type", "")
        sid = resp.headers.get("Mcp-Session-Id")
    if not raw.strip():
        return None, sid
    if "text/event-stream" in ctype:
        msgs = [
            json.loads(line[5:].strip())
            for line in raw.splitlines()
            if line.startswith("data:") and line[5:].strip()
        ]
        msgs = [m for m in msgs if m.get("id") == body.get("id")]
        return (msgs[-1] if msgs else None), sid
    return json.loads(raw), sid


def fetch_tools(url, wait):
    """Drive initialize + tools/list, waiting up to `wait`s for the server."""
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    deadline = time.time() + wait
    last = None
    while True:
        try:
            resp, sid = post(url, INIT, headers)
            break
        except urllib.error.HTTPError as exc:
            die(["initialize -> HTTP %s: %s" % (exc.code, exc.read()[:300])])
        except Exception as exc:  # not listening yet
            last = exc
            if time.time() > deadline:
                die(["server not reachable at %s after %ss: %s" % (url, wait, last)])
            time.sleep(1)
    if not resp or "error" in resp:
        die(["bad initialize response: %s" % json.dumps(resp)])
    if sid:
        headers["Mcp-Session-Id"] = sid
    try:
        post(url, INITIALIZED, headers)
        resp, _ = post(url, TOOLS, headers)
    except urllib.error.HTTPError as exc:
        die(["tools/list -> HTTP %s: %s" % (exc.code, exc.read()[:300])])
    if not resp or "error" in resp:
        die(["bad tools/list response: %s" % json.dumps(resp)])
    return resp.get("result", {}).get("tools", [])


def die(lines):
    """Print every violation and exit non-zero."""
    print("SURFACE FAIL:", file=sys.stderr)
    for line in lines:
        print("  " + line, file=sys.stderr)
    sys.exit(1)


def main(argv=None):
    """Run the assertions against a live MCP endpoint."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mode", choices=["http"], help="only http is supported")
    parser.add_argument("url", help="streamable-HTTP MCP endpoint, e.g. http://127.0.0.1:7999/mcp")
    parser.add_argument(
        "--prefix-length",
        type=int,
        default=28,
        help="length to assume for the client's mcp__<server>__ prefix (default 28)",
    )
    parser.add_argument(
        "--max-length",
        type=int,
        default=None,
        help="maximum bare name length; defaults to %s minus the prefix" % API_NAME_LIMIT,
    )
    parser.add_argument(
        "--min-tools", type=int, default=100, help="fail below this tool count (default 100)"
    )
    parser.add_argument(
        "--skip-naming",
        action="store_true",
        help="skip the length and duplicate-name checks, keeping only the safety ones",
    )
    parser.add_argument("--wait", type=int, default=90, help="seconds to wait for the server")
    args = parser.parse_args(argv)

    tools = fetch_tools(args.url, args.wait)
    names = [t.get("name", "") for t in tools]
    present = set(names)
    limit = (
        args.max_length
        if args.max_length is not None
        else API_NAME_LIMIT - args.prefix_length
    )

    violations = []
    if len(names) < args.min_tools:
        violations.append(
            "only %d tools advertised, expected at least %d" % (len(names), args.min_tools)
        )

    if not args.skip_naming:
        over = sorted(names, key=len, reverse=True)[:0] if False else sorted(
            (n for n in names if len(n) > limit), key=len, reverse=True
        )
        if over:
            violations.append(
                "%d name(s) over %d characters (budget = %d API limit - %d prefix); longest %d:"
                % (len(over), limit, API_NAME_LIMIT, args.prefix_length, len(over[0]))
            )
            violations.extend(over[:15])

        unprintable = sorted(n for n in names if not n or any(ord(c) < 32 or ord(c) > 126 for c in n))
        if unprintable:
            violations.append(
                "%d name(s) empty or outside printable ASCII: %r" % (len(unprintable), unprintable[:10])
            )

        seen = set()
        dupes = sorted({n for n in names if n in seen or seen.add(n)})
        if dupes:
            violations.append("duplicate names: %r" % dupes[:10])

    leaked = sorted(route for route, forms in MUST_BE_ABSENT.items() if present & set(forms))
    if leaked:
        violations.append(
            "irreversible mass-delete route(s) are advertised: "
            + "; ".join("%s as %r" % (route, sorted(present & set(MUST_BE_ABSENT[route]))) for route in leaked)
        )

    missing = sorted(route for route, forms in MUST_BE_PRESENT.items() if not present & set(forms))
    if missing:
        violations.append(
            "scoped tool(s) are gone - the exclusion net grew past the mass deletes: "
            + "; ".join(missing)
        )

    if violations:
        die(violations)

    longest = max(len(n) for n in names)
    print(
        "SURFACE OK: %d tools, longest name %d chars (budget %d), no duplicates, "
        "no mass-delete exposure" % (len(names), longest, limit)
    )


if __name__ == "__main__":
    main()
