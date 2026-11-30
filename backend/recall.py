"""Recall: what the ledger knows about a query, with the state of every claim attached.

The response envelope is the boundary. Only `current` entries carry `claim_text`,
and a `CurrentEntry` can only be built from a VALID claim whose check was made at
HEAD. The `PreToolUse` gate is a nudge with teeth: it makes an agent call
`recall_claims` before an edit, and cannot stop a call the harness already approved.

Spec: .kiro/specs/recall-policy/. Standard library only.
"""
from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass

from . import trace_store
from .indexer import AUTHOR as INDEX_AUTHOR

MAX_TERMS = 8
MAX_SCOPE_PATHS = 20
STOP_WORDS = frozenset("the and for are was how what with this that about does from into our any all of to is in on or an".split())
WEIGHTS = {"subject": 4, "object": 4, "symbol": 4, "path": 3, "scope_paths": 2, "test_node": 2, "predicate": 1}
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


class RecallError(Exception):
    """Base of recall's own errors."""


class InvalidQuery(RecallError): ...
class ValidationUnavailable(RecallError): ...
class UnmappedState(RecallError): ...
class NotCurrent(RecallError): ...


def lc(text) -> str:
    """ASCII-only lowercase, the same folding as SQLite's lower() without ICU."""
    return (text or "").translate(_ASCII_LOWER)


# ---------------------------------------------------------------- tokenising (design 5.1)

def terms(query) -> list:
    if not isinstance(query, str):
        raise InvalidQuery("query must be a string")
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", query)
    spaced = re.sub(r"(?<=[A-Za-z])(?=[0-9])|(?<=[0-9])(?=[A-Za-z])", " ", spaced)
    out = []
    for tok in re.split(r"[^A-Za-z0-9]+", spaced):
        t = lc(tok)
        if len(t) < 2 or t in STOP_WORDS or t in out:
            continue
        out.append(t)
        if len(out) == MAX_TERMS:
            break
    return out


def check_scope(repo_root, scope_paths) -> tuple:
    if scope_paths is None:
        return ()
    if isinstance(scope_paths, str) or not isinstance(scope_paths, (list, tuple)) \
            or len(scope_paths) > MAX_SCOPE_PATHS:
        raise InvalidQuery(f"scope_paths must be a list of at most {MAX_SCOPE_PATHS} paths")
    out = []
    for p in scope_paths:
        try:
            out.append(trace_store.normalize_repo_path(repo_root, p))
        except trace_store.InvalidAnchorPath as exc:
            raise InvalidQuery(f"scope path rejected: {p!r}: {exc}") from exc
    return tuple(sorted(set(out)))


def scope_passes(claim_scopes, requested) -> bool:
    """A claim passes when one stored scope equals a requested path or one is a directory prefix of the other."""
    if not requested:
        return True
    for a in claim_scopes:
        for b in requested:
            if a == b or a.startswith(b + "/") or b.startswith(a + "/"):
                return True
    return False


# ---------------------------------------------------------------- scoring (design 5.2)

@dataclass(frozen=True)
class ClaimView:
    claim_id: str
    subject: str
    predicate: str
    object: str
    scope_paths: str          # the stored JSON text
    paths: tuple
    symbols: tuple
    test_nodes: tuple
    state: str | None
    written_at: str
    supersedes: str | None


def score(term_list, view: ClaimView) -> int:
    """Sum over distinct terms of the highest field weight the term matched. Integer, corpus-independent."""
    fields = [("subject", (view.subject,)), ("object", (view.object,)), ("symbol", view.symbols), ("path", view.paths),
              ("scope_paths", (view.scope_paths,)), ("test_node", view.test_nodes), ("predicate", (view.predicate,))]
    total = 0
    for t in term_list:
        best = 0
        for name, values in fields:
            if WEIGHTS[name] > best and any(t in lc(x) for x in values if x):
                best = WEIGHTS[name]
        total += best
    return total


# ---------------------------------------------------------------- queries (design 5.3)

