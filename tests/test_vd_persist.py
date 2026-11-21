"""Validity task 6: persistence and interruption (R14, R15, R16.6 to R16.8; V4)."""
import glob
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from backend import trace_store as ts
from backend import validity as v
from backend.trace_store import AnchorInput as A, ClaimInput
from backend.validity import Outcome, Verdict
from tests.test_vd_validate import record

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def conn(tmp_path):
    c = ts.open_store(tmp_path / "data")
    yield c
    c.close()


def counts(conn):
    return {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("checks", "evidence", "ledger_seals")}


def fake_pytest(verdict=Verdict.REFUTED):
    def run(repo, node, **kw):
        r = v.TestRun(node, tuple(v.pytest_argv("python", str(repo), node)), 1, 0, 1, 0, 0, 3, False, "d" * 64, 9, "assert")
        return verdict, None, r
    return run


# ---- R14: one row, owned by the store ------------------------------------------

def test_check_claim_writes_one_check_and_refreshes_the_docket(conn, repo):
    repo.commit({"a.py": "x\n"})
    cid = record(conn, repo, [("path_blob", "a.py")])
    o = v.check_claim(conn, repo.path, cid)
    assert o.created and o.persisted and o.record.head_at_check == repo.head() and o.outcome is Outcome.VALID
    assert ts.get_docket(conn, cid).check_id == o.record.check_id
    stored = v.CheckDetail.from_json(o.record.detail, o.record.outcome)
    assert stored == o.result.detail
    assert counts(conn)["evidence"] == 0


def test_a_repeat_at_the_same_head_and_mode_returns_the_row_and_runs_nothing(conn, repo):
    repo.commit({"a.py": "x\n"})
    cid = record(conn, repo, [("path_blob", "a.py")])
    first = v.check_claim(conn, repo.path, cid)
    calls = []

    def runner(argv, **kw):
        calls.append(argv[3])
        return v.subprocess_runner(argv, **kw)

    again = v.check_claim(conn, repo.path, cid, runner=runner)
    assert (again.created, again.result, again.record) == (False, None, first.record)
    assert [c for c in calls if c != "--version"] == ["rev-parse"]
    assert counts(conn)["checks"] == 1


def test_a_new_head_or_a_new_mode_appends(conn, repo):
    repo.commit({"tests/t.py": "def test_a():\n    pass\n"})
    cid = record(conn, repo, [("test_node", "tests/t.py::test_a")])
    v.check_claim(conn, repo.path, cid)
    deep = v.check_claim(conn, repo.path, cid, rerun_tests=True, pytest_runner=fake_pytest())
    repo.commit({"other.txt": "moved"})
    later = v.check_claim(conn, repo.path, cid)
    assert deep.created and later.created and counts(conn)["checks"] == 3
    assert deep.outcome is Outcome.REFUTED and later.outcome is Outcome.VALID


def test_a_deep_check_writes_test_run_evidence_in_the_same_transaction(conn, repo):
    repo.commit({"tests/t.py": "def test_a():\n    pass\n"})
    cid = record(conn, repo, [("test_node", "tests/t.py::test_a")])
    o = v.check_claim(conn, repo.path, cid, rerun_tests=True, pytest_runner=fake_pytest())
    (ev,) = ts.list_evidence(conn, cid)
    assert (ev.kind, ev.exit_code, ev.passed, ev.failed, ev.output_digest) == ("test_run", 1, 0, 1, "d" * 64)
    assert "-m pytest" in ev.cmd and ev.cmd.endswith("-- tests/t.py::test_a") and "{report}" in ev.cmd
    assert v.check_claim(conn, repo.path, cid, rerun_tests=True, pytest_runner=fake_pytest()).created is False
    assert len(ts.list_evidence(conn, cid)) == 1


def test_a_deep_check_with_no_resolving_test_writes_no_evidence(conn, repo):
    repo.commit({"a.py": "x\n"})
    cid = record(conn, repo, [("path_blob", "a.py")])
    assert v.check_claim(conn, repo.path, cid, rerun_tests=True, pytest_runner=fake_pytest()).created
    assert counts(conn)["evidence"] == 0


