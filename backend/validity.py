"""The validity engine: does a recorded claim still hold at the current HEAD?

Five outcomes: VALID, STALE, REFUTED, GONE, UNVERIFIABLE. Every anchor is
evaluated, findings are collected, then ranked once by `rank_outcome`.
Anything the engine could not read is UNRESOLVED, and one UNRESOLVED anchor
withholds VALID. The engine computes; the store inserts.

`rerun_tests` defaults to false. A test run costs seconds where the static
checks cost milliseconds, executes repository code, depends on the interpreter
and its plugins, can be flaky, and its result is then fixed at that HEAD by the
check-identity rule. Recall never passes it.

Spec: .kiro/specs/validity-engine/. Standard library only.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import NamedTuple, Protocol

from . import trace_store

LOCATOR_VERSION = 1
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_DETAIL_BYTES = 64 * 1024


# ---------------------------------------------------------------- types

class Outcome(StrEnum):
    VALID = "VALID"
    STALE = "STALE"
    REFUTED = "REFUTED"
    GONE = "GONE"
    UNVERIFIABLE = "UNVERIFIABLE"


class Verdict(StrEnum):
    MATCH = "MATCH"
    RESOLVED = "RESOLVED"
    PASSED = "PASSED"
    CONTEXT = "CONTEXT"
    DRIFT = "DRIFT"
    GONE = "GONE"
    REFUTED = "REFUTED"
    UNRESOLVED = "UNRESOLVED"


NEUTRAL = frozenset({Verdict.MATCH, Verdict.RESOLVED, Verdict.PASSED, Verdict.CONTEXT})


class Reason(StrEnum):
    SHALLOW = "SHALLOW"
    RECORDED_OBJECT_MISSING = "RECORDED_OBJECT_MISSING"
    TREE_UNREADABLE = "TREE_UNREADABLE"
    SOURCE_UNREADABLE = "SOURCE_UNREADABLE"
    FILE_ABSENT = "FILE_ABSENT"
    SYMBOL_NOT_FOUND = "SYMBOL_NOT_FOUND"
    UNSUPPORTED_LANGUAGE = "UNSUPPORTED_LANGUAGE"
    UNSUPPORTED_SYMBOL = "UNSUPPORTED_SYMBOL"
    CAP_EXCEEDED = "CAP_EXCEEDED"
    TOO_LARGE = "TOO_LARGE"
    TYPE_CHANGED = "TYPE_CHANGED"
    NO_REPO_EVIDENCE = "NO_REPO_EVIDENCE"
    UNSUPPORTED_KIND = "UNSUPPORTED_KIND"
    NO_ANCHORS = "NO_ANCHORS"
    NOT_RERUN = "NOT_RERUN"
    SPAN_DECIDES = "SPAN_DECIDES"
    TEST_NOT_FOUND = "TEST_NOT_FOUND"
    UNSUPPORTED_TEST_FRAMEWORK = "UNSUPPORTED_TEST_FRAMEWORK"
    TEST_TIMEOUT = "TEST_TIMEOUT"
    TEST_COLLECTION_ERROR = "TEST_COLLECTION_ERROR"
    TEST_ERROR = "TEST_ERROR"
    TEST_SKIPPED = "TEST_SKIPPED"
    TEST_NOT_COLLECTED = "TEST_NOT_COLLECTED"
    TEST_INTERNAL_ERROR = "TEST_INTERNAL_ERROR"
    TEST_NO_REPORT = "TEST_NO_REPORT"
    TEST_INTERPRETER = "TEST_INTERPRETER"
    # first-change availability
    RECORDED_COMMIT_MISSING = "RECORDED_COMMIT_MISSING"
    NO_COMMIT_IN_RANGE = "NO_COMMIT_IN_RANGE"
    GIT_ERROR = "GIT_ERROR"
    TIMEOUT = "TIMEOUT"


class DetailMismatch(ValueError):
    """A stored detail whose findings do not rank to the stored outcome."""


class FactUnavailable(Exception):
    """A per-anchor fact git could not supply. Always becomes UNRESOLVED, never MATCH."""

    def __init__(self, reason: Reason, git_error: str | None = None):
        super().__init__(reason)
        self.reason, self.git_error = reason, git_error


@dataclass(frozen=True, slots=True)
class FirstChange:
    commit: str | None
    committed_at: str | None = None
    subject: str | None = None
    unavailable: Reason | None = None

    def to_json(self):
        return {"commit": self.commit, "committed_at": self.committed_at, "subject": self.subject,
                "unavailable": self.unavailable}

    @classmethod
    def from_json(cls, d):
        return None if d is None else cls(d["commit"], d["committed_at"], d["subject"],
                                          Reason(d["unavailable"]) if d["unavailable"] else None)


@dataclass(frozen=True, slots=True)
class TestRun:
    __test__ = False  # not a pytest class
    node: str
    argv: tuple
    exit_code: int | None
    passed: int | None
    failed: int | None
    errors: int | None
    skipped: int | None
    duration_ms: int
    timed_out: bool
    output_digest: str
    output_bytes: int
    excerpt: str

    def to_json(self):
        d = {k: getattr(self, k) for k in self.__slots__}
        d["argv"] = list(self.argv)
        return d

    @classmethod
    def from_json(cls, d):
        return cls(**{**d, "argv": tuple(d["argv"])})


@dataclass(frozen=True, slots=True)
class AnchorFinding:
    anchor_id: str | None
    kind: str
    verdict: Verdict
    reason: Reason | None = None
    path: str | None = None
    symbol: str | None = None
    test_node: str | None = None
    recorded: str | None = None
    current: str | None = None
    first_change: FirstChange | None = None
    run_ref: str | None = None
    located: tuple | None = None
    candidates: int | None = None
    git_error: str | None = None
    demoted_by: str | None = None

    def to_json(self):
        return {"anchor_id": self.anchor_id, "kind": self.kind, "verdict": self.verdict, "reason": self.reason,
                "path": self.path, "symbol": self.symbol, "test_node": self.test_node, "recorded": self.recorded,
                "current": self.current, "first_change": self.first_change.to_json() if self.first_change else None,
                "run_ref": self.run_ref, "located": list(self.located) if self.located else None,
                "candidates": self.candidates, "git_error": self.git_error, "demoted_by": self.demoted_by}

    @classmethod
    def from_json(cls, d):
        return cls(anchor_id=d["anchor_id"], kind=d["kind"], verdict=Verdict(d["verdict"]),
                   reason=Reason(d["reason"]) if d["reason"] else None, path=d["path"], symbol=d["symbol"],
                   test_node=d["test_node"], recorded=d["recorded"], current=d["current"],
                   first_change=FirstChange.from_json(d["first_change"]), run_ref=d["run_ref"],
                   located=tuple(d["located"]) if d["located"] else None, candidates=d["candidates"],
                   git_error=d["git_error"], demoted_by=d["demoted_by"])


def _finding_key(f: AnchorFinding):
    return (f.anchor_id is None, f.anchor_id or "")


@dataclass(frozen=True, slots=True)
class CheckDetail:
    head: str
    recorded_commit: str
    shallow: bool
    rerun_tests: bool
    findings: tuple
    decisive: tuple
    runs: tuple = ()
    recorded_is_ancestor: bool | None = None
    locator_version: int = LOCATOR_VERSION
    truncated: bool = False
    v: int = 1

    def to_json(self, outcome: Outcome) -> dict:
        """The stored form. `outcome` is written beside the findings and must be their rank."""
        if Outcome(outcome) != rank_outcome(self.findings):
            raise DetailMismatch(f"outcome {outcome} is not the rank of these findings")
        doc = self._doc(self.findings, self.runs, self.truncated)
        if len(json.dumps(doc, separators=(",", ":"))) > MAX_DETAIL_BYTES:
            runs = tuple(replace(r, excerpt="") for r in self.runs)
            doc = self._doc(self.findings, runs, True)
            if len(json.dumps(doc, separators=(",", ":"))) > MAX_DETAIL_BYTES:
                findings = tuple(replace(f, first_change=replace(f.first_change, subject=None)) if f.first_change else f
                                 for f in self.findings)
                doc = self._doc(findings, runs, True)
        return doc

    def _doc(self, findings, runs, truncated):
        return {"v": self.v, "head": self.head, "recorded_commit": self.recorded_commit,
                "recorded_is_ancestor": self.recorded_is_ancestor, "shallow": self.shallow,
                "rerun_tests": self.rerun_tests, "locator_version": self.locator_version,
                "findings": [f.to_json() for f in findings], "decisive": list(self.decisive),
                "runs": [r.to_json() for r in runs], "truncated": truncated}

    @classmethod
    def from_json(cls, d, outcome) -> "CheckDetail":
        if isinstance(d, str):
            d = json.loads(d)
        findings = tuple(AnchorFinding.from_json(f) for f in d["findings"])
        if rank_outcome(findings) != Outcome(outcome):
            raise DetailMismatch(f"stored outcome {outcome} disagrees with its findings ({rank_outcome(findings)})")
        return cls(head=d["head"], recorded_commit=d["recorded_commit"], shallow=d["shallow"],
                   rerun_tests=d["rerun_tests"], findings=findings, decisive=tuple(d["decisive"]),
                   runs=tuple(TestRun.from_json(r) for r in d["runs"]), recorded_is_ancestor=d["recorded_is_ancestor"],
                   locator_version=d["locator_version"], truncated=d["truncated"], v=d["v"])


class ValidationResult(NamedTuple):
    outcome: Outcome
    detail: CheckDetail


# ---------------------------------------------------------------- ranking

_ORDER = (  # most severe first
    (Verdict.GONE, Outcome.GONE),
    (Verdict.REFUTED, Outcome.REFUTED),
    (Verdict.DRIFT, Outcome.STALE),
    (Verdict.UNRESOLVED, Outcome.UNVERIFIABLE),
)


def rank_outcome(findings) -> Outcome:
    """The only place the ranking exists. A function of the set of verdicts, so row order cannot matter."""
    if not findings:
        return Outcome.UNVERIFIABLE  # never VALID from nothing
    seen = {f.verdict for f in findings}
    for verdict, outcome in _ORDER:
        if verdict in seen:
            return outcome
    return Outcome.VALID


def decisive_ids(findings, outcome: Outcome) -> tuple:
    if outcome is Outcome.VALID:
        return ()
    verdict = next(v for v, o in _ORDER if o is outcome)
    return tuple(sorted(f.anchor_id for f in findings if f.verdict is verdict and f.anchor_id is not None))


def apply_precedence(findings, anchors) -> tuple:
    """A symbol_span decides its path: demote path_blob DRIFT on a path that also carries a span. Nothing else changes."""
    span_on = {}
    for a in anchors:
        if a.kind == "symbol_span" and a.path is not None:
            span_on.setdefault(a.path, a.anchor_id)
    out = []
    for f in findings:
        if f.kind == "path_blob" and f.verdict is Verdict.DRIFT and f.path in span_on:
            f = replace(f, verdict=Verdict.CONTEXT, reason=Reason.SPAN_DECIDES, demoted_by=span_on[f.path], first_change=None)
        out.append(f)
    return tuple(out)


# ---------------------------------------------------------------- facts the core reads

@dataclass(frozen=True, slots=True)
class TreeEntry:
    mode: str
    type: str
    sha: str


class Facts(Protocol):
    """Per-session facts at one HEAD. GitSession implements it; tests use a dictionary-backed fake."""

    def shallow(self) -> bool: ...
    def tree_entry(self, path: str) -> TreeEntry | None: ...   # None: absent. FactUnavailable: unreadable
    def object_exists(self, sha: str) -> bool: ...
    def read_blob(self, sha: str) -> bytes: ...
    def first_change(self, commit: str, path: str) -> FirstChange: ...
    def first_span_change(self, commit: str, path: str, symbol: str, recorded_span: str) -> FirstChange: ...
    def run_test(self, node: str): ...                         # -> (Verdict, Reason | None, TestRun | None)


@dataclass(frozen=True, slots=True)
class Located:
    start: int
    end: int
    sha: str
    candidates: int = 1


class Locator(Protocol):
    def locate(self, path: str, source: bytes, symbol: str): ...          # -> Located | Reason
    def resolve_test(self, path: str, source: bytes, parts: tuple) -> bool: ...


# ---------------------------------------------------------------- per-anchor dispatch

def _unresolved(a, reason, **kw):
    return AnchorFinding(a.anchor_id, a.kind, Verdict.UNRESOLVED, reason, path=a.path, symbol=a.symbol,
                         test_node=a.test_node, **kw)


def _eval_path_blob(a, facts: Facts):
    base = dict(path=a.path, recorded=a.blob_sha)
    if facts.shallow():
        return _unresolved(a, Reason.SHALLOW, recorded=a.blob_sha)
    try:
        entry = facts.tree_entry(a.path)
    except FactUnavailable as fu:
        return _unresolved(a, fu.reason, recorded=a.blob_sha, git_error=fu.git_error)
    if entry is None:
        return AnchorFinding(a.anchor_id, a.kind, Verdict.GONE, Reason.FILE_ABSENT, **base)
    if entry.type != "blob":
        return AnchorFinding(a.anchor_id, a.kind, Verdict.GONE, Reason.TYPE_CHANGED, current=entry.sha, **base)
    try:
        exists = facts.object_exists(a.blob_sha)
    except FactUnavailable as fu:
        return _unresolved(a, fu.reason, recorded=a.blob_sha, current=entry.sha, git_error=fu.git_error)
    if not exists:  # checked before the hashes are compared: a pruned object is never proof
        return _unresolved(a, Reason.RECORDED_OBJECT_MISSING, recorded=a.blob_sha, current=entry.sha)
    if entry.sha != a.blob_sha:
        return AnchorFinding(a.anchor_id, a.kind, Verdict.DRIFT, current=entry.sha, **base)
    return AnchorFinding(a.anchor_id, a.kind, Verdict.MATCH, current=entry.sha, **base)


def _source_at(a_path, facts: Facts):
    """(source bytes, blob sha) at HEAD, or a Reason."""
    try:
        entry = facts.tree_entry(a_path)
    except FactUnavailable as fu:
        return fu
    if entry is None:
        return Reason.FILE_ABSENT
    if entry.type != "blob":
        return Reason.TYPE_CHANGED
    try:
        src = facts.read_blob(entry.sha)
    except FactUnavailable as fu:
        return fu
    if len(src) > MAX_SOURCE_BYTES:
        return Reason.TOO_LARGE
    return src, entry.sha


def _eval_symbol_span(a, facts: Facts, locator: Locator):
    if facts.shallow():
        return _unresolved(a, Reason.SHALLOW, recorded=a.span_sha)
    got = _source_at(a.path, facts)
    if isinstance(got, FactUnavailable):
        return _unresolved(a, got.reason, recorded=a.span_sha, git_error=got.git_error)
    if isinstance(got, Reason):
        return _unresolved(a, got, recorded=a.span_sha)
    src, _ = got
    hit = locator.locate(a.path, src, a.symbol)
    if not isinstance(hit, Located):
        return _unresolved(a, hit, recorded=a.span_sha)
    kw = dict(path=a.path, symbol=a.symbol, recorded=a.span_sha, current=hit.sha, located=(hit.start, hit.end),
              candidates=hit.candidates)
    verdict = Verdict.MATCH if hit.sha == a.span_sha else Verdict.DRIFT
    return AnchorFinding(a.anchor_id, a.kind, verdict, **kw)


def _eval_test_node(a, facts: Facts, locator: Locator, rerun: bool):
    file_part, _, rest = (a.test_node or "").partition("::")
    parts = tuple(p for p in rest.split("::") if p)
    kw = dict(test_node=a.test_node, path=None)
    if not file_part.endswith(".py"):
        return AnchorFinding(a.anchor_id, a.kind, Verdict.UNRESOLVED, Reason.UNSUPPORTED_TEST_FRAMEWORK, **kw)
    got = _source_at(file_part, facts)
    if isinstance(got, FactUnavailable):
        return AnchorFinding(a.anchor_id, a.kind, Verdict.UNRESOLVED, got.reason, git_error=got.git_error, **kw)
    if isinstance(got, Reason) or not parts or not locator.resolve_test(file_part, got[0], parts):
        return AnchorFinding(a.anchor_id, a.kind, Verdict.UNRESOLVED, Reason.TEST_NOT_FOUND, **kw)  # deleted is not failing
    if not rerun:
        return AnchorFinding(a.anchor_id, a.kind, Verdict.RESOLVED, Reason.NOT_RERUN, **kw)
    verdict, reason, run = facts.run_test(a.test_node)
    return AnchorFinding(a.anchor_id, a.kind, Verdict(verdict), reason, run_ref=run.output_digest if run else None, **kw)


def _evaluate_anchor(a, facts, locator, rerun):
    if a.kind == "path_blob":
        return _eval_path_blob(a, facts)
    if a.kind == "symbol_span":
        return _eval_symbol_span(a, facts, locator)
    if a.kind == "test_node":
        return _eval_test_node(a, facts, locator, rerun)
    if a.kind in ("config_key", "external"):
        return _unresolved(a, Reason.NO_REPO_EVIDENCE)  # quarantined at write; if reached, fail closed
    return _unresolved(a, Reason.UNSUPPORTED_KIND)


def evaluate_claim(claim, anchors, facts: Facts, *, head: str, rerun_tests: bool = False,
                   locator: Locator | None = None, runs: dict | None = None) -> ValidationResult:
    """Pure core. Every anchor is evaluated, nothing returns from inside the loop, then one ranking.

    First-change commits are attached for surviving DRIFT findings; their dates and subjects are
    filled later by `attach_commit_info`, so a batch needs one `git log` for all claims.
    """
    locator = locator or default_locator()
    anchors = sorted(anchors, key=lambda a: a.anchor_id)
    if not anchors:
        findings = (AnchorFinding(None, "none", Verdict.UNRESOLVED, Reason.NO_ANCHORS),)
    else:
        findings = tuple(_evaluate_anchor(a, facts, locator, rerun_tests) for a in anchors)
    findings = apply_precedence(findings, anchors)
    findings = tuple(replace(f, first_change=_first_change_for(f, claim, facts)) if f.verdict is Verdict.DRIFT else f
                     for f in findings)
    findings = tuple(sorted(findings, key=_finding_key))
    outcome = rank_outcome(findings)
    used_runs = tuple(sorted((r for r in (runs or {}).values() if any(
        f.run_ref == r.output_digest and f.test_node == r.node for f in findings)),
                             key=lambda r: r.node))
    detail = CheckDetail(head=head, recorded_commit=claim.commit_sha, shallow=bool(facts.shallow()),
                         rerun_tests=bool(rerun_tests), findings=findings, decisive=decisive_ids(findings, outcome),
                         runs=used_runs)
    return ValidationResult(outcome, detail)


def _first_change_for(f: AnchorFinding, claim, facts: Facts) -> FirstChange:
    """A blob's first change is the first commit that touched its path. A span's is the first of those
    commits where the span hash differs from the recorded one: a neighbour edit is never named."""
    if f.kind == "symbol_span":
        return facts.first_span_change(claim.commit_sha, f.path, f.symbol, f.recorded)
    return facts.first_change(claim.commit_sha, f.path)


def attach_commit_info(result: ValidationResult, info: dict, recorded_is_ancestor=None) -> ValidationResult:
    """Fill first-change dates and subjects from one batched lookup. The outcome cannot change."""
    def fill(f):
        fc = f.first_change
        if fc is None or fc.commit is None or fc.commit not in info:
            return f
        when, subject = info[fc.commit]
        return replace(f, first_change=replace(fc, committed_at=when, subject=subject))
    d = result.detail
    detail = replace(d, findings=tuple(fill(f) for f in d.findings), recorded_is_ancestor=recorded_is_ancestor)
    return ValidationResult(result.outcome, detail)


def default_locator() -> Locator:
    return _LOCATOR  # defined with the locator (task 2)


# ---------------------------------------------------------------- the symbol locator (design 7)

import hashlib as _hashlib
import re as _re

_PY_EXT = (".py",)
_JS_EXT = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
_GO_EXT = (".go",)
BRACE_CAP = 400


def language_of(path: str) -> str | None:
    p = path.lower()
    if p.endswith(_PY_EXT):
        return "python"
    if p.endswith(_JS_EXT):
        return "js"
    if p.endswith(_GO_EXT):
        return "go"
    return None


def _lines(source) -> list:
    text = source.decode("utf-8", "surrogateescape") if isinstance(source, bytes) else source
    if text.startswith("\ufeff"):
        text = text[1:]
    return text.replace("\r\n", "\n").split("\n")


def normalise_span(lines) -> str:
    """Strip trailing whitespace per line, drop trailing blank lines, join with LF. Leading indentation is kept."""
    out = [ln.rstrip(" \t\r\f\v") for ln in lines]
    while out and not out[-1]:
        out.pop()
    return "\n".join(out)


def span_hash(lines) -> str:
    return _hashlib.sha256(normalise_span(lines).encode("utf-8", "surrogateescape")).hexdigest()


def _indent(line: str) -> int:
    return len(line.expandtabs(8)) - len(line.expandtabs(8).lstrip(" "))


def _py_landmark(name: str, kinds=("def", "class")):
    return _re.compile(r"^[ \t]*(?:async[ \t]+)?(?:" + "|".join(kinds) + r")[ \t]+" + _re.escape(name) + r"(?![A-Za-z0-9_])")


_TRIPLE = ("'''", '"""')