def _rq1(n_terms: int, scoped: bool) -> str:
    per_term = []
    for i in range(n_terms):
        t = f":t{i}"
        per_term.append(f"(instr(lower(c.subject), {t}) OR instr(lower(c.object), {t}) OR instr(lower(c.predicate), {t}) "
                        f"OR instr(lower(c.scope_paths), {t}) OR EXISTS (SELECT 1 FROM anchors a WHERE a.claim_id = c.claim_id "
                        f"AND (instr(lower(a.path), {t}) OR instr(lower(a.symbol), {t}) OR instr(lower(a.test_node), {t}))))")
    scope = ""
    if scoped:
        scope = (" AND EXISTS (SELECT 1 FROM json_each(c.scope_paths) j, json_each(:scopes) s WHERE j.value = s.value "
                 "OR substr(j.value, 1, length(s.value) + 1) = s.value || '/' "
                 "OR substr(s.value, 1, length(j.value) + 1) = j.value || '/')")
    # An index claim is an observation about the tree, not something an agent believed; recall serves beliefs.
    return ("SELECT c.claim_id, c.subject, c.predicate, c.object, c.scope_paths, c.written_at, c.supersedes, d.state "
            "FROM claims c LEFT JOIN dockets d ON d.claim_id = c.claim_id "
            f"WHERE c.repo_id = :r AND c.author_agent != :author_not AND ({' OR '.join(per_term)}){scope}")


RQ2 = "SELECT claim_id, kind, path, symbol, test_node FROM anchors WHERE claim_id IN ({marks}) ORDER BY claim_id, anchor_id"
RQ3 = "SELECT claim_id, supersedes FROM claims WHERE supersedes IN ({marks})"
CHUNK = 500


def _chunks(ids):
    ids = list(ids)
    for i in range(0, len(ids), CHUNK):
        yield ids[i:i + CHUNK]


def _anchor_fields(conn, ids) -> dict:
    out = {cid: ([], [], []) for cid in ids}
    for chunk in _chunks(ids):
        for r in conn.execute(RQ2.format(marks=",".join("?" * len(chunk))), chunk):
            paths, symbols, nodes = out[r["claim_id"]]
            if r["path"]:
                paths.append(r["path"])
            if r["symbol"]:
                symbols.append(r["symbol"])
            if r["test_node"]:
                nodes.append(r["test_node"])
    return out


def _views(conn, rows) -> list:
    fields = _anchor_fields(conn, [r["claim_id"] for r in rows])
    return [ClaimView(r["claim_id"], r["subject"], r["predicate"], r["object"], r["scope_paths"],
                      tuple(fields[r["claim_id"]][0]), tuple(fields[r["claim_id"]][1]), tuple(fields[r["claim_id"]][2]),
                      r["state"], r["written_at"], r["supersedes"]) for r in rows]


@dataclass(frozen=True)
class Match:
    view: ClaimView
    score: int

    @property
    def claim_id(self):
        return self.view.claim_id


def match(conn, repo_id: str, term_list, scope=()) -> list:
    """Every claim matching at least one term and the scope filter, scored. QUARANTINED claims are included
    here so the caller can count them; they are never candidates."""
    if not term_list:
        raise InvalidQuery("query has no search term")
    params = {"r": repo_id, "author_not": INDEX_AUTHOR, **{f"t{i}": t for i, t in enumerate(term_list)}}
    if scope:
        params["scopes"] = json.dumps(list(scope))
    rows = conn.execute(_rq1(len(term_list), bool(scope)), params).fetchall()
    return [Match(view, score(term_list, view)) for view in _views(conn, rows)]


def reference_match(conn, repo_id: str, term_list, scope=()) -> list:
    """The same matching, done in Python over every claim of the repository. Tests compare it to match() (RP1)."""
    rows = conn.execute("SELECT c.claim_id, c.subject, c.predicate, c.object, c.scope_paths, c.written_at, c.supersedes, "
                        "d.state FROM claims c LEFT JOIN dockets d ON d.claim_id = c.claim_id "
                        "WHERE c.repo_id = ? AND c.author_agent != ?", (repo_id, INDEX_AUTHOR)).fetchall()
    out = []
    for view in _views(conn, rows):
        s = score(term_list, view)
        if s > 0 and scope_passes(json.loads(view.scope_paths), scope):
            out.append(Match(view, s))
    return out


def order_matches(ms) -> list:
    """Text order: score descending, then newest claim_id first. Total over distinct claim ids."""
    ms = sorted(ms, key=lambda m: m.claim_id, reverse=True)
    return sorted(ms, key=lambda m: -m.score)


