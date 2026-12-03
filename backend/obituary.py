"""The morning obituary: the beliefs that died inside a window, the commit that killed each one, and one line of
reason. A report over stored results. Standard library only; no host import, no model, no network.

`deaths(conn, since, until)` is the one implementation. `render` turns it into markdown and `GET /obituary`
returns it as JSON, so the page and the file cannot disagree.

A death is a claim whose projected docket state was `VALID` at some moment inside the window, or at its start,
and moved from `VALID` to `STALE`, `REFUTED`, `GONE`, `CONTRADICTED` or `UNVERIFIABLE`, and is still in one of
those states at the window's end. The state at each moment is `trace_store.project_dockets` over the claims and
checks that existed then, so nothing here computes or adjusts a state. A claim that died and returned to `VALID`
inside the window is not a death. `QUARANTINED` and `SUPERSEDED` claims never appear.

Writing: `write(...)` puts the file at `memory/OBITUARY.md` inside the configured repository, or at
`<data_dir>/OBITUARY.md` when no repository is configured. It writes a temporary file in the same directory and
then `os.replace`s it, so a failure leaves no partial file. This is the one place the product touches a user's
working tree. **The app never runs `git add` or `git commit`.** The person decides whether to commit the file.
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import trace_store, validity

# The five death states in projection order: the one total order of the eight docket states, most terminal first.
DEATH_ORDER = ("CONTRADICTED", "GONE", "REFUTED", "STALE", "UNVERIFIABLE")
FILE_IN_REPO = Path("memory") / "OBITUARY.md"
FILE_IN_DATA = "OBITUARY.md"


class WindowError(ValueError):
    """`since` or `until` is not an ISO8601 UTC time, or the window is empty or reversed."""


# ---------------------------------------------------------------- window
def stamp(value) -> str:
    """An ISO8601 time in the store's form, `YYYY-MM-DDTHH:MM:SS.mmmZ`, so window bounds compare with stored rows."""
    if not isinstance(value, str) or not value.strip():
        raise WindowError(f"a window bound must be an ISO8601 time, got {value!r}")
    text = value.strip().replace("Z", "+00:00").replace("z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise WindowError(f"not an ISO8601 time: {value!r}") from exc
    if dt.tzinfo is None:
        raise WindowError(f"a window bound must carry a UTC offset or Z: {value!r}")
    return trace_store.utc_timestamp(dt)


def window(since=None, until=None, *, now: datetime | None = None) -> tuple:
    """(since, until) in store form. Defaults: `until` now, `since` 24 hours before `until`."""
    end = stamp(until) if until else trace_store.utc_timestamp(now or datetime.now(timezone.utc))
    if since:
        start = stamp(since)
    else:
        start = trace_store.utc_timestamp(datetime.fromisoformat(end.replace("Z", "+00:00")) - timedelta(hours=24))
    if start >= end:
        raise WindowError(f"since {start} is not before until {end}")
    return start, end


# ---------------------------------------------------------------- replay
def _inputs(conn, repo_id=None):
    """The claims and checks to project: the whole store, or the ones belonging to one repository."""
    kinds: dict = {}
    for r in conn.execute("SELECT claim_id, kind FROM anchors ORDER BY claim_id, anchor_id"):
        kinds.setdefault(r["claim_id"], []).append(r["kind"])
    where, args = (" WHERE repo_id = ?", (repo_id,)) if repo_id else ("", ())
    claims = [trace_store.ProjectionClaim(r["claim_id"], r["repo_id"], r["subject"], r["predicate"], r["object"],
                                          r["written_at"], r["supersedes"], tuple(sorted(kinds.get(r["claim_id"], ()))))
              for r in conn.execute("SELECT claim_id, repo_id, subject, predicate, object, written_at, supersedes "
                                    "FROM claims" + where + " ORDER BY claim_id", args)]
    kept = {c.claim_id for c in claims}
    checks = [trace_store.ProjectionCheck(r["check_id"], r["claim_id"], r["checked_at"], r["outcome"],
                                          r["head_at_check"], r["reran_tests"])
              for r in conn.execute("SELECT check_id, claim_id, checked_at, outcome, head_at_check, reran_tests "
                                    "FROM checks ORDER BY check_id") if r["claim_id"] in kept]
    return claims, checks


def _project_at(claims, checks, t: str) -> dict:
    rows = trace_store.project_dockets([c for c in claims if c.written_at <= t], [k for k in checks if k.checked_at <= t])
    return {r.claim_id: r for r in rows}


def _died(claims, checks, since: str, until: str) -> dict:
    """claim_id -> (final DocketRow, the moment it last left VALID) for every death in (since, until]."""
    moments = sorted({since, until} | {c.written_at for c in claims if since < c.written_at <= until}
                     | {k.checked_at for k in checks if since < k.checked_at <= until})
    previous: dict = {}
    left: dict = {}
    final: dict = {}
    for t in moments:
        now = _project_at(claims, checks, t)
        for cid, row in now.items():
            before = previous.get(cid)
            if before == "VALID" and row.state in DEATH_ORDER:
                left[cid] = t
            elif row.state == "VALID":
                left.pop(cid, None)
        previous = {cid: r.state for cid, r in now.items()}
        final = now
    return {cid: (final[cid], t) for cid, t in left.items() if final[cid].state in DEATH_ORDER}


# ---------------------------------------------------------------- one entry
def _detail(conn, check_id):
    if not check_id:
        return None, None
    r = conn.execute("SELECT outcome, detail, head_at_check FROM checks WHERE check_id = ?", (check_id,)).fetchone()
    if r is None or not r["detail"]:
        return None, (r["head_at_check"] if r else None)
    try:
        return validity.CheckDetail.from_json(r["detail"], r["outcome"]), r["head_at_check"]
    except Exception:  # an unreadable stored detail gives a reason without findings, never a guess
        return None, r["head_at_check"]


def _where(f) -> str:
    if f.kind == "symbol_span" and f.symbol:
        return f"{f.symbol} in {f.path}"
    return f.path or f.test_node or f.kind


def _entry(conn, claim, row, first_seen: str, claims_by_id: dict, final: dict) -> dict:
    detail, head = _detail(conn, row.check_id)
    findings = list(detail.findings) if detail else []
    decisive = set(detail.decisive) if detail else set()
    pick = lambda verdict: next((f for f in findings if f.verdict is verdict and f.anchor_id in decisive),
                                next((f for f in findings if f.verdict is verdict), None))
    killed_by, killed_kind, drift_time = head, "checked_at", None
    state = row.state
    V = validity.Verdict
    if state == "STALE" and (f := pick(V.DRIFT)) is not None:
        reason = f"{_where(f)} changed after {claim.commit_sha[:7]}"
        if f.first_change and f.first_change.commit:
            killed_by, killed_kind, drift_time = f.first_change.commit, "first_change", f.first_change.committed_at
        elif f.first_change and f.first_change.unavailable:
            reason += f"; first change unavailable ({f.first_change.unavailable})"
    elif state == "GONE" and (f := pick(V.GONE)) is not None:
        reason = f"{_where(f)} is absent at {(head or '')[:7]}"
    elif state == "REFUTED" and (f := pick(V.REFUTED)) is not None:
        reason = f"{f.test_node or _where(f)} failed at {(head or '')[:7]}"
    elif state == "UNVERIFIABLE" and (f := pick(V.UNRESOLVED)) is not None:
        reason = f"{_where(f)} cannot be resolved ({f.reason or 'no reason code'})"
    elif state == "CONTRADICTED":
        group = sorted(c.claim_id for c in claims_by_id.values()
                       if (c.repo_id, c.subject, c.predicate) == (claim.repo_id, claim.subject, claim.predicate)
                       and c.claim_id != claim.claim_id and c.claim_id in final and final[c.claim_id].state == "CONTRADICTED")
        reason = f"{claim.claim_id} and {', '.join(group) or 'another claim'} record different objects for {claim.subject} {claim.predicate}"
        newest = max([claims_by_id[g] for g in group] + [claim], key=lambda c: (c.written_at, c.claim_id))
        killed_by, killed_kind = newest.commit_sha, "recorded_at"
    else:
        reason = f"{state} at {(head or '')[:7]}, no finding stored for it"
    return {"claim_id": claim.claim_id, "recorded_text": claim.claim_text, "state": state, "killed_by": killed_by,
            "killed_by_kind": killed_kind, "reason": reason, "first_seen": first_seen,
            "_order": (DEATH_ORDER.index(state), drift_time or first_seen, claim.claim_id)}


def deaths(conn, since, until, repo_id=None) -> list:
    """The deaths in (since, until], in projection order, then first-drift time, then claim id.

    With `repo_id`, only that repository's beliefs are considered; without it, the whole store.
    """
    since, until = window(since, until)
    claims, checks = _inputs(conn, repo_id)
    died = _died(claims, checks, since, until)
    if not died:
        return []
    by_id = {cid: trace_store.get_claim(conn, cid) for cid in sorted({c.claim_id for c in claims})}
    final = _project_at(claims, checks, until)
    out = [_entry(conn, by_id[cid], row, t, by_id, final) for cid, (row, t) in died.items()]
    out.sort(key=lambda e: e["_order"])
    for e in out:
        del e["_order"]
    return out


# ---------------------------------------------------------------- markdown
def _plain(text: str) -> str:
    """History text as plain markdown: one line, no em dash, no HTML, no emoji or other pictographs."""
    text = " ".join(str(text).split()).replace("\u2014", "-").replace("\u2013", "-")
    text = text.replace("&", "and").replace("<", "\\<").replace(">", "\\>")
    return "".join(ch for ch in text if unicodedata.category(ch) not in ("So", "Cs", "Co"))


KIND_WORDS = {"first_change": "first change", "checked_at": "checked at", "recorded_at": "contradicting claim recorded at"}


def to_markdown(entries: list, since: str, until: str) -> str:
    lines = [f"# Obituary, {since} to {until}", ""]
    n = len(entries)
    lines.append(f"{n} {'belief' if n == 1 else 'beliefs'} died in this window. "
                 "These are dead beliefs, kept as history. None of them is current.")
    for state in DEATH_ORDER:
        group = [e for e in entries if e["state"] == state]
        if not group:
            continue
        lines += ["", f"## {state}", ""]
        for e in group:
            lines.append(f"- `{e['claim_id']}`, recorded belief: {_plain(e['recorded_text'])}")
            killed = f"`{e['killed_by'][:7]}`" if e["killed_by"] else "no commit stored"
            lines.append(f"  - killed by {killed} ({KIND_WORDS[e['killed_by_kind']]}), seen dead at {e['first_seen']}")
            lines.append(f"  - reason: {_plain(e['reason'])}")
    return "\n".join(lines) + "\n"


def _read_conn(data_dir) -> sqlite3.Connection | None:
    path = trace_store.store_path(data_dir)
    if not path.exists():
        return None
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def render(since, until, *, conn=None, data_dir=None, repo_id=None) -> str:
    """Markdown for (since, until]. Pure over the store: the same store and window give the same bytes. Without
    `conn` it opens the app's own store read-only (`<app root>/data`); a missing store renders zero deaths."""
    since, until = window(since, until)
    own = None
    if conn is None:
        own = _read_conn(data_dir or trace_store.data_dir_for(__file__))
    try:
        entries = deaths(conn or own, since, until, repo_id) if (conn or own) is not None else []
    finally:
        if own is not None:
            own.close()
    return to_markdown(entries, since, until)


# ---------------------------------------------------------------- writing
def target(repo_path, data_dir) -> Path:
    if repo_path:
        return Path(repo_path) / FILE_IN_REPO
    if data_dir is None:
        raise ValueError("no repository and no data directory to write the obituary to")
    return Path(data_dir) / FILE_IN_DATA


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".obituary-", suffix=".md")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def write(conn, since, until, *, repo_path=None, data_dir=None, repo_id=None) -> dict:
    """Render (since, until] and write it. Returns {path, deaths, since, until}. Never runs git.

    `repo_id` limits the report to one repository; the file still goes to `repo_path`'s memory/OBITUARY.md.
    """
    since, until = window(since, until)
    entries = deaths(conn, since, until, repo_id)
    path = target(repo_path, data_dir)
    write_atomic(path, to_markdown(entries, since, until))
    return {"path": str(path), "deaths": len(entries), "since": since, "until": until}


PUBLIC_FIELDS = ("claim_id", "recorded_text", "state", "killed_by", "reason", "first_seen")


def public(entry: dict) -> dict:
    """The GET /obituary row. The claim's text is `recorded_text`, the name every history view uses, because
    `claim_text` is the field recall reserves for VALID claims served as current."""
    return {k: entry[k] for k in PUBLIC_FIELDS}


def as_json(entries: list) -> str:
    return json.dumps([public(e) for e in entries], sort_keys=True, separators=(",", ":"))