def _bracket_delta(line: str, quote=None):
    """Bracket depth delta ignoring quoted spans, with the closing quote state.

    `quote` threads triple-quoted-string state across lines: None, a single quote, or a
    triple quote. Single-quoted spans never cross a line; triple-quoted ones do, so a
    docstring holding column-0 lines or brackets cannot end the span early or corrupt it."""
    depth, i, n = 0, 0, len(line)
    while i < n:
        if quote in _TRIPLE:
            if line[i] == "\\":
                i += 1
            elif line.startswith(quote, i):
                quote, i = None, i + 2
        elif quote:
            if line[i] == "\\":
                i += 1
            elif line[i] == quote:
                quote = None
        elif line.startswith(_TRIPLE, i):
            quote = line[i:i + 3]
            i += 2
        elif line[i] in "'\"":
            quote = line[i]
        elif line[i] == "#":
            break
        elif line[i] in "([{":
            depth += 1
        elif line[i] in ")]}":
            depth -= 1
        i += 1
    if quote not in _TRIPLE:
        quote = None  # a single-quoted span ends at the line, broken or not
    return depth, quote


def _py_block(lines, h):
    """(end_exclusive) of the block whose header starts at line index h, or a Reason."""
    depth, j, quote = 0, h, None
    while True:
        delta, quote = _bracket_delta(lines[j], quote)
        depth += delta
        if depth <= 0:
            break
        j += 1
        if j >= len(lines) or j - h >= BRACE_CAP:
            return Reason.CAP_EXCEEDED
    base = _indent(lines[h])
    k = j + 1
    while k < len(lines):
        in_string = quote in _TRIPLE  # a line starting inside a docstring is body, whatever its indent
        _, quote = _bracket_delta(lines[k], quote)
        if not in_string and lines[k].strip() and _indent(lines[k]) <= base:
            break
        k += 1
    while k > h + 1 and not lines[k - 1].strip():
        k -= 1
    return k


