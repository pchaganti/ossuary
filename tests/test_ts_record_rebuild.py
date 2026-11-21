"""Trace store task 6: record_claim, rebuild_dockets, the read path (R10.11, R11, R12, R17; property 3)."""
import ast
import os
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

from backend import trace_store as ts
from backend.trace_store import AnchorInput as A, ClaimInput, PreparedAnchor, PreparedClaim

HEADS = ["1" * 40, "2" * 40, "3" * 40]


@pytest.fixture
def conn(tmp_path):
    c = ts.open_store(tmp_path / "data")
    yield c
    c.close()


def make(conn, obj="O", kinds=("path_blob",), subject="S", supersedes=None):
    anchors = tuple(PreparedAnchor("path_blob", path="a.py", blob_sha="a" * 40) if k == "path_blob" else
                    PreparedAnchor("test_node", test_node="t.py::t") if k == "test_node" else
                    PreparedAnchor("symbol_span", path="a.py", symbol="f", span_sha="b" * 64) if k == "symbol_span" else
                    PreparedAnchor(k, value="v") for k in kinds)
    with ts.write_txn(conn) as tx:
        return tx.insert_claim(PreparedClaim(repo_id="r", subject=subject, predicate="uses", object=obj, author_agent="x",
                                             commit_sha="a" * 40, anchors=anchors, supersedes=supersedes)).claim_id


def live_bytes(conn):
    return ts.serialize_dockets(ts.current_dockets(conn))


# ---- rebuild (R11, property 3) -------------------------------------------------

def test_rebuild_on_an_empty_store_and_on_a_store_with_no_checks(conn):
    assert ts.rebuild_dockets(conn).rows == 0 and live_bytes(conn) == b""
    for i in range(3):
        make(conn, f"O{i}")
    before = live_bytes(conn)
    ts.rebuild_dockets(conn)
    assert live_bytes(conn) == before and b'"state":"UNVERIFIABLE"' in before


def test_rebuild_restores_an_emptied_or_hand_edited_docket_and_leaves_tickets(conn):
    a = make(conn)
    with ts.write_txn(conn) as tx:
        tx.insert_check(a, head_at_check=HEADS[0], outcome="VALID")
    ts.upsert_ticket(conn, ts.path_hash("a.py"), a, HEADS[0], "2026-01-01T00:00:00.000Z")
    want = live_bytes(conn)
    conn.execute("UPDATE dockets SET state = 'STALE'")
    ts.rebuild_dockets(conn)
    assert live_bytes(conn) == want
    conn.execute("DELETE FROM dockets")
    r = ts.rebuild_dockets(conn)
    assert live_bytes(conn) == want and r.rows == 1
    assert conn.execute("SELECT count(*) FROM tickets").fetchone()[0] == 1


def test_a_failed_rebuild_leaves_the_previous_rows(conn):
    make(conn)
    want = live_bytes(conn)
    conn.execute("CREATE TEMP TRIGGER boom BEFORE INSERT ON main.dockets BEGIN SELECT RAISE(ABORT, 'boom'); END")
    with pytest.raises(Exception, match="boom"):
        ts.rebuild_dockets(conn)
    assert live_bytes(conn) == want


ops = st.lists(st.one_of(
    st.tuples(st.just("claim"), st.sampled_from(["A", "B"]), st.sampled_from(["S", "T"]),
              st.lists(st.sampled_from(ts.ANCHOR_KINDS), max_size=2, unique=True), st.booleans()),
    st.tuples(st.just("check"), st.integers(0, 20), st.sampled_from(ts.CHECK_OUTCOMES), st.integers(0, 2), st.booleans()),
), max_size=14)


@settings(max_examples=40)
@given(ops)
def test_property_3_live_dockets_equal_rebuilt_dockets_twice_in_a_row(tmp_path_factory, history):
    c = ts.open_store(tmp_path_factory.mktemp("p3") / "d")
    ids = []
    for op in history:
        if op[0] == "claim":
            _, obj, subj, kinds, supersede = op
            sup = ids[-1] if supersede and ids else None
            ids.append(make(c, obj, tuple(kinds), subj, sup))
        elif ids:
            _, i, outcome, h, rerun = op
            cid = ids[i % len(ids)]
            if ts.get_docket(c, cid).state == "QUARANTINED":
                continue
            with ts.write_txn(c) as tx:
                tx.insert_check(cid, head_at_check=HEADS[h], outcome=outcome, reran_tests=rerun)
    live = live_bytes(c)
    ts.rebuild_dockets(c)
    once = live_bytes(c)
    ts.rebuild_dockets(c)
    assert live == once == live_bytes(c)
    c.close()


# ---- record_claim (R12) --------------------------------------------------------

def committed(repo):
    repo.commit({"src/a.py": "x = 1\n"})


def recording_checker(outcome="VALID", calls=None):
    def checker(conn, claim_id):
        assert not conn.in_transaction
        (calls if calls is not None else []).append(claim_id)
        with ts.write_txn(conn) as tx:
            tx.insert_check(claim_id, head_at_check=ts.resolve_head(REPO[0]), outcome=outcome)
    return checker


REPO = [None]


def test_record_claim_runs_one_check_after_commit_and_reports_its_state(conn, repo):
    committed(repo)
    REPO[0] = repo.path
    calls = []
    res = ts.record_claim(conn, repo.path, ClaimInput("r", "Svc", "uses", "V1", "archivist", anchors=(A("path_blob", path="src/a.py"),)),
                          checker=recording_checker(calls=calls))
    assert calls == [res.claim_id] and res.state == "VALID" and res.check_id is not None
    assert [a.path for a in res.anchors] == ["src/a.py"]