def fts5_report() -> dict:
    """Whether this interpreter's SQLite has fts5 and its trigram tokenizer. Reported, never required."""
    out = {"sqlite": sqlite3.sqlite_version, "fts5": False, "trigram": False}
    mem = sqlite3.connect(":memory:")
    try:
        for key, ddl in (("fts5", "CREATE VIRTUAL TABLE f USING fts5(x)"),
                         ("trigram", "CREATE VIRTUAL TABLE g USING fts5(x, tokenize='trigram')")):
            try:
                mem.execute(ddl)
                out[key] = True
            except sqlite3.OperationalError:
                out[key] = False
    finally:
        mem.close()
    return out


# ---------------------------------------------------------------- buckets (R4)

BUCKETS = {
    "VALID": "current",
    "STALE": "history", "REFUTED": "history", "UNVERIFIABLE": "history", "GONE": "history", "SUPERSEDED": "history",
    "CONTRADICTED": "contradictions",
    "QUARANTINED": None,                                    # held out of retrieval entirely
}
STATE_RANK = {"VALID": 0, "CONTRADICTED": 1, "REFUTED": 2, "GONE": 3, "STALE": 4, "UNVERIFIABLE": 5, "SUPERSEDED": 6}


def bucket_of(state: str):
    if state not in BUCKETS:
        raise UnmappedState(f"no bucket for docket state {state!r}")
    return BUCKETS[state]


# ---------------------------------------------------------------- reason and evidence summary (design 3.3)

def _short(sha):
    return (sha or "unknown")[:7]


def _day(ts_):
    return (ts_ or "unknown date")[:10]


def describe(state: str, detail, head: str, *, successor=None) -> tuple:
    """(reason, evidence_summary) by fixed templates from a stored check detail. No claim text, no source."""
    findings = list(detail.findings) if detail else []
    decisive = [f for f in findings if f.anchor_id in set(detail.decisive)] if detail else []
    first = decisive[0] if decisive else None
    if state == "SUPERSEDED":
        sid, when = successor or (None, None)
        reason = {"code": "SUPERSEDED", "summary": f"superseded by {sid} on {_day(when)}"}
    elif state in ("VALID", "CONTRADICTED"):
        reason = {"code": "ALL_ANCHORS_MATCH", "summary": f"{len(findings)} anchors match at {_short(head)}"}
    elif state == "STALE" and first is not None:
        more = f" (+{len(decisive) - 1} more)" if len(decisive) > 1 else ""
        fc = first.first_change
        where = first.path or first.test_node
        if fc and fc.commit:
            tail = f"first change {_short(fc.commit)} on {_day(fc.committed_at)}: {fc.subject or ''}".rstrip(": ")
        else:
            tail = f"first change unavailable ({fc.unavailable if fc else 'UNKNOWN'})"
        reason = {"code": "ANCHOR_DRIFT", "summary": f"{where} changed after {_short(detail.recorded_commit)}; {tail}{more}"}
    elif state == "REFUTED" and first is not None:
        run = next((r for r in detail.runs if r.output_digest == first.run_ref), None)
        exit_code = run.exit_code if run else None
        failed = run.failed if run else None
        reason = {"code": "TEST_FAILED", "summary": f"{first.test_node} failed (exit {exit_code}, {failed} failed)"}
    elif state == "GONE" and first is not None:
        reason = {"code": first.reason or "FILE_ABSENT", "summary": f"{first.path} no longer exists at {_short(head)}"}
    elif state == "UNVERIFIABLE" and first is not None:
        codes = ", ".join(sorted({f.reason or "UNKNOWN" for f in decisive}))
        reason = {"code": first.reason or "UNVERIFIABLE", "summary": f"{len(decisive)} anchor(s) could not be resolved: {codes}"}
    else:
        reason = {"code": state, "summary": state}
    return reason, _evidence_summary(detail, head, first)


def _evidence_summary(detail, head, first) -> dict:
    if detail is None:
        return {"head": head, "anchors": [], "anchors_omitted": 0, "decisive": [], "first_change": None, "run": None}
    anchors = [{"anchor_id": f.anchor_id, "kind": f.kind, "path": f.path, "symbol": f.symbol, "test_node": f.test_node,
                "verdict": str(f.verdict), "reason": f.reason, "recorded": f.recorded, "current": f.current}
               for f in detail.findings[:10]]
    fc = first.first_change if first is not None and first.first_change else None
    run = next((r for r in detail.runs if first is not None and r.output_digest == first.run_ref), None)
    return {"head": detail.head, "anchors": anchors, "anchors_omitted": max(0, len(detail.findings) - 10),
            "decisive": list(detail.decisive), "first_change": fc.to_json() if fc else None,
            "run": {"exit_code": run.exit_code, "passed": run.passed, "failed": run.failed, "output_digest": run.output_digest,
                    "excerpt": run.excerpt[-500:]} if run else None}