def _py_find(lines, name, lo, hi, *, at_indent=None, kinds=("def", "class")):
    pat = _py_landmark(name, kinds)
    hits = [i for i in range(lo, hi) if pat.match(lines[i]) and (at_indent is None or _indent(lines[i]) == at_indent)]
    return hits


def _body_indent(lines, header_end, block_end):
    for i in range(header_end, block_end):
        s = lines[i].strip()
        if s and not s.startswith("#"):
            return _indent(lines[i])
    return None


def _header_end(lines, h):
    depth, j, quote = 0, h, None
    while True:
        delta, quote = _bracket_delta(lines[j], quote)
        depth += delta
        if depth <= 0 or j + 1 >= len(lines):
            return j + 1
        j += 1


def _locate_python(lines, symbol):
    parts = symbol.split(".")
    if any(not p for p in parts):
        return Reason.UNSUPPORTED_SYMBOL
    lo, hi, at_indent, candidates = 0, len(lines), None, None
    hit = None
    for depth, name in enumerate(parts):
        last = depth == len(parts) - 1
        kinds = ("def", "class") if last else ("class",)
        hits = _py_find(lines, name, lo, hi, at_indent=at_indent, kinds=kinds)
        if not hits:
            return Reason.SYMBOL_NOT_FOUND
        hit = hits[0]
        if len(parts) == 1:
            candidates = len(hits)
        end = _py_block(lines, hit)
        if isinstance(end, Reason):
            return end
        if not last:
            lo, hi = _header_end(lines, hit), end
            at_indent = _body_indent(lines, lo, hi)
            if at_indent is None:
                return Reason.SYMBOL_NOT_FOUND
    return hit, end, candidates or 1


