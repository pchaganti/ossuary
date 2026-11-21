"""Trace store task 5: checks, evidence and tickets (R7.4 to R7.6, R8.2, R8.3, R9, R15; S3, S6)."""
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from hypothesis import given, strategies as st

from backend import trace_store as ts
from backend.trace_store import PreparedAnchor, PreparedClaim

ROOT = Path(__file__).resolve().parent.parent
H1, H2 = "1" * 40, "2" * 40


@pytest.fixture
def conn(tmp_path):
    c = ts.open_store(tmp_path / "data")
    yield c
    c.close()


def make(conn, obj="O", anchors=None, subject="S"):
    anchors = anchors if anchors is not None else (PreparedAnchor("path_blob", path="a.py", blob_sha="a" * 40),)
    with ts.write_txn(conn) as tx:
        return tx.insert_claim(PreparedClaim(repo_id="r", subject=subject, predicate="uses", object=obj, author_agent="x",
                                             commit_sha="a" * 40, anchors=anchors)).claim_id


def count(conn, table):
    return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def docket(conn, cid):
    return dict(conn.execute("SELECT * FROM dockets WHERE claim_id = ?", (cid,)).fetchone())


# ---- R9: checks ----------------------------------------------------------------

def test_a_new_check_appends_one_row_and_refreshes_the_docket_together(conn):
    cid = make(conn)
    with ts.write_txn(conn) as tx:
        rec, created = tx.insert_check(cid, head_at_check=H1, outcome="VALID", detail={"b": 1, "a": [2]})
    assert created and rec.reran_tests == 0 and rec.detail == '{"a":[2],"b":1}'
    d = docket(conn, cid)
    assert (d["state"], d["check_id"], d["since"]) == ("VALID", rec.check_id, rec.checked_at)
    assert count(conn, "checks") == 1


def test_s3_repeating_an_identity_returns_the_first_row_and_writes_nothing(conn):
    cid = make(conn)
    with ts.write_txn(conn) as tx:
        first, _ = tx.insert_check(cid, head_at_check=H1, outcome="VALID")
    seals = count(conn, "ledger_seals")
    with ts.write_txn(conn) as tx:
        again, created = tx.insert_check(cid, head_at_check=H1, outcome="STALE", detail={"x": 1})
    assert not created and again == first
    assert (count(conn, "checks"), count(conn, "ledger_seals"), docket(conn, cid)["state"]) == (1, seals, "VALID")


def test_a_different_mode_or_head_appends(conn):
    cid = make(conn)
    with ts.write_txn(conn) as tx:
        tx.insert_check(cid, head_at_check=H1, outcome="VALID")
        _, a = tx.insert_check(cid, head_at_check=H1, outcome="REFUTED", reran_tests=True)
        _, b = tx.insert_check(cid, head_at_check=H2, outcome="STALE")
    assert a and b and count(conn, "checks") == 3
    assert docket(conn, cid)["state"] == "STALE"


def test_a_plain_check_appended_after_a_deep_one_leaves_the_deep_one_speaking(conn):
    cid = make(conn)
    with ts.write_txn(conn) as tx:
        deep, _ = tx.insert_check(cid, head_at_check=H1, outcome="REFUTED", reran_tests=True)
    with ts.write_txn(conn) as tx:
        plain, created = tx.insert_check(cid, head_at_check=H1, outcome="VALID")
    d = docket(conn, cid)
    assert created and ts.get_latest_check(conn, cid) == plain
    assert (d["state"], d["check_id"], d["since"]) == ("REFUTED", deep.check_id, deep.checked_at)


def test_rebuild_heals_a_docket_row_written_under_the_old_rule(conn):
    cid = make(conn)
    with ts.write_txn(conn) as tx:
        deep, _ = tx.insert_check(cid, head_at_check=H1, outcome="REFUTED", reran_tests=True)
        plain, _ = tx.insert_check(cid, head_at_check=H1, outcome="VALID")
    conn.execute("UPDATE dockets SET state = 'VALID', check_id = ?, since = ? WHERE claim_id = ?",
                 (plain.check_id, plain.checked_at, cid))          # what the latest-check rule wrote
    assert not ts.verify_integrity(conn, deep=True).ok
    ts.rebuild_dockets(conn)
    assert (docket(conn, cid)["state"], docket(conn, cid)["check_id"]) == ("REFUTED", deep.check_id)
    assert ts.verify_integrity(conn, deep=True).ok


