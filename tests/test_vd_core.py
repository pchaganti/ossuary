"""Validity task 1: types, ranking, dispatch, precedence on a dictionary-backed fake (R1 to R4, R6, R18.1; properties 3, 7; V5)."""
import ast
import json
import random
import sys
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from hypothesis import given, strategies as st

from backend import validity as v
from backend.validity import FactUnavailable, FirstChange, Located, Outcome, Reason, TreeEntry, Verdict

SRC = Path(v.__file__)
C0, HEAD = "c" * 40, "h" * 40
B1, B2 = "1" * 40, "2" * 40
S1, S2 = "a" * 64, "b" * 64


@dataclass(frozen=True)
class Anchor:
    anchor_id: str
    kind: str
    path: str | None = None
    symbol: str | None = None
    blob_sha: str | None = None
    span_sha: str | None = None
    test_node: str | None = None
    value: str | None = None


@dataclass(frozen=True)
class Claim:
    commit_sha: str = C0


class FakeFacts:
    def __init__(self, tree=None, objects=(), blobs=None, shallow=False, unreadable=(), tests=None):
        self.tree = tree or {}             # path -> TreeEntry
        self.objects = set(objects)
        self.blobs = blobs or {}           # sha -> bytes
        self._shallow = shallow
        self.unreadable = set(unreadable)
        self.tests = tests or {}           # node -> (verdict, reason, run)
        self.first_calls = []

    def shallow(self):
        return self._shallow

    def tree_entry(self, path):
        if path in self.unreadable:
            raise FactUnavailable(Reason.TREE_UNREADABLE, "fatal: bad tree")
        return self.tree.get(path)

    def object_exists(self, sha):
        return sha in self.objects

    def read_blob(self, sha):
        if sha not in self.blobs:
            raise FactUnavailable(Reason.SOURCE_UNREADABLE)
        return self.blobs[sha]

    def first_change(self, commit, path):
        self.first_calls.append((commit, path))
        return FirstChange("f" * 40)

    def first_span_change(self, commit, path, symbol, recorded_span):
        self.first_calls.append((commit, path, symbol))
        return FirstChange("e" * 40)

    def run_test(self, node):
        return self.tests[node]


class FakeLocator:
    """Symbols are lines 'sym:<name>=<hash>' in the source; tests are lines 'test:<name>'."""

    def locate(self, path, source, symbol):
        if not path.endswith(".py"):
            return Reason.UNSUPPORTED_LANGUAGE
        for i, line in enumerate(source.decode().splitlines(), 1):
            if line.startswith(f"sym:{symbol}="):
                return Located(i, i, line.split("=", 1)[1])
        return Reason.SYMBOL_NOT_FOUND

    def resolve_test(self, path, source, parts):
        return f"test:{parts[-1]}" in source.decode().splitlines()


def blob(sha):
    return TreeEntry("100644", "blob", sha)


def run(anchors, facts, rerun=False):
    return v.evaluate_claim(Claim(), anchors, facts, head=HEAD, rerun_tests=rerun, locator=FakeLocator())


# ---- R1: the result type -------------------------------------------------------

def test_outcome_has_exactly_five_members_and_contradicted_is_absent_from_the_module():
    assert [o.value for o in Outcome] == ["VALID", "STALE", "REFUTED", "GONE", "UNVERIFIABLE"]
    assert "CONTRADICTED" not in SRC.read_text()


def test_result_unpacks_as_outcome_and_detail_sorted_by_anchor_id():
    facts = FakeFacts(tree={"a.py": blob(B1), "b.py": blob(B1)}, objects={B1})
    anchors = [Anchor("02", "path_blob", "b.py", blob_sha=B1), Anchor("01", "path_blob", "a.py", blob_sha=B1)]
    outcome, detail = run(anchors, facts)
    assert outcome is Outcome.VALID and [f.anchor_id for f in detail.findings] == ["01", "02"]
    assert detail.head == HEAD and detail.recorded_commit == C0 and detail.decisive == ()


def test_stored_detail_has_sorted_keys_no_source_and_round_trips():
    src = b"sym:f=" + S1.encode() + b"\nSECRET SOURCE LINE\n"
    facts = FakeFacts(tree={"a.py": blob(B2)}, objects={B1}, blobs={B2: src})
    anchors = [Anchor("01", "path_blob", "a.py", blob_sha=B1), Anchor("02", "symbol_span", "a.py", "f", span_sha=S2)]
    res = run(anchors, facts)
    stored = json.dumps(res.detail.to_json(res.outcome), sort_keys=True)
    assert "SECRET" not in stored
    back = v.CheckDetail.from_json(json.loads(stored), res.outcome)
    assert back == res.detail


