"""In-gateway HTTP routes under /api/apps/ossuary, loaded by the host from `backend.hooks.routes`.

Every route that a hook depends on catches everything and fails closed, and every answer is JSON, error paths
included, because the panel parses the body. All `ctx` access lives here and in `backend/hooks.py`; the engine,
the store and `backend/sweep.py` never see the host.

Host contract (KiroCrew 0.13.0, the gateway's app route registry): `register_routes(ctx)` is called once,
synchronously, and returns a list of objects with `method`, `path` (relative to /api/apps/ossuary) and
`handler`; each handler is `async def handler(request, ctx)` with an aiohttp `web.Request` and must return an
aiohttp `web.Response`. Path parameters arrive in `request.match_info`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import indexer, obituary, recall, sweep, trace_store, validity

log = logging.getLogger(__name__)

SWEEP_JOB = "nightly-revalidation"
APP_NAME = "ossuary"
# The host stores an app cron as `<app>/<name>` (the host's apps/bridges_crons.py `_cron_defs_from_manifest`, through
# apps/bridges_sources.py `_namespace`), so the job the manifest calls nightly-revalidation is listed under this name.
HOST_SWEEP_JOB = f"{APP_NAME}/{SWEEP_JOB}"
JOB_KIND = "revalidate"
PENDING_FILE = "pending-filter.json"
GRAVEYARD_EXCLUDED = ("VALID", "QUARANTINED")
MAX_CLAIMS = 200
INDEX_BUDGET_S = 20.0


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    handler: Callable


def _aiohttp_json(body: dict, status: int = 200):
    from aiohttp import web  # the gateway's own HTTP layer; present wherever the host loads this file
    return web.json_response(body, status=status)


class _Deps:
    """What a handler needs besides the request: the response factory and the read connection."""

    def __init__(self, respond):
        self.respond = respond or _aiohttp_json
        self.lock = threading.Lock()
        self.ro = None
        self.ro_path = None
        self.warned_no_data_dir = False


# ---------------------------------------------------------------- shared helpers

def _now() -> str:
    return trace_store.utc_timestamp(datetime.now(timezone.utc))


def _data_dir(ctx):
    d = getattr(ctx, "data_dir", None)
    return Path(d) if d else None


def _read_conn(deps: _Deps, ctx):
    """One read-only connection (`mode=ro`) per process, opened on first use and kept. None if no store yet.

    The cached handle is shared between the event loop and `asyncio.to_thread` handlers, which is only
    safe when the linked SQLite is compiled serialized; anything else fails closed. When the store path
    moves, the previous handle is closed so it cannot serve reads from the old store.
    """
    data_dir = _data_dir(ctx)
    if data_dir is None:
        return None
    path = trace_store.store_path(data_dir)
    with deps.lock:
        if deps.ro is not None and deps.ro_path == path:
            return deps.ro
        if not path.exists():
            return None
        if sqlite3.threadsafety != 3:
            raise RuntimeError(
                f"ossuary: sqlite3.threadsafety is {sqlite3.threadsafety}, not 3 (serialized); "
                "the shared read connection cannot cross threads safely")
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        old = deps.ro
        deps.ro, deps.ro_path = conn, path
    if old is not None:
        old.close()
    return conn


def _repo(ctx):
    return trace_store.load_repo_path(_data_dir(ctx))


def _named_repo(ctx, asked) -> str:
    """The repository a caller names, or the configured one when it names none.

    A path that is not a work tree is refused, because answering it from the configured repository would show
    another repository's claims under this one's name.
    """
    if isinstance(asked, str) and asked.strip():
        found = trace_store.repo_for(asked.strip())
        if found is None:
            raise ValueError(f"repo is not inside a git work tree: {asked}")
        return found
    return str(_repo(ctx))


def _repo_arg(ctx, request) -> str:
    """`?repo=` on a read. The gateway gives a route no session context, so the panel passes the repository."""
    query = getattr(request, "query", None)
    return _named_repo(ctx, query.get("repo") if query is not None else None)


def _optional_repo(ctx, asked):
    """The repository a caller names, else the configured one, else None when nothing is configured.

    None reaches the obituary as the whole store, which is what a store with no repoPath still has; with a
    configured repository the answer matches `/claims` and `/graveyard`, which also default to it.
    """
    if isinstance(asked, str) and asked.strip():
        return _named_repo(ctx, asked)
    configured = _repo_or_none(ctx)
    return str(configured) if configured else None


async def _body(request) -> dict:
    try:
        got = await request.json()
    except Exception:  # no body or not JSON: treated as an empty object, every field then validated
        return {}
    return got if isinstance(got, dict) else {}


def _error(deps, status: int, message: str, **extra):
    return deps.respond({"error": message, "at": _now(), **extra}, status)


def _claim_view(claim, docket) -> dict:
    return {"claim_id": claim.claim_id, "recorded_text": claim.claim_text, "subject": claim.subject,
            "predicate": claim.predicate, "object": claim.object, "state": docket.state if docket else None,
            "since": docket.since if docket else None, "check_id": docket.check_id if docket else None,
            "commit_sha": claim.commit_sha, "written_at": claim.written_at, "scope_paths": list(claim.scope_paths),
            "supersedes": claim.supersedes, "author_agent": claim.author_agent}


def _anchor_paths(anchors) -> list:
    out = []
    for a in anchors:
        if a.path:
            out.append(a.path)
        elif a.test_node:
            out.append(a.test_node.partition("::")[0])
    return out


def _detail(check):
    if check is None or not check.detail:
        return None
    try:
        return validity.CheckDetail.from_json(check.detail, check.outcome)
    except Exception:  # an unreadable stored detail is shown as absent, never as a guess
        return None


# ---------------------------------------------------------------- recall-ticket (the gate's read)

async def _resolve_head(repo) -> str:
    return await asyncio.to_thread(trace_store.resolve_head, repo)


def make_recall_ticket(deps):
    async def recall_ticket(request, ctx):
        path, head = None, None
        try:
            body = await _body(request)
            path = body.get("path")
            if not isinstance(path, str) or not path:
                raise ValueError("path is required")
            repo = _repo(ctx)
            head = await _resolve_head(repo)
            conn = _read_conn(deps, ctx)
            if conn is None:
                raise LookupError("no ledger yet")
            decision = recall.gate_decision(conn, repo, path, head)
            if decision.allow:
                ticket = trace_store.get_ticket(conn, trace_store.path_hash(
                    trace_store.normalize_repo_path(os.path.realpath(repo), path)))
                return deps.respond({"commit": ticket.commit_sha, "checked_at": ticket.checked_at}, 200)
            reason = "no ticket at HEAD for a VALID claim"
        except Exception as exc:  # the gate fails closed: any failure here is a refusal
            reason = f"{type(exc).__name__}: {exc}"
        message = recall.deny_message(path, head)
        try:
            ctx.audit.record("recall_ticket", "refused", resources=str(path or ""), error=reason[:500])
        except Exception:  # audit is best effort; the refusal still goes out
            log.exception("ossuary: audit.record failed for a recall-ticket refusal")
        return deps.respond({"error": "no fresh recall ticket", "message": message, "path": path,
                             "head": head, "reason": reason}, 404)
    return recall_ticket


# ---------------------------------------------------------------- reads for the Docket, Inspector, Graveyard

def _split(values) -> list:
    out = []
    for v in values:
        out.extend(x for x in (p.strip() for p in v.split(",")) if x)
    return out


# The three read-model listings. They are the only whole-table readers outside `rebuild_dockets` and
# `verify_integrity` (trace-store R14.3, exceptions dated November 22 and December 2): a listing is a full read by nature,
# neither runs on a recall or validation hot path, and `/claims` is page-capped at `MAX_CLAIMS`.
# Most recently changed first. With an index in the store the panel would otherwise show the 200 newest claim ids,
# which after a refresh is the 200 last-indexed definitions and not the rows that just moved.
_CLAIMS_SCAN = ("SELECT c.claim_id FROM claims c LEFT JOIN dockets d ON d.claim_id = c.claim_id "
                "ORDER BY COALESCE(d.since, c.written_at) DESC, c.claim_id DESC")
_DOCKETS_SCAN = "SELECT claim_id, state FROM dockets ORDER BY claim_id DESC"
# One row per repository, for the picker both screens draw: grouped, so it reads no anchors and no checks.
_REPOS_SCAN = "SELECT repo_id, count(*) AS claims, max(written_at) AS last FROM claims GROUP BY repo_id"


def _with_pairs(views: list) -> list:
    """A retired claim directly after the claim that replaced it, everything else in the order it came.

    The scan is newest first, so a replacement is above the row it retired and the retired row falls wherever its own
    last change falls. On the click checkout that was six rows down, between claims from the same file that the Stop
    hook had just re-checked, and the two rows read as a pair only by their line ranges. Reading the pair is the
    point of the Docket, so the chain is closed here rather than in each client: follow `supersedes` from a
    replacement until the chain leaves the window.
    """
    by_id = {v["claim_id"]: v for v in views}
    out, seen = [], set()
    for view in views:
        cur = view
        while cur is not None and cur["claim_id"] not in seen:
            seen.add(cur["claim_id"])
            out.append(cur)
            parent = cur.get("supersedes")
            cur = by_id.get(parent) if parent else None
    return out


def make_claims(deps):
    async def claims(request, ctx):
        try:
            q = request.query
            states = set(_split(q.getall("state", []) if hasattr(q, "getall") else [q.get("state", "")]))
            scopes = _split(q.getall("scope_paths", []) if hasattr(q, "getall") else [q.get("scope_paths", "")])
            limit = int(q.get("limit", "50"))
            if not 1 <= limit <= MAX_CLAIMS:
                return _error(deps, 400, f"limit must be from 1 to {MAX_CLAIMS}")
            unknown = states - set(trace_store.DOCKET_STATES)
            if unknown:
                return _error(deps, 400, f"unknown state {sorted(unknown)}")
            repo_id = os.path.realpath(_repo_arg(ctx, request))
            root = repo_id if scopes else None
            scopes = [trace_store.normalize_repo_path(root, s) for s in scopes]
            conn = _read_conn(deps, ctx)
            if conn is None:
                return deps.respond({"claims": [], "total": 0}, 200)
            out = []
            for row in conn.execute(_CLAIMS_SCAN):
                claim = trace_store.get_claim(conn, row["claim_id"])
                if claim.repo_id != repo_id:
                    continue
                docket = trace_store.get_docket(conn, claim.claim_id)
                if states and (docket is None or docket.state not in states):
                    continue
                anchors = trace_store.get_anchors(conn, claim.claim_id)
                if scopes and not recall.scope_passes(list(claim.scope_paths) + _anchor_paths(anchors), scopes):
                    continue
                view = _claim_view(claim, docket)
                view["paths"] = sorted(set(_anchor_paths(anchors)))
                out.append(view)
            return deps.respond({"claims": _with_pairs(out)[:limit], "total": len(out)}, 200)
        except (trace_store.InvalidAnchorPath, ValueError) as exc:
            return _error(deps, 400, str(exc))
        except trace_store.RepoNotConfigured as exc:
            return _error(deps, 409, f"no repository is configured: {exc}")
        except Exception as exc:
            log.exception("ossuary: GET claims failed")
            return _error(deps, 500, f"{type(exc).__name__}: {exc}")
    return claims


def make_claim(deps):
    async def claim(request, ctx):
        try:
            cid = request.match_info.get("claim_id")
            conn = _read_conn(deps, ctx)
            rec = trace_store.get_claim(conn, cid) if conn is not None else None
            if rec is None:
                return _error(deps, 404, "unknown claim", claim_id=cid)
            docket = trace_store.get_docket(conn, cid)
            checks = trace_store.list_checks(conn, cid)
            speaking = next((k for k in checks if docket and k.check_id == docket.check_id), None)
            detail = _detail(speaking)
            drift = [f.to_json() for f in detail.findings if f.verdict is validity.Verdict.DRIFT] if detail else []
            view = _claim_view(rec, docket)
            view.update({
                "anchors": [vars(a) for a in trace_store.get_anchors(conn, cid)],
                "checks": [{"check_id": k.check_id, "checked_at": k.checked_at, "head_at_check": k.head_at_check,
                            "outcome": k.outcome, "reran_tests": bool(k.reran_tests),
                            "detail": json.loads(k.detail) if k.detail else None} for k in reversed(checks)],
                "evidence": [vars(e) for e in trace_store.list_evidence(conn, cid)],
                "drift": drift,
                # The sentence, not the id: the Inspector's one line for a retired row read "Replaced by 01M8QGXW…",
                # which is a raw key in the frame of a shot about what replaced what.
                "superseded_by": [{"claim_id": r["claim_id"], "recorded_text": r["claim_text"]} for r in conn.execute(
                    "SELECT claim_id, claim_text FROM claims WHERE supersedes = ? ORDER BY claim_id", (cid,))],
            })
            return deps.respond(view, 200)
        except Exception as exc:
            log.exception("ossuary: GET claims/{id} failed")
            return _error(deps, 500, f"{type(exc).__name__}: {exc}")
    return claim


def _settled(conn, claim, docket):
    """(commit, at, line) that settled a dead belief, for the Graveyard row."""
    if docket.state == "SUPERSEDED":
        kids = [trace_store.get_claim(conn, r["claim_id"]) for r in conn.execute(
            "SELECT claim_id FROM claims WHERE supersedes = ? ORDER BY claim_id", (claim.claim_id,))]
        if kids:
            k = min(kids, key=lambda c: c.written_at)
            return k.commit_sha, k.written_at, {"claim_id": k.claim_id, "recorded_text": k.claim_text,
                                                "predicate": k.predicate, "object": k.object}
        return None, docket.since, None
    check = next((k for k in trace_store.list_checks(conn, claim.claim_id) if k.check_id == docket.check_id), None)
    detail = _detail(check)
    if detail is not None and docket.state == "STALE":
        fc = next((f.first_change for f in detail.findings
                   if f.anchor_id in detail.decisive and f.first_change and f.first_change.commit), None)
        if fc is not None:
            return fc.commit, fc.committed_at or docket.since, None
    return (check.head_at_check if check else None), docket.since, None


def make_graveyard(deps):
    async def graveyard(request, ctx):
        try:
            repo_id = os.path.realpath(_repo_arg(ctx, request))
            conn = _read_conn(deps, ctx)
            if conn is None:
                return deps.respond({"claims": []}, 200)
            out = []
            for row in conn.execute(_DOCKETS_SCAN):
                if row["state"] in GRAVEYARD_EXCLUDED:
                    continue
                claim = trace_store.get_claim(conn, row["claim_id"])
                if claim.repo_id != repo_id:
                    continue
                docket = trace_store.get_docket(conn, row["claim_id"])
                commit, at, replaced_by = _settled(conn, claim, docket)
                out.append({"claim_id": claim.claim_id, "recorded_text": claim.claim_text, "state": docket.state,
                            "replaced_by": replaced_by, "settled_commit": commit, "settled_at": at})
            out.sort(key=lambda r: (r["settled_at"] or "", r["claim_id"]), reverse=True)
            return deps.respond({"claims": out}, 200)
        except (trace_store.InvalidAnchorPath, ValueError) as exc:
            return _error(deps, 400, str(exc))
        except trace_store.RepoNotConfigured as exc:
            return _error(deps, 409, f"no repository is configured: {exc}")
        except Exception as exc:
            log.exception("ossuary: GET graveyard failed")
            return _error(deps, 500, f"{type(exc).__name__}: {exc}")
    return graveyard


# ---------------------------------------------------------------- controls

def make_recheck(deps):
    async def recheck(request, ctx):
        try:
            body = await _body(request)
            cid = body.get("claim_id")
            if not isinstance(cid, str) or not cid or len(cid) > 512:
                return _error(deps, 400, "claim_id is required")
            conn = _read_conn(deps, ctx)
            if conn is None or trace_store.get_claim(conn, cid) is None:
                return _error(deps, 404, "unknown claim", claim_id=cid)
            job = getattr(ctx, "job", None)
            if job is not None:
                job_id = job.start(JOB_KIND, dedupe_key=cid, params={"claim": cid, "rerun_tests": "true"})
                return deps.respond({"job_id": job_id}, 200)
            state = await asyncio.to_thread(sweep.revalidate_claim, _data_dir(ctx), _repo(ctx), cid, True)
            return deps.respond({"state": state}, 200)
        except Exception as exc:
            log.exception("ossuary: POST recheck failed")
            return _error(deps, 500, f"{type(exc).__name__}: {exc}")
    return recheck


def make_sweep(deps):
    async def run_sweep_now(request, ctx):
        try:
            cron = getattr(ctx, "cron", None)
            if cron is None:
                return _error(deps, 409, "cron is off for this app")
            job = next((j for j in cron.list_jobs() if getattr(j, "name", None) == HOST_SWEEP_JOB), None)
            if job is None:
                return _error(deps, 409, f"the {HOST_SWEEP_JOB} job is not registered")
            try:
                started = await cron.run_job_async(job.id)
            except PermissionError as exc:
                return _error(deps, 409, f"this app does not own the {SWEEP_JOB} job: {exc}")
            if not started:
                return _error(deps, 409, "a sweep run is already in flight")
            return deps.respond({"started": True, "job_id": job.id}, 200)
        except Exception as exc:
            log.exception("ossuary: POST sweep failed")
            return _error(deps, 500, f"{type(exc).__name__}: {exc}")
    return run_sweep_now


# ---------------------------------------------------------------- the obituary (one implementation, two shapes)
def _repo_or_none(ctx):
    try:
        return str(_repo(ctx))
    except trace_store.RepoNotConfigured:
        return None


def make_obituary_write(deps):
    async def write_obituary(request, ctx):
        try:
            body = await _body(request)
            since, until = obituary.window(body.get("since"), body.get("until"))
            data_dir = _data_dir(ctx)
            repo = _optional_repo(ctx, body.get("repo"))
            if repo is None and data_dir is None:
                return _no_data_dir(deps)
            conn = _read_conn(deps, ctx)

            def run():
                if conn is None:
                    path = obituary.target(repo, data_dir)
                    obituary.write_atomic(path, obituary.to_markdown([], since, until))
                    return {"path": str(path), "deaths": 0, "since": since, "until": until}
                return obituary.write(conn, since, until, repo_path=repo, data_dir=data_dir,
                                      repo_id=os.path.realpath(repo) if repo else None)
            return deps.respond(await asyncio.to_thread(run), 200)
        except obituary.WindowError as exc:
            return _error(deps, 400, str(exc))
        except (ValueError, trace_store.InvalidAnchorPath) as exc:
            return _error(deps, 400, str(exc))
        except Exception as exc:
            log.exception("ossuary: POST obituary failed")
            return _error(deps, 500, f"{type(exc).__name__}: {exc}")
    return write_obituary


def make_obituary_read(deps):
    async def read_obituary(request, ctx):
        try:
            q = request.query
            since, until = obituary.window(q.get("since") or None, q.get("until") or None)
            repo = _optional_repo(ctx, q.get("repo"))
            conn = _read_conn(deps, ctx)
            entries = [] if conn is None else obituary.deaths(conn, since, until,
                                                              os.path.realpath(repo) if repo else None)
            return deps.respond([obituary.public(e) for e in entries], 200)
        except obituary.WindowError as exc:
            return _error(deps, 400, str(exc))
        except (ValueError, trace_store.InvalidAnchorPath) as exc:
            return _error(deps, 400, str(exc))
        except Exception as exc:
            log.exception("ossuary: GET obituary failed")
            return _error(deps, 500, f"{type(exc).__name__}: {exc}")
    return read_obituary


def _no_data_dir(deps):
    if not deps.warned_no_data_dir:
        log.warning("ossuary: ctx.data_dir is absent; the pending filter cannot be stored")
        deps.warned_no_data_dir = True
    return _error(deps, 503, "the app data directory is unavailable")


def make_claims_for(deps):
    async def claims_for(request, ctx):
        try:
            data_dir = _data_dir(ctx)
            if data_dir is None:
                return _no_data_dir(deps)
            body = await _body(request)
            raw = body.get("path")
            if not isinstance(raw, str) or not raw:
                return _error(deps, 400, "path is required")
            repo = os.path.realpath(_repo(ctx))
            if os.path.isabs(raw) and (os.path.realpath(raw) + os.sep).startswith(repo + os.sep):
                raw = os.path.relpath(os.path.realpath(raw), repo)
            path = trace_store.normalize_repo_path(repo, raw)
            data_dir.mkdir(parents=True, exist_ok=True)
            tmp = data_dir / (PENDING_FILE + ".tmp")
            tmp.write_text(json.dumps({"path": path, "at": _now()}), encoding="utf-8")
            os.replace(tmp, data_dir / PENDING_FILE)
            origin = ctx.gateway_origin() if callable(getattr(ctx, "gateway_origin", None)) else ""
            return deps.respond({"message": f"Showing claims for {path} in Ossuary.",
                                 "url": f"{origin}/apps/ossuary" if origin else "/apps/ossuary"}, 200)
        except trace_store.InvalidAnchorPath as exc:
            return _error(deps, 400, str(exc))
        except Exception as exc:
            log.exception("ossuary: POST claims-for failed")
            return _error(deps, 500, f"{type(exc).__name__}: {exc}")
    return claims_for


def make_index(deps):
    """Index the repository on demand: the Docket's own button, and the recovery path when enable ran before
    repoPath was set. Idempotent, so calling it twice costs one scan and writes no second claim."""
    async def index_now(request, ctx):
        try:
            data_dir = _data_dir(ctx)
            if data_dir is None:
                return _no_data_dir(deps)
            repo = _named_repo(ctx, (await _body(request)).get("repo"))

            def run():
                conn = trace_store.open_store(data_dir)
                try:
                    # A request may wait a few seconds; it may not wait for a monorepo. What is not reached now
                    # is reached by the next press, because the index only ever adds what is missing.
                    return indexer.index_repo(conn, repo, os.path.realpath(repo),
                                              deadline=time.monotonic() + INDEX_BUDGET_S)
                finally:
                    conn.close()
            return deps.respond(await asyncio.to_thread(run), 200)
        except ValueError as exc:
            return _error(deps, 400, str(exc))
        except trace_store.RepoNotConfigured as exc:
            return _error(deps, 409, f"no repository is configured: {exc}")
        except trace_store.TraceStoreError as exc:
            return _error(deps, 409, f"the index could not read the repository: {exc}")
        except Exception as exc:
            log.exception("ossuary: POST index failed")
            return _error(deps, 500, f"{type(exc).__name__}: {exc}")
    return index_now


def make_repos(deps):
    """The repositories this install holds claims about, and the configured one even while it is still empty.

    The panel's list: a route cannot see the session's workspace, so the user names a repository here and every
    read then carries it as `?repo=`.
    """
    async def repos(request, ctx):
        try:
            configured = _repo_or_none(ctx)
            conn = _read_conn(deps, ctx)
            counts = {} if conn is None else {
                row["repo_id"]: (row["claims"], row["last"]) for row in conn.execute(_REPOS_SCAN)}
            out = [{"repo_id": rid, "claims": n, "last_written_at": last} for rid, (n, last) in counts.items()]
            if configured and os.path.realpath(configured) not in counts:
                out.append({"repo_id": os.path.realpath(configured), "claims": 0, "last_written_at": None})
            first = os.path.realpath(configured) if configured else None
            out.sort(key=lambda r: (r["repo_id"] != first, r["repo_id"]))
            return deps.respond({"repos": out, "configured": first}, 200)
        except Exception as exc:
            log.exception("ossuary: GET repos failed")
            return _error(deps, 500, f"{type(exc).__name__}: {exc}")
    return repos


def make_pending_filter(deps):
    async def pending_filter(request, ctx):
        try:
            data_dir = _data_dir(ctx)
            if data_dir is None:
                return _no_data_dir(deps)
            f = data_dir / PENDING_FILE
            with deps.lock:                      # read-and-clear is one step inside this process
                if not f.exists():
                    return deps.respond({"path": None}, 200)
                got = json.loads(f.read_text(encoding="utf-8"))
                f.unlink()
            return deps.respond({"path": got.get("path")}, 200)
        except Exception as exc:
            log.exception("ossuary: GET pending-filter failed")
            return _error(deps, 500, f"{type(exc).__name__}: {exc}")
    return pending_filter


# ---------------------------------------------------------------- lessons

_SCOPE_OK = re.compile(r"[^A-Za-z0-9._/-]+")


def _repo_scope(ctx) -> str:
    """The repository fragment Crew scopes the lesson to: the repository directory's name."""
    try:
        name = Path(_repo(ctx)).resolve().name
    except Exception:  # an unconfigured repository gives an unscoped lesson rather than none
        return ""
    return _SCOPE_OK.sub("-", name)[:120]