def _brace_landmark(language, name):
    n = _re.escape(name)
    if language == "js":
        return _re.compile(r"^[ \t]*(?:export[ \t]+)?(?:default[ \t]+)?(?:async[ \t]+)?(?:function[ \t]*\*?|const|let|var|class)"
                           r"[ \t]+" + n + r"(?![A-Za-z0-9_$])")
    return _re.compile(r"^[ \t]*(?:func|const)[ \t]+" + n + r"(?![A-Za-z0-9_])")


def _mask_line(line: str, language: str, state):
    """The line with string spans and comments blanked, so brace counting sees code only.

    `state` is (block_comment, quote) threaded across lines; quote is None, a quote, or
    a backtick. Only backtick spans cross lines. A template literal and its `${...}`
    interior are masked together: a brace there can push the span long (fail closed),
    never short. `#` is code: a JS private field is not a comment."""
    block, quote = state
    out = list(line)
    n = len(line)

    def blank(a, b):
        for k in range(a, min(b, n)):
            out[k] = " "

    i = 0
    while i < n:
        if block:
            end = line.find("*/", i)
            if end == -1:
                blank(i, n)
                return "".join(out), (True, quote)
            blank(i, end + 2)
            i, block = end + 2, False
            continue
        if quote:
            if line[i] == "\\" and not (language == "go" and quote == "`"):
                blank(i, i + 2)
                i += 2
                continue
            if line[i] == quote:
                blank(i, i + 1)
                quote, i = None, i + 1
                continue
            blank(i, i + 1)
            i += 1
            continue
        if line.startswith("/*", i):
            blank(i, i + 2)
            block, i = True, i + 2
            continue
        if line.startswith("//", i):
            blank(i, n)
            break
        if line[i] in ("'", '"', "`"):
            quote = line[i]
            blank(i, i + 1)
            i += 1
            continue
        i += 1
    if quote in ("'", '"'):
        quote = None  # a single-line quote ends at the line, broken or not
    return "".join(out), (block, quote)


def _locate_brace(lines, language, symbol):
    if "." in symbol:
        return Reason.UNSUPPORTED_SYMBOL
    masked, state = [], (False, None)
    for ln in lines:
        m, state = _mask_line(ln, language, state)
        masked.append(m)
    pat = _brace_landmark(language, symbol)
    hits = [i for i, ln in enumerate(masked) if pat.match(ln)]
    if not hits:
        return Reason.SYMBOL_NOT_FOUND
    h = hits[0]
    depth, opened = 0, False
    for j in range(h, min(len(lines), h + BRACE_CAP)):
        line = masked[j]
        if not opened and "{" not in line and line.rstrip().endswith(";"):
            return h, j + 1, len(hits)
        for ch in line:
            if ch == "{":
                depth, opened = depth + 1, True
            elif ch == "}" and opened:
                depth -= 1
                if depth == 0:
                    return h, j + 1, len(hits)
    return Reason.CAP_EXCEEDED


# Discovery: the names `locate` can resolve in a file, in source order. Used by the index, so an index claim
# can only be made about a definition the validity engine can find again later.
_PY_DEF = _re.compile(r"^(?:async[ \t]+)?(def|class)[ \t]+([A-Za-z_][A-Za-z0-9_]*)")
_PY_METHOD = _re.compile(r"^[ \t]+(?:async[ \t]+)?def[ \t]+([A-Za-z_][A-Za-z0-9_]*)")
_JS_DEF = _re.compile(r"^[ \t]*(?:export[ \t]+)?(?:default[ \t]+)?(?:async[ \t]+)?"
                      r"(?:function[ \t]*\*?|const|let|var|class)[ \t]+([A-Za-z_$][A-Za-z0-9_$]*)")
_GO_DEF = _re.compile(r"^[ \t]*(?:func|const)[ \t]+([A-Za-z_][A-Za-z0-9_]*)")


