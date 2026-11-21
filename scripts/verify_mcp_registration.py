#!/usr/bin/env python3
"""Prove that the Ossuary MCP server is registered and answers, without a human reading a screen. Standard library only.

1. Read the `ossuary:ossuary` entry from the host's agent config and print it verbatim.
2. Check that its command resolves to an interpreter and its last argument is the installed `mcp/server.py`.
3. Spawn that exact recorded command from /tmp, send initialize, tools/list and one get_obligations call, close stdin.
4. Require exactly the five tool names. Exit 1 listing what is missing or extra.
Compare step 1 with `registered_app_mcp_servers()` from inside the gateway when checking a live install; this
script cannot import the gateway.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEY = "ossuary:ossuary"
FIVE = ("record_claim", "recall_claims", "validate_claim", "supersede_claim", "get_obligations")
DEFAULT_AGENTS_FILE = Path.home() / ".kiro" / "agents" / "kirocrew.json"


def fail(message: str) -> int:
    print(f"FAIL: {message}")
    return 1


def read_entry(agents_file: Path):
    """(entry, count of entries whose key starts with 'ossuary:'), or (None, message)."""
    try:
        config = json.loads(agents_file.read_text(encoding="utf-8"))
    except OSError as exc:
        return None, f"cannot read {agents_file}: {exc}"
    except ValueError as exc:
        return None, f"{agents_file} is not valid JSON: {exc}"
    servers = config.get("mcpServers") if isinstance(config, dict) else None
    if not isinstance(servers, dict):
        return None, f"{agents_file} has no mcpServers object"
    ours = [k for k in servers if k.startswith("ossuary:")]
    if KEY not in servers:
        return None, (f"no {KEY} registration exists in {agents_file}; the registration is gone, "
                      f"or the app was never enabled (entries starting 'ossuary:': {ours or 'none'})")
    return (servers[KEY], len(ours)), None


def resolve_command(entry: dict):
    command, args = entry.get("command"), entry.get("args")
    if not isinstance(command, str) or not command:
        return None, None, "the entry has no command"
    if not isinstance(args, list) or not args or not all(isinstance(a, str) for a in args):
        return None, None, "the entry has no args list ending in the server path"
    exe = shutil.which(command) if os.sep not in command else (command if os.access(command, os.X_OK) else None)
    if exe is None:
        return None, None, f"command {command!r} does not resolve to an executable interpreter"
    operand = Path(args[-1])
    if not operand.is_absolute():
        return None, None, f"the server operand {args[-1]!r} is not absolute, so a host working directory could change it"
    if operand.name != "server.py" or operand.parent.name != "mcp" or not operand.is_file():
        return None, None, f"the server operand {operand} is not an existing .../mcp/server.py"
    if not (operand.parent.parent / "backend" / "trace_store.py").is_file():
        return None, None, f"{operand.parent.parent} has no backend/trace_store.py, so it is not an Ossuary install"
    return exe, operand, None


def spawn(entry: dict, call: bool, timeout: float):
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "verify", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    if call:
        requests.append({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                         "params": {"name": "get_obligations", "arguments": {}}})
    env = dict(os.environ, **(entry.get("env") or {}))
    proc = subprocess.run([entry["command"], *entry["args"]], input="".join(json.dumps(r) + "\n" for r in requests),
                          capture_output=True, text=True, cwd=os.path.realpath("/tmp"), env=env, timeout=timeout)
    replies, bad = {}, []
    for line in proc.stdout.splitlines():
        try:
            msg = json.loads(line)
        except ValueError:
            bad.append(line)
            continue
        replies[msg.get("id")] = msg
    return proc, replies, bad


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--agents-file", type=Path, default=DEFAULT_AGENTS_FILE)
    p.add_argument("--allow-checkout", action="store_true", help="accept a server path inside this checkout (tests only)")
    p.add_argument("--skip-call", action="store_true", help="do not call get_obligations")
    p.add_argument("--timeout", type=float, default=30)
    args = p.parse_args(argv)

    got, problem = read_entry(args.agents_file)
    if problem:
        return fail(problem)
    entry, count = got
    print(f"{KEY} from {args.agents_file}:")
    print(json.dumps(entry, indent=2, sort_keys=True))
    if count != 1:
        return fail(f"expected exactly one entry starting 'ossuary:', found {count}")
    exe, operand, problem = resolve_command(entry)
    if problem:
        return fail(problem)
    print(f"PASS: command resolves to {exe}")
    if not args.allow_checkout and ROOT in operand.resolve().parents:
        return fail(f"{operand} is inside this checkout ({ROOT}); the registration must point at the installed copy")
    print(f"PASS: server operand is {operand}")

    try:
        proc, replies, bad = spawn(entry, not args.skip_call, args.timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return fail(f"the recorded command did not run from /tmp: {type(exc).__name__}: {exc}")
    if bad:
        return fail(f"stdout carried a line that is not JSON: {bad[0][:120]!r}")
    if 1 not in replies or "result" not in replies[1]:
        return fail(f"initialize got no result (exit {proc.returncode}); stderr: {proc.stderr.strip()[:300]!r}")
    print(f"PASS: initialize answered, protocolVersion {replies[1]['result'].get('protocolVersion')}")
    names = [t.get("name") for t in replies.get(2, {}).get("result", {}).get("tools", [])]
    missing, extra = sorted(set(FIVE) - set(names)), sorted(set(names) - set(FIVE))
    if missing or extra or len(names) != len(set(names)):
        return fail(f"tools/list returned {names}; missing {missing}, extra {extra}")
    print("PASS: tools/list returned " + ", ".join(sorted(names)))
    if not args.skip_call:
        result = replies.get(3, {}).get("result")
        if result is None:
            return fail(f"get_obligations got no result: {replies.get(3)}")
        text = result["content"][0]["text"]
        if result.get("isError"):
            print(f"NOTE: get_obligations answered with an error result, which proves dispatch: {text}")
        else:
            print(f"PASS: get_obligations returned {len(json.loads(text))} entries")
    return 0


if __name__ == "__main__":
    sys.exit(main())
