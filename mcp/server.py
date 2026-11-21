#!/usr/bin/env python3
"""Ossuary MCP server: newline-delimited JSON-RPC 2.0 over stdio. Standard library only.

stdout carries protocol messages and nothing else; every log line and traceback goes to stderr. The store and the
repository are resolved from this file's location (`<app root>/data`), never from the working directory.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) != sys.path[0]:
    sys.path.insert(0, str(ROOT))

from backend import trace_store  # noqa: E402
from mcp import schemas, tools  # noqa: E402

SERVER_NAME = "ossuary"
SERVER_VERSION = "0.1.0"
# The tool surface (tools/list, tools/call, text content, isError) is the same in all of these, so echoing a client's
# version from this list promises nothing the server does not do. A version outside it gets LATEST back.
SUPPORTED_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18")
LATEST_VERSION = SUPPORTED_VERSIONS[-1]

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = -32700, -32600, -32601, -32602, -32603


def _log(text: str) -> None:
    print(f"ossuary-mcp: {text}", file=sys.stderr, flush=True)


def _ok(id_, result) -> dict:
    return {"jsonrpc": "2.0", "id": id_, "result": result}


def _err(id_, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


def handle(ctx: tools.Context, msg):
    """One decoded message to one response dict, or None for a notification."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return _err(msg.get("id") if isinstance(msg, dict) else None, INVALID_REQUEST,
                    "Each message must be one JSON-RPC 2.0 request object with a method.")
    method, id_, params = msg["method"], msg.get("id"), msg.get("params") or {}
    is_notification = "id" not in msg
    if is_notification:
        return None  # notifications/initialized, notifications/cancelled and the rest need no answer
    if not isinstance(params, dict):
        return _err(id_, INVALID_PARAMS, "params must be an object.")
    if method == "initialize":
        asked = params.get("protocolVersion")
        version = asked if asked in SUPPORTED_VERSIONS else LATEST_VERSION
        return _ok(id_, {"protocolVersion": version, "capabilities": {"tools": {}},
                         "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION}})
    if method == "ping":
        return _ok(id_, {})
    if method == "tools/list":
        return _ok(id_, {"tools": schemas.TOOLS})
    if method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str):
            return _err(id_, INVALID_PARAMS, "tools/call needs a tool name.")
        try:
            return _ok(id_, tools.call_tool(ctx, name, params.get("arguments")))
        except tools.UnknownTool:
            return _err(id_, INVALID_PARAMS, f"Unknown tool {name!r}; the tools are {', '.join(schemas.TOOL_NAMES)}.")
    return _err(id_, METHOD_NOT_FOUND, f"Method not found: {method}")


def serve(ctx: tools.Context, stdin, stdout) -> None:
    for raw in stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError as exc:
            reply = _err(None, PARSE_ERROR, f"Parse error: {exc}")
        else:
            try:
                reply = handle(ctx, msg)
            except Exception as exc:  # one bad request must not end the session
                _log(f"{type(exc).__name__}: {exc}")
                reply = _err(msg.get("id") if isinstance(msg, dict) else None, INTERNAL_ERROR,
                             f"Internal error: {type(exc).__name__}: {exc}")
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False, separators=(",", ":")) + "\n")
            stdout.flush()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--data-dir", type=Path, default=None, help="test seam; the manifest passes no arguments")
    args = p.parse_args(argv)
    data_dir = args.data_dir or trace_store.data_dir_for(__file__)
    real_out = sys.stdout
    if hasattr(real_out, "reconfigure"):
        real_out.reconfigure(encoding="utf-8", newline="\n")
    sys.stdout = sys.stderr  # a stray print() lands on stderr and cannot corrupt the stream
    ctx = tools.Context(data_dir)
    try:
        serve(ctx, (line.decode("utf-8", "replace") for line in sys.stdin.buffer), real_out)
    finally:
        ctx.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