def discover_symbols(source, path: str) -> list[str]:
    """Pure: the definition names in `source`, deduplicated, in the order they appear.

    Python yields top-level defs and classes plus one level of methods (`Class.method`), which is exactly the
    dotted form `_locate_python` resolves. Brace languages yield the top-level declarations the brace locator
    accepts. Every name is confirmed through `locate`, so nothing is returned that cannot be anchored.
    """
    language = language_of(path)
    if language is None:
        return []
    lines = _lines(source)
    found: list[str] = []
    if language == "python":
        for i, line in enumerate(lines):
            m = _PY_DEF.match(line)
            if m is None:
                continue
            kind, name = m.group(1), m.group(2)
            found.append(name)
            if kind != "class":
                continue
            end = _py_block(lines, i)
            if isinstance(end, Reason):
                continue
            header = _header_end(lines, i)
            base = _body_indent(lines, header, end)
            if base is None:
                continue
            for j in range(header, end):
                m2 = _PY_METHOD.match(lines[j])
                if m2 is not None and _indent(lines[j]) == base:
                    found.append(f"{name}.{m2.group(1)}")
    else:
        pattern = _GO_DEF if language == "go" else _JS_DEF
        found = [m.group(1) for line in lines if (m := pattern.match(line))]
    names, seen = [], set()
    for name in found:
        if name in seen:
            continue
        seen.add(name)
        if isinstance(locate(source, language, name), Located):
            names.append(name)
    return names


def locate(source, language: str | None, symbol: str):
    """Pure: Located(start, end, sha) with 1-based inclusive lines, or a Reason. No parser, no model."""
    if language is None:
        return Reason.UNSUPPORTED_LANGUAGE
    if not isinstance(symbol, str) or not symbol.strip():
        return Reason.SYMBOL_NOT_FOUND
    lines = _lines(source)
    got = _locate_python(lines, symbol) if language == "python" else _locate_brace(lines, language, symbol)
    if isinstance(got, Reason):
        return got
    start, end, candidates = got
    return Located(start + 1, end, span_hash(lines[start:end]), candidates)


def test_selector_resolves(source, parts) -> bool:
    """Static: does `path::Class::test_name[param]` still name a definition? No pytest is started."""
    parts = tuple(parts)
    if not parts:
        return False
    last = _re.sub(r"\[.*\]$", "", parts[-1])
    if not last:
        return False
    return isinstance(locate(source, "python", ".".join(parts[:-1] + (last,))), Located)


test_selector_resolves.__test__ = False


class _DefaultLocator:
    def locate(self, path, source, symbol):
        return locate(source, language_of(path), symbol)

    def resolve_test(self, path, source, parts):
        return test_selector_resolves(source, parts)


_LOCATOR = _DefaultLocator()


def span_sha_of(path: str, source, symbol: str) -> str | None:
    hit = locate(source, language_of(path), symbol)
    return hit.sha if isinstance(hit, Located) else None


def compute_span_sha(repo, commit_sha: str, path: str, symbol: str) -> str | None:
    """The write-time span hash for a symbol_span anchor: the value the engine computes for a HEAD equal to commit_sha."""
    code, out, _ = trace_store._run_git(repo, ["cat-file", "blob", f"{commit_sha}:{path}"])
    if code != 0 or len(out) > MAX_SOURCE_BYTES:
        return None
    return span_sha_of(path, out, symbol)


# ---------------------------------------------------------------- git (design 6)

import os as _os
import subprocess as _subprocess
from datetime import datetime as _datetime


class GitError(trace_store.GitError):
    """A session-level git call failed. No check row is written."""


class GitUnavailable(GitError):
    """git is missing, too old, or the repository has no commit."""


class GitTimeout(GitError):
    pass


MIN_GIT = (2, 30)
LS_TREE_CHUNK = 200
GIT_ENV = {"LC_ALL": "C", "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GIT_LITERAL_PATHSPECS": "1",
           "GIT_NO_LAZY_FETCH": "1"}
_HEX = _re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_git_version_memo: dict = {}


def subprocess_runner(argv, *, stdin=None, timeout=10, env=None, cwd=None):
    """The default runner. Tests replace it to record vectors or to raise at call n."""
    try:
        p = _subprocess.run(argv, input=stdin, capture_output=True, timeout=timeout, env=env, cwd=cwd)
    except _subprocess.TimeoutExpired as exc:
        raise GitTimeout(f"{' '.join(argv[3:5])} timed out after {timeout}s") from exc
    except FileNotFoundError as exc:
        raise GitUnavailable("git is not installed") from exc
    return p.returncode, p.stdout, p.stderr.decode("utf-8", "replace")[:500]


_ISO_STRICT = _re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:Z|[+-]\d\d:\d\d)$")


def _iso_utc(text: str) -> str | None:
    """git's %cI, as the store's UTC millisecond form. An unexpected format is shown as unknown."""
    return trace_store.utc_timestamp(_datetime.fromisoformat(text)) if _ISO_STRICT.match(text or "") else None


