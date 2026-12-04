#!/usr/bin/env python3
"""Ossuary's hook handler: the only place the gate logic lives. Standard library and this app's backend only.

  ossuary_hook.py pre-tool-use   PreToolUse: block a write to a claimed path that has no fresh recall ticket
  (a path with no claim anchored to it passes: there is nothing to recall)
  ossuary_hook.py stop           Stop: re-check what the new HEAD touched, let the index follow it, then ask for
  one more turn when a belief an agent recorded drifted and nothing answered it

Both the Hooks-page store (installed by scripts/register_hooks.py) and the repo's recall-gate.json call this file.
Every path is resolved from __file__, because the gateway runs hooks from its own working directory with an
allowlisted environment. The repository is not: both events carry the session's `cwd` and a write carries its
target path, so one install answers for whichever repository the session is in, and `repoPath` is the fallback for
a host that supplies neither. PreToolUse reads the store with a read-only SQLite connection: a hook subprocess holds
no app token, so the in-gateway recall-ticket route is not reachable from here. Stop needs the write lock: it is
what records the check that makes a stale row visible without anyone calling a tool, so it opens the store for
writing (WAL, short busy timeout) and gives itself a wall-clock budget. No traceback reaches stderr.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = APP_ROOT / "data"
STORE = DATA_DIR / "ledger" / "ossuary.db"
STOP_FILE = DATA_DIR / "stop-refusal.json"
TIMEOUT_S = 3
# The installed hook timeout is 10s. Re-checking stops before this so the refusal always gets out; the claim
# cap in backend/indexer.py bounds the check that runs before the budget is consulted.
WORK_BUDGET_S = 8.0
BLOCK, ALLOW = 2, 0
# The write tools, by every name they arrive under. The Hooks-page matcher is fnmatch, so the stored row matches
# `*` and this set decides; the live dashboard write arrived as "Write File".
WRITE_TOOLS = {"write", "fs_write", "str_replace", "Write File", "Append to File", "fs_append"}

if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))


def note(text: str) -> None:
    print(f"ossuary: {text}", file=sys.stderr, flush=True)


def git(repo: str, *args: str) -> str:
    out = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=TIMEOUT_S,
                         env=dict(os.environ, GIT_OPTIONAL_LOCKS="0", LC_ALL="C"))
    if out.returncode != 0:
        raise RuntimeError(f"git {args[0]} failed: {out.stderr.strip()[:200]}")
    return out.stdout.strip()


def configured_repo() -> str | None:
    try:
        value = json.loads((DATA_DIR / "config.json").read_text(encoding="utf-8")).get("repoPath")
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) and value.strip() else None


def repo_for(path: str | None, cwd: str | None) -> str | None:
    """The repository a write or a turn belongs to: the write path's work tree, then the session's cwd, then repoPath.

    A relative path is joined to the session's cwd before the tree is looked up, because that is where the host's
    tool call ran. A path that is inside no work tree yields no candidate, and the next one is tried.
    """
    from backend import trace_store

    start = path
    if start and not os.path.isabs(start) and cwd:
        start = os.path.join(cwd, start)
    for candidate in (start, cwd):
        if not candidate:
            continue
        base = candidate if os.path.isdir(candidate) else os.path.dirname(candidate)
        found = trace_store.repo_for(base)
        if found:
            return found
    return configured_repo()


def read_only_store() -> sqlite3.Connection:
    if not STORE.exists():
        raise FileNotFoundError(f"no ledger at {STORE}")
    conn = sqlite3.connect(f"file:{STORE}?mode=ro", uri=True, timeout=TIMEOUT_S)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={TIMEOUT_S * 1000}")
    return conn


def read_event() -> dict | None:
    """The event object, or None when stdin is empty or not a JSON object. A hook that cannot read its event
    cannot tell a write from a read, so PreToolUse treats None as a block."""
    try:
        event = json.loads(sys.stdin.read())
    except ValueError:
        return None
    return event if isinstance(event, dict) else None


# ---------------------------------------------------------------- PreToolUse
def repository_relative(repo: str, raw: str) -> str | None:
    """The repository-relative key for `raw`, or None when the path is outside this repository.

    An absolute path inside the repository is made relative, because the live dashboard write carries absolute
    paths. A relative path is taken against the repository root, as recall does. `./` is stripped, and a `..`
    segment or a path that resolves outside the root raises ValueError, which the caller turns into a block.
    """
    from backend import trace_store

    root = os.path.realpath(repo)
    if os.path.isabs(raw):
        real = os.path.realpath(raw)
        if real != root and not real.startswith(root + os.sep):
            return None
        raw = os.path.relpath(real, root)
    try:
        return trace_store.normalize_repo_path(root, raw)
    except trace_store.InvalidAnchorPath as exc:
        raise ValueError(str(exc)) from exc


def pre_tool_use(event: dict) -> int:
    if event.get("hook_event_name") != "PreToolUse":
        return ALLOW
    tool = event.get("tool_name")
    if tool not in WRITE_TOOLS:
        return ALLOW
    tool_input = event.get("tool_input")
    raw = tool_input.get("path") if isinstance(tool_input, dict) else None
    if not isinstance(raw, str) or not raw:
        # 0.13.0 drops tool_input when the display text is not JSON (#32830); the Stop hook covers this edit.
        note(f"{tool} carried no path; left to the Stop hook")
        return ALLOW
    from backend import recall

    cwd = event.get("cwd") if isinstance(event.get("cwd"), str) else None
    repo = repo_for(raw, cwd)
    if repo is None:
        note("no git work tree for this write and no repoPath configured; allowing")
        return ALLOW
    head = None
    try:
        head = git(repo, "rev-parse", "HEAD")
        rel = repository_relative(repo, raw)
        if rel is None:
            return ALLOW  # a file outside the configured repository is not this gate's to judge
        with read_only_store() as conn:
            if not recall.path_is_covered(conn, os.path.realpath(repo), rel):
                # The common case, so it says nothing: most writes touch a file no belief anchors, and a line per
                # write is noise in the gateway log and, where a host shows hook output, in the turn itself. The
                # notes below are for the two states a reader would want to know about, an unset repo and a tool
                # that carried no path; this one is simply an allow.
                return ALLOW
            decision = recall.gate_decision(conn, repo, rel, head)
        if decision.allow:
            return ALLOW
        print(decision.message, file=sys.stderr, flush=True)
        return BLOCK
    except Exception as exc:  # fail closed: any error is a block with the one sentence
        print(recall.deny_message(raw, head), file=sys.stderr, flush=True)
        note(f"gate error: {type(exc).__name__}: {str(exc)[:200]}")
        return BLOCK


# ---------------------------------------------------------------- Stop
def load_refusals() -> dict:
    try:
        got = json.loads(STOP_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def save_refusal(key: str, head: str) -> None:
    """Add one `<session_key>|<repo>|<HEAD>` entry. Other sessions' entries are kept."""
    entries = load_refusals()
    entries[key] = head
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STOP_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(entries, sort_keys=True, indent=1), encoding="utf-8")
    os.replace(tmp, STOP_FILE)