def test_from_json_refuses_a_stored_outcome_that_disagrees():
    facts = FakeFacts(tree={"a.py": blob(B2)}, objects={B1})
    res = run([Anchor("01", "path_blob", "a.py", blob_sha=B1)], facts)
    with pytest.raises(v.DetailMismatch):
        v.CheckDetail.from_json(res.detail.to_json(res.outcome), Outcome.VALID)
    with pytest.raises(v.DetailMismatch):
        res.detail.to_json(Outcome.VALID)


def test_large_detail_is_trimmed_keeping_every_verdict():
    runs = {}
    tests = {}
    anchors = []
    src = "\n".join(f"test:t{i}" for i in range(40)).encode()
    for i in range(40):
        r = v.TestRun(f"t.py::t{i}", ("python",), 1, 0, 1, 0, 0, 5, False, f"{i:064d}", 10, "x" * 2000)
        runs[r.node] = r
        tests[r.node] = (Verdict.REFUTED, None, r)
        anchors.append(Anchor(f"{i:02d}", "test_node", test_node=f"t.py::t{i}"))
    facts = FakeFacts(tree={"t.py": blob(B1)}, blobs={B1: src}, tests=tests)
    res = v.evaluate_claim(Claim(), anchors, facts, head=HEAD, rerun_tests=True, locator=FakeLocator(), runs=runs)
    doc = res.detail.to_json(res.outcome)
    assert len(json.dumps(doc, separators=(",", ":"))) <= v.MAX_DETAIL_BYTES and doc["truncated"]
    assert [f["verdict"] for f in doc["findings"]] == ["REFUTED"] * 40


# ---- R2: dispatch --------------------------------------------------------------

@pytest.mark.parametrize("facts,want", [
    (FakeFacts(tree={}, objects={B1}), (Verdict.GONE, Reason.FILE_ABSENT)),
    (FakeFacts(tree={"a.py": TreeEntry("040000", "tree", B2)}, objects={B1}), (Verdict.GONE, Reason.TYPE_CHANGED)),
    (FakeFacts(tree={"a.py": TreeEntry("160000", "commit", B2)}, objects={B1}), (Verdict.GONE, Reason.TYPE_CHANGED)),
    (FakeFacts(tree={"a.py": blob(B1)}, objects=set()), (Verdict.UNRESOLVED, Reason.RECORDED_OBJECT_MISSING)),
    (FakeFacts(tree={"a.py": blob(B2)}, objects=set()), (Verdict.UNRESOLVED, Reason.RECORDED_OBJECT_MISSING)),
    (FakeFacts(tree={"a.py": blob(B2)}, objects={B1}), (Verdict.DRIFT, None)),
    (FakeFacts(tree={"a.py": blob(B1)}, objects={B1}), (Verdict.MATCH, None)),
    (FakeFacts(unreadable={"a.py"}, objects={B1}), (Verdict.UNRESOLVED, Reason.TREE_UNREADABLE)),
    (FakeFacts(tree={"a.py": blob(B1)}, objects={B1}, shallow=True), (Verdict.UNRESOLVED, Reason.SHALLOW)),
])
def test_path_blob_rules(facts, want):
    (f,) = run([Anchor("01", "path_blob", "a.py", blob_sha=B1)], facts).detail.findings
    assert (f.verdict, f.reason) == want


def test_drift_carries_both_hashes_and_a_first_change():
    facts = FakeFacts(tree={"a.py": blob(B2)}, objects={B1})
    (f,) = run([Anchor("01", "path_blob", "a.py", blob_sha=B1)], facts).detail.findings
    assert (f.recorded, f.current, f.first_change.commit) == (B1, B2, "f" * 40)
    assert facts.first_calls == [(C0, "a.py")]