# ---------------------------------------------------------------- the entry types (design 3.4)

@dataclass(frozen=True)
class ServedClaim:
    """A claim read from one snapshot, with the docket's state. Nothing here is computed by recall."""
    claim_id: str
    repo_id: str
    subject: str
    predicate: str
    object: str
    recorded_text: str
    state: str
    head_at_check: str | None
    score: int
    matched: bool
    as_of: str
    reason: dict
    evidence_summary: dict
    superseded_by: tuple = ()


_ADMIT = object()


@dataclass(frozen=True)
class CurrentEntry:
    _token: object
    claim_id: str
    claim_text: str
    reason: dict
    evidence_summary: dict
    as_of: str

    def __post_init__(self):
        if self._token is not _ADMIT:
            raise NotCurrent("a CurrentEntry is only built by CurrentEntry.admit")

    @classmethod
    def admit(cls, served: ServedClaim, head: str) -> "CurrentEntry":
        if served.state != "VALID" or served.head_at_check != head:
            raise NotCurrent(f"{served.claim_id} is {served.state} (checked at {served.head_at_check}), not VALID at {head}")
        return cls(_ADMIT, served.claim_id, served.recorded_text, served.reason, served.evidence_summary, served.as_of)


@dataclass(frozen=True)
class HistoryEntry:
    claim_id: str
    recorded_text: str
    state: str
    matched: bool
    reason: dict
    evidence_summary: dict
    as_of: str
    superseded_by: tuple = ()

    def __post_init__(self):
        if self.state in ("QUARANTINED", "VALID") or self.state not in BUCKETS:
            raise NotCurrent(f"state {self.state} cannot be a history entry")

    @classmethod
    def of(cls, s: ServedClaim, as_of=None):
        return cls(s.claim_id, s.recorded_text, s.state, s.matched, s.reason, s.evidence_summary, as_of or s.as_of,
                   tuple(s.superseded_by))


@dataclass(frozen=True)
class ContradictionGroup:
    subject: str
    predicate: str
    reason: dict
    claims: tuple

    def __post_init__(self):
        if len(self.claims) < 2 or any(c.state != "CONTRADICTED" for c in self.claims):
            raise NotCurrent("a contradiction group needs at least two CONTRADICTED claims")


@dataclass(frozen=True)
class Unit:
    bucket: str
    entry: object
    score: int
    state: str
    greatest_claim_id: str
    claim_ids: tuple
    matched_claims: int


def order_units(units) -> list:
    us = sorted(units, key=lambda u: u.greatest_claim_id, reverse=True)
    us = sorted(us, key=lambda u: STATE_RANK[u.state])
    return sorted(us, key=lambda u: -u.score)


# ---------------------------------------------------------------- assemble (design 8)

@dataclass(frozen=True)
class Envelope:
    head: str
    query: dict
    current: tuple
    history: tuple
    contradictions: tuple
    completeness: dict


def _units(served, head) -> list:
    units, groups = [], {}
    for s in served:
        b = bucket_of(s.state)
        if b is None:
            raise UnmappedState(f"{s.claim_id} is QUARANTINED and can never be served")
        if b == "current":
            e = CurrentEntry.admit(s, head)
            units.append(Unit("current", e, s.score, s.state, s.claim_id, (s.claim_id,), int(s.matched)))
        elif b == "history":
            units.append(Unit("history", HistoryEntry.of(s), s.score, s.state, s.claim_id, (s.claim_id,), int(s.matched)))
        else:
            groups.setdefault((s.repo_id, s.subject, s.predicate), []).append(s)
    for (_, subject, predicate), members in sorted(groups.items()):
        members = sorted(members, key=lambda m: m.claim_id)
        as_of = max(m.as_of for m in members)
        reason = {"code": "DIFFERENT_OBJECT",
                  "summary": f"{len(members)} valid claims give different objects for {subject} {predicate}"}
        g = ContradictionGroup(subject, predicate, reason, tuple(HistoryEntry.of(m, as_of) for m in members))
        units.append(Unit("contradictions", g, max(m.score for m in members), "CONTRADICTED", members[-1].claim_id,
                          tuple(m.claim_id for m in members), sum(1 for m in members if m.matched)))
    return units