@given(st.sampled_from(["CONTRADICTED", "SUPERSEDED", "QUARANTINED", "valid", "", "MAYBE"]))
def test_only_the_five_outcomes_are_accepted(tmp_path_factory, outcome):
    c = ts.open_store(tmp_path_factory.mktemp("o") / "d")
    cid = make(c)
    with pytest.raises(ts.InvalidCheck):
        with ts.write_txn(c) as tx:
            tx.insert_check(cid, head_at_check=H1, outcome=outcome)
    assert count(c, "checks") == 0
    c.close()


def test_unknown_claim_bad_head_bad_detail_bad_time(conn):
    cid = make(conn)
    cases = [
        (ts.UnknownClaim, dict(claim_id="01NOPE0000000000000000000", head_at_check=H1, outcome="VALID")),
        (ts.InvalidCheck, dict(claim_id=cid, head_at_check="HEAD", outcome="VALID")),
        (ts.InvalidCheck, dict(claim_id=cid, head_at_check=H1, outcome="VALID", detail=[1, 2])),
        (ts.InvalidCheck, dict(claim_id=cid, head_at_check=H1, outcome="VALID", detail={"x": object()})),
        (ValueError, dict(claim_id=cid, head_at_check=H1, outcome="VALID", checked_at="yesterday")),
    ]
    for exc, kw in cases:
        with pytest.raises(exc):
            with ts.write_txn(conn) as tx:
                tx.insert_check(kw.pop("claim_id"), **kw)
    assert count(conn, "checks") == 0


def test_check_ids_increase_per_claim_even_if_the_clock_is_behind(conn, monkeypatch):
    cid = make(conn)
    future = "7ZZZZZZZZZ" + "0" * 16
    conn.execute("INSERT INTO checks(check_id, claim_id, checked_at, head_at_check, outcome) VALUES (?, ?, ?, ?, 'STALE')",
                 (future, cid, "2026-01-01T00:00:00.000Z", H1))
    with ts.write_txn(conn) as tx:
        rec, _ = tx.insert_check(cid, head_at_check=H2, outcome="VALID")
    assert rec.check_id > future and docket(conn, cid)["check_id"] == rec.check_id


def test_two_processes_checking_the_same_identity_leave_one_row(tmp_path):
    data = tmp_path / "data"
    c = ts.open_store(data)
    cid = make(c)
    code = (f"import sys; sys.path.insert(0, {str(ROOT)!r}); from backend import trace_store as ts\n"
            "c = ts.open_store(sys.argv[1])\n"
            "with ts.write_txn(c) as tx:\n"
            "    rec, created = tx.insert_check(sys.argv[2], head_at_check='1'*40, outcome=sys.argv[3])\n"
            "print(rec.check_id, rec.outcome, created)\n")
    procs = [subprocess.Popen([sys.executable, "-c", code, str(data), cid, o], stdout=subprocess.PIPE, text=True)
             for o in ("VALID", "STALE")]
    outs = [p.communicate(timeout=60)[0].split() for p in procs]
    assert count(c, "checks") == 1
    assert outs[0][:2] == outs[1][:2]
    assert sorted(o[2] for o in outs) == ["False", "True"]


# ---- R8.2, R8.3: quarantine ----------------------------------------------------

def test_a_quarantined_claim_cannot_be_checked(conn):
    cid = make(conn, anchors=(PreparedAnchor("external", value="v"),))
    with pytest.raises(ts.QuarantinedClaim):
        with ts.write_txn(conn) as tx:
            tx.insert_check(cid, head_at_check=H1, outcome="UNVERIFIABLE")
    assert count(conn, "checks") == 0 and docket(conn, cid)["state"] == "QUARANTINED"


# ---- contradiction through live refresh (R10.7, R10.9, R10.10) -----------------

def test_live_refresh_marks_and_clears_a_contradiction(conn):
    a, b = make(conn, "V1"), make(conn, "V2")
    with ts.write_txn(conn) as tx:
        tx.insert_check(a, head_at_check=H1, outcome="VALID")
    assert docket(conn, a)["state"] == "VALID"
    with ts.write_txn(conn) as tx:
        tx.insert_check(b, head_at_check=H1, outcome="VALID")
    assert (docket(conn, a)["state"], docket(conn, b)["state"]) == ("CONTRADICTED", "CONTRADICTED")
    with ts.write_txn(conn) as tx:
        tx.insert_check(b, head_at_check=H2, outcome="STALE")
    assert (docket(conn, a)["state"], docket(conn, b)["state"]) == ("VALID", "STALE")