def baseline(conn, session_key: str, repo: str, entries: dict, repo_id: str) -> str | None:
    """The newest HEAD this session was refused at in this repository, else that repository's first check.

    The repository is part of the key: one session can move between work trees, and a baseline from another one
    is a commit that this repository may not even contain.
    """
    prefix = f"{session_key}|{repo}|"
    mine = [v for k, v in entries.items() if k.startswith(prefix)]
    if mine:
        return mine[-1]
    row = conn.execute(
        "SELECT k.head_at_check FROM checks k JOIN claims c ON c.claim_id = k.claim_id "
        "WHERE c.repo_id = ? AND k.head_at_check IS NOT NULL ORDER BY k.check_id LIMIT 1", (repo_id,)).fetchone()
    return row["head_at_check"] if row else None


def drifted_paths(conn, repo: str, head: str, since: str | None) -> list:
    """Anchored files whose blob at HEAD differs from the recorded blob and that changed after `since`, among claims
    that are not QUARANTINED or SUPERSEDED, with no claim recorded at HEAD anchoring the same file.

    Index claims are left out: they are observations the index keeps current itself (backend/indexer.py), and
    asking an agent to answer for one would be a refusal with nothing behind it. Other repositories are left out
    too: the store can hold more than one, and a path is not unique across them. Without that filter a claim on
    `tests/test_service.py` in a repository that once used this same directory refused a turn in a repository
    that has no such file, which is a block with nothing behind it as well."""
    from backend import indexer

    rows = conn.execute(
        "SELECT a.path, a.blob_sha, c.commit_sha FROM anchors a JOIN claims c ON c.claim_id = a.claim_id "
        "LEFT JOIN dockets d ON d.claim_id = a.claim_id WHERE a.kind = 'path_blob' AND c.repo_id = ? "
        "AND c.author_agent != ? AND COALESCE(d.state, '') NOT IN ('QUARANTINED', 'SUPERSEDED') "
        "ORDER BY a.path", (os.path.realpath(repo), indexer.AUTHOR)).fetchall()
    fresh = {r["path"] for r in rows if r["commit_sha"] == head}
    changed = None
    if since and since != head:
        try:
            changed = set(git(repo, "diff", "--name-only", f"{since}..{head}").splitlines())
        except RuntimeError:
            changed = None  # an unreachable baseline counts every drift
    out = []
    for r in rows:
        path = r["path"]
        if path in out or path in fresh or (changed is not None and path not in changed):
            continue
        try:
            current = git(repo, "rev-parse", f"{head}:{path}")
        except RuntimeError:
            current = None  # the path is gone at HEAD, which is drift too
        if current != r["blob_sha"]:
            out.append(path)
    return out