class GitSession:
    """One HEAD, resolved once; every git fact the session reads is memoised for this session only.

    Nothing survives a session: the repository can change between two checks.
    """

    def __init__(self, repo, *, runner=None, timeout: float = 10, revlist_timeout: float = 30):
        self.repo = str(repo)
        self.runner = runner or subprocess_runner
        self.timeout, self.revlist_timeout = timeout, revlist_timeout
        self.env = dict(_os.environ, **GIT_ENV)
        self._head = None
        self._shallow = None
        self._tree: dict = {}        # path -> TreeEntry | None | FactUnavailable
        self._objects: dict = {}     # name -> bool
        self._blobs: dict = {}       # sha -> bytes | None
        self._first: dict = {}       # (commit, path) -> FirstChange
        self.calls = 0

    def _git(self, *args, stdin=None, timeout=None):
        self.calls += 1
        return self.runner(["git", "-C", self.repo, *args], stdin=stdin, timeout=timeout or self.timeout, env=self.env)

    # -- A1, A2, A3
    def check_version(self):
        key = "version"
        if key not in _git_version_memo:
            code, out, err = self._git("--version")
            m = _re.search(rb"git version (\d+)\.(\d+)", out or b"")
            _git_version_memo[key] = (int(m.group(1)), int(m.group(2))) if code == 0 and m else None
        got = _git_version_memo[key]
        if got is None or got < MIN_GIT:
            raise GitUnavailable(f"git {MIN_GIT[0]}.{MIN_GIT[1]} or newer is required (found {got})")

    def head(self) -> str:
        if self._head is None:
            self.check_version()
            self._head = self.resolve_head()
        return self._head

    def resolve_head(self) -> str:
        code, out, err = self._git("rev-parse", "--verify", "--quiet", "HEAD^{commit}")
        sha = out.decode().strip()
        if code == 1 and not sha:
            raise GitUnavailable(f"HEAD does not resolve in {self.repo}: no commit yet")
        if code != 0 or not _HEX.match(sha):
            raise GitError(f"rev-parse HEAD failed ({code}): {err}")
        return sha

    def shallow(self) -> bool:
        if self._shallow is None:
            code, out, err = self._git("rev-parse", "--is-shallow-repository")
            text = out.decode().strip()
            if code != 0 or text not in ("true", "false"):
                raise GitError(f"--is-shallow-repository failed ({code}): {err}")
            self._shallow = text == "true"
        return self._shallow

    # -- A4
    def prefetch_tree(self, paths):
        todo = sorted({p for p in paths if p not in self._tree})
        for i in range(0, len(todo), LS_TREE_CHUNK):
            chunk = todo[i:i + LS_TREE_CHUNK]
            code, out, err = self._git("ls-tree", "-z", "--full-tree", self.head(), "--", *chunk)
            if code == 0:
                self._store_tree(chunk, out)
                continue
            for p in chunk:  # retry alone: one bad path does not poison the others
                code, out, err = self._git("ls-tree", "-z", "--full-tree", self.head(), "--", p)
                if code == 0:
                    self._store_tree([p], out)
                else:
                    self._tree[p] = FactUnavailable(Reason.TREE_UNREADABLE, err)

    def _store_tree(self, chunk, out: bytes):
        found = {}
        for rec in out.split(b"\0"):
            if not rec:
                continue
            meta, _, path = rec.partition(b"\t")
            mode, typ, sha = meta.decode().split(" ")
            found[path.decode("utf-8", "surrogateescape")] = TreeEntry(mode, typ, sha)
        for p in chunk:
            self._tree[p] = found.get(p)

    def tree_entry(self, path):
        if path not in self._tree:
            self.prefetch_tree([path])
        got = self._tree[path]
        if isinstance(got, FactUnavailable):
            raise got
        return got

    # -- A5
    def prefetch_objects(self, names):
        todo = sorted({n for n in names if n and n not in self._objects})
        if not todo:
            return
        code, out, err = self._git("cat-file", "--batch-check", stdin=("\n".join(todo) + "\n").encode())
        if code != 0:
            raise GitError(f"cat-file --batch-check failed ({code}): {err}")
        lines = out.decode().split("\n")
        for name, line in zip(todo, lines):
            self._objects[name] = not line.endswith(" missing")

    def object_exists(self, sha) -> bool:
        if sha not in self._objects:
            self.prefetch_objects([sha])
        return self._objects[sha]

    def commit_exists(self, commit) -> bool:
        return self.object_exists(f"{commit}^{{commit}}")

    # -- A6
    def prefetch_blobs(self, shas):
        todo = sorted({x for x in shas if x and x not in self._blobs})
        self._blobs.update(self._batch_read(todo))

    def read_blob(self, sha) -> bytes:
        if sha not in self._blobs:
            self.prefetch_blobs([sha])
        got = self._blobs[sha]
        if got is None:
            raise FactUnavailable(Reason.SOURCE_UNREADABLE)
        return got

    # -- A7
    def _candidates(self, commit, path):
        """(commits touching path in <commit>..<head>, oldest first, or None; unavailable Reason or None)."""
        key = (commit, path)
        if key in self._first:
            return self._first[key]
        if not self.commit_exists(commit):
            got = (None, Reason.RECORDED_COMMIT_MISSING)
        else:
            try:
                code, out, err = self._git("rev-list", "--reverse", f"{commit}..{self.head()}", "--", path,
                                           timeout=self.revlist_timeout)
            except GitTimeout:
                got = (None, Reason.TIMEOUT)
            else:
                lines = out.decode().split()   # the whole output: --reverse applies after traversal
                if code != 0:
                    got = (None, Reason.GIT_ERROR)
                elif not lines:
                    got = (None, Reason.NO_COMMIT_IN_RANGE)
                else:
                    got = (tuple(lines), None)
        self._first[key] = got
        return got

    def first_change(self, commit, path) -> FirstChange:
        commits, unavailable = self._candidates(commit, path)
        return FirstChange(commits[0]) if commits else FirstChange(None, unavailable=unavailable)

    # -- A12
    def first_span_change(self, commit, path, symbol, recorded_span) -> FirstChange:
        """Walk the A7 candidates oldest first and name the first commit whose span hash differs from the
        recorded one (a span that cannot be located there counts as differing). One candidate needs no read:
        the path did not change again, so that commit holds the HEAD content, whose span already differs.
        Otherwise one cat-file --batch reads every candidate's blob."""
        key = ("span", commit, path, symbol, recorded_span)
        if key in self._first:
            return self._first[key]
        commits, unavailable = self._candidates(commit, path)
        if not commits:
            fc = FirstChange(None, unavailable=unavailable)
        elif len(commits) == 1:
            fc = FirstChange(commits[0])
        else:
            blobs = self._batch_read([f"{c}:{path}" for c in commits])
            fc = FirstChange(None, unavailable=Reason.NO_COMMIT_IN_RANGE)
            for c in commits:
                src = blobs.get(f"{c}:{path}")
                hit = _LOCATOR.locate(path, src, symbol) if src is not None else None
                if not isinstance(hit, Located) or hit.sha != recorded_span:
                    fc = FirstChange(c)
                    break
        self._first[key] = fc
        return fc

    def _batch_read(self, names) -> dict:
        """One cat-file --batch for object names ('<sha>' or '<commit>:<path>'). Missing names map to None."""
        names = list(dict.fromkeys(names))
        if not names:
            return {}
        code, out, err = self._git("cat-file", "--batch", stdin=("\n".join(names) + "\n").encode())
        if code != 0:
            raise GitError(f"cat-file --batch failed ({code}): {err}")
        got, pos = {}, 0
        for name in names:
            try:
                nl = out.index(b"\n", pos)
                header = out[pos:nl].decode("utf-8", "replace")
                pos = nl + 1
            except ValueError as exc:
                raise GitError(f"cat-file --batch output malformed near {name!r}: {exc}") from exc
            if header.endswith(" missing") or header.endswith(" ambiguous"):
                got[name] = None
                continue
            try:
                size = int(header.split(" ")[2])
            except (ValueError, IndexError) as exc:
                raise GitError(f"cat-file --batch output malformed near {name!r}: {exc}") from exc
            got[name] = out[pos:pos + size]
            pos += size + 1
        return got

    # -- A8
    def commit_info(self, commits) -> dict:
        commits = sorted({c for c in commits if c})
        if not commits:
            return {}
        code, out, err = self._git("log", "--no-walk=unsorted", "-z", "--format=%H%x1f%cI%x1f%s", *commits)
        if code != 0:
            return {}
        info = {}
        for rec in out.decode("utf-8", "replace").split("\0"):
            rec = rec.strip("\n")
            if not rec:
                continue
            sha, when, subject = (rec.split("\x1f") + ["", ""])[:3]
            info[sha] = (_iso_utc(when), subject[:200])
        return info

    # -- A9
    def is_ancestor(self, commit):
        code, _, _ = self._git("merge-base", "--is-ancestor", commit, self.head())
        return True if code == 0 else False if code == 1 else None

    # -- A10
    def worktree_clean(self) -> bool:
        code, out, err = self._git("status", "--porcelain=v1", "-z", "--untracked-files=no", "--ignore-submodules=all")
        if code != 0:
            raise GitError(f"git status failed ({code}): {err}")
        return out == b""

    # -- tests run through a TestRunner (task 4)
    def run_test(self, node):
        raise NotImplementedError("tests are only run in a deep check")


# ---------------------------------------------------------------- deep checks: one pytest process per node (design 8)

import hashlib as _hl
import shutil as _shutil
import signal as _signal
import sys as _sys
import tempfile as _tempfile
import time as _time
import xml.etree.ElementTree as _ET

TEST_TIMEOUT_S = 60
EXCERPT_CHARS = 2000
REPORT_PLACEHOLDER = "{report}"


class WorktreeDirty(GitError):
    """A deep check refuses to run tests on uncommitted edits: the row would claim a commit it did not test."""


class HeadMoved(GitError):
    """HEAD moved while tests ran; the result belongs to neither commit."""


