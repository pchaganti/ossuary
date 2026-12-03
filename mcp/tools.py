"""Dispatch and the five tool bodies. Each body parses nothing, derives no state, and calls engine functions.

record_claim     trace_store.record_claim(..., checker=validity.checker_for(repo))
recall_claims    recall.recall_claims
validate_claim   validity.check_claim
supersede_claim  trace_store.get_claim, get_docket, rebuild_dockets (assertion over the stored link, see design 4)
get_obligations  trace_store.list_dockets, get_anchors, list_checks, claim_group (projection over the docket)

Errors are results: `call_tool` returns {"content": [...], "isError": true} and never raises for a tool failure.
"""
from __future__ import annotations

import json
import os
import sys

from backend import indexer, recall, trace_store, validity

from . import schemas

AUTHOR = "mcp"
# Order of obligations: the projection order of the eight docket states, among the ones an obligation can have.
OBLIGATION_ORDER = ("CONTRADICTED", "GONE", "REFUTED", "STALE", "UNVERIFIABLE")
NO_OBLIGATION = ("VALID", "QUARANTINED", "SUPERSEDED")


class Context:
    """The store connection and the default repository, resolved from the data directory.

    The repository is no longer only the data directory's `repoPath`: a call may name its own repository, and the
    rest of the resolution lives in `resolve_repo`. This is the fallback for a call that names none.
    """

    def __init__(self, data_dir):
        self.data_dir = data_dir
        self._conn = None

    def conn(self):
        if self._conn is None:
            self._conn = trace_store.open_store(self.data_dir)
        return self._conn

    def repo(self) -> str:
        """Read on every call, so a repoPath saved after the server started takes effect."""
        return str(trace_store.load_repo_path(self.data_dir))

    def repo_id(self, repo: str) -> str:
        return os.path.realpath(repo)  # the id scripts/ossuary_cli.py and the engine acceptance use

    def close(self):
        if self._conn is not None:
            self._conn.close()
            self._conn = None


class UnknownTool(KeyError):
    pass


# ---------------------------------------------------------------- record_claim
def _anchor_path(raw: str, root: str) -> str:
    """An anchor may name its file absolutely, which is how a host names one; the store keeps it root-relative."""
    if os.path.isabs(raw):
        real_root = os.path.realpath(root)
        real = os.path.realpath(raw)
        if real.startswith(real_root + os.sep):
            return os.path.relpath(real, real_root)
    return raw


def _anchor_input(a: dict, repo: str, head: str, root: str):
    kind = a["kind"]
    if kind == "path_blob":
        return trace_store.AnchorInput("path_blob", path=trace_store.normalize_repo_path(root, _anchor_path(a["path"], root)))
    if kind == "symbol_span":
        path = trace_store.normalize_repo_path(root, _anchor_path(a["path"], root))
        span = validity.compute_span_sha(repo, head, path, a["symbol"])  # the engine's function, not ours
        if span is None:
            raise trace_store.AnchorNotFound(
                f"record_claim: {a['symbol']} cannot be located in {path} at {head[:7]}; "
                "check the name, or anchor the whole file with path_blob.")
        return trace_store.AnchorInput("symbol_span", path=path, symbol=a["symbol"], span_sha=span)
    if kind == "test_node":
        file_part, sep, rest = a["test_node"].partition("::")
        if not sep or not rest.strip():
            raise trace_store.InvalidAnchor(f"record_claim: test_node must be '<path>::<name>', got {a['test_node']!r}.")
        return trace_store.AnchorInput("test_node",
                                       test_node=trace_store.normalize_repo_path(root, _anchor_path(file_part, root)) + "::" + rest)
    return trace_store.AnchorInput(kind, value=a["value"])


def _scope_of(anchors) -> tuple:
    """Retrieval scope: the files the anchors name, so a scoped recall for a path finds the claim."""
    out = set()
    for a in anchors:
        if a.path:
            out.add(a.path)
        elif a.test_node:
            out.add(a.test_node.partition("::")[0])
    return tuple(sorted(out))


def _claim_repo(conn, claim_id) -> str | None:
    """The repository a stored claim belongs to, when its id still names a work tree."""
    rec = trace_store.get_claim(conn, claim_id) if claim_id else None
    return trace_store.repo_for(rec.repo_id) if rec is not None else None


def _anchor_repo(anchors, scopes) -> str | None:
    """The tree an absolute anchor or scope path names. A relative path says nothing about which repository."""
    for path in (*(x.get("path") for x in anchors or ()), *(scopes or ())):
        if isinstance(path, str) and os.path.isabs(path):
            found = trace_store.repo_for(path if os.path.isdir(path) else os.path.dirname(path))
            if found:
                return found
    return None