def maintain(conn, repo: str, deadline: float) -> None:
    """After a turn: re-check what the new HEAD touched and refresh the index claims that moved.

    Best effort by construction. A hook that cannot keep the Docket current must still be able to refuse a
    turn, so every failure is a line on stderr and the caller carries on. Seeding the index is the panel's job
    (`POST /index`), not this hook's: a turn must not spend its ten seconds reading a repository for the first time.
    """
    from backend import indexer
    try:
        repo_id = os.path.realpath(repo)
        counts = indexer.maintain(conn, repo, repo_id=repo_id, deadline=deadline)
        if counts["checked"] or counts["refreshed"]:
            note(f"re-checked {counts['checked']}, refreshed {counts['refreshed']}")
    except Exception as exc:
        note(f"index update skipped: {type(exc).__name__}: {str(exc)[:200]}")


def stop(event: dict) -> int:
    if event.get("hook_event_name") != "Stop":
        return ALLOW
    session_key = event.get("session_key")
    if not isinstance(session_key, str) or not session_key:
        note("Stop carried no session_key; not refusing")
        return ALLOW
    cwd = event.get("cwd") if isinstance(event.get("cwd"), str) else None
    repo = repo_for(None, cwd)
    if repo is None:
        note("no git work tree for this turn and no repoPath configured; not refusing")
        return ALLOW
    try:
        head = git(repo, "rev-parse", "HEAD")
    except Exception as exc:
        note(f"cannot read HEAD: {type(exc).__name__}: {str(exc)[:200]}")
        return ALLOW
    key = f"{session_key}|{repo}|{head}"
    entries = load_refusals()
    if key in entries:
        return ALLOW
    deadline = time.monotonic() + WORK_BUDGET_S
    try:
        from backend import trace_store
        conn = trace_store.open_store(DATA_DIR, busy_timeout_ms=2000)
        try:
            maintain(conn, repo, deadline)
            paths = drifted_paths(conn, repo, head,
                                  baseline(conn, session_key, repo, entries, os.path.realpath(repo)))
        finally:
            conn.close()
    except Exception as exc:
        note(f"Stop check failed: {type(exc).__name__}: {str(exc)[:200]}")
        return ALLOW
    if not paths:
        return ALLOW
    shown = ", ".join(paths[:3]) + (f" and {len(paths) - 3} more" if len(paths) > 3 else "")
    reason = f"{shown} changed; record the belief or say why not"
    print(json.dumps({"decision": "block", "reason": reason}), flush=True)
    try:
        save_refusal(key, head)
    except OSError as exc:
        note(f"could not record the refusal: {exc}")
    return ALLOW


def main(argv) -> int:
    mode = argv[1] if len(argv) > 1 else ""
    event = read_event()
    try:
        if mode == "pre-tool-use":
            if event is None:
                note("pre-tool-use: stdin held no event object; blocking")
                return BLOCK
            return pre_tool_use(event)
        if mode == "stop":
            return stop(event or {})
    except Exception as exc:  # never a traceback; PreToolUse fails closed, Stop stays advisory
        note(f"{mode}: {type(exc).__name__}: {str(exc)[:200]}")
        return BLOCK if mode == "pre-tool-use" else ALLOW
    note(f"unknown mode {mode!r}; use pre-tool-use or stop")
    return BLOCK


if __name__ == "__main__":
    sys.exit(main(sys.argv))