def assemble(served, *, head: str, limit: int, query: dict, matched: int, not_validated: int = 0,
             withheld_quarantined: int = 0, unvalidated=(), unvalidated_matched: int = 0) -> Envelope:
    """Pure: type, group, rank, truncate, account. Every matched claim lands in exactly one category (RP5)."""
    units = order_units(_units(served, head))
    kept, cut = units[:limit], units[limit:]
    by = lambda us, b: tuple(u.entry for u in us if u.bucket == b)
    count = lambda us: {b: sum(1 for u in us if u.bucket == b) for b in ("current", "history", "contradictions")}
    returned_claims = sum(u.matched_claims for u in kept)
    omitted_claims = sum(u.matched_claims for u in cut)
    unvalidated = sorted(unvalidated, key=lambda d: d["claim_id"])
    complete = not cut and not_validated == 0 and not unvalidated
    if served:
        empty = None
    elif matched == 0:
        empty = "NO_MATCH"
    elif unvalidated_matched or not_validated:
        empty = "NONE_VALIDATED"
    else:
        empty = "ALL_WITHHELD"
    completeness = {
        "complete": complete,
        "empty": empty,
        "matched": matched,
        "pulled_in": sum(1 for s in served if not s.matched),
        "returned": count(kept),
        "omitted_by_limit": count(cut),
        "not_validated": not_validated,
        "withheld": {"quarantined": withheld_quarantined},
        "unvalidated": unvalidated,
        "accounting": {"returned": returned_claims, "omitted_by_limit": omitted_claims, "not_validated": not_validated,
                       "withheld": withheld_quarantined, "unvalidated": unvalidated_matched},
    }
    return Envelope(head, query, by(kept, "current"), by(kept, "history"), by(kept, "contradictions"), completeness)


def _history_json(h: HistoryEntry) -> dict:
    d = {"claim_id": h.claim_id, "recorded_text": h.recorded_text, "state": h.state, "matched": h.matched,
         "reason": h.reason, "evidence_summary": h.evidence_summary, "as_of": h.as_of}
    if h.state == "SUPERSEDED":
        d["superseded_by"] = list(h.superseded_by)
    return d


def to_json(env: Envelope) -> dict:
    """The only serialiser, and the only place the key for current text is written."""
    current = []
    for e in env.current:
        if not isinstance(e, CurrentEntry):
            raise NotCurrent("current holds only CurrentEntry values")
        current.append({"claim_id": e.claim_id, "claim_text": e.claim_text, "state": "VALID", "reason": e.reason,
                        "evidence_summary": e.evidence_summary, "as_of": e.as_of})
    return {
        "head": env.head,
        "query": env.query,
        "current": current,
        "history": [_history_json(h) for h in env.history],
        "contradictions": [{"group": {"subject": g.subject, "predicate": g.predicate}, "state": "CONTRADICTED",
                            "reason": g.reason, "claims": [_history_json(c) for c in g.claims]} for g in env.contradictions],
        "completeness": env.completeness,
    }


# ---------------------------------------------------------------- recall_claims (design 4)

import os as _os

from . import validity

DEFAULT_LIMIT = 10
MAX_LIMIT = 50
CANDIDATE_BOUND = 50
LIFECYCLE = ("SUPERSEDED", "QUARANTINED")


def _check_limit(limit):
    if limit is None:
        return DEFAULT_LIMIT
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
        raise InvalidQuery(f"limit must be an integer from 1 to {MAX_LIMIT}")
    return limit


class _Snapshot:
    """A deferred read transaction: every read inside sees one WAL snapshot."""

    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN")
        return self.conn

    def __exit__(self, *exc):
        if self.conn.in_transaction:
            self.conn.execute("COMMIT")
        return False


def _successors(conn, ids) -> dict:
    out: dict = {}
    for chunk in _chunks(sorted(ids)):
        for r in conn.execute(RQ3.format(marks=",".join("?" * len(chunk))), chunk):
            out.setdefault(r["supersedes"], []).append(r["claim_id"])
    return {k: sorted(v) for k, v in out.items()}