def test_record_claim_requires_a_checker(conn, repo):
    committed(repo)
    with pytest.raises(TypeError):
        ts.record_claim(conn, repo.path, ClaimInput("r", "s", "p", "o", "a"))
    assert conn.execute("SELECT count(*) FROM claims").fetchone()[0] == 0


def test_quarantined_claim_is_not_checked(conn, repo):
    committed(repo)
    calls = []
    res = ts.record_claim(conn, repo.path, ClaimInput("r", "s", "p", "o", "a", anchors=(A("external", value="https://x"),)),
                          checker=recording_checker(calls=calls))
    assert res.state == "QUARANTINED" and calls == [] and res.check_id is None


def test_checker_failure_leaves_the_claim_recorded_as_unverifiable(conn, repo):
    committed(repo)

    def broken(conn, claim_id):
        raise RuntimeError("git exploded")

    with pytest.raises(ts.CheckerFailed) as info:
        ts.record_claim(conn, repo.path, ClaimInput("r", "s", "p", "o", "a", anchors=(A("path_blob", path="src/a.py"),)), checker=broken)
    d = ts.get_docket(conn, info.value.claim_id)
    assert (d.state, d.check_id) == ("UNVERIFIABLE", None)
    assert isinstance(info.value.cause, RuntimeError)


def test_checker_that_records_nothing_is_reported(conn, repo):
    committed(repo)
    with pytest.raises(ts.CheckNotRecorded):
        ts.record_claim(conn, repo.path, ClaimInput("r", "s", "p", "o", "a", anchors=(A("path_blob", path="src/a.py"),)),
                        checker=lambda c, cid: None)


def test_record_claim_never_reports_an_unchecked_claim_as_valid(conn, repo):
    committed(repo)
    seen = []

    def peek(conn, claim_id):
        seen.append(ts.get_docket(conn, claim_id).state)
        recording_checker()(conn, claim_id)

    REPO[0] = repo.path
    ts.record_claim(conn, repo.path, ClaimInput("r", "s", "p", "o", "a", anchors=(A("path_blob", path="src/a.py"),)), checker=peek)
    assert seen == ["UNVERIFIABLE"]


# ---- reads (R17) ---------------------------------------------------------------

def test_reads_return_frozen_records_none_and_empty_for_unknown(conn):
    assert ts.get_claim(conn, "nope") is None and ts.get_docket(conn, "nope") is None
    assert ts.get_latest_check(conn, "nope") is None and ts.get_ticket(conn, "0" * 64) is None
    assert ts.get_anchors(conn, "nope") == [] and ts.list_checks(conn, "nope") == [] and ts.list_evidence(conn, "nope") == []
    cid = make(conn)
    rec = ts.get_claim(conn, cid)
    with pytest.raises(Exception):
        rec.subject = "x"


def test_list_orders_and_path_reads(conn):
    a = make(conn, "A")
    b = make(conn, "B", subject="Other")
    with ts.write_txn(conn) as tx:
        tx.insert_check(a, head_at_check=HEADS[0], outcome="STALE")
        tx.insert_check(a, head_at_check=HEADS[1], outcome="VALID")
    assert [c.head_at_check for c in ts.list_checks(conn, a)] == HEADS[:2]
    assert ts.get_latest_check(conn, a).head_at_check == HEADS[1]
    assert [c.claim_id for c in ts.list_claims(conn, "r")] == [b, a]
    assert [c.claim_id for c in ts.list_claims(conn, "r", before=b)] == [a]
    assert {d.claim_id: d.state for d in ts.list_dockets(conn, "r")} == {a: "VALID", b: "UNVERIFIABLE"}
    assert [d.claim_id for d in ts.list_dockets(conn, "r", ["VALID"])] == [a]
    assert ts.claims_anchored_at(conn, "r", "./a.py") == sorted([a, b])
    assert [c.claim_id for c in ts.claim_group(conn, "r", "S", "uses")] == [a]


def test_scoped_and_anchored_reads_are_independent(conn):
    with ts.write_txn(conn) as tx:
        c = tx.insert_claim(PreparedClaim(repo_id="r", subject="s", predicate="p", object="o", author_agent="x",
                                          commit_sha="a" * 40, scope_paths=("src/pay",),
                                          anchors=(PreparedAnchor("path_blob", path="lib/z.py", blob_sha="a" * 40),))).claim_id
    assert ts.claims_scoped_to(conn, "r", "src/pay") == [c] and ts.claims_anchored_at(conn, "r", "src/pay") == []
    assert ts.claims_anchored_at(conn, "r", "lib/z.py") == [c] and ts.claims_scoped_to(conn, "r", "lib/z.py") == []


def test_no_read_function_starts_a_subprocess(conn, monkeypatch):
    cid = make(conn)
    monkeypatch.setenv("PATH", "")
    import subprocess

    def refuse(*a, **k):
        raise AssertionError("a read started a subprocess")

    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    for f, args in [(ts.get_claim, (cid,)), (ts.get_anchors, (cid,)), (ts.get_docket, (cid,)), (ts.get_latest_check, (cid,)),
                    (ts.list_checks, (cid,)), (ts.list_evidence, (cid,)), (ts.list_claims, ("r",)), (ts.list_dockets, ("r",)),
                    (ts.claims_anchored_at, ("r", "a.py")), (ts.claims_scoped_to, ("r", "a.py")),
                    (ts.get_ticket, ("0" * 64,)), (ts.claim_group, ("r", "S", "uses"))]:
        f(conn, *args)
    assert ts.get_anchors(conn, cid)[0].blob_sha == "a" * 40