def resolve_repo(ctx: Context, a: dict, conn=None) -> str:
    """The repository this call is about.

    In order: an explicit `repo`, then the repository the named claim belongs to, then the tree an absolute anchor
    or scope path is in, then repoPath. A host gives an MCP server no session context, so the argument is how one
    install answers for whichever repository a chat is working in.
    """
    explicit = a.get("repo")
    if explicit:
        found = trace_store.repo_for(explicit)
        if found is None:
            raise trace_store.RepoNotConfigured(f"repo {explicit} is not a git work tree")
        return found
    for key in ("claim_id", "old_claim_id", "new_claim_id"):
        found = _claim_repo(conn, a.get(key)) if conn is not None else None
        if found:
            return found
    found = _anchor_repo(a.get("anchors"), a.get("scope_paths"))
    return found or ctx.repo()


def record_claim(ctx: Context, a: dict):
    repo = resolve_repo(ctx, a)
    conn = ctx.conn()
    root = trace_store.repo_root(repo)
    head = trace_store.resolve_head(repo)
    anchors = tuple(_anchor_input(x, repo, head, root) for x in a["anchors"])
    ci = trace_store.ClaimInput(repo_id=ctx.repo_id(repo), subject=a["subject"], predicate=a["predicate"],
                                object=a["object"], author_agent=AUTHOR, anchors=anchors,
                                scope_paths=_scope_of(anchors), supersedes=a["supersedes"])
    res = trace_store.record_claim(conn, repo, ci, checker=validity.checker_for(repo))
    return {"claim_id": res.claim_id, "state": res.state}


# ---------------------------------------------------------------- recall_claims
def recall_claims(ctx: Context, a: dict):
    repo = resolve_repo(ctx, a)
    return recall.recall_claims(ctx.conn(), repo, ctx.repo_id(repo), a["query"],
                                scope_paths=a["scope_paths"], limit=a["limit"])


# ---------------------------------------------------------------- validate_claim
def _detail_of(outcome):
    if outcome.result is not None:
        return outcome.result.detail
    rec = outcome.record
    if rec is not None and rec.detail:
        try:
            return validity.CheckDetail.from_json(rec.detail, rec.outcome)
        except Exception:  # an unreadable stored detail is reported as no drift found, with the state beside it
            return None
    return None


def validate_claim(ctx: Context, a: dict):
    conn = ctx.conn()
    repo = resolve_repo(ctx, a, conn)
    if trace_store.get_claim(conn, a["claim_id"]) is None:
        raise trace_store.UnknownClaim(f"validate_claim: no claim {a['claim_id']}; recall_claims lists the ids.")
    outcome = validity.check_claim(conn, repo, a["claim_id"], rerun_tests=a["rerun_tests"])
    detail = _detail_of(outcome)
    drift = []
    for f in (detail.findings if detail else ()):
        if f.verdict is validity.Verdict.DRIFT:
            drift.append({"anchor_id": f.anchor_id, "kind": f.kind, "path": f.path, "symbol": f.symbol,
                          "recorded": f.recorded, "current": f.current,
                          "first_change": f.first_change.to_json() if f.first_change else None})
    docket = trace_store.get_docket(conn, a["claim_id"])
    return {"state": docket.state, "drift": drift,
            "checked_at": outcome.record.checked_at if outcome.record else None}


# ---------------------------------------------------------------- supersede_claim
def supersede_claim(ctx: Context, a: dict):
    conn = ctx.conn()
    old_id, new_id = a["old_claim_id"], a["new_claim_id"]
    old = trace_store.get_claim(conn, old_id)
    new = trace_store.get_claim(conn, new_id)
    if old is None:
        raise trace_store.UnknownClaim(f"supersede_claim: no claim {old_id}; old_claim_id must be an existing claim.")
    if new is None:
        raise trace_store.UnknownClaim(f"supersede_claim: no claim {new_id}; record the newer claim first.")
    if new.supersedes != old_id:
        if old.supersedes == new_id:
            raise schemas.ArgError(f"supersede_claim: {old_id} was recorded as the newer claim; "
                                   "the link points the other way, so swap the two ids.")
        raise schemas.ArgError(f"supersede_claim: {new_id} was not recorded with supersedes={old_id}; "
                               "record the newer claim with supersedes set, then call this again.")
    docket = trace_store.get_docket(conn, old_id)
    if docket is None or docket.state != "SUPERSEDED":
        trace_store.rebuild_dockets(conn)  # the docket is a cache; this is the only write, and only on disagreement
        docket = trace_store.get_docket(conn, old_id)
    if docket is None or docket.state != "SUPERSEDED":
        raise schemas.ArgError(f"supersede_claim: the link exists, but {old_id} reads {docket.state if docket else 'no state'} "
                               "because that state outranks SUPERSEDED.")
    return {"ok": True}