def _deepest_at_head(conn, claim_id, head):
    """The check recall may reuse at HEAD: a deep one if any exists, else the latest plain one, else None."""
    at_head = [k for k in trace_store.list_checks(conn, claim_id) if k.head_at_check == head]
    return max(at_head, key=lambda k: (k.reran_tests, k.check_id)) if at_head else None


def recall_claims(conn, repo, repo_id: str, query, scope_paths=None, limit=None, *, runner=None) -> dict:
    """The tool body. Returns the envelope as a JSON-serialisable dict. Writes tickets, and checks through validity."""
    limit = _check_limit(limit)
    term_list = terms(query)
    if not term_list:
        raise InvalidQuery("query has no search term")
    scope = check_scope(_os.path.realpath(repo), scope_paths)
    try:
        head = validity.GitSession(repo, runner=runner).resolve_head()
    except trace_store.GitError as exc:
        raise ValidationUnavailable(f"HEAD cannot be resolved: {exc}") from exc
    query_doc = {"terms": term_list, "scope_paths": list(scope), "limit": limit}

    # ---- snapshot 1: match, bound, expand, find what needs a check at HEAD
    with _Snapshot(conn):
        matches = match(conn, repo_id, term_list, scope)
        quarantined = [m for m in matches if m.view.state == "QUARANTINED"]
        ordered = order_matches([m for m in matches if m.view.state != "QUARANTINED"])
        candidates, beyond = ordered[:CANDIDATE_BOUND], ordered[CANDIDATE_BOUND:]
        score = {m.claim_id: m.score for m in candidates}
        matched_ids = set(score)
        serve = set(matched_ids)                      # claims that may appear in the response
        state = {m.claim_id: m.view.state for m in candidates}
        succ = _successors(conn, [c for c in matched_ids if state[c] == "SUPERSEDED"])
        for pred, kids in succ.items():
            for k in kids:
                score[k] = max(score.get(k, 0), score[pred])
                serve.add(k)
        group_of: dict = {}
        for cid in sorted(serve):
            c = trace_store.get_claim(conn, cid)
            d = trace_store.get_docket(conn, cid)
            state[cid] = d.state if d else None
            group_of[cid] = (c.repo_id, c.subject, c.predicate)
        validate_ids = set()
        for key in sorted({group_of[c] for c in serve if state[c] not in LIFECYCLE}):
            for member in trace_store.claim_group(conn, *key):
                d = trace_store.get_docket(conn, member.claim_id)
                state[member.claim_id] = d.state if d else None
                group_of[member.claim_id] = key
                if state[member.claim_id] not in LIFECYCLE:
                    validate_ids.add(member.claim_id)
        validate_ids |= {c for c in serve if state[c] not in LIFECYCLE}
        need = [c for c in sorted(validate_ids) if _deepest_at_head(conn, c, head) is None]
        has_test_node = {c for c in validate_ids
                         if any(a.kind == "test_node" for a in trace_store.get_anchors(conn, c))}

    # ---- validation at HEAD, outside any transaction
    failures: dict = {}
    if need:
        try:
            validity.check_many(conn, repo, need, False, runner=runner)
        except validity.GitUnavailable as exc:
            raise ValidationUnavailable(str(exc)) from exc
        except Exception:
            for cid in need:
                try:
                    validity.check_many(conn, repo, [cid], False, runner=runner)
                except validity.GitUnavailable as exc:
                    raise ValidationUnavailable(str(exc)) from exc
                except trace_store.StoreBusy:
                    raise  # R18.3: contention propagates, it is never a per-claim failure
                except Exception as exc:  # isolated per claim and reported, never served
                    failures[cid] = type(exc).__name__

    # ---- a plain VALID does not satisfy recall when a cited test file changed since the recorded commit.
    # Only a plain check that says VALID is in doubt: STALE, GONE and UNVERIFIABLE come from anchor resolution,
    # which a deep check repeats unchanged, and only a test run can turn VALID into REFUTED. So the rev-list runs
    # only for claims with a test anchor whose deepest check at HEAD is plain and VALID.
    test_changed = set()
    for cid in sorted(has_test_node - set(failures)):
        deepest = _deepest_at_head(conn, cid, head)
        if (deepest is not None and not deepest.reran_tests and deepest.outcome == "VALID"
                and validity.needs_rerun(conn, repo, cid, runner=runner, head=head)):
            test_changed.add(cid)

    # ---- snapshot 2: read every served state from one snapshot
    served, unvalidated = [], dict(failures)
    with _Snapshot(conn):
        dockets = {}
        for cid in sorted(serve | validate_ids):
            dockets[cid] = trace_store.get_docket(conn, cid)
        checks = {}
        for cid, d in dockets.items():
            if d is None or cid in unvalidated:
                continue
            if d.state == "QUARANTINED":
                continue
            claim = trace_store.get_claim(conn, cid)
            if not all(isinstance(x, str) and x.strip() for x in (claim.subject, claim.predicate, claim.object)):
                unvalidated[cid] = "MALFORMED_TRIPLE"
                continue
            if d.state == "SUPERSEDED":
                continue
            chk = next((k for k in trace_store.list_checks(conn, cid) if k.check_id == d.check_id), None)
            if chk is None or chk.head_at_check != head:
                unvalidated[cid] = "DOCKET_NOT_AT_HEAD"
                continue
            if chk.check_id != _deepest_at_head(conn, cid, head).check_id:
                unvalidated[cid] = "DOCKET_NOT_DEEPEST"     # a plain check sits on top of a deep one at this HEAD
                continue
            if cid in test_changed and chk.outcome == "VALID":
                unvalidated[cid] = "TEST_CHANGED_NOT_RERUN"  # only a deep check may vouch for a changed test
                continue
            checks[cid] = chk
        # a contradiction group is served whole or not at all
        contradicted = {cid for cid in serve if dockets.get(cid) and dockets[cid].state == "CONTRADICTED"}
        for key in sorted({group_of[c] for c in contradicted}):
            members = []
            for m in trace_store.claim_group(conn, *key):
                md = trace_store.get_docket(conn, m.claim_id)
                if md is not None and md.state == "CONTRADICTED":
                    members.append(m.claim_id)
            if len(members) < 2 or any(m not in dockets or m in unvalidated for m in members):
                for m in set(members) | {c for c in contradicted if group_of[c] == key}:
                    unvalidated.setdefault(m, "GROUP_CHANGED")
            else:
                serve.update(members)
        succ_all = _successors(conn, [c for c in serve if dockets.get(c) and dockets[c].state == "SUPERSEDED"])
        for cid in sorted(serve):
            d = dockets.get(cid) or trace_store.get_docket(conn, cid)
            if d is None or d.state == "QUARANTINED" or cid in unvalidated:
                continue
            claim = trace_store.get_claim(conn, cid)
            if d.state == "SUPERSEDED":
                kids = [k for k in succ_all.get(cid, []) if (trace_store.get_docket(conn, k) or d).state != "QUARANTINED"]
                kid_claims = [trace_store.get_claim(conn, k) for k in kids]
                first = min(kid_claims, key=lambda c: c.written_at) if kid_claims else None
                as_of = first.written_at if first else d.since
                reason, ev = describe("SUPERSEDED", None, head, successor=(first.claim_id if first else None, as_of))
                served.append(ServedClaim(cid, claim.repo_id, claim.subject, claim.predicate, claim.object,
                                          claim.claim_text, "SUPERSEDED", None, score.get(cid, 0), cid in matched_ids,
                                          as_of, reason, ev, tuple(kids)))
                continue
            chk = checks[cid]
            try:
                detail = validity.CheckDetail.from_json(chk.detail, chk.outcome) if chk.detail else None
            except (ValueError, KeyError, TypeError):
                unvalidated[cid] = "DETAIL_UNREADABLE"
                continue
            reason, ev = describe(d.state, detail, head)
            served.append(ServedClaim(cid, claim.repo_id, claim.subject, claim.predicate, claim.object, claim.claim_text,
                                      d.state, chk.head_at_check, score.get(cid, 0), cid in matched_ids, chk.checked_at,
                                      reason, ev))
    # groups broken after the fact take their already-built members with them
    broken = {c for c, why in unvalidated.items() if why == "GROUP_CHANGED"}
    served = [s for s in served if s.claim_id not in broken]
    reported = [{"claim_id": c, "error": e} for c, e in sorted(unvalidated.items()) if c in serve or c in matched_ids]
    env = assemble(served, head=head, limit=limit, query=query_doc, matched=len(matches), not_validated=len(beyond),
                   withheld_quarantined=len(quarantined), unvalidated=reported,
                   unvalidated_matched=sum(1 for c in unvalidated if c in matched_ids))
    _write_tickets(conn, env, head)
    return to_json(env)


