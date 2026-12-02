#!/usr/bin/env python3
"""setup.onEnable: install Ossuary's two Hooks-page entries and read back the MCP registration. Standard library only.

Runs under the shell's python3 from /bin/bash -c with the host's minimal environment, so every path comes from
__file__ and nothing imports kiro_crew. The host has already registered the static `mcpServers` entry during
register_app, before this script runs; this script only reads it back. app.json is never written.

The hook store is the gateway's hooks.json (kiro_crew/hook_runtime/script_hooks.py, ScriptHookStore). It is
written the way the host writes it: under the same `hooks.json.lock` flock, the `hooks` list merged by id, every
other top-level key kept (webhook resume contexts live there), and an atomic replace. A second run changes nothing.

Exit status is non-zero when the MCP entry is missing or unresolvable, or when either hook could not be written.
"""
from __future__ import annotations

import fcntl
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _interpreter import ensure, preferred  # noqa: E402

# Before anything reads sys.executable: a hook command recorded under 3.9.6 would be inert, because the handler
# imports the backend, which needs 3.11.
ensure()

APP_ROOT = Path(__file__).resolve().parent.parent
HANDLER = APP_ROOT / ".kiro" / "hooks" / "ossuary_hook.py"
MCP_KEY = "ossuary:ossuary"
HOOK_IDS = ("ossuary-recall-gate", "ossuary-stop-gate")
HOOK_TIMEOUT = 10


def crew_home() -> Path:
    override = os.environ.get("KIROCREW_HOME")
    return Path(override) if override else Path.home() / ".kiro" / "crew"


def hooks_file() -> Path:
    return crew_home() / "hooks.json"


def agents_file() -> Path:
    return Path.home() / ".kiro" / "agents" / "kirocrew.json"


def hook_entries(python: str = sys.executable) -> list:
    """The two stored hooks. The matcher is `*` because the Hooks-page matcher is fnmatch; the handler picks the
    write tools by name. The command is absolute, because a hook runs with the gateway's working directory."""
    base = f"{shlex.quote(python)} {shlex.quote(str(HANDLER))}"
    common = {"matcher_mode": "glob", "skills": [], "timeout": HOOK_TIMEOUT, "enabled": True}
    return [
        {"id": HOOK_IDS[0], "name": "Ossuary recall gate", "event": "PreToolUse", "matcher": "*",
         "command": f"{base} pre-tool-use", **common},
        {"id": HOOK_IDS[1], "name": "Ossuary stop gate", "event": "Stop", "matcher": "",
         "command": f"{base} stop", **common},
    ]