@pytest.mark.parametrize("tree,blobs,want", [
    ({}, {}, (Verdict.UNRESOLVED, Reason.FILE_ABSENT)),
    ({"a.py": blob(B1)}, {B1: b"sym:other=x"}, (Verdict.UNRESOLVED, Reason.SYMBOL_NOT_FOUND)),
    ({"a.py": blob(B1)}, {B1: b"sym:f=" + S1.encode()}, (Verdict.MATCH, None)),
    ({"a.py": blob(B1)}, {B1: b"sym:f=" + S2.encode()}, (Verdict.DRIFT, None)),
    ({"a.py": blob(B1)}, {}, (Verdict.UNRESOLVED, Reason.SOURCE_UNREADABLE)),
    ({"a.py": blob(B1)}, {B1: b"x" * (v.MAX_SOURCE_BYTES + 1)}, (Verdict.UNRESOLVED, Reason.TOO_LARGE)),
])
def test_symbol_span_rules(tree, blobs, want):
    (f,) = run([Anchor("01", "symbol_span", "a.py", "f", span_sha=S1)], FakeFacts(tree=tree, blobs=blobs)).detail.findings
    assert (f.verdict, f.reason) == want


def test_symbol_in_an_unsupported_language():
    facts = FakeFacts(tree={"a.rb": blob(B1)}, blobs={B1: b"def f"})
    (f,) = run([Anchor("01", "symbol_span", "a.rb", "f", span_sha=S1)], facts).detail.findings
    assert (f.verdict, f.reason) == (Verdict.UNRESOLVED, Reason.UNSUPPORTED_LANGUAGE)


@pytest.mark.parametrize("node,tree,blobs,rerun,want", [
    ("t.py::test_a", {"t.py": blob(B1)}, {B1: b"test:test_a"}, False, (Verdict.RESOLVED, Reason.NOT_RERUN)),
    ("t.py::test_gone", {"t.py": blob(B1)}, {B1: b"test:test_a"}, False, (Verdict.UNRESOLVED, Reason.TEST_NOT_FOUND)),
    ("t.py::test_a", {}, {}, False, (Verdict.UNRESOLVED, Reason.TEST_NOT_FOUND)),
    ("t.js::test_a", {}, {}, False, (Verdict.UNRESOLVED, Reason.UNSUPPORTED_TEST_FRAMEWORK)),
    ("t.py::test_gone", {"t.py": blob(B1)}, {B1: b"test:test_a"}, True, (Verdict.UNRESOLVED, Reason.TEST_NOT_FOUND)),
])
def test_test_node_rules(node, tree, blobs, rerun, want):
    facts = FakeFacts(tree=tree, blobs=blobs, tests={})
    (f,) = run([Anchor("01", "test_node", test_node=node)], facts, rerun).detail.findings
    assert (f.verdict, f.reason) == want


def test_test_node_rerun_uses_the_runner_and_is_refuted_not_contradicted():
    r = v.TestRun("t.py::test_a", ("python",), 1, 0, 1, 0, 0, 5, False, "d" * 64, 3, "boom")
    facts = FakeFacts(tree={"t.py": blob(B1)}, blobs={B1: b"test:test_a"}, tests={"t.py::test_a": (Verdict.REFUTED, None, r)})
    res = v.evaluate_claim(Claim(), [Anchor("01", "test_node", test_node="t.py::test_a")], facts, head=HEAD, rerun_tests=True,
                           locator=FakeLocator(), runs={r.node: r})
    assert res.outcome is Outcome.REFUTED and res.detail.findings[0].run_ref == "d" * 64 and res.detail.runs == (r,)


def test_test_node_in_a_shallow_clone_is_evaluated_normally():
    facts = FakeFacts(tree={"t.py": blob(B1)}, blobs={B1: b"test:test_a"}, shallow=True)
    assert run([Anchor("01", "test_node", test_node="t.py::test_a")], facts).outcome is Outcome.VALID


@pytest.mark.parametrize("kind,reason", [("config_key", Reason.NO_REPO_EVIDENCE), ("external", Reason.NO_REPO_EVIDENCE),
                                         ("telepathy", Reason.UNSUPPORTED_KIND)])
def test_evidence_free_and_unknown_kinds_fail_closed(kind, reason):
    (f,) = run([Anchor("01", kind, value="x")], FakeFacts()).detail.findings
    assert (f.verdict, f.reason) == (Verdict.UNRESOLVED, reason)


def test_a_claim_with_no_anchors_is_unverifiable():
    res = run([], FakeFacts())
    assert res.outcome is Outcome.UNVERIFIABLE and res.detail.findings[0].reason is Reason.NO_ANCHORS


# ---- R3: ranking ---------------------------------------------------------------

def F(verdict, i="01"):
    return v.AnchorFinding(i, "path_blob", verdict)


