#!/usr/bin/env python3
"""Ossuary's install check. Standard library only; it imports neither kiro_crew nor this app's backend.

It prints one line per item and exits 1 when any item fails:
  the manifest parses and every path it declares exists;
  both hook ids are in the Hooks-page store, their interpreter exists and is the app's own (repair: python3
  scripts/register_hooks.py);
  the `ossuary:ossuary` entry is in ~/.kiro/agents/kirocrew.json, its command is an interpreter and its last
  argument is an existing mcp/server.py, and that exact command answers initialize and tools/list;
  the hook handler exits 2 on an empty PreToolUse event;
  the cron's script target exists and defines run(ctx), and the runtime config path it reads is named;
  no claim in the ledger anchors a file under a `dist/` directory, which the index skips as build output and the
  append-only store cannot drop;
  the installed tree matches the source its install record names, file for file and byte for byte, so the private
  material a path install copies in is a failure and not something an operator has to notice.
KiroCrew 0.13.0's own doctor does not name a dropped MCP server (#38427); this one does.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import shlex
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import register_hooks as rh  # noqa: E402
from _interpreter import gateway_python  # noqa: E402

ROOT = rh.APP_ROOT
FIVE = {"record_claim", "recall_claims", "validate_claim", "supersede_claim", "get_obligations"}
SKIP_DIRS = {"data", "node_modules", "__pycache__", ".git", ".venv", ".pytest_cache"}
SKIP_NAMES = {"installed.json", "app-crons.json"}
problems: list = []


def ok(text: str) -> None:
    print(f"ok    {text}")


def bad(text: str) -> None:
    print(f"FAIL  {text}")
    problems.append(text)


def manifest() -> dict | None:
    try:
        m = json.loads((ROOT / "app.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        bad(f"app.json does not parse: {exc}")
        return None
    ok(f"app.json parses: {m.get('name')} {m.get('version')}, minKiroCrewVersion {m.get('minKiroCrewVersion')}")
    paths = ["ui/" + m["ui"]["entry"]] + ["ui/" + t["entry"] for t in m["contributes"]["panelTabs"]]
    paths += list(m["agents"]) + list(m["skills"]) + list(m["sops"]) + [m["iconPath"]]
    paths += [c["script"].split(":")[0] for c in m.get("crons", [])]
    for srv in m.get("mcpServers", {}).values():
        paths += [a for a in srv.get("args", []) if a.endswith(".py")]
    missing = [p for p in paths if not (ROOT / p).exists()]
    if missing:
        bad(f"declared paths missing: {missing}")
    else:
        ok(f"{len(paths)} declared paths exist")
    return m


def hooks() -> None:
    path = rh.hooks_file()
    try:
        data = rh.read_store(path)
    except Exception as exc:
        bad(f"hook store {path} is unreadable: {exc}")
        return
    by_id = {h.get("id"): h for h in data.get("hooks", []) if isinstance(h, dict)}
    for hook_id in rh.HOOK_IDS:
        h = by_id.get(hook_id)
        if h is None:
            bad(f"hook {hook_id} is not in {path}; repair: python3 scripts/register_hooks.py")
        else:
            ok(f"hook {hook_id} ({h.get('event')}, matcher {h.get('matcher')!r}, enabled {h.get('enabled')}): {h.get('command')}")
            interpreter(hook_id, h.get("command") or "")


def interpreter(hook_id: str, command: str) -> None:
    """The stored command has to name an executable interpreter, and the app's own when the app is installed.

    The enable step records whatever `python3` resolves to there, so a store written under an older registration
    names Homebrew's interpreter on this machine. An upgrade can move that path and both hooks then fire nothing,
    which is silent. Only compared against the app's interpreter when one is found, because a tree that is not
    installed records the interpreter the enable step itself ran on."""
    try:
        exe = shlex.split(command)[0]
    except (IndexError, ValueError):
        bad(f"hook {hook_id} has no readable command: {command!r}")
        return
    if not os.access(exe, os.X_OK):
        bad(f"hook {hook_id} names {exe}, which is not an executable; repair: python3 scripts/register_hooks.py")
        return
    app = gateway_python()
    if app and exe != app:
        bad(f"hook {hook_id} runs on {exe}, not the app's own {app}; repair: python3 scripts/register_hooks.py")
        return
    ok(f"hook {hook_id} runs on {exe}" + (" (the app's own)" if app else ""))


def mcp() -> None:
    entry, why = rh.mcp_entry()
    if entry is None:
        bad(f"MCP server ossuary: {why}; enable the app while the gateway runs")
        return
    ok(f"{rh.MCP_KEY} entry: {json.dumps(entry, sort_keys=True)}")
    exe, server, why = rh.resolve_entry(entry)
    if why:
        bad(f"MCP server ossuary: {why}")
        return
    ok(f"MCP command resolves: {exe}; server operand {server}")
    reqs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
    try:
        out = subprocess.run([entry["command"], *entry["args"]], input="".join(json.dumps(r) + "\n" for r in reqs),
                             capture_output=True, text=True, cwd="/tmp", timeout=30,
                             env=dict(os.environ, **(entry.get("env") or {})))
        replies = {m.get("id"): m for m in map(json.loads, out.stdout.splitlines())}
        names = {t["name"] for t in replies[2]["result"]["tools"]}
    except Exception as exc:
        bad(f"MCP server ossuary did not answer from /tmp: {type(exc).__name__}: {exc}")
        return
    if names != FIVE:
        bad(f"MCP server ossuary lists {sorted(names)}, not the five tools")
    else:
        ok(f"MCP server ossuary answered from /tmp with {len(names)} tools")


def gate() -> None:
    handler = ROOT / ".kiro" / "hooks" / "ossuary_hook.py"
    try:
        out = subprocess.run([sys.executable, str(handler), "pre-tool-use"], input="", capture_output=True,
                             text=True, timeout=15, cwd="/")
    except (OSError, subprocess.SubprocessError) as exc:
        bad(f"hook handler did not run: {exc}")
        return
    if out.returncode == 2:
        ok("hook handler exits 2 on an empty PreToolUse event")
    else:
        bad(f"hook handler exited {out.returncode} on an empty event, not 2")


def data_dir(m: dict | None) -> tuple[Path, str]:
    """(the data directory the app that is registered reads, which copy that is).

    The hooks and the MCP entry this check inspects belong to the installed copy under `~/.kiro/crew/apps/<name>`;
    the doctor is usually run from a source tree. Reading the source tree's own `data/config.json` reported a
    leftover run path as if it were the repository the app audits, which is a false report about the wrong
    app. The installed copy wins whenever it is there; a tree that is not installed reads itself, because that is
    what an app running where it was built reads."""
    name = (m or {}).get("name")
    if name:
        installed = rh.crew_home() / "apps" / name
        if (installed / "app.json").is_file():
            same = installed.resolve() == ROOT.resolve()
            return installed / "data", "this app" if same else f"the installed app at {installed}"
    return ROOT / "data", f"this tree at {ROOT}, not an installed app"


def cron(m: dict | None) -> None:
    data, which = data_dir(m)
    for c in (m or {}).get("crons", []):
        file, _, fn = c["script"].partition(":")
        path = ROOT / file
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError) as exc:
            bad(f"cron {c['name']}: {file} does not load: {exc}")
            continue
        if any(isinstance(n, ast.FunctionDef) and n.name == fn for n in tree.body):
            ok(f"cron {c['name']}: {file} defines {fn}(ctx); it reads {data / 'config.json'}")
        else:
            bad(f"cron {c['name']}: {file} has no top-level {fn}")
    cfg = data / "config.json"
    if cfg.exists():
        try:
            repo = json.loads(cfg.read_text(encoding="utf-8")).get("repoPath")
            ok(f"repoPath is {repo!r}, from {which}: {cfg}")
        except ValueError as exc:
            bad(f"{cfg} does not parse: {exc}")
    else:
        print(f"note  {cfg} is absent ({which}): repoPath is unset, so the gate passes every write until it is set")


def claims(m: dict | None) -> None:
    """A configured repository whose ledger is empty means the enable's indexer never ran.

    `setup.onEnable` chains the indexer, so an enable on a configured repository leaves claims behind. The 0.14.0 CLI
    enable prints only registration counts, not the indexer's line, so this count is the check that the index step
    actually happened."""
    data, which = data_dir(m)
    cfg = data / "config.json"
    if not cfg.is_file():
        return
    try:
        repo = json.loads(cfg.read_text(encoding="utf-8")).get("repoPath")
    except ValueError:
        return  # cron() already reports the file that does not parse
    if not repo:
        return
    db = data / "ledger" / "ossuary.db"
    if not db.is_file():
        bad(f"repoPath is {repo!r} but {db} is absent ({which}): the enable's indexer never ran")
        return
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            n = conn.execute("SELECT COUNT(*) FROM claims").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error as exc:
        bad(f"ledger {db} could not be read: {exc}")
        return
    if n:
        ok(f"ledger at {db} ({which}) holds {n} claim(s) for repoPath {repo!r}")
    else:
        bad(f"repoPath is {repo!r} but the ledger at {db} ({which}) holds no claims: the enable's indexer failed")


def bundles(m: dict | None) -> None:
    """Claims anchored in build output, which the index no longer writes.

    `dist/` is generated code, so a claim about a file there is noise in the Docket. The store is append-only, which
    means a claim written before that rule cannot be deleted: a rebuilt ledger is the only way to drop it."""
    data, which = data_dir(m)
    db = data / "ledger" / "ossuary.db"
    if not db.is_file():
        return
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            n = conn.execute(
                "SELECT COUNT(*) FROM claims c JOIN anchors a ON a.claim_id = c.claim_id "
                "WHERE a.kind = 'path_blob' AND (a.path LIKE 'dist/%' OR a.path LIKE '%/dist/%')").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error as exc:
        bad(f"ledger {db} could not be read: {exc}")
        return
    if n:
        print(f"note  {n} claim(s) in {db} ({which}) anchor a file under dist/, which the index skips now; "
              f"the store is append-only, so only a rebuilt ledger drops them")
    else:
        ok(f"no claim in {db} ({which}) anchors build output")


def _tree_files(app: Path) -> set:
    """Every file in an installed tree that is not app data or host metadata.

    `data/` is the app's own state and survives updates; `installed.json`, `app-crons.json` and the dependency
    markers are written by the host on install. Everything else has to come from the source."""
    files = set()
    for path in app.rglob("*"):
        rel = path.relative_to(app)
        if any(part in SKIP_DIRS or part.startswith(".kirocrew-deps") for part in rel.parts):
            continue
        if not path.is_file() or rel.name in SKIP_NAMES or rel.suffix == ".pyc":
            continue
        files.add(rel.as_posix())
    return files


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def installed_tree(m: dict | None) -> None:
    """The installed files against the source its install record names.

    A path install copies the directory as it is, and the host's ignore list is only `node_modules`, `.git`,
    `.venv`, `__pycache__` and its own metadata: ignored folders travel with it, so the install can hold notes,
    caches and scripts that never shipped, and nothing above reports that. A URL install is a clone of a commit
    and holds the tracked files alone. Comparing the two trees is the check, and it runs from either side.

    Names first, because copied-in material is the failure this exists for; then bytes, because an install that
    predates its source serves the old code while every path still resolves, which is the other silent state."""
    name = (m or {}).get("name")
    if not name:
        return
    app = rh.crew_home() / "apps" / name
    record = app / "installed.json"
    if not record.is_file():
        print(f"note  {app} is not an installed app, so there is no recorded source to compare: expected in a checkout")
        return
    try:
        raw = json.loads(record.read_text(encoding="utf-8")).get("source")
    except (OSError, ValueError) as exc:
        bad(f"{record} does not parse: {exc}")
        return
    if not isinstance(raw, str) or not raw:
        bad(f"{record} records no source, so `kirocrew app update {name}` has nothing to rebuild from")
        return
    source = Path(raw)
    if not source.is_dir():
        bad(f"{record} names the source {source}, which is not a directory; repair: install from the git URL again")
        return
    try:
        out = subprocess.run(["git", "-C", str(source), "ls-files"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        bad(f"git could not read the source {source}: {exc}")
        return
    if out.returncode != 0:
        print(f"note  the source {source} is not a git checkout, so it has no file list to compare: "
              f"an install copied from it is unchecked here")
        return
    tracked = {line for line in out.stdout.splitlines() if line}
    files = _tree_files(app)
    extra, missing = sorted(files - tracked), sorted(tracked - files)
    if extra:
        bad(f"{len(extra)} file(s) in {app} are not in its source {source}: {', '.join(extra[:5])}"
            f"{', ...' if len(extra) > 5 else ''}; a path install copies ignored material, so install from the git URL")
        return
    if missing:
        bad(f"{len(missing)} file(s) of {source} are not in {app}: {', '.join(missing[:5])}"
            f"{', ...' if len(missing) > 5 else ''}; repair: `kirocrew app update {name}`")
        return
    changed = [rel for rel in sorted(files) if _digest(app / rel) != _digest(source / rel)]
    if changed:
        bad(f"{len(changed)} file(s) in {app} differ from {source}: {', '.join(changed[:5])}"
            f"{', ...' if len(changed) > 5 else ''}; repair: `kirocrew app update {name}`")
        return
    head = subprocess.run(["git", "-C", str(source), "rev-parse", "--short", "HEAD"], capture_output=True,
                          text=True, timeout=60).stdout.strip()
    ok(f"installed tree {app} matches its source {source}{' at ' + head if head else ''}: {len(files)} files, same bytes")


def gateway_started_at(pid: int) -> float | None:
    """The epoch second the gateway process started, or None when ps cannot say.

    A running gateway loads hooks.json once, at start. The file's mtime against this value is how the doctor tells
    an enable whose entries are live from one whose entries are waiting for a restart.
    """
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10)
        return time.mktime(time.strptime(" ".join(out.stdout.split()), "%a %b %d %H:%M:%S %Y"))
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def hooks_after_start(hooks_mtime: float | None, started_at: float | None) -> bool:
    """Whether the hook store was written after the gateway that reads it started, which leaves the hooks inert."""
    return bool(hooks_mtime and started_at and hooks_mtime > started_at + 1)


def main() -> int:
    print(f"ossuary doctor: app root {ROOT}, python {sys.version.split()[0]}")
    m = manifest()
    hooks()
    mcp()
    gate()
    cron(m)
    claims(m)
    bundles(m)
    installed_tree(m)
    pid = rh.gateway_pid()
    print(f"note  gateway {'running, pid ' + str(pid) if pid else 'not running'}")
    if pid:
        try:
            written = rh.hooks_file().stat().st_mtime
        except OSError:
            written = None
        if hooks_after_start(written, gateway_started_at(pid)):
            print("note  hooks.json changed after the gateway started; a running gateway loads it at start, so "
                  "restart the gateway if the gate is not firing")
    print(f"{'FAIL' if problems else 'ok'}    {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