def _write_tickets(conn, env: Envelope, head: str) -> None:
    """One ticket per distinct path of a path_blob or symbol_span anchor of a served current claim (R14)."""
    if not env.current:
        return
    chosen: dict = {}
    for e in env.current:                              # unit order: the first claim covering a path names it
        for a in trace_store.get_anchors(conn, e.claim_id):
            if a.kind in ("path_blob", "symbol_span") and a.path and a.path not in chosen:
                chosen[a.path] = (e.claim_id, e.as_of)
    if not chosen:
        return
    with trace_store.write_txn(conn) as tx:
        for path, (cid, as_of) in sorted(chosen.items()):
            tx.upsert_ticket(trace_store.path_hash(path), cid, head, as_of)


# ---------------------------------------------------------------- the gate (design 9.3, 10)

DENY_PREFIX = "BLOCKED: no recall for "
DENY_SUFFIX = " \u2014 call recall_claims first"
DENY_LIMIT = 200
PATH_BUDGET = DENY_LIMIT - len((DENY_PREFIX + " at 0000000" + DENY_SUFFIX).encode("utf-8"))   # 137 bytes
ELLIPSIS = "..."


@dataclass(frozen=True)
class GateDecision:
    allow: bool
    message: str | None


def fit_path(path: str) -> str:
    """The path is the elastic clause: whole if it fits in 137 UTF-8 bytes, else '...' plus its longest suffix."""
    path = path.encode('utf-8', 'replace').decode('utf-8')  # lone surrogates become U+FFFD up front
    raw = path.encode('utf-8')
    if len(raw) <= PATH_BUDGET:
        return path
    room = PATH_BUDGET - len(ELLIPSIS)
    tail = raw[-room:]
    while tail and (tail[0] & 0xC0) == 0x80:          # never start inside a multi-byte character
        tail = tail[1:]
    name = raw.rsplit(b"/", 1)[-1]
    if len(name) <= room:
        cut = tail.find(b"/")
        if cut > 0:
            tail = tail[cut:]                           # keep whole segments: '.../dir/file.py'
    return ELLIPSIS + tail.decode("utf-8")