@dataclass(frozen=True, slots=True)
class JunitCounts:
    cases: int
    failures: int
    errors: int
    skipped: int

    @property
    def passed(self) -> int:
        return self.cases - self.failures - self.errors - self.skipped


def parse_junit(text):
    """Counts from a pytest junit report, or None when there is no readable report."""
    if not text:
        return None
    try:
        root = _ET.fromstring(text)
    except _ET.ParseError:
        return None
    cases = list(root.iter("testcase"))
    has = lambda tag: sum(1 for c in cases if c.find(tag) is not None)
    return JunitCounts(len(cases), has("failure"), has("error"), has("skipped"))


def classify_pytest(*, started: bool, timed_out: bool, exit_code, counts):
    """(Verdict, Reason | None) by the fixed table of design 8.3. Only a <failure> is REFUTED."""
    if not started:
        return Verdict.UNRESOLVED, Reason.TEST_INTERPRETER
    if timed_out:
        return Verdict.UNRESOLVED, Reason.TEST_TIMEOUT
    # pytest is unpinned in this repository: 9.2.0 exits 4 for a node id in a module that will not import and 2
    # for the same module run by file, so 2 and 4 share one verdict and one label rather than one asserted number.
    fixed = {5: Reason.TEST_NOT_COLLECTED, 4: Reason.TEST_COLLECTION_ERROR, 3: Reason.TEST_INTERNAL_ERROR,
             2: Reason.TEST_COLLECTION_ERROR}
    if exit_code in fixed:
        return Verdict.UNRESOLVED, fixed[exit_code]
    if exit_code not in (0, 1):
        return Verdict.UNRESOLVED, Reason.TEST_INTERNAL_ERROR
    if counts is None:
        return Verdict.UNRESOLVED, Reason.TEST_NO_REPORT
    if counts.failures:
        return Verdict.REFUTED, None
    if counts.errors:
        return Verdict.UNRESOLVED, Reason.TEST_ERROR
    if counts.passed > 0:
        return Verdict.PASSED, None
    if counts.skipped:
        return Verdict.UNRESOLVED, Reason.TEST_SKIPPED
    return Verdict.UNRESOLVED, Reason.TEST_NOT_COLLECTED


def pytest_argv(python: str, repo: str, node: str, report: str = REPORT_PLACEHOLDER) -> list:
    return [python, "-m", "pytest", "-p", "no:cacheprovider", "-q", f"--junitxml={report}", "--rootdir", repo, "--", node]


def run_pytest(repo, node: str, *, python: str | None = None, timeout: float = TEST_TIMEOUT_S):
    """Exactly one pytest process for one node, in its own process group, killed on every exit path."""
    python = python or _sys.executable
    repo = str(repo)
    tmp = _tempfile.mkdtemp(prefix="ossuary-pytest-")
    report, out_path = _os.path.join(tmp, "report.xml"), _os.path.join(tmp, "output")
    argv = pytest_argv(python, repo, node, report)
    started, timed_out, exit_code, proc = False, False, None, None
    t0 = _time.monotonic()
    try:
        with open(out_path, "wb") as out:
            try:
                proc = _subprocess.Popen(argv, cwd=repo, stdin=_subprocess.DEVNULL, stdout=out, stderr=_subprocess.STDOUT,
                                         start_new_session=True, env=dict(_os.environ, PYTHONDONTWRITEBYTECODE="1"))
                started = True
            except OSError:
                started = False
            if proc is not None:
                try:
                    exit_code = proc.wait(timeout=timeout)
                except _subprocess.TimeoutExpired:
                    timed_out = True
                    _kill_group(proc)
                    proc.wait()
                    exit_code = None
        duration_ms = int((_time.monotonic() - t0) * 1000)
        digest, size, tail = _digest_file(out_path)
        counts = None
        if started and not timed_out and _os.path.exists(report):
            with open(report, "rb") as fh:
                counts = parse_junit(fh.read())
        verdict, reason = classify_pytest(started=started, timed_out=timed_out, exit_code=exit_code, counts=counts)
        run = TestRun(node=node, argv=tuple(pytest_argv(python, repo, node)), exit_code=exit_code,
                      passed=counts.passed if counts else None,
                      failed=(counts.failures + counts.errors) if counts else None,
                      errors=counts.errors if counts else None, skipped=counts.skipped if counts else None,
                      duration_ms=duration_ms, timed_out=timed_out, output_digest=digest, output_bytes=size, excerpt=tail)
        return verdict, reason, run
    finally:
        if proc is not None and proc.poll() is None:
            _kill_group(proc)
            proc.wait()
        elif proc is not None:
            _kill_group(proc)  # children the test left behind share the group
        _shutil.rmtree(tmp, ignore_errors=True)


run_pytest.__test__ = False