# ---------------------------------------------------------------- get_obligations
def _blocks(anchors) -> list:
    out = []
    for a in anchors:
        item = a.path if a.kind in ("path_blob", "symbol_span") else a.test_node if a.kind == "test_node" else \
            a.value if a.kind == "config_key" else None
        if item and item not in out:
            out.append(item)
    return out


def _speaking_detail(conn, claim_id, docket):
    for c in trace_store.list_checks(conn, claim_id):
        if c.check_id == docket.check_id and c.detail:
            try:
                return validity.CheckDetail.from_json(c.detail, c.outcome)
            except Exception:  # fall back to naming every anchor
                return None
    return None


def _named(detail, verdict, field, fallback) -> str:
    got = []
    for f in (detail.findings if detail else ()):
        if f.verdict is verdict:
            value = getattr(f, field) or f.path
            if value and value not in got:
                got.append(value)
    return ", ".join(got or fallback) or "its anchors"


def _obligation(conn, claim, docket, anchors, blocks) -> str:
    state = docket.state
    detail = _speaking_detail(conn, claim.claim_id, docket)
    V = validity.Verdict
    if state == "STALE":
        return f"Re-check {_named(detail, V.DRIFT, 'path', blocks)} at HEAD, then validate this claim or supersede it."
    if state == "REFUTED":
        nodes = [a.test_node for a in anchors if a.test_node]
        return (f"Make {_named(detail, V.REFUTED, 'test_node', nodes)} pass, or supersede this claim "
                "with one that records what the test now shows.")
    if state == "CONTRADICTED":
        others = [c.claim_id for c in trace_store.claim_group(conn, claim.repo_id, claim.subject, claim.predicate)
                  if c.claim_id != claim.claim_id and (trace_store.get_docket(conn, c.claim_id) or docket).state == "CONTRADICTED"]
        return (f"Resolve the contradiction between {claim.claim_id} and {', '.join(others) or 'its counterpart'}: "
                "supersede the one that is wrong.")
    if state == "UNVERIFIABLE":
        return (f"Re-ground the unresolvable anchor {_named(detail, V.UNRESOLVED, 'path', blocks)}, "
                "then call validate_claim.")
    return (f"Confirm {_named(detail, V.GONE, 'path', blocks)} was removed, and record why with a claim "
            "that supersedes this one.")  # GONE


def get_obligations(ctx: Context, a: dict):
    conn = ctx.conn()
    repo = resolve_repo(ctx, a, conn)
    scope = recall.check_scope(os.path.realpath(repo), a["scope_paths"])
    rows = trace_store.list_dockets(conn, ctx.repo_id(repo), OBLIGATION_ORDER)
    rows.sort(key=lambda d: (OBLIGATION_ORDER.index(d.state), d.claim_id))
    out = []
    for docket in rows:
        claim = trace_store.get_claim(conn, docket.claim_id)
        if claim is None or claim.author_agent == indexer.AUTHOR:
            continue  # an observation the index keeps current is never a person's obligation
        anchors = trace_store.get_anchors(conn, docket.claim_id)
        if scope:
            touched = [a_.path or a_.test_node.partition("::")[0] for a_ in anchors if a_.path or a_.test_node]
            if not recall.scope_passes(touched, scope):
                continue
        blocks = _blocks(anchors)
        out.append({"claim_id": docket.claim_id, "obligation": _obligation(conn, claim, docket, anchors, blocks),
                    "state": docket.state, "blocks": blocks})
    return out


BODIES = {"record_claim": record_claim, "recall_claims": recall_claims, "validate_claim": validate_claim,
          "supersede_claim": supersede_claim, "get_obligations": get_obligations}


# ---------------------------------------------------------------- dispatch
def _sentence(exc: Exception) -> str:
    """One plain sentence for the caller. Engine and store errors already say what failed."""
    if isinstance(exc, trace_store.RepoNotConfigured):
        return (f"No repository is configured: the repoPath setting is missing or unusable ({exc}). "
                "Set repoPath in data/config.json, then call again.")
    if isinstance(exc, trace_store.StoreBusy):
        return "The store stayed locked for 5 seconds by another writer. Call again."
    text = " ".join(str(exc).split()) or type(exc).__name__
    return text if text.endswith((".", "?")) else text + "."


def _error(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": True}


def call_tool(ctx: Context, name: str, arguments) -> dict:
    """Run one tool. Raises UnknownTool for a name outside the five; every other failure is a result."""
    if name not in BODIES:
        raise UnknownTool(name)
    try:
        args = schemas.validate(name, arguments)
        value = BODIES[name](ctx, args)
    except Exception as exc:  # errors are results; the same sentence goes to stderr with the exception type
        text = _sentence(exc)
        print(f"ossuary-mcp: {name}: {type(exc).__name__}: {text}", file=sys.stderr, flush=True)
        return _error(text)
    return {"content": [{"type": "text", "text": json.dumps(value, sort_keys=True, ensure_ascii=False,
                                                          separators=(",", ":"))}]}
