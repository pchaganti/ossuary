"""Recall task 1: tokenizer, scoring, the candidate query (R2; RP1)."""
import ast
import json
import sys
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

from backend import recall as rc
from backend import trace_store as ts
from backend.trace_store import PreparedAnchor, PreparedClaim

SRC = Path(rc.__file__)


@pytest.fixture
def conn(tmp_path):
    c = ts.open_store(tmp_path / "d")
    yield c
    c.close()


def add(conn, subject="S", obj="O", paths=("a.py",), symbol=None, node=None, scope=(), kinds=None, repo="r"):
    anchors = [PreparedAnchor("path_blob", path=p, blob_sha="a" * 40) for p in paths]
    if symbol:
        anchors.append(PreparedAnchor("symbol_span", path=paths[0] if paths else "x.py", symbol=symbol, span_sha="b" * 64))
    if node:
        anchors.append(PreparedAnchor("test_node", test_node=node))
    if kinds == "quarantined":
        anchors = [PreparedAnchor("external", value="v")]
    with ts.write_txn(conn) as tx:
        return tx.insert_claim(PreparedClaim(repo_id=repo, subject=subject, predicate="uses", object=obj, author_agent="t",
                                             commit_sha="c" * 40, anchors=tuple(anchors), scope_paths=tuple(scope))).claim_id


# ---- tokenising (R2.1) ---------------------------------------------------------

@pytest.mark.parametrize("query,want", [
    ("payments service", ["payments", "service"]),
    ("PaymentService.provider", ["payment", "service", "provider"]),
    ("What is the retry policy for the V2 client?", ["retry", "policy", "client"]),
    ("PaymentProviderV2", ["payment", "provider"]),
    ("src/payments/service.py", ["src", "payments", "service", "py"]),
    ("a b c d", []),
    ("café naïve", ["caf", "na", "ve"]),
    ("one two three four five six seven eight nine ten", ["one", "two", "three", "four", "five", "six", "seven", "eight"]),
    ("service SERVICE Service", ["service"]),
])
def test_terms(query, want):
    assert rc.terms(query) == want


def test_term_folding_matches_sqlite_lower():
    import sqlite3
    c = sqlite3.connect(":memory:")
    for word in ("PaymentService", "ÉCOLE", "Straße", "İstanbul"):
        assert rc.lc(word) == c.execute("SELECT lower(?)", (word,)).fetchone()[0]


# ---- the examples of R2.4 ------------------------------------------------------

def test_a_path_query_finds_a_claim_by_its_anchor_path(conn):
    cid = add(conn, subject="Billing.total", obj="Decimal", paths=("src/payments/service.py",))
    add(conn, subject="Auth.login", obj="Session", paths=("src/auth/login.py",))
    got = {m.claim_id: m.score for m in rc.match(conn, "r", rc.terms("payments service"))}
    assert set(got) == {cid} and got[cid] == 6


def test_a_camel_case_query_finds_the_subject(conn):
    cid = add(conn, subject="PaymentService.provider", obj="PaymentProviderV1", paths=("src/p.py",))
    (m,) = rc.match(conn, "r", rc.terms("PaymentService"))
    assert m.claim_id == cid and m.score == 8


def test_weights_prefer_subject_and_symbol_over_path_and_predicate(conn):
    subj = add(conn, subject="Refund", paths=("x.py",))
    path = add(conn, subject="Other", paths=("src/refund.py",))
    node = add(conn, subject="Third", paths=("y.py",), node="tests/test_refund.py::t")
    scores = {m.claim_id: m.score for m in rc.match(conn, "r", ["refund"])}
    assert scores == {subj: 4, path: 3, node: 2}
    assert [m.claim_id for m in rc.order_matches(rc.match(conn, "r", ["refund"]))] == [subj, path, node]


def test_matching_is_repository_scoped_and_includes_quarantined_for_counting(conn):
    add(conn, subject="Pay", repo="other")
    q = add(conn, subject="Pay", kinds="quarantined")
    (m,) = rc.match(conn, "r", ["pay"])
    assert m.claim_id == q and m.view.state == "QUARANTINED"


