"""Trace store task 7c: every named query has an index and a stated plan (R14)."""
import re

import pytest

from backend import trace_store as ts
from backend.trace_store import PreparedAnchor, PreparedClaim

# Query id -> (table, index that must appear). Q12 and Q16 carry their own expectations below.
EXPECTED = {
    "Q1": ("claims", "sqlite_autoindex_claims_1"),
    "Q2": ("anchors", "idx_anchors_claim"),
    "Q3": ("checks", "idx_checks_claim"),
    "Q4": ("checks", "idx_checks_claim"),
    "Q5": ("checks", "uq_checks_identity"),
    "Q6": ("dockets", "sqlite_autoindex_dockets_1"),
    "Q7": ("claims", "idx_claims_repo_claim"),
    "Q8": ("dockets", "idx_dockets_state"),
    "Q9": ("claims", "idx_claims_triple"),
    "Q10": ("claims", "idx_claims_supersedes"),
    "Q11": ("anchors", "idx_anchors_path"),
    "Q12": ("claims", None),
    "Q13": ("claims", "idx_claims_repo_claim"),
    "Q14": ("evidence", "idx_evidence_claim"),
    "Q15": ("tickets", "sqlite_autoindex_tickets_1"),
    "Q16": ("ledger_seals", "USING INTEGER PRIMARY KEY (rowid=?)"),
    "Q17": ("checks", "idx_checks_claim"),
}


@pytest.fixture(scope="module")
def conn(tmp_path_factory):
    return ts.open_store(tmp_path_factory.mktemp("plans") / "d")


def plan(conn, sql):
    sql = sql.format(marks="?,?")
    return [r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + sql, [None] * sql.count("?"))]


def test_every_registered_query_has_an_expected_plan():
    assert set(ts.QUERIES) == set(EXPECTED)


@pytest.mark.parametrize("qid", sorted(EXPECTED, key=lambda q: int(q[1:])))
def test_query_plan(conn, qid):
    table, index = EXPECTED[qid]
    lines = plan(conn, ts.QUERIES[qid])
    text = " | ".join(lines)
    print(qid, text)
    assert "TEMP B-TREE" not in text, text
    if qid == "Q12":
        # json_each cannot be indexed: narrow by repository, then a linear scan of each claim's array.
        assert re.search(r"SEARCH c USING (COVERING )?INDEX idx_claims_\w+ \(repo_id=\?", lines[0]), text
        assert "SCAN j VIRTUAL TABLE" in text
    else:
        assert index in text, text
        assert not re.search(r"\bSCAN (\w+ )?(" + table + r"|[a-z])\b(?! VIRTUAL)", text), text


def test_no_hot_path_statement_scans_claims_anchors_or_checks(tmp_path):
    """R14.3: only rebuild_dockets and verify_integrity may read whole tables."""
    c = ts.open_store(tmp_path / "d")
    traced = []
    c.set_trace_callback(traced.append)
    with ts.write_txn(c) as tx:
        a = tx.insert_claim(PreparedClaim(repo_id="r", subject="S", predicate="uses", object="A", author_agent="x",
                                          commit_sha="a" * 40, anchors=(PreparedAnchor("path_blob", path="a.py", blob_sha="a" * 40),)))
        b = tx.insert_claim(PreparedClaim(repo_id="r", subject="S", predicate="uses", object="B", author_agent="x",
                                          commit_sha="a" * 40, supersedes=a.claim_id,
                                          anchors=(PreparedAnchor("path_blob", path="a.py", blob_sha="a" * 40),)))
        tx.insert_check(b.claim_id, head_at_check="1" * 40, outcome="VALID")
        tx.upsert_ticket(ts.path_hash("a.py"), b.claim_id, "1" * 40, tx.now)
    for f, args in [(ts.get_claim, (a.claim_id,)), (ts.get_anchors, (a.claim_id,)), (ts.get_docket, (a.claim_id,)),
                    (ts.get_latest_check, (b.claim_id,)), (ts.list_checks, (b.claim_id,)), (ts.list_evidence, (b.claim_id,)),
                    (ts.list_claims, ("r",)), (ts.list_dockets, ("r",)), (ts.claims_anchored_at, ("r", "a.py")),
                    (ts.claims_scoped_to, ("r", "a.py")), (ts.get_ticket, (ts.path_hash("a.py"),)), (ts.claim_group, ("r", "S", "uses"))]:
        f(c, *args)
    c.set_trace_callback(None)
    selects = sorted({s for s in traced if s.lstrip().upper().startswith("SELECT")})
    assert selects
    for sql in selects:
        lines = [r[3] for r in c.execute("EXPLAIN QUERY PLAN " + sql)]
        bad = [l for l in lines if re.match(r"SCAN (claims|anchors|checks)\b", l)]
        assert not bad, (sql, lines)


def test_route_selects_are_indexed_or_registered_whole_table_readers(conn):
    """R14.3, exceptions dated November 22 and December 2: the three read-model listings may scan;
    every other SELECT literal in routes.py must use an index, and an unregistered scanner fails this test."""
    import ast
    from pathlib import Path
    from backend import routes as r
    tree = ast.parse(Path(r.__file__).read_text())
    selects = sorted({n.value for n in ast.walk(tree)
                      if isinstance(n, ast.Constant) and isinstance(n.value, str)
                      and re.search(r"(?i)\bselect\b", n.value)})
    assert len(selects) >= 3, selects
    for sql in selects:
        bad = [l for l in plan(conn, sql) if re.match(r"SCAN (claims|anchors|checks|dockets)\b", l)]
        if bad:
            assert sql in (r._CLAIMS_SCAN, r._DOCKETS_SCAN, r._REPOS_SCAN), (sql, bad)