def test_the_loser_of_a_race_gets_the_winners_row_and_writes_no_evidence(conn, repo):
    """Two sessions both pass the identity read; the store's unique identity decides."""
    repo.commit({"tests/t.py": "def test_a():\n    pass\n"})
    cid = record(conn, repo, [("test_node", "tests/t.py::test_a")])
    head = repo.head()
    claims = {cid: ts.get_claim(conn, cid)}
    anchors = {cid: ts.get_anchors(conn, cid)}
    win = v._run_session(v.DeepSession(repo.path, pytest_runner=fake_pytest(Verdict.REFUTED)), [cid], claims, anchors, True)
    lose = v._run_session(v.DeepSession(repo.path, pytest_runner=fake_pytest(Verdict.PASSED)), [cid], claims, anchors, True)
    a = v._persist(conn, win, head=head, rerun_tests=True, quarantined=set())[cid]
    b = v._persist(conn, lose, head=head, rerun_tests=True, quarantined=set())[cid]
    assert a.created and not b.created and b.record == a.record and b.outcome is Outcome.REFUTED
    assert counts(conn)["checks"] == 1 and counts(conn)["evidence"] == 1


def test_two_processes_checking_the_same_claim_leave_one_row(tmp_path):
    from tests.gitrepo import GitRepo
    repo = GitRepo(tmp_path / "r")
    repo.commit({"a.py": "x\n"})
    data = tmp_path / "data"
    c = ts.open_store(data)
    cid = record(c, repo, [("path_blob", "a.py")])
    code = (f"import sys; sys.path.insert(0, {str(ROOT)!r})\n"
            "from backend import trace_store as ts, validity as v\n"
            "c = ts.open_store(sys.argv[1]); o = v.check_claim(c, sys.argv[2], sys.argv[3])\n"
            "print(o.record.check_id, o.created)\n")
    procs = [subprocess.Popen([sys.executable, "-c", code, str(data), str(repo.path), cid], stdout=subprocess.PIPE, text=True)
             for _ in range(2)]
    outs = [p.communicate(timeout=60)[0].split() for p in procs]
    assert outs[0][0] == outs[1][0] and counts(c)["checks"] == 1


def test_a_quarantined_claim_is_computed_but_never_persisted(conn, repo):
    repo.commit({"a.py": "x\n"})
    q = record(conn, repo, [("external",)])
    ok = record(conn, repo, [("path_blob", "a.py")], subject="T")
    got = {o.claim_id: o for o in v.check_many(conn, repo.path, [q, ok])}
    assert (got[q].persisted, got[q].record, got[q].result.outcome) == (False, None, Outcome.UNVERIFIABLE)
    assert got[ok].persisted and counts(conn)["checks"] == 1
    assert ts.get_docket(conn, q).state == "QUARANTINED"


def test_validate_writes_nothing(conn, repo):
    repo.commit({"a.py": "x\n"})
    cid = record(conn, repo, [("path_blob", "a.py")])
    before = counts(conn)
    v.validate(conn, repo.path, cid)
    v.validate_many(conn, repo.path, [cid])
    assert counts(conn) == before


def test_check_many_is_one_transaction(conn, repo, monkeypatch):
    repo.commit({"a.py": "x\n", "b.py": "y\n"})
    a = record(conn, repo, [("path_blob", "a.py")])
    b = record(conn, repo, [("path_blob", "b.py")], subject="T")
    real = ts.WriteTx.insert_check
    seen = []

    def boom(self, claim_id, **kw):
        seen.append(claim_id)
        if len(seen) == 2:
            raise RuntimeError("second insert fails")
        return real(self, claim_id, **kw)

    monkeypatch.setattr(ts.WriteTx, "insert_check", boom)
    with pytest.raises(RuntimeError):
        v.check_many(conn, repo.path, [a, b])
    assert counts(conn)["checks"] == 0


def test_store_busy_propagates_and_writes_nothing(tmp_path):
    from tests.gitrepo import GitRepo
    repo = GitRepo(tmp_path / "r")
    repo.commit({"a.py": "x\n"})
    data = tmp_path / "data"
    c = ts.open_store(data, busy_timeout_ms=200)
    cid = record(c, repo, [("path_blob", "a.py")])
    holder = ts.open_store(data)
    holder.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(ts.StoreBusy):
            v.check_claim(c, repo.path, cid)
    finally:
        holder.execute("ROLLBACK")
    assert counts(c)["checks"] == 0