def deny_message(path, head) -> str:
    commit = head[:7] if isinstance(head, str) and len(head) >= 7 else "unknown"
    shown = fit_path(path) if isinstance(path, str) and path else "<no path>"
    return f"{DENY_PREFIX}{shown} at {commit}{DENY_SUFFIX}"


def gate_decision(conn, repo, path, head) -> GateDecision:
    """Pure read. Allow only when a ticket for the path names this HEAD and a claim still VALID at it. Anything else,
    including any error, denies with the one sentence."""
    deny = GateDecision(False, deny_message(path, head))
    try:
        if not head or not isinstance(head, str):
            return deny
        norm = trace_store.normalize_repo_path(_os.path.realpath(repo), path)
        ticket = trace_store.get_ticket(conn, trace_store.path_hash(norm))
        if ticket is None or ticket.commit_sha != head:
            return deny
        docket = trace_store.get_docket(conn, ticket.claim_id)
        if docket is None or docket.state != "VALID" or docket.check_id is None:
            return deny
        check = next((k for k in trace_store.list_checks(conn, ticket.claim_id) if k.check_id == docket.check_id), None)
        if check is None or check.head_at_check != ticket.commit_sha:
            return deny
        return GateDecision(True, None)
    except Exception:  # the gate fails closed: any error is a deny, never an allow
        return GateDecision(False, deny_message(path if isinstance(path, str) else None, head))


def path_is_covered(conn, repo_id, path) -> bool:
    """True when a belief that is not QUARANTINED anchors a path_blob or symbol_span at `path`.

    Index claims are observations the index keeps current by itself; refusing an edit over one would be
    friction with nothing behind it, so only claims an agent recorded can cover a path for the gate.
    """
    for cid in trace_store.claims_anchored_at(conn, repo_id, path):
        claim = trace_store.get_claim(conn, cid)
        if claim is None or claim.author_agent == INDEX_AUTHOR:
            continue
        d = trace_store.get_docket(conn, cid)
        if d is not None and d.state != "QUARANTINED":
            return True
    return False