@contextmanager
def locked(path: Path):
    """The host's lock discipline (kiro_crew/webhooks.py `locked`): an exclusive flock on `<file>.lock`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.parent / (path.name + ".lock"), "a+") as fd:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)


def read_store(path: Path) -> dict:
    """The whole file, or {} when absent. An unreadable file raises, so nothing overwrites what cannot be read."""
    if not path.exists():
        return {}
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict):
        raise ValueError(f"{path} root is not an object; refusing to overwrite it")
    if "hooks" in data and not isinstance(data["hooks"], list):
        raise ValueError(f"{path} hooks collection is not a list; refusing to overwrite it")
    return data


def write_store(path: Path, data: dict) -> None:
    fd, tmp = tempfile.mkstemp(prefix=".hooks.", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(json.dumps(data, indent=2).encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def upsert_hooks(path: Path, entries: list) -> list:
    """Merge `entries` into the store by id. Returns one (id, action) pair per entry."""
    actions = []
    with locked(path):
        data = read_store(path)
        hooks = list(data.get("hooks", []))
        for entry in entries:
            at = next((i for i, h in enumerate(hooks) if isinstance(h, dict) and h.get("id") == entry["id"]), None)
            if at is None:
                hooks.append(dict(entry))
                actions.append((entry["id"], "installed"))
                continue
            current = hooks[at]
            if all(current.get(k) == v for k, v in entry.items()):
                actions.append((entry["id"], "unchanged"))
                continue
            hooks[at] = {**current, **entry}  # the host's run counters survive an update
            actions.append((entry["id"], "updated"))
        if any(a != "unchanged" for _, a in actions):
            data["hooks"] = hooks
            write_store(path, data)
    return actions


def remove_hooks(path: Path, ids=HOOK_IDS) -> list:
    actions = []
    with locked(path):
        data = read_store(path)
        hooks = list(data.get("hooks", []))
        kept = [h for h in hooks if not (isinstance(h, dict) and h.get("id") in ids)]
        gone = {h.get("id") for h in hooks if isinstance(h, dict) and h.get("id") in ids}
        actions = [(i, "removed" if i in gone else "absent") for i in ids]
        if gone:
            data["hooks"] = kept
            write_store(path, data)
    return actions


def mcp_entry(path: Path | None = None):
    """(entry, None) for the `ossuary:ossuary` record in the host agent config, or (None, reason)."""
    path = path or agents_file()
    try:
        servers = json.loads(path.read_text(encoding="utf-8")).get("mcpServers")
    except (OSError, ValueError, AttributeError) as exc:
        return None, f"cannot read {MCP_KEY} from {path}: {exc}"
    if not isinstance(servers, dict) or MCP_KEY not in servers:
        return None, f"{path} has no {MCP_KEY} entry"
    return servers[MCP_KEY], None


def resolve_entry(entry: dict):
    """(interpreter, server.py, None) for a recorded entry, or (None, None, reason). The host stores the resolved
    form (an absolute interpreter, `-s`, an absolute launcher); a bare python3 is accepted too."""
    command, args = entry.get("command"), entry.get("args")
    if not isinstance(command, str) or not command:
        return None, None, "the entry has no command"
    exe = shutil.which(command) if os.sep not in command else (command if os.access(command, os.X_OK) else None)
    if not exe:
        return None, None, f"command {command!r} is not an executable interpreter"
    if not isinstance(args, list) or not args or not isinstance(args[-1], str):
        return None, None, "the entry has no args ending in mcp/server.py"
    server = Path(args[-1])
    if not server.is_absolute() or server.name != "server.py" or server.parent.name != "mcp" or not server.is_file():
        return None, None, f"the server operand {args[-1]!r} is not an existing absolute .../mcp/server.py"
    return exe, server, None


def gateway_pid():
    """The PID in the home's gateway.lock when that process is alive, else None."""
    try:
        pid = int((crew_home() / "gateway.lock").read_text().strip().split()[0])
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError, IndexError):
        return None


def main() -> int:
    failed = False
    print(f"ossuary: app root {APP_ROOT}")
    entry, why = mcp_entry()
    if entry is None:
        print(f"ossuary: FAIL mcp: {why}")
        failed = True
    else:
        exe, server, why = resolve_entry(entry)
        if why:
            print(f"ossuary: FAIL mcp {MCP_KEY}: {why}")
            failed = True
        else:
            print(f"ossuary: ok mcp {MCP_KEY} -> {exe} {server}")
    if not HANDLER.is_file():
        print(f"ossuary: FAIL hook handler missing at {HANDLER}")
        return 1
    try:
        for hook_id, action in upsert_hooks(hooks_file(), hook_entries(preferred())):
            print(f"ossuary: ok hook {hook_id} {action} in {hooks_file()}")
    except Exception as exc:
        print(f"ossuary: FAIL hooks: {type(exc).__name__}: {exc}")
        failed = True
    if gateway_pid() is not None:
        # A running gateway holds hooks.json in memory (ScriptHookStore is loaded once at start), so it fires the
        # new entries only after it reloads the file.
        print("ossuary: note a running gateway reads hooks.json at start; run `kirocrew restart` to load the hooks")
    doctor = APP_ROOT / "scripts" / "doctor.py"
    try:
        out = subprocess.run([sys.executable, str(doctor)], capture_output=True, text=True, timeout=60)
        for line in out.stdout.splitlines():
            print(f"ossuary: doctor {line}")
        if out.returncode != 0:
            print(f"ossuary: doctor exited {out.returncode}; run `{sys.executable} {doctor}` for the full report")
            failed = True
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"ossuary: doctor could not run ({exc}); run `python3 {doctor}`")
        failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
