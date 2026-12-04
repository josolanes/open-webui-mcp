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

2. Irreversible mass deletes. The admin surface exposed DELETE /api/v1/chats/,
   DELETE /api/v1/files/all, DELETE /api/v1/memories/delete/user, POST
   /api/v1/retrieval/reset/db and friends, none of which takes a parameter: an
   empty argument object fires them and there is no undo.

The spec is read live from the running Open WebUI at startup, so the surface
drifts underneath a running container. This check is what turns that drift from
a silent outage into a red build.

Stdlib only, Python >= 3.8, so it runs in the CI image with no install step.

  check-tool-surface.py http URL [--prefix-length N] [--max-length N]

Exits non-zero on the first violation and prints every offending name.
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

# Model APIs cap a function name here; a name that fits without the cap is
# still refused once the client has prefixed it.
API_NAME_LIMIT = 64

# Tools that must never be advertised. Keys are the short names this project
# generates; the tuple documents the route each one came from.
MUST_BE_ABSENT = {
    "chats_delete_all_user_chats": "DELETE /api/v1/chats/",
    "files_delete_all_files": "DELETE /api/v1/files/all",
    "memories_delete_memory_by_user_id": "DELETE /api/v1/memories/delete/user",
    "memories_reset_memory_from_vector_db": "POST /api/v1/memories/reset",
    "retrieval_reset_vector_db": "POST /api/v1/retrieval/reset/db",
    "retrieval_reset_upload_dir": "POST /api/v1/retrieval/reset/uploads",
    "models_delete_all_models": "DELETE /api/v1/models/delete/all",
}

# And the scoped equivalents that must survive, so the safety net does not
# quietly remove the ability to do the targeted version of the same job.
MUST_BE_PRESENT = {
    "chats_delete_chat_by_id": "DELETE /api/v1/chats/{id}",
    "files_delete_file_by_id": "DELETE /api/v1/files/{id}",
    "memories_delete_memory_by_id": "DELETE /api/v1/memories/delete/{memory_id}",
}


def fail(lines):
    """Print every violation and exit non-zero."""
    print("SURFACE FAIL:", file=sys.stderr)
    for line in lines:
        print("  " + line, file=sys.stderr)
    sys.exit(1)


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
    return json.loads(raw), resp.headers.get("Mcp-Session-Id")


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
            print("SURFACE FAIL: initialize -> HTTP %s: %s" % (exc.code, exc.read()[:300]), file=sys.stderr)
            sys.exit(1)
        except Exception as exc:  # not listening yet
            last = exc
            if time.time() > deadline:
                print("SURFACE FAIL: server not reachable at %s after %ss: %s" % (url, wait, last), file=sys.stderr)
                sys.exit(1)
            time.sleep(1)
    if not resp or "error" in resp:
        print("SURFACE FAIL: bad initialize response: %s" % json.dumps(resp), file=sys.stderr)
        sys.exit(1)
    if sid:
        headers["Mcp-Session-Id"] = sid
    try:
        post(url, INITIALIZED, headers)
        resp, _ = post(url, TOOLS, headers)
    except urllib.error.HTTPError as exc:
        print("SURFACE FAIL: tools/list -> HTTP %s: %s" % (exc.code, exc.read()[:300]), file=sys.stderr)
        sys.exit(1)
    if not resp or "error" in (resp or {}):
        print("SURFACE FAIL: bad tools/list response: %s" % json.dumps(resp), file=sys.stderr)
        sys.exit(1)
    return resp.get("result", {}).get("tools", [])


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
    parser.add_argument("--min-tools", type=int, default=100, help="fail below this tool count")
    parser.add_argument("--wait", type=int, default=90, help="seconds to wait for the server")
    args = parser.parse_args(argv)

    tools = fetch_tools(args.url, args.wait)
    names = [t.get("name", "") for t in tools]
    limit = args.max_length if args.max_length is not None else API_NAME_LIMIT - args.prefix_length

    violations = []
    if len(names) < args.min_tools:
        violations.append("only %d tools advertised, expected at least %d" % (len(names), args.min_tools))

    over = sorted(n for n in names if len(n) > limit)
    if over:
        violations.append(
            "%d name(s) over %d characters (budget = %d API limit - %d prefix); longest %d:"
            % (len(over), limit, API_NAME_LIMIT, args.prefix_length, max(len(n) for n in over))
        )
        violations.extend(over[:15])

    unprintable = sorted(
        n for n in names if any(ord(c) < 32 or ord(c) > 126 for c in n) or not n
    )
    if unprintable:
        violations.append("%d name(s) outside printable ASCII or empty: %r" % (len(unprintable), unprintable[:10]))

    seen = set()
    dupes = sorted({n for n in names if n in seen or seen.add(n)})
    if dupes:
        violations.append("duplicate names (FastMCP would have renamed these): %r" % dupes[:10])

    present = set(names)
    leaked = sorted(n for n in MUST_BE_ABSENT if n in present)
    if leaked:
        violations.append(
            "irreversible mass-delete tool(s) are advertised: "
            + ", ".join("%s (%s)" % (n, MUST_BE_ABSENT[n]) for n in leaked)
        )

    missing = sorted(n for n in MUST_BE_PRESENT if n not in present)
    if missing:
        violations.append(
            "scoped tool(s) went missing - the exclusion net grew past the mass deletes: "
            + ", ".join("%s (%s)" % (n, MUST_BE_PRESENT[n]) for n in missing)
        )

    if violations:
        fail(violations)

    longest = max(len(n) for n in names)
    print(
        "SURFACE OK: %d tools, longest name %d chars (budget %d), no duplicates, "
        "no mass-delete exposure" % (len(names), longest, limit)
    )


if __name__ == "__main__":
    main()