def test_record_claim_with_checker_for_leaves_exactly_one_check(conn, repo):
    repo.commit({"src/a.py": "x\n"})
    res = ts.record_claim(conn, repo.path, ClaimInput("r", "Svc", "uses", "V1", "archivist", anchors=(A("path_blob", path="src/a.py"),)),
                          checker=v.checker_for(repo.path))
    assert res.state == "VALID" and counts(conn)["checks"] == 1
    assert ts.get_latest_check(conn, res.claim_id).head_at_check == repo.head()


# ---- R15: interruption (V4) ----------------------------------------------------

def _git_call_count(conn, repo, cid, rerun):
    n = [0]

    def runner(argv, **kw):
        n[0] += 1
        return v.subprocess_runner(argv, **kw)

    v.validate(conn, repo.path, cid, rerun, runner=runner, pytest_runner=fake_pytest())
    return n[0]


@pytest.mark.parametrize("rerun", [False, True])
def test_v4_a_keyboard_interrupt_at_any_git_call_leaves_no_row(conn, repo, rerun):
    repo.commit({"a.py": "x\n", "tests/t.py": "def test_a():\n    pass\n"})
    cid = record(conn, repo, [("path_blob", "a.py"), ("test_node", "tests/t.py::test_a")])
    repo.commit({"a.py": "changed\n"})
    total = _git_call_count(conn, repo, cid, rerun)
    before = counts(conn)
    for k in range(total):
        def runner(argv, _k=k, _n=[0], **kw):
            _n[0] += 1
            if _n[0] == _k + 1:
                raise KeyboardInterrupt
            return v.subprocess_runner(argv, **kw)
        with pytest.raises(KeyboardInterrupt):
            v.check_claim(conn, repo.path, cid, rerun, runner=runner, pytest_runner=fake_pytest())
        assert counts(conn) == before and not conn.in_transaction


def test_an_interrupt_inside_the_write_transaction_rolls_back(conn, repo, monkeypatch):
    repo.commit({"tests/t.py": "def test_a():\n    pass\n"})
    cid = record(conn, repo, [("test_node", "tests/t.py::test_a")])

    def interrupted(self, *a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(ts.WriteTx, "insert_evidence", interrupted)
    with pytest.raises(KeyboardInterrupt):
        v.check_claim(conn, repo.path, cid, rerun_tests=True, pytest_runner=fake_pytest())
    assert counts(conn)["checks"] == 0 and ts.get_docket(conn, cid).state == "UNVERIFIABLE"


def test_an_interrupted_real_test_run_leaves_no_temporary_files(conn, repo):
    repo.commit({"tests/t.py": "def test_a():\n    pass\n"})
    cid = record(conn, repo, [("test_node", "tests/t.py::test_a")])
    before = set(glob.glob(os.path.join(tempfile.gettempdir(), "ossuary-pytest-*")))

    def interrupt_after_run(repo_, node, **kw):
        v.run_pytest(repo_, node, **kw)
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        v.check_claim(conn, repo.path, cid, rerun_tests=True, pytest_runner=interrupt_after_run)
    assert set(glob.glob(os.path.join(tempfile.gettempdir(), "ossuary-pytest-*"))) == before
    assert counts(conn)["checks"] == 0


def test_a_process_killed_before_commit_leaves_no_row(tmp_path):
    from tests.gitrepo import GitRepo
    repo = GitRepo(tmp_path / "r")
    repo.commit({"a.py": "x\n"})
    data = tmp_path / "data"
    c = ts.open_store(data)
    cid = record(c, repo, [("path_blob", "a.py")])
    code = (f"import sys, os; sys.path.insert(0, {str(ROOT)!r})\n"
            "from backend import trace_store as ts, validity as v\n"
            "c = ts.open_store(sys.argv[1])\n"
            "real = ts.WriteTx.insert_check\n"
            "def die(self, *a, **k):\n    real(self, *a, **k); os._exit(9)\n"
            "ts.WriteTx.insert_check = die\n"
            "v.check_claim(c, sys.argv[2], sys.argv[3])\n")
    assert subprocess.run([sys.executable, "-c", code, str(data), str(repo.path), cid]).returncode == 9
    c2 = ts.open_store(data)
    assert counts(c2)["checks"] == 0 and ts.verify_integrity(c2, deep=True).ok
