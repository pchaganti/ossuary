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
    if isinstance(scope_paths, str) or len(scope_paths) > MAX_SCOPE_PATHS:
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
    return ("SELECT c.claim_id, c.subject, c.predicate, c.object, c.scope_paths, c.written_at, c.supersedes, d.state "
            "FROM claims c LEFT JOIN dockets d ON d.claim_id = c.claim_id "
            f"WHERE c.repo_id = :r AND ({' OR '.join(per_term)}){scope}")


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
    params = {"r": repo_id, **{f"t{i}": t for i, t in enumerate(term_list)}}
    if scope:
        params["scopes"] = json.dumps(list(scope))
    rows = conn.execute(_rq1(len(term_list), bool(scope)), params).fetchall()
    return [Match(view, score(term_list, view)) for view in _views(conn, rows)]


def reference_match(conn, repo_id: str, term_list, scope=()) -> list:
    """The same matching, done in Python over every claim of the repository. Tests compare it to match() (RP1)."""
    rows = conn.execute("SELECT c.claim_id, c.subject, c.predicate, c.object, c.scope_paths, c.written_at, c.supersedes, "
                        "d.state FROM claims c LEFT JOIN dockets d ON d.claim_id = c.claim_id WHERE c.repo_id = ?",
                        (repo_id,)).fetchall()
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