def _post_lesson(url: str, body: dict) -> tuple:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read() or b"{}")
        except ValueError:
            payload = {}
        return exc.code, payload
    except urllib.error.URLError as exc:
        return 0, {"error": f"{type(exc).__name__}: {exc}"}


async def flush_lessons(ctx) -> dict:
    """Send every pending line to POST {origin}/api/lessons with the app token; mark the accepted ones sent.

    A refusal (403 when the owner has memory writes off, or anything else) leaves the lines pending.
    """
    data_dir = _data_dir(ctx)
    pending = sweep.pending_lessons(data_dir)
    if not pending:
        return {"sent": 0}
    origin = ctx.gateway_origin()
    token = await ctx.app_token()
    if not origin:
        return {"sent": 0, "refused": "the gateway origin is unknown"}
    if not token:
        return {"sent": 0, "refused": "no app token: the app is not enabled by its owner"}
    scope = _repo_scope(ctx)
    url = f"{origin}/api/lessons?{urllib.parse.urlencode({'token': token})}"
    sent, refused = 0, None
    for line in pending:
        body = {"rule": line["rule"], "category": line.get("category", "knowledge")}
        if scope:
            body["repo_scope"] = scope
        status, payload = await asyncio.to_thread(_post_lesson, url, body)
        if status == 200:
            sweep.mark_sent(data_dir, line["claim_id"], str(payload.get("outcome", "")))
            sent += 1
        else:
            refused = str(payload.get("code") or payload.get("error") or f"HTTP {status}")
            break
    out = {"sent": sent}
    if refused:
        out["refused"] = refused
    return out


