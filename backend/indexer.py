"""The index: what the repository says about itself, so the Docket fills without anyone asking an agent.

An index claim is one definition at one commit: `<symbol> lives in <path>:<start>-<end>`, anchored on the
file's blob and the symbol's span. It is not a belief an agent formed, and it says so: every claim here is
written with `author_agent = "index"`, which is what keeps observations out of retrieval and out of the write
gate (see `recall`). The two are deliberately different products: a belief is worth refusing an edit over, an
observation is not.

The index is idempotent. A definition that already has an index claim which is not SUPERSEDED or QUARANTINED is
left alone; `refresh` supersedes one that went STALE with what is at HEAD now. Definitions whose name is not
unique in the repository are skipped, because a claim about a name that names two things is a claim about
neither. A belief an agent recorded about the same definition is not this module's business and does not stop
an observation from being made.

A `dist/` directory is build output and is skipped. A committed bundle is generated code, and the names in it
are not what the tree says about itself: the locator reads a minified file as a pile of one-letter definitions
that the duplicate-name rule throws away anyway.

A top-level definition is also cited to one test when exactly one test calls it: `<path>::<test>` becomes a
`test_node` anchor the Inspector can show and the engine can re-resolve. That is a selector, not a claim about
coverage; two tests calling the same definition leave it uncited rather than letting the index pick one.

Nothing here runs a model or opens a socket. Git and SQLite, standard library only.
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, replace

from . import trace_store, validity

AUTHOR = "index"
PREDICATE = "lives in"
# A run is bounded so an enable or a button press cannot hold the gateway: files, definitions, and a wall clock.
MAX_FILES = 1000
MAX_SYMBOLS = 4000
MAX_CHECK = 300
MAX_REFRESH = 25
BATCH = 40
CLOSED = ("SUPERSEDED", "QUARANTINED")
MAX_SOURCE_BYTES = validity.MAX_SOURCE_BYTES


@dataclass(frozen=True)
class Symbol:
    """One definition, as the index writes it: the name, where it starts and ends, and both hashes."""

    path: str
    name: str
    start: int
    end: int
    span_sha: str
    blob_sha: str
    test_node: str | None = None   # `path::name` of the one test that names this definition, when exactly one does

    @property
    def object(self) -> str:
        return f"{self.path}:{self.start}-{self.end}"


class Source:
    """One commit, read through one git session: one `ls-tree`, then batched blob reads."""

    def __init__(self, repo, commit: str | None = None):
        self.repo = str(repo)
        self.session = validity.GitSession(self.repo)
        self.commit = commit or self.session.head()

    def files(self) -> list[tuple[str, str]]:
        """(path, blob sha) for every tracked file in a language the locator understands, minus build output."""
        code, out, err = trace_store._run_git(self.repo, ["ls-tree", "-r", "-z", "--full-tree", self.commit])
        if code != 0:
            raise trace_store.GitError(f"ls-tree failed at {self.commit[:7]}: {err}")
        found = []
        for record in out.split(b"\0"):
            if not record:
                continue
            meta, _, path = record.partition(b"\t")
            try:
                _mode, kind, sha = meta.decode().split(" ")
            except ValueError:
                continue
            name = path.decode("utf-8", "surrogateescape")
            if kind == "blob" and validity.language_of(name) and not _build_output(name):
                found.append((name, sha))
        return found

    def symbols(self, path: str, blob_sha: str) -> list[Symbol]:
        """Every definition `discover_symbols` can find in this blob, each with its span hash."""
        try:
            source = self.session.read_blob(blob_sha)
        except validity.FactUnavailable:
            return []
        if len(source) > MAX_SOURCE_BYTES:
            return []
        language = validity.language_of(path)
        out = []
        for name in validity.discover_symbols(source, path):
            hit = validity.locate(source, language, name)
            if isinstance(hit, validity.Located):
                out.append(Symbol(path, name, hit.start, hit.end, hit.sha, blob_sha))
        return out

    def cited(self, node: str) -> bool:
        """Whether a `path::name` test selector still resolves at this commit."""
        path, _, name = node.partition("::")
        if not path or not name:
            return False
        try:
            entry = self.session.tree_entry(path)
        except validity.FactUnavailable:
            return False
        if entry is None or entry.type != "blob":
            return False
        try:
            source = self.session.read_blob(entry.sha)
        except validity.FactUnavailable:
            return False
        return isinstance(validity.locate(source, "python", name), validity.Located)

    def one(self, path: str, name: str) -> Symbol | None:
        """The named definition at this commit, or None when it is gone or no longer locatable."""
        try:
            entry = self.session.tree_entry(path)
        except validity.FactUnavailable:
            return None
        if entry is None or entry.type != "blob":
            return None
        for symbol in self.symbols(path, entry.sha):
            if symbol.name == name:
                return symbol
        return None


def _build_output(path: str) -> bool:
    """True for a file under a `dist/` directory: bundle output, not source."""
    return "dist" in path.split("/")[:-1]


def _unique(symbols: list[Symbol]) -> list[Symbol]:
    """Drop every name that appears more than once: `main` in two files is not one claim's subject."""
    counts: dict = {}
    for s in symbols:
        counts[s.name] = counts.get(s.name, 0) + 1
    return [s for s in symbols if counts[s.name] == 1]


