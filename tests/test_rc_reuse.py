"""Recall reuses the deepest check at HEAD, and a plain check never vouches for a changed test (recall R3.6, R3.14, R3.15)."""
import pytest

from backend import recall as rc
from backend import trace_store as ts
from backend import validity as v
from backend.trace_store import AnchorInput as A, ClaimInput
from backend.validity import Verdict
from tests.gitrepo import GitRepo

TEST = "tests/test_pay.py"
PASSING = "def test_pay():\n    assert True\n"
FAILING = "def test_pay():\n    assert False\n"


@pytest.fixture
def world(tmp_path):
    repo = GitRepo(tmp_path / "repo")
    conn = ts.open_store(tmp_path / "data")
    repo.commit({"src/pay.py": "x = 1\n", TEST: PASSING})
    cid = ts.record_claim(conn, repo.path, ClaimInput("r", "Payments.test", "passes", "green", "archivist",
                                                      anchors=(A("path_blob", path="src/pay.py"),
                                                               A("test_node", test_node=f"{TEST}::test_pay"))),
                          checker=v.checker_for(repo.path)).claim_id
    yield conn, repo, cid
    conn.close()


def refuting(repo_, node, **kw):
    return Verdict.REFUTED, None, v.TestRun(node, ("python",), 1, 0, 1, 0, 0, 2, False, "f" * 64, 4, "assert False")


def passing(repo_, node, **kw):
    return Verdict.PASSED, None, v.TestRun(node, ("python",), 0, 1, 0, 0, 0, 2, False, "a" * 64, 4, "1 passed")


def recall(conn, repo):
    return rc.recall_claims(conn, repo.path, "r", "payments")


def tickets(conn):
    return conn.execute("SELECT count(*) FROM tickets").fetchone()[0]


def test_a_plain_check_on_top_of_a_deep_refuted_one_leaves_every_reader_on_refuted(world):
    """The defect: deep REFUTED at HEAD, then a plain check at the same HEAD. The deep check keeps speaking."""
    conn, repo, cid = world
    repo.commit({TEST: FAILING}, message="Break the test")
    assert v.check_claim(conn, repo.path, cid, rerun_tests=True, pytest_runner=refuting).outcome is v.Outcome.REFUTED
    plain = v.check_claim(conn, repo.path, cid)                 # what a plain validate_claim at the same HEAD does
    assert plain.created and ts.get_docket(conn, cid).state == "REFUTED"     # the docket, as the UI and sweep read it
    j = recall(conn, repo)
    assert [(h["claim_id"], h["state"]) for h in j["history"]] == [(cid, "REFUTED")] and j["current"] == []
    assert tickets(conn) == 0 and not rc.gate_decision(conn, repo.path, "src/pay.py", repo.head()).allow


def test_the_guard_refuses_a_docket_row_written_before_the_rebuild(world):
    conn, repo, cid = world
    repo.commit({TEST: FAILING}, message="Break the test")
    v.check_claim(conn, repo.path, cid, rerun_tests=True, pytest_runner=refuting)
    plain = v.check_claim(conn, repo.path, cid).record
    conn.execute("UPDATE dockets SET state = 'VALID', check_id = ?, since = ? WHERE claim_id = ?",
                 (plain.check_id, plain.checked_at, cid))          # the row the latest-check rule used to write
    j = recall(conn, repo)
    assert j["current"] == [] and j["completeness"]["unvalidated"] == [{"claim_id": cid, "error": "DOCKET_NOT_DEEPEST"}]
    ts.rebuild_dockets(conn)
    assert [h["state"] for h in recall(conn, repo)["history"]] == ["REFUTED"]


def test_a_plain_check_does_not_vouch_for_a_test_file_changed_since_the_recorded_commit(world):
    conn, repo, cid = world
    repo.commit({TEST: FAILING}, message="Break the test")
    j = recall(conn, repo)                                      # recall makes a plain check; it resolves, so it reads VALID
    assert ts.get_docket(conn, cid).state == "VALID" and not ts.get_latest_check(conn, cid).reran_tests
    assert j["current"] == [] and tickets(conn) == 0
    assert j["completeness"]["unvalidated"] == [{"claim_id": cid, "error": "TEST_CHANGED_NOT_RERUN"}]
    assert j["completeness"]["complete"] is False and j["completeness"]["empty"] == "NONE_VALIDATED"


def test_a_plain_check_still_serves_when_the_test_file_is_unchanged(world):
    conn, repo, cid = world
    repo.commit({"src/other.py": "unrelated\n"})
    j = recall(conn, repo)
    assert [c["claim_id"] for c in j["current"]] == [cid] and tickets(conn) == 1


def test_a_deep_check_at_head_vouches_for_a_changed_test_and_is_reused(world):
    conn, repo, cid = world
    repo.commit({TEST: PASSING + "\n# reworded\n"}, message="Touch the test")
    v.check_claim(conn, repo.path, cid, rerun_tests=True, pytest_runner=passing)
    before = len(ts.list_checks(conn, cid))
    j = recall(conn, repo)
    assert [c["claim_id"] for c in j["current"]] == [cid]
    assert len(ts.list_checks(conn, cid)) == before             # reused, no plain check appended beside it


def test_a_deep_refuted_check_at_head_is_served_as_refuted(world):
    conn, repo, cid = world
    repo.commit({TEST: FAILING}, message="Break the test")
    v.check_claim(conn, repo.path, cid, rerun_tests=True, pytest_runner=refuting)
    j = recall(conn, repo)
    assert [(h["claim_id"], h["state"]) for h in j["history"]] == [(cid, "REFUTED")] and j["current"] == []