@pytest.mark.parametrize("verdicts,want", [
    ([Verdict.GONE, Verdict.DRIFT], Outcome.GONE),
    ([Verdict.DRIFT, Verdict.UNRESOLVED], Outcome.STALE),
    ([Verdict.REFUTED, Verdict.DRIFT], Outcome.REFUTED),
    ([Verdict.UNRESOLVED, Verdict.MATCH], Outcome.UNVERIFIABLE),
    ([Verdict.MATCH, Verdict.RESOLVED, Verdict.PASSED, Verdict.CONTEXT], Outcome.VALID),
    ([], Outcome.UNVERIFIABLE),
])
def test_ranking_examples(verdicts, want):
    assert v.rank_outcome([F(x, f"{i:02d}") for i, x in enumerate(verdicts)]) is want


@given(st.lists(st.sampled_from(list(Verdict))), st.randoms(use_true_random=False))
def test_property_3_ranking_is_total_and_order_independent(verdicts, rnd):
    fs = [F(x, f"{i:02d}") for i, x in enumerate(verdicts)]
    want = v.rank_outcome(fs)
    rnd.shuffle(fs)
    assert v.rank_outcome(fs) is want and want in set(Outcome)


@st.composite
def anchor_sets(draw):
    n = draw(st.integers(0, 6))
    anchors, tree, objects, blobs = [], {}, set(), {}
    for i in range(n):
        kind = draw(st.sampled_from(["path_blob", "symbol_span", "test_node", "config_key", "external"]))
        path = draw(st.sampled_from(["a.py", "b.py"]))
        if kind == "path_blob":
            anchors.append(Anchor(f"{i:02d}", kind, path, blob_sha=draw(st.sampled_from([B1, B2]))))
        elif kind == "symbol_span":
            anchors.append(Anchor(f"{i:02d}", kind, path, "f", span_sha=draw(st.sampled_from([S1, S2]))))
        elif kind == "test_node":
            anchors.append(Anchor(f"{i:02d}", kind, test_node=f"{path}::" + draw(st.sampled_from(["t", "gone"]))))
        else:
            anchors.append(Anchor(f"{i:02d}", kind, value="x"))
    for path in ("a.py", "b.py"):
        state = draw(st.sampled_from(["absent", "B1", "B2", "unreadable"]))
        if state in ("B1", "B2"):
            sha = B1 if state == "B1" else B2
            tree[path] = blob(sha)
            blobs[sha] = ("sym:f=" + draw(st.sampled_from([S1, S2])) + "\ntest:t").encode()
    objects = set(draw(st.lists(st.sampled_from([B1, B2]), unique=True)))
    unreadable = {p for p in ("a.py", "b.py") if p not in tree and draw(st.booleans())}
    return anchors, FakeFacts(tree, objects, blobs, draw(st.booleans()), unreadable)


@given(anchor_sets(), st.randoms(use_true_random=False))
def test_property_3_anchor_order_cannot_change_the_result(case, rnd):
    anchors, facts = case
    want = run(anchors, facts)
    shuffled = list(anchors)
    rnd.shuffle(shuffled)
    got = run(shuffled, facts)
    assert got.outcome is want.outcome and got.detail == want.detail


@given(anchor_sets())
def test_property_7_one_unresolved_anchor_withholds_valid(case):
    anchors, facts = case
    res = run(anchors, facts)
    verdicts = {f.verdict for f in res.detail.findings}
    if Verdict.UNRESOLVED in verdicts or not anchors:
        assert res.outcome is not Outcome.VALID
    if res.outcome is Outcome.VALID:
        assert verdicts <= v.NEUTRAL and anchors


@given(anchor_sets())
def test_v5_stored_detail_ranks_back_to_its_outcome(case):
    anchors, facts = case
    res = run(anchors, facts)
    back = v.CheckDetail.from_json(json.loads(json.dumps(res.detail.to_json(res.outcome))), res.outcome)
    assert v.rank_outcome(back.findings) is res.outcome and back == res.detail


def test_decisive_lists_the_findings_that_produced_the_outcome():
    facts = FakeFacts(tree={"a.py": blob(B2), "b.py": blob(B1)}, objects={B1})
    anchors = [Anchor("01", "path_blob", "a.py", blob_sha=B1), Anchor("02", "path_blob", "b.py", blob_sha=B1),
               Anchor("03", "external", value="x")]
    res = run(anchors, facts)
    assert res.outcome is Outcome.STALE and res.detail.decisive == ("01",)


# ---- R4: fail closed -----------------------------------------------------------

