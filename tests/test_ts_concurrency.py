"""Trace store task 7b: concurrency (R13)."""
import subprocess
import sys
import time
from pathlib import Path

import pytest

from backend import trace_store as ts
from backend.trace_store import PreparedAnchor, PreparedClaim

ROOT = Path(__file__).resolve().parent.parent
N = 25

WRITER = f"""
import sys; sys.path.insert(0, {str(ROOT)!r})
from backend import trace_store as ts
c = ts.open_store(sys.argv[1])
for i in range({N}):
    p = ts.PreparedClaim(repo_id='r', subject=sys.argv[2] + str(i), predicate='uses', object='O', author_agent='w',
                         commit_sha='a' * 40, anchors=(ts.PreparedAnchor('path_blob', path='a.py', blob_sha='a' * 40),))
    with ts.write_txn(c) as tx:
        tx.insert_claim(p)
print('ok')
"""


def prepared(subject="S"):
    return PreparedClaim(repo_id="r", subject=subject, predicate="uses", object="O", author_agent="x", commit_sha="a" * 40,
                         anchors=(PreparedAnchor("path_blob", path="a.py", blob_sha="a" * 40),))


def test_two_processes_writing_different_claims_both_commit_with_a_contiguous_chain(tmp_path):
    data = tmp_path / "d"
    ts.open_store(data).close()
    procs = [subprocess.Popen([sys.executable, "-c", WRITER, str(data), name], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True) for name in ("A", "B")]
    outs = [p.communicate(timeout=120) for p in procs]
    assert [p.returncode for p in procs] == [0, 0], outs
    c = ts.open_store(data)
    assert c.execute("SELECT count(*) FROM claims").fetchone()[0] == 2 * N
    assert c.execute("SELECT count(*) FROM anchors").fetchone()[0] == 2 * N
    seqs = [r[0] for r in c.execute("SELECT seq FROM ledger_seals ORDER BY seq")]
    assert seqs == list(range(1, 4 * N + 1))
    assert ts.verify_integrity(c, deep=True).ok


def test_every_write_begins_immediate(tmp_path):
    c = ts.open_store(tmp_path / "d")
    seen = []
    c.set_trace_callback(seen.append)
    with ts.write_txn(c) as tx:
        cid = tx.insert_claim(prepared()).claim_id
    with ts.write_txn(c) as tx:
        tx.insert_check(cid, head_at_check="1" * 40, outcome="VALID")
    ts.upsert_ticket(c, ts.path_hash("a.py"), cid, "1" * 40, "2026-01-01T00:00:00.000Z")
    ts.rebuild_dockets(c)
    begins = [s for s in seen if s.startswith("BEGIN")]
    assert begins == ["BEGIN IMMEDIATE"] * 4
    first_write = next(i for i, s in enumerate(seen) if s.split()[0] in ("INSERT", "DELETE", "UPDATE"))
    assert seen[first_write - 1].startswith("SELECT") or "BEGIN IMMEDIATE" in seen[:first_write]


def test_a_writer_that_cannot_get_the_lock_raises_storebusy_and_writes_nothing(tmp_path):
    data = tmp_path / "d"
    holder = ts.open_store(data)
    holder.execute("BEGIN IMMEDIATE")
    c = ts.open_store(data, busy_timeout_ms=200)
    assert c.execute("PRAGMA busy_timeout").fetchone()[0] == 200
    t0 = time.monotonic()
    with pytest.raises(ts.StoreBusy):
        with ts.write_txn(c) as tx:
            tx.insert_claim(prepared())
    assert 0.15 < time.monotonic() - t0 < 3
    holder.execute("ROLLBACK")
    assert c.execute("SELECT count(*) FROM claims").fetchone()[0] == 0 and not c.in_transaction


def test_default_busy_timeout_is_5000(tmp_path):
    assert ts.open_store(tmp_path / "d").execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_a_reader_sees_the_last_committed_snapshot_while_a_writer_holds_the_lock(tmp_path):
    data = tmp_path / "d"
    w = ts.open_store(data)
    with ts.write_txn(w) as tx:
        first = tx.insert_claim(prepared("first")).claim_id
    r = ts.open_store(data, busy_timeout_ms=200)
    w.execute("BEGIN IMMEDIATE")
    tx = ts.WriteTx(w)
    tx.insert_claim(prepared("second"))
    t0 = time.monotonic()
    assert [c.claim_id for c in ts.list_claims(r, "r")] == [first]
    assert time.monotonic() - t0 < 0.15
    w.execute("COMMIT")
    assert len(ts.list_claims(r, "r")) == 2
