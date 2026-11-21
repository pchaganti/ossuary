"""Trace store task 7a: the integrity self-check (R16; store property S7)."""
import pytest
from hypothesis import given, settings, strategies as st

from backend import trace_store as ts
from backend.trace_store import PreparedAnchor, PreparedClaim

H = "1" * 40


def populated(path):
    c = ts.open_store(path)
    ids = []
    for i, obj in enumerate(["A", "B", "C"]):
        with ts.write_txn(c) as tx:
            ids.append(tx.insert_claim(PreparedClaim(repo_id="r", subject=f"S{i}", predicate="uses", object=obj,
                                                     author_agent="x", commit_sha="a" * 40,
                                                     anchors=(PreparedAnchor("path_blob", path="a.py", blob_sha="a" * 40),))).claim_id)
    with ts.write_txn(c) as tx:
        tx.insert_check(ids[0], head_at_check=H, outcome="REFUTED", reran_tests=True)
        tx.insert_evidence(ids[0], kind="test_run", exit_code=1)
    return c, ids


def drop_triggers(c):
    for (name,) in c.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
        c.execute(f"DROP TRIGGER {name}")


def kinds(report):
    return {f.kind for f in report.findings}


def test_an_honest_store_verifies_shallow_and_deep(tmp_path):
    c, _ = populated(tmp_path / "d")
    assert ts.verify_integrity(c) == ts.IntegrityReport(True, ())
    assert ts.verify_integrity(c, deep=True).ok


@settings(max_examples=25)
@given(st.lists(st.tuples(st.sampled_from(["claim", "check"]), st.integers(0, 9), st.sampled_from(ts.CHECK_OUTCOMES)), max_size=10))
def test_s7_any_honest_history_verifies(tmp_path_factory, ops):
    c = ts.open_store(tmp_path_factory.mktemp("s7") / "d")
    ids = []
    for op, i, outcome in ops:
        if op == "claim" or not ids:
            with ts.write_txn(c) as tx:
                ids.append(tx.insert_claim(PreparedClaim(repo_id="r", subject="S", predicate="uses", object=str(i % 2),
                                                         author_agent="x", commit_sha="a" * 40,
                                                         anchors=(PreparedAnchor("test_node", test_node="t.py::t"),))).claim_id)
        else:
            with ts.write_txn(c) as tx:
                tx.insert_check(ids[i % len(ids)], head_at_check=str(i % 3) * 40, outcome=outcome)
    report = ts.verify_integrity(c, deep=True)
    assert report.ok, report.findings
    c.close()


def test_an_edited_row_is_a_digest_mismatch_naming_the_row(tmp_path):
    c, ids = populated(tmp_path / "d")
    drop_triggers(c)
    c.execute("UPDATE claims SET object = 'EDITED' WHERE claim_id = ?", (ids[1],))
    r = ts.verify_integrity(c)
    assert not r.ok
    assert ts.Finding("ROW_DIGEST_MISMATCH", "claims", ids[1], "row or seal differs from what was sealed") in r.findings


def test_a_deleted_row_is_missing(tmp_path):
    c, ids = populated(tmp_path / "d")
    drop_triggers(c)
    c.execute("DELETE FROM evidence")
    r = ts.verify_integrity(c)
    assert "ROW_MISSING" in kinds(r) and any(f.table == "evidence" for f in r.findings if f.kind == "ROW_MISSING")


def test_a_row_inserted_without_a_seal_is_unsealed(tmp_path):
    c, ids = populated(tmp_path / "d")
    c.execute("INSERT INTO checks(check_id, claim_id, checked_at, head_at_check, outcome) VALUES "
              "('01OUTOFBAND00000000000000', ?, '2026-01-01T00:00:00.000Z', ?, 'VALID')", (ids[2], "9" * 40))
    r = ts.verify_integrity(c)
    assert ts.Finding("UNSEALED_ROW", "checks", "01OUTOFBAND00000000000000", "row has no seal") in r.findings


def test_a_seal_edited_or_removed_from_the_middle_breaks_the_chain(tmp_path):
    c, _ = populated(tmp_path / "d")
    drop_triggers(c)
    c.execute("UPDATE ledger_seals SET digest = ? WHERE seq = 3", ("f" * 64,))
    assert "CHAIN_BREAK" in kinds(ts.verify_integrity(c))
    c2, _ = populated(tmp_path / "e")
    drop_triggers(c2)
    c2.execute("DELETE FROM ledger_seals WHERE seq = 2")
    r = ts.verify_integrity(c2)
    assert "CHAIN_BREAK" in kinds(r) and "UNSEALED_ROW" in kinds(r)


def test_dropped_trigger_index_or_added_column_is_schema_drift(tmp_path):
    c, _ = populated(tmp_path / "d")
    c.execute("DROP TRIGGER claims_no_update")
    assert ts.Finding("SCHEMA_DRIFT", None, "claims_no_update",
                      "trigger claims_no_update differs from a fresh build at version 1") in ts.verify_integrity(c).findings
    c2, _ = populated(tmp_path / "e")
    c2.execute("DROP INDEX idx_anchors_path")
    c2.execute("ALTER TABLE claims ADD COLUMN sneaky TEXT")
    names = {f.row_id for f in ts.verify_integrity(c2).findings if f.kind == "SCHEMA_DRIFT"}
    assert names == {"idx_anchors_path", "claims"}


def test_invariant_violations(tmp_path):
    c, ids = populated(tmp_path / "d")
    c.execute("DELETE FROM dockets WHERE claim_id = ?", (ids[2],))
    r = ts.verify_integrity(c)
    assert ts.Finding("INVARIANT_VIOLATION", "dockets", ids[2], "claim has no docket row") in r.findings


def test_docket_drift_is_reported_separately_and_only_when_deep(tmp_path):
    c, ids = populated(tmp_path / "d")
    c.execute("UPDATE dockets SET state = 'VALID' WHERE claim_id = ?", (ids[0],))
    assert ts.verify_integrity(c).ok
    deep = ts.verify_integrity(c, deep=True)
    assert kinds(deep) == {"DOCKET_DRIFT"}


def test_verify_takes_no_write_lock_and_writes_nothing(tmp_path):
    c, _ = populated(tmp_path / "d")
    holder = ts.open_store(tmp_path / "d")
    holder.execute("BEGIN IMMEDIATE")
    try:
        before = c.total_changes
        assert ts.verify_integrity(c, deep=True).ok
        assert c.total_changes == before
    finally:
        holder.execute("ROLLBACK")