def _kill_group(proc):
    try:
        _os.killpg(proc.pid, _signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass  # the group is already gone


def _digest_file(path):
    h, size, tail = _hl.sha256(), 0, b""
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
            size += len(chunk)
            tail = (tail + chunk)[-8 * EXCERPT_CHARS:]
    return h.hexdigest(), size, tail.decode("utf-8", "replace")[-EXCERPT_CHARS:]


class DeepSession(GitSession):
    """A GitSession that may run tests: clean tree first, one run per node per session, HEAD rechecked after."""

    def __init__(self, repo, *, python=None, test_timeout=TEST_TIMEOUT_S, pytest_runner=None, **kw):
        super().__init__(repo, **kw)
        self.python, self.test_timeout = python, test_timeout
        self.pytest_runner = pytest_runner or run_pytest
        self.runs: dict = {}
        self._results: dict = {}
        self._clean = None

    def run_test(self, node):
        if self._clean is None:
            self._clean = self.worktree_clean()
            if not self._clean:
                raise WorktreeDirty(f"{self.repo} has uncommitted changes to tracked files; commit or stash before a deep check")
        if node not in self._results:
            verdict, reason, run = self.pytest_runner(self.repo, node, python=self.python, timeout=self.test_timeout)
            self._results[node] = (verdict, reason, run)
            if run is not None:
                self.runs[node] = run
        return self._results[node]

    def assert_head_unchanged(self):
        if self._results and self.resolve_head() != self.head():
            raise HeadMoved("HEAD moved while tests ran; no row is written")


# ---------------------------------------------------------------- validate, validate_many (design 2, 10)

class ClaimResult(NamedTuple):
    claim_id: str
    outcome: Outcome
    detail: CheckDetail


def _load(conn, claim_ids):
    ids = sorted(set(claim_ids))
    claims, anchors = {}, {}
    for cid in ids:
        c = trace_store.get_claim(conn, cid)
        if c is None:
            raise trace_store.UnknownClaim(f"no claim {cid}")
        claims[cid] = c
        anchors[cid] = trace_store.get_anchors(conn, cid)
    return ids, claims, anchors


def _session(repo, rerun_tests, *, python=None, test_timeout_s=TEST_TIMEOUT_S, runner=None, pytest_runner=None):
    if rerun_tests:
        return DeepSession(repo, python=python, test_timeout=test_timeout_s, runner=runner, pytest_runner=pytest_runner)
    return GitSession(repo, runner=runner)


def _prefetch(session, claims, anchors):
    """One ls-tree per 200 paths, one batch-check, one batch read for the whole screen."""
    shallow = session.shallow()
    paths, objects = set(), set()
    for cid, anchor_list in anchors.items():
        objects.add(f"{claims[cid].commit_sha}^{{commit}}")
        for a in anchor_list:
            if a.kind in ("path_blob", "symbol_span") and not shallow:
                paths.add(a.path)
                if a.kind == "path_blob":
                    objects.add(a.blob_sha)
            elif a.kind == "test_node" and a.test_node:
                paths.add(a.test_node.partition("::")[0])
    session.prefetch_tree(paths)
    session.prefetch_objects(objects)
    need = set()
    for anchor_list in anchors.values():
        for a in anchor_list:
            p = a.path if a.kind == "symbol_span" and not shallow else (
                a.test_node.partition("::")[0] if a.kind == "test_node" and a.test_node else None)
            if p is None:
                continue
            try:
                e = session.tree_entry(p)
            except FactUnavailable:
                continue
            if e is not None and e.type == "blob":
                need.add(e.sha)
    session.prefetch_blobs(need)


def _run_session(session, ids, claims, anchors, rerun_tests) -> list:
    head = session.head()
    _prefetch(session, claims, anchors)
    raw = {cid: evaluate_claim(claims[cid], anchors[cid], session, head=head, rerun_tests=rerun_tests,
                               runs=getattr(session, "runs", None)) for cid in ids}
    if rerun_tests:
        session.assert_head_unchanged()
    commits = {f.first_change.commit for r in raw.values() for f in r.detail.findings
               if f.first_change and f.first_change.commit}
    info = session.commit_info(commits)
    ancestry = {}
    for cid in ids:
        if any(f.verdict is Verdict.DRIFT for f in raw[cid].detail.findings):
            c = claims[cid].commit_sha
            if c not in ancestry:
                ancestry[c] = session.is_ancestor(c) if session.commit_exists(c) else None
    out = []
    for cid in ids:
        drifted = any(f.verdict is Verdict.DRIFT for f in raw[cid].detail.findings)
        # Only a claim's own drift asks the ancestry question, so a batch neighbour cannot change its detail (V1).
        res = attach_commit_info(raw[cid], info, ancestry.get(claims[cid].commit_sha) if drifted else None)
        out.append(ClaimResult(cid, res.outcome, res.detail))
    return out


def validate_many(conn, repo, claim_ids, rerun_tests: bool = False, *, python=None, test_timeout_s=TEST_TIMEOUT_S,
                  runner=None, pytest_runner=None) -> list:
    """One session for a screen of claims. Writes nothing. Results sorted by claim_id; each equals validate()."""
    ids, claims, anchors = _load(conn, claim_ids)
    if not ids:
        return []
    session = _session(repo, rerun_tests, python=python, test_timeout_s=test_timeout_s, runner=runner,
                       pytest_runner=pytest_runner)
    return _run_session(session, ids, claims, anchors, rerun_tests)


def validate(conn, repo, claim_id, rerun_tests: bool = False, **kw) -> ValidationResult:
    """`(outcome, detail)` for one claim at the current HEAD. Writes nothing."""
    (r,) = validate_many(conn, repo, [claim_id], rerun_tests, **kw)
    return ValidationResult(r.outcome, r.detail)


def needs_rerun(conn, repo, claim_id, *, runner=None, head=None) -> bool:
    """True when a test anchor's file changed since the recorded commit, or git cannot say. It changes no outcome.
    Pass `head` to reuse an already resolved HEAD and save one process."""
    claim = trace_store.get_claim(conn, claim_id)
    if claim is None:
        raise trace_store.UnknownClaim(f"no claim {claim_id}")
    s = GitSession(repo, runner=runner)
    head = head or s.head()
    seen = set()
    for a in trace_store.get_anchors(conn, claim_id):
        if a.kind == "test_node" and a.test_node:
            test_file = a.test_node.partition("::")[0]
            if test_file in seen:
                continue
            seen.add(test_file)
            code, out, _ = s._git("rev-list", "-1", f"{claim.commit_sha}..{head}", "--", test_file)
            if code != 0 or out.strip():
                return True
    return False


# ---------------------------------------------------------------- persistence (design 9)

import shlex as _shlex


@dataclass(frozen=True)
class CheckOutcome:
    claim_id: str
    record: object | None          # trace_store.CheckRecord, or None when not persisted
    created: bool
    persisted: bool
    result: ValidationResult | None  # None when the identity short-circuit skipped the work

    @property
    def outcome(self) -> Outcome:
        return Outcome(self.record.outcome) if self.record is not None else self.result.outcome


def _persist(conn, results, *, head: str, rerun_tests: bool, quarantined: set) -> dict:
    """One short write transaction: checks, evidence for created checks, docket refresh. No git, no tests inside."""
    out = {}
    with trace_store.write_txn(conn) as tx:
        for r in results:
            res = ValidationResult(r.outcome, r.detail)
            if r.claim_id in quarantined:
                out[r.claim_id] = CheckOutcome(r.claim_id, None, False, False, res)
                continue
            rec, created = tx.insert_check(r.claim_id, head_at_check=head, outcome=r.outcome.value,
                                           detail=r.detail.to_json(r.outcome), reran_tests=rerun_tests)
            if created:
                for run in r.detail.runs:
                    tx.insert_evidence(r.claim_id, kind="test_run", cmd=_shlex.join(run.argv), exit_code=run.exit_code,
                                       passed=run.passed, failed=run.failed, output_digest=run.output_digest)
            out[r.claim_id] = CheckOutcome(r.claim_id, rec, created, True, res)
    return out


def check_many(conn, repo, claim_ids, rerun_tests: bool = False, *, python=None, test_timeout_s=TEST_TIMEOUT_S,
               runner=None, pytest_runner=None) -> list:
    """Compute, then persist through the store in one transaction. A repeat at the same claim, HEAD and mode
    returns the stored row without evaluating anything. Sorted by claim_id."""
    ids, claims, anchors = _load(conn, claim_ids)
    if not ids:
        return []
    session = _session(repo, rerun_tests, python=python, test_timeout_s=test_timeout_s, runner=runner,
                       pytest_runner=pytest_runner)
    head = session.head()
    mode = 1 if rerun_tests else 0
    done, todo, quarantined = {}, [], set()
    for cid in ids:
        docket = trace_store.get_docket(conn, cid)
        if docket is not None and docket.state == "QUARANTINED":
            quarantined.add(cid)
            todo.append(cid)
            continue
        same = [c for c in trace_store.list_checks(conn, cid) if c.head_at_check == head and c.reran_tests == mode]
        if same:
            done[cid] = CheckOutcome(cid, same[0], False, True, None)
        else:
            todo.append(cid)
    if todo:
        results = _run_session(session, todo, {c: claims[c] for c in todo}, {c: anchors[c] for c in todo}, rerun_tests)
        done.update(_persist(conn, results, head=head, rerun_tests=rerun_tests, quarantined=quarantined))
    return [done[cid] for cid in ids]


def check_claim(conn, repo, claim_id, rerun_tests: bool = False, **kw) -> CheckOutcome:
    (o,) = check_many(conn, repo, [claim_id], rerun_tests, **kw)
    return o


def checker_for(repo, *, python=None, runner=None):
    """The checker(conn, claim_id) that trace_store.record_claim expects: one shallow check at HEAD."""
    def checker(conn, claim_id):
        check_claim(conn, repo, claim_id, False, python=python, runner=runner)
    return checker