def make_lesson(deps):
    async def lesson(request, ctx):
        written, flushed = False, {"sent": 0}
        try:
            data_dir = _data_dir(ctx)
            if data_dir is None:
                return _no_data_dir(deps)
            body = await _body(request)
            cid = body.get("claim_id")
            if cid:
                conn = _read_conn(deps, ctx)
                claim = trace_store.get_claim(conn, cid) if conn is not None else None
                if claim is None:
                    return _error(deps, 404, "unknown claim", claim_id=cid, written=False, sent=0)
                docket = trace_store.get_docket(conn, cid)
                if docket.state in sweep.DEAD:
                    check = next((k for k in trace_store.list_checks(conn, cid) if k.check_id == docket.check_id), None)
                    head = check.head_at_check if check else claim.commit_sha
                    written = sweep.write_lesson(data_dir, cid, sweep.lesson_rule(claim, docket.state, head))
            flushed = await flush_lessons(ctx)
        except Exception as exc:  # a lesson failure is reported, never raised into the caller
            log.exception("ossuary: POST lesson failed")
            return deps.respond({"written": written, "sent": flushed.get("sent", 0),
                                 "error": f"{type(exc).__name__}: {exc}", "at": _now()}, 200)
        return deps.respond({"written": written, **flushed}, 200)
    return lesson


# ---------------------------------------------------------------- registration

def register_routes(ctx, *, respond=None) -> list:
    """The host calls this once with the app context. `respond` exists for tests; the gateway uses aiohttp."""
    deps = _Deps(respond)
    return [
        Route("POST", "/recall-ticket", make_recall_ticket(deps)),
        Route("GET", "/claims", make_claims(deps)),
        Route("GET", "/claims/{claim_id}", make_claim(deps)),
        Route("GET", "/graveyard", make_graveyard(deps)),
        Route("GET", "/repos", make_repos(deps)),
        Route("POST", "/recheck", make_recheck(deps)),
        Route("POST", "/sweep", make_sweep(deps)),
        Route("POST", "/claims-for", make_claims_for(deps)),
        Route("POST", "/index", make_index(deps)),
        Route("POST", "/lesson", make_lesson(deps)),
        Route("GET", "/pending-filter", make_pending_filter(deps)),
        Route("POST", "/obituary", make_obituary_write(deps)),
        Route("GET", "/obituary", make_obituary_read(deps)),
    ]