def test_refresh_touches_only_the_affected_group(conn):
    a, other = make(conn, "V1"), make(conn, "Z", subject="Unrelated")
    conn.execute("UPDATE dockets SET since = 'sentinel' WHERE claim_id = ?", (other,))
    with ts.write_txn(conn) as tx:
        tx.insert_check(a, head_at_check=H1, outcome="VALID")
    assert docket(conn, other)["since"] == "sentinel"


# ---- R7.4 to R7.6: evidence ----------------------------------------------------

def test_evidence_commits_with_the_check_that_created_it(conn):
    cid = make(conn)
    with ts.write_txn(conn) as tx:
        tx.insert_check(cid, head_at_check=H1, outcome="REFUTED", reran_tests=True)
        ev = tx.insert_evidence(cid, kind="test_run", cmd="python -m pytest -- t.py::t", exit_code=1, passed=0, failed=1,
                                output_digest="f" * 64)
    assert ev.captured_at and count(conn, "evidence") == 1


def test_evidence_without_a_created_check_is_refused(conn):
    cid = make(conn)
    with pytest.raises(ts.EvidenceWithoutCheck):
        with ts.write_txn(conn) as tx:
            tx.insert_evidence(cid, kind="test_run")
    with ts.write_txn(conn) as tx:
        tx.insert_check(cid, head_at_check=H1, outcome="VALID")
    with pytest.raises(ts.EvidenceWithoutCheck):
        with ts.write_txn(conn) as tx:
            _, created = tx.insert_check(cid, head_at_check=H1, outcome="VALID")
            assert not created
            tx.insert_evidence(cid, kind="test_run")
    assert count(conn, "evidence") == 0


def test_rolled_back_evidence_takes_its_check_with_it(conn):
    cid = make(conn)
    with pytest.raises(RuntimeError):
        with ts.write_txn(conn) as tx:
            tx.insert_check(cid, head_at_check=H1, outcome="REFUTED", reran_tests=True)
            tx.insert_evidence(cid, kind="test_run", exit_code=1)
            raise RuntimeError("interrupted")
    assert (count(conn, "checks"), count(conn, "evidence")) == (0, 0)
    assert docket(conn, cid)["state"] == "UNVERIFIABLE"


# ---- R15: tickets (S6) ---------------------------------------------------------

def test_path_hash_is_sha256_of_the_normalised_path():
    import hashlib
    assert ts.path_hash("./a.py") == ts.path_hash("a.py") == hashlib.sha256(b"a.py").hexdigest()
    assert ts.path_hash("src\\x.py") == ts.path_hash("src/x.py")


@given(st.lists(st.sampled_from(["a.py", "./a.py", "src/b.py", "src//b.py"]), min_size=1, max_size=12))
def test_s6_one_row_per_path_hash_after_any_number_of_upserts(tmp_path_factory, paths):
    c = ts.open_store(tmp_path_factory.mktemp("t") / "d")
    cid = make(c)
    for i, p in enumerate(paths):
        ts.upsert_ticket(c, ts.path_hash(p), cid, f"{i % 10}" * 40, f"2026-01-01T00:00:{i:02d}.000Z")
    rows = c.execute("SELECT * FROM tickets").fetchall()
    assert len(rows) == len({ts.path_hash(p) for p in paths})
    last = {ts.path_hash(p): i for i, p in enumerate(paths)}
    for r in rows:
        assert r["commit_sha"] == f"{last[r['path_hash']] % 10}" * 40
    c.close()


def test_ticket_for_unknown_claim_fails_and_tickets_are_not_sealed(conn):
    with pytest.raises(sqlite3.IntegrityError):
        ts.upsert_ticket(conn, ts.path_hash("a.py"), "01NOPE0000000000000000000", H1, "2026-01-01T00:00:00.000Z")
    cid = make(conn)
    seals = count(conn, "ledger_seals")
    ts.upsert_ticket(conn, ts.path_hash("a.py"), cid, H1, "2026-01-01T00:00:00.000Z")
    assert count(conn, "ledger_seals") == seals and count(conn, "tickets") == 1