def test_an_empty_term_list_is_an_invalid_query(conn):
    with pytest.raises(rc.InvalidQuery):
        rc.match(conn, "r", [])


# ---- scope (R2.5) --------------------------------------------------------------

@pytest.mark.parametrize("stored,requested,want", [
    (("src/payments",), ("src/payments",), True),
    (("src/payments",), ("src",), True),
    (("src",), ("src/payments/service.py",), True),
    (("src/pay",), ("src/payments",), False),
    ((), ("src",), False),
    (("src",), (), True),
])
def test_scope_rule(stored, requested, want):
    assert rc.scope_passes(stored, requested) is want


def test_scope_filter_in_sql(conn):
    inside = add(conn, subject="Pay", scope=("src/payments",))
    add(conn, subject="Pay", scope=("src/pay",))
    add(conn, subject="Pay")
    assert [m.claim_id for m in rc.match(conn, "r", ["pay"], ("src/payments/service.py",))] == [inside]


def test_scope_paths_are_normalised_and_bounded(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    assert rc.check_scope(root, ["./src//a", "src/a/"]) == ("src/a",)
    with pytest.raises(rc.InvalidQuery):
        rc.check_scope(root, ["../x"])
    with pytest.raises(rc.InvalidQuery):
        rc.check_scope(root, [f"p{i}" for i in range(21)])
    for bad in (7, 4.5, {"src/a"}, object()):
        with pytest.raises(rc.InvalidQuery):
            rc.check_scope(root, bad)


# ---- RP1, RP2 ------------------------------------------------------------------

WORDS = ["pay", "ment", "service", "provider", "auth", "token", "Order", "cart", "v2"]


@settings(max_examples=40)
@given(st.lists(st.tuples(st.sampled_from(WORDS), st.sampled_from(WORDS), st.sampled_from(WORDS),
                          st.lists(st.sampled_from(["src/pay", "src/auth", "lib"]), max_size=2)), max_size=10),
       st.lists(st.sampled_from(WORDS + ["src", "py", "zzz"]), min_size=1, max_size=3),
       st.lists(st.sampled_from(["src", "src/pay", "lib/x"]), max_size=1))
def test_rp1_sql_prefilter_equals_the_reference_matcher(tmp_path_factory, corpus, query_words, scope):
    c = ts.open_store(tmp_path_factory.mktemp("rp1") / "d")
    for s, o, p, sc in corpus:
        add(c, subject=f"{s.title()}{o.title()}.x", obj=o, paths=(f"src/{p}/{s}.py",), symbol=f"{p}_{o}", scope=sc)
    t = rc.terms(" ".join(query_words)) or ["zz"]
    sql = sorted((m.claim_id, m.score) for m in rc.match(c, "r", t, tuple(scope)))
    ref = sorted((m.claim_id, m.score) for m in rc.reference_match(c, "r", t, tuple(scope)))
    assert sql == ref
    assert all(s > 0 for _, s in sql)
    c.close()


def test_rp2_the_same_store_and_query_give_the_same_candidates_in_the_same_order(conn):
    for i in range(12):
        add(conn, subject=f"Pay{i % 3}", obj=str(i))
    a = [m.claim_id for m in rc.order_matches(rc.match(conn, "r", ["pay"]))]
    b = [m.claim_id for m in rc.order_matches(rc.match(conn, "r", ["pay"]))]
    assert a == b and a == sorted(a, reverse=True)


def test_fts5_is_reported_and_nothing_depends_on_it():
    report = rc.fts5_report()
    print("fts5 report:", report)
    assert set(report) == {"sqlite", "fts5", "trigram"}
    assert "fts5" not in SRC.read_text().split("def fts5_report")[0]


def test_recall_imports_only_stdlib_and_its_siblings():
    tree = ast.parse(SRC.read_text())
    banned = {"random", "secrets", "uuid", "urllib", "http", "socket", "requests"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                assert a.name.split(".")[0] in sys.stdlib_module_names and a.name not in banned
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            assert (node.module or "").split(".")[0] in sys.stdlib_module_names
