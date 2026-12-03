"""The nightly sweep, the in-process Re-check, and the lesson file. No host import, no model, no network.

`run_sweep` checks every live claim at the HEAD of its own repository and deep-checks only claims whose cited
test file changed.
`revalidate_claim` is what the Re-check job runner calls in process. `write_lesson` appends one line to
`<data_dir>/lessons.jsonl`; `backend/routes.py` flushes those lines to the host.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import obituary, trace_store, validity

log = logging.getLogger(__name__)

LIVE_EXCLUDED = ("QUARANTINED", "SUPERSEDED")
DEAD = ("CONTRADICTED", "REFUTED")
LESSONS_FILE = "lessons.jsonl"
SUMMARY_FILE = "sweep-last.json"


class SweepError(Exception):
    """The sweep could not start: nothing was checked."""


def _now() -> str:
    return trace_store.utc_timestamp(datetime.now(timezone.utc))


def _open(store_path) -> "trace_store.sqlite3.Connection":
    store_path = Path(store_path)
    data_dir = store_path.parent.parent
    if trace_store.store_path(data_dir) != store_path:
        raise ValueError(f"store path must be <data_dir>/ledger/ossuary.db, got {store_path}")
    return trace_store.open_store(data_dir)


# ---------------------------------------------------------------- lessons

def lesson_rule(claim, state: str, head: str) -> str:
    """The rule text Crew stores. It carries the claim id, which is how a second write is refused."""
    return (f"Ossuary claim {claim.claim_id}: the belief \"{claim.claim_text}\" is {state} at commit {head[:7]}. "
            f"Re-verify it against the repository before relying on it.")


def _read_lines(data_dir) -> list:
    path = Path(data_dir) / LESSONS_FILE
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                out.append(json.loads(line))
            except ValueError:
                log.warning("ossuary: skipping an unreadable line in %s", path)
    return out


def _append(data_dir, record: dict) -> None:
    path = Path(data_dir) / LESSONS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def write_lesson(data_dir, claim_id: str, rule: str) -> bool:
    """Append one lesson line unless this claim id already has one. Returns whether a line was written."""
    if not isinstance(claim_id, str) or not claim_id or claim_id not in rule:
        raise ValueError("a lesson needs a claim id, and its rule text must carry that id")
    if any(r.get("kind") == "lesson" and r.get("claim_id") == claim_id for r in _read_lines(data_dir)):
        return False
    _append(data_dir, {"kind": "lesson", "claim_id": claim_id, "rule": rule, "category": "knowledge",
                       "written_at": _now()})
    return True


def pending_lessons(data_dir) -> list:
    """Lesson lines that have no `sent` line yet, in file order."""
    lines = _read_lines(data_dir)
    sent = {r.get("claim_id") for r in lines if r.get("kind") == "sent"}
    return [r for r in lines if r.get("kind") == "lesson" and r.get("claim_id") not in sent]


def mark_sent(data_dir, claim_id: str, outcome: str = "") -> None:
    _append(data_dir, {"kind": "sent", "claim_id": claim_id, "outcome": outcome, "sent_at": _now()})


def _lesson_if_dead(data_dir, conn, claim_id: str, state: str, head: str) -> bool:
    """Write a lesson for a claim that is CONTRADICTED or REFUTED. A failure is logged, never raised."""
    if state not in DEAD:
        return False
    try:
        claim = trace_store.get_claim(conn, claim_id)
        return write_lesson(data_dir, claim_id, lesson_rule(claim, state, head))
    except Exception:  # a lesson is a side effect; it must not fail a check or a sweep
        log.exception("ossuary: writing the lesson for %s failed", claim_id)
        return False


# ---------------------------------------------------------------- Re-check, in process

def revalidate_claim(data_dir, repo_path, claim_id: str, rerun_tests: bool = True, *, python=None) -> str:
    """One check of one claim at HEAD through the store's own write transaction, then its docket state.

    This is the Re-check job's body and the inline path of `POST /recheck`. With `rerun_tests` it is the deep
    path that can produce REFUTED. A claim that lands in CONTRADICTED or REFUTED gets a lesson line.
    """
    conn = trace_store.open_store(data_dir)
    try:
        if trace_store.get_claim(conn, claim_id) is None:
            raise trace_store.UnknownClaim(f"no claim {claim_id}")
        outcome = validity.check_claim(conn, repo_path, claim_id, rerun_tests=rerun_tests, python=python)
        docket = trace_store.get_docket(conn, claim_id)
        head = outcome.record.head_at_check if outcome.record else validity.GitSession(repo_path).head()
        _lesson_if_dead(data_dir, conn, claim_id, docket.state, head)
        return docket.state
    finally:
        conn.close()


# ---------------------------------------------------------------- the sweep

def _live(conn) -> dict:
    """claim_id -> (repo_id, state) for every claim the sweep may check, in claim-id order."""
    out = {}
    for r in conn.execute("SELECT c.claim_id, c.repo_id, d.state FROM claims c JOIN dockets d "
                          "ON d.claim_id = c.claim_id ORDER BY c.claim_id"):
        if r["state"] not in LIVE_EXCLUDED:
            out[r["claim_id"]] = (r["repo_id"], r["state"])
    return out


def _states(conn, ids) -> dict:
    return {cid: trace_store.get_docket(conn, cid).state for cid in ids}


def _write_summary(data_dir, summary: dict) -> None:
    path = Path(data_dir) / SUMMARY_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".sweep-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2, sort_keys=True)
    os.replace(tmp, path)


def _previous_start(data_dir) -> str | None:
    try:
        got = json.loads((Path(data_dir) / SUMMARY_FILE).read_text(encoding="utf-8")).get("started_at")
    except (OSError, ValueError, AttributeError):
        return None
    return got if isinstance(got, str) and got else None


def _render_obituary(store_path, repo_path, data_dir, since: str, until: str) -> dict:
    """The step after sweep-last.json. Any failure is returned as {"error": ...} and logged, never raised."""
    try:
        conn = _open(store_path)
        try:
            return obituary.write(conn, since, until, repo_path=repo_path, data_dir=data_dir)
        finally:
            conn.close()
    except Exception as exc:  # a render failure must not fail the sweep
        log.exception("ossuary: rendering the obituary after the sweep failed")
        return {"error": f"{type(exc).__name__}: {exc}", "since": since, "until": until}


def run_sweep(store_path, repo_path, data_dir, *, python=None) -> dict:
    """Check every live claim at the HEAD of its own repository, deep-check claims whose cited test changed, write
    lessons for new deaths.

    Raises SweepError, checking nothing, when the configured repository's HEAD cannot be read. Claims from another
    repository are checked against that repository's own tree and HEAD, and a claim whose repository is no longer a
    work tree is recorded in the summary's `errors` rather than checked against the wrong tree. A claim that raises
    is recorded there too and does not stop the others. Writes `<data_dir>/sweep-last.json`, then renders the
    obituary for the window since the previous sweep started (`backend/obituary.py`) and records its result under
    `obituary` in the same file. A render failure is recorded there and never fails the run.
    """
    started = _now()
    previous = _previous_start(data_dir)
    try:
        head = validity.GitSession(repo_path).head()
    except Exception as exc:
        raise SweepError(f"HEAD of {repo_path} cannot be read: {exc}") from exc
    conn = _open(store_path)
    errors: dict = {}
    shallow_failed: set = set()
    deep: list = []
    heads: dict = {}
    try:
        before = _live(conn)
        ids = sorted(before)
        groups: dict = {}
        for cid in ids:
            groups.setdefault(before[cid][0], []).append(cid)
        for repo_id, group in sorted(groups.items()):
            repo = trace_store.repo_for(repo_id)
            if repo is None:
                for cid in group:
                    errors[cid] = f"no git work tree at {repo_id}"
                    shallow_failed.add(cid)
                continue
            try:
                repo_head = heads[repo_id] = validity.GitSession(repo).head()
            except Exception as exc:
                for cid in group:
                    errors[cid] = f"{type(exc).__name__}: HEAD of {repo} cannot be read: {exc}"
                    shallow_failed.add(cid)
                continue
            try:
                validity.check_many(conn, repo, group, False, python=python)
            except Exception:
                for cid in group:          # isolate the claim that raised; the rest still get their check
                    try:
                        validity.check_claim(conn, repo, cid, False, python=python)
                    except Exception as exc:
                        errors[cid] = f"{type(exc).__name__}: {exc}"
                        shallow_failed.add(cid)
            for cid in group:
                if cid in errors:
                    continue
                try:
                    has_test = any(a.kind == "test_node" for a in trace_store.get_anchors(conn, cid))
                    if has_test and validity.needs_rerun(conn, repo, cid, head=repo_head):
                        validity.check_claim(conn, repo, cid, True, python=python)
                        deep.append(cid)
                except Exception as exc:
                    errors[cid] = f"{type(exc).__name__}: {exc}"
        after = _states(conn, ids)
        died = sorted(cid for cid in ids if after[cid] in DEAD and before[cid][1] not in DEAD)
        lessons = [cid for cid in died
                   if _lesson_if_dead(data_dir, conn, cid, after[cid], heads.get(before[cid][0], head))]
    finally:
        conn.close()
    summary = {
        "started_at": started, "finished_at": _now(), "head": head, "heads": heads,
        "checked": len(ids) - len(shallow_failed),
        "deep_checked": len(deep), "newly_dead": len(died), "died": died,
        "lessons_written": lessons, "errors": errors,
    }
    _write_summary(data_dir, summary)
    # The obituary window starts at the previous sweep's start, or 24 hours back on the first run.
    since = previous if previous and previous < summary["finished_at"] else trace_store.utc_timestamp(
        datetime.fromisoformat(started.replace("Z", "+00:00")) - timedelta(hours=24))
    summary["obituary"] = _render_obituary(store_path, repo_path, data_dir, since, summary["finished_at"])
    _write_summary(data_dir, summary)
    return summary