def test_an_unexpected_exception_propagates_and_is_never_a_verdict():
    class Broken(FakeFacts):
        def tree_entry(self, path):
            raise KeyError("bug")

    with pytest.raises(KeyError):
        run([Anchor("01", "path_blob", "a.py", blob_sha=B1)], Broken())


# Handlers that neither raise nor build a finding, and why each cannot reach a neutral verdict.
ALLOWED_HANDLERS = {
    "parse_junit": "returns None, which classify_pytest maps to TEST_NO_REPORT (UNRESOLVED)",
    "run_pytest": "sets started/timed_out, which classify_pytest maps to TEST_INTERPRETER/TEST_TIMEOUT (UNRESOLVED)",
    "_kill_group": "the process group is already gone; no verdict is involved",
    "_prefetch": "skips prefetching an unreadable path; evaluation re-reads it and gets TREE_UNREADABLE (UNRESOLVED)",
}


def test_every_except_block_re_raises_or_produces_unresolved():
    tree = ast.parse(SRC.read_text())
    seen_allowed = set()
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(fn):
            if not isinstance(node, ast.ExceptHandler):
                continue
            body = ast.unparse(node)
            for bad in ("Verdict.MATCH", "Verdict.RESOLVED", "Verdict.PASSED"):
                assert bad not in body, (fn.name, body)
            if "raise" in body or "UNRESOLVED" in body or "_unresolved" in body or "Reason." in body or "return fu" in body:
                continue
            assert fn.name in ALLOWED_HANDLERS, (fn.name, body)
            seen_allowed.add(fn.name)
    assert seen_allowed == set(ALLOWED_HANDLERS)


# ---- R6: the precedence rule ---------------------------------------------------

def span_and_blob(blob_now, span_now, blob_recorded=B1):
    src = ("sym:f=" + span_now).encode()
    facts = FakeFacts(tree={"a.py": blob(blob_now)}, objects={B1}, blobs={blob_now: src})
    anchors = [Anchor("01", "path_blob", "a.py", blob_sha=blob_recorded), Anchor("02", "symbol_span", "a.py", "f", span_sha=S1)]
    return run(anchors, facts), facts


def test_neighbour_edit_with_span_holds_is_valid_and_keeps_blob_context():
    res, facts = span_and_blob(B2, S1)
    blob_f = res.detail.findings[0]
    assert res.outcome is Outcome.VALID
    assert (blob_f.verdict, blob_f.reason, blob_f.recorded, blob_f.current, blob_f.demoted_by) == \
        (Verdict.CONTEXT, Reason.SPAN_DECIDES, B1, B2, "02")
    assert facts.first_calls == []           # a demoted blob costs no rev-list


def test_cited_function_edit_is_stale_and_the_span_decides():
    res, _ = span_and_blob(B2, S2)
    assert res.outcome is Outcome.STALE and res.detail.decisive == ("02",)


def test_same_neighbour_edit_makes_a_blob_only_claim_stale():
    facts = FakeFacts(tree={"a.py": blob(B2)}, objects={B1})
    assert run([Anchor("01", "path_blob", "a.py", blob_sha=B1)], facts).outcome is Outcome.STALE


def test_a_missing_span_is_unverifiable_even_when_the_blob_matches():
    facts = FakeFacts(tree={"a.py": blob(B1)}, objects={B1}, blobs={B1: b"nothing"})
    anchors = [Anchor("01", "path_blob", "a.py", blob_sha=B1), Anchor("02", "symbol_span", "a.py", "f", span_sha=S1)]
    assert run(anchors, facts).outcome is Outcome.UNVERIFIABLE


def test_precedence_only_demotes_blob_drift_on_the_same_path():
    findings = (v.AnchorFinding("01", "path_blob", Verdict.GONE, path="a.py"),
                v.AnchorFinding("02", "path_blob", Verdict.DRIFT, path="b.py"),
                v.AnchorFinding("03", "path_blob", Verdict.UNRESOLVED, path="a.py"))
    anchors = [Anchor("09", "symbol_span", "a.py", "f", span_sha=S1)]
    assert v.apply_precedence(findings, anchors) == findings


# ---- R18.1: imports ------------------------------------------------------------

def test_only_stdlib_and_relative_imports_and_nothing_random_or_networked():
    tree = ast.parse(SRC.read_text())
    banned = {"random", "secrets", "uuid", "urllib", "http", "socket", "requests"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                top = a.name.split(".")[0]
                assert top in sys.stdlib_module_names and top not in banned, top
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            top = (node.module or "").split(".")[0]
            assert top in sys.stdlib_module_names and top not in banned, top