def _leaves(symbols: list[Symbol]) -> list[Symbol]:
    """Drop a definition whose span contains another's: a class that has methods is represented by its methods.

    A class span runs over its whole body, so an edit to one method moves the class's span too. Claiming both
    would report a single edit twice and supersede two rows for one change.
    """
    names = {s.name for s in symbols}
    return [s for s in symbols if not any(other != s.name and other.startswith(s.name + ".") for other in names)]


def _is_test_file(path: str) -> bool:
    parts = path.split("/")
    name = parts[-1]
    return (path.endswith(".py")
            and (name.startswith("test_") or name.endswith("_test.py") or "tests" in parts[:-1]))


def _test_nodes(source: bytes, path: str) -> list[tuple[str, str]]:
    """(node id, body) for every test function in one test file, in the locator's own view of its lines."""
    if not _is_test_file(path):
        return []
    lines = validity._lines(source)
    out = []
    for name in validity.discover_symbols(source, path):
        member = name.split(".")[-1]
        if not (member.startswith("test") or name.split(".")[0].startswith("Test")):
            continue
        hit = validity.locate(source, "python", name)
        if isinstance(hit, validity.Located):
            out.append((f"{path}::{name}", "\n".join(lines[hit.start - 1:hit.end])))
    return out


def _citable(symbol: Symbol) -> bool:
    """What may be cited: a top-level definition, read in a test as a call. A method is left uncited because
    `Context.exit` would match a test writing `sys.exit(`, and `FakeClock.time` any test with the word `time`;
    the index would rather say nothing than cite a test that does not name the thing."""
    return "." not in symbol.name and len(symbol.name) >= 4


def _cite(symbol: Symbol, bodies: dict) -> Symbol:
    """Attach the one test that calls this definition, when exactly one does.

    A test that calls the name is evidence the selector resolves, not evidence the test covers the thing; the
    anchor is checked as a selector, and the claim text says nothing about coverage. Two tests calling the same
    definition leave it uncited: the index must not pick the likelier one.
    """
    if not _citable(symbol):
        return symbol
    own = f"{symbol.path}::{symbol.name}"          # a test's body contains its own def line; that is not a citation
    hits = [node for node, called in bodies.items() if node != own and symbol.name in called]
    return replace(symbol, test_node=hits[0]) if len(hits) == 1 else symbol


def _bodies(nodes: list[tuple[str, str]]) -> dict:
    """node id -> the names its body calls, `name(`, minus the names it defines itself: a test with its own
    local `processor` would otherwise cite a claim about the real one. Built once per run, so citing is a lookup."""
    call = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*\(")
    defined = re.compile(r"\b(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)")
    return {node: frozenset(call.findall(body)) - set(defined.findall(body)) for node, body in nodes}


def _open_keys(conn, repo_id: str) -> set:
    """(path, symbol) pairs this index already has an open claim about. An agent's belief about the same
    definition is a different sentence and does not suppress the observation."""
    rows = conn.execute(
        "SELECT a.path, a.symbol, d.state FROM anchors a JOIN claims c ON c.claim_id = a.claim_id "
        "LEFT JOIN dockets d ON d.claim_id = a.claim_id "
        "WHERE a.kind = 'symbol_span' AND c.repo_id = ? AND c.author_agent = ?", (repo_id, AUTHOR)).fetchall()
    return {(r["path"], r["symbol"]) for r in rows if r["state"] not in CLOSED}


def _prepared(repo_id: str, head: str, symbol: Symbol, supersedes: str | None = None) -> trace_store.PreparedClaim:
    return trace_store.PreparedClaim(
        repo_id=repo_id, subject=symbol.name, predicate=PREDICATE, object=symbol.object, author_agent=AUTHOR,
        commit_sha=head,
        anchors=_anchors(symbol),
        scope_paths=(symbol.path,), supersedes=supersedes)


def _anchors(symbol: Symbol) -> tuple:
    out = [trace_store.PreparedAnchor("path_blob", path=symbol.path, blob_sha=symbol.blob_sha),
           trace_store.PreparedAnchor("symbol_span", path=symbol.path, symbol=symbol.name,
                                      span_sha=symbol.span_sha)]
    if symbol.test_node:
        out.append(trace_store.PreparedAnchor("test_node", test_node=symbol.test_node))
    return tuple(out)


def _write(conn, repo_id: str, head: str, symbols: list[Symbol], supersedes: dict | None = None) -> list[str]:
    """Insert in batches and return the new ids. One transaction per batch, so a killed run keeps what it wrote."""
    supersedes = supersedes or {}
    ids: list[str] = []
    for i in range(0, len(symbols), BATCH):
        chunk = symbols[i:i + BATCH]
        with trace_store.write_txn(conn) as tx:
            for symbol in chunk:
                claim = tx.insert_claim(_prepared(repo_id, head, symbol, supersedes.get(symbol.name)))
                ids.append(claim.claim_id)
    return ids


def _expired(deadline: float | None) -> bool:
    return deadline is not None and time.monotonic() >= deadline


def index_repo(conn, repo, repo_id: str, *, deadline: float | None = None,
               max_files: int = MAX_FILES, max_symbols: int = MAX_SYMBOLS) -> dict:
    """Claim every definition the repository does not already have a claim about. Idempotent.

    Returns counts only: this runs from an enable script and from an HTTP route, and neither should have to know
    what a claim id looks like. `deadline` is the caller's budget; a run that stops early keeps what it wrote and
    the next run continues from there.
    """
    source = Source(repo)
    head = source.commit
    open_keys = _open_keys(conn, repo_id)
    files = source.files()[:max_files]
    source.session.prefetch_blobs([sha for _, sha in files])   # one batch read for the whole screen
    found: list[Symbol] = []
    tests: list[tuple[str, str]] = []
    scanned = 0
    for path, blob_sha in files:
        if _expired(deadline):
            break
        scanned += 1
        found.extend(source.symbols(path, blob_sha))
        if _is_test_file(path):
            try:
                tests.extend(_test_nodes(source.session.read_blob(blob_sha), path))
            except validity.FactUnavailable:
                continue
    # Both filters are computed on everything the repository holds, never on what is left after the claims
    # already recorded: a class whose methods are all claimed would otherwise look like a leaf on the second run.
    unique = _unique(found)
    leaves = _leaves(unique)
    candidates = [s for s in leaves if (s.path, s.name) not in open_keys]
    recorded = candidates[:max_symbols]
    bodies = _bodies(tests) if recorded and tests else {}
    if bodies:
        recorded = [_cite(s, bodies) for s in recorded]
    counts = {"head": head, "files": scanned, "existing": len(open_keys),
              "ambiguous": len(found) - len(unique), "contained": len(unique) - len(leaves),
              "cited": sum(1 for s in recorded if s.test_node)}
    if not recorded:
        return {**counts, "recorded": 0}
    ids = _write(conn, repo_id, head, recorded)
    validity.check_many(conn, source.repo, ids, False)
    return {**counts, "recorded": len(ids)}


def _changed_paths(repo, since: str, head: str) -> set | None:
    """Paths whose blob differs between two commits, or None when git cannot say (then everything is checked)."""
    code, out, err = trace_store._run_git(repo, ["diff", "--name-only", "-z", f"{since}..{head}"])
    if code != 0:
        return None
    return {p.decode("utf-8", "surrogateescape") for p in out.split(b"\0") if p}


def _anchor_paths(conn, repo_id: str) -> dict:
    """The file each claim can be moved by: an anchor's path, or a cited test's file."""
    out: dict = {}
    for row in conn.execute("SELECT a.claim_id, a.path, a.test_node FROM anchors a "
                            "JOIN claims c ON c.claim_id = a.claim_id WHERE c.repo_id = ?", (repo_id,)):
        path = row["path"] or (row["test_node"] or "").partition("::")[0]
        if path:
            out.setdefault(row["claim_id"], set()).add(path)
    return out


def revalidate(conn, repo, repo_id: str, *, deadline: float | None = None, max_claims: int = MAX_CHECK) -> int:
    """Check the open claims this HEAD moved, so a commit shows up as STALE without anyone calling `validate_claim`.

    The set is chosen by the commit, not by claim order: one `git diff` names the files that changed since the
    oldest check, and only claims anchored in one of them are handed to the engine. Asking about a file the
    commit did not touch would cost a check row and could never change the answer. Returns how many claims were
    handed over (bounded by `max_claims`; the rest are picked up by the next turn).
    """
    head = trace_store.resolve_head(repo)
    rows = conn.execute(
        "SELECT c.claim_id, d.state, k.head_at_check FROM claims c "
        "LEFT JOIN dockets d ON d.claim_id = c.claim_id "
        "LEFT JOIN checks k ON k.check_id = d.check_id "
        "WHERE c.repo_id = ? ORDER BY c.claim_id", (repo_id,)).fetchall()
    pending = [r for r in rows if r["state"] not in CLOSED and r["head_at_check"] != head]
    if not pending:
        return 0
    since = min([r["head_at_check"] for r in pending if r["head_at_check"]], default=None)
    changed = _changed_paths(repo, since, head) if since else None
    if changed is not None and not changed:
        return 0
    paths = _anchor_paths(conn, repo_id) if changed is not None else {}
    todo = [r["claim_id"] for r in pending
            if changed is None or paths.get(r["claim_id"], set()) & changed][:max_claims]
    if todo and not _expired(deadline):
        validity.check_many(conn, repo, todo, False)
    return len(todo)


def refresh(conn, repo, repo_id: str, *, deadline: float | None = None, max_refresh: int = MAX_REFRESH) -> int:
    """Supersede an index claim that went STALE with the definition as it is at HEAD now.

    Only a STALE claim whose definition still locates is replaced. A name the locator can no longer find reads
    UNVERIFIABLE (the engine does not guess whether a definition was deleted or merely unreadable) and is left
    exactly as it is: recording a replacement there would be inventing an answer. Returns how many were replaced.
    """
    head = trace_store.resolve_head(repo)
    stale = conn.execute(
        "SELECT c.claim_id FROM claims c JOIN dockets d ON d.claim_id = c.claim_id "
        "WHERE c.repo_id = ? AND c.author_agent = ? AND d.state = 'STALE' ORDER BY c.claim_id",
        (repo_id, AUTHOR)).fetchall()
    if not stale:
        return 0
    source = Source(repo, head)
    replaced = 0
    for row in stale[:max_refresh]:
        if _expired(deadline):
            break
        cid = row["claim_id"]
        symbol = None
        for anchor in trace_store.get_anchors(conn, cid):
            if anchor.kind == "symbol_span" and anchor.path and anchor.symbol:
                symbol = source.one(anchor.path, anchor.symbol)
                if symbol is not None:
                    break
        if symbol is None:
            continue
        anchors = trace_store.get_anchors(conn, cid)
        cited = next((a.test_node for a in anchors if a.kind == "test_node"), None)
        if cited and not source.cited(cited):
            cited = None
        ids = _write(conn, repo_id, head, [replace(symbol, test_node=cited)], supersedes={symbol.name: cid})
        if ids:
            validity.check_many(conn, source.repo, ids, False)
            replaced += 1
    return replaced


def maintain(conn, repo, *, repo_id: str | None = None, deadline: float | None = None) -> dict:
    """The Stop-hook entry point: re-check what the new HEAD touched, then let the index follow it."""
    repo_id = repo_id or os.path.realpath(str(repo))
    checked = revalidate(conn, repo, repo_id, deadline=deadline)
    if _expired(deadline):
        return {"checked": checked, "refreshed": 0}
    refreshed = refresh(conn, repo, repo_id, deadline=deadline)
    return {"checked": checked, "refreshed": refreshed}
