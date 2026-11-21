"""Span first-change: a STALE span names the commit that changed the symbol, never a neighbour edit (validity R9.8 to R9.11)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from backend import recall as rc
from backend import trace_store as ts
from backend import validity as v
from backend.validity import Outcome, Reason
from tests.gitrepo import GitRepo
from tests.test_vd_validate import record

CLI = Path(__file__).resolve().parent.parent / "scripts" / "ossuary_cli.py"
SVC = 'class PaymentService:\n    def resolve(self):\n        return "v1"\n\n    def other(self):\n        return 0\n'
PATH = "src/payments/service.py"


def cli(data, *args):
    p = subprocess.run([sys.executable, str(CLI), "--data-dir", str(data), *args], capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def test_the_kill_gate_session_names_the_span_commit_not_the_neighbour_edit(tmp_path):
    """The exact sequence from the terminal session that exposed the defect."""
    repo = GitRepo(tmp_path / "repo")
    repo.commit({PATH: SVC}, message="Add PaymentService")
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.json").write_text(json.dumps({"repoPath": str(repo.path)}))
    rec = cli(data, "record", "--subject", "PaymentService.provider", "--predicate", "uses", "--object", "PaymentProviderV1",
              "--anchor", f"path_blob:{PATH}", "--anchor", f"symbol_span:{PATH}::PaymentService.resolve")
    assert rec["state"] == "VALID"
    neighbour = repo.commit({PATH: SVC.replace("return 0", "return 1")}, message="Tune other")
    after_neighbour = cli(data, "validate", rec["claim_id"])
    assert (after_neighbour["state"], after_neighbour["drift"]) == ("VALID", [])
    span = repo.commit({PATH: SVC.replace("return 0", "return 1").replace('"v1"', '"v2"')},
                       message="Switch resolve to the v2 provider")
    stale = cli(data, "validate", rec["claim_id"])
    assert stale["state"] == "STALE"
    (d,) = stale["drift"]
    assert (d["kind"], d["symbol"]) == ("symbol_span", "PaymentService.resolve")
    assert d["first_change"]["commit"] == span != neighbour
    assert d["first_change"]["subject"] == "Switch resolve to the v2 provider"
    summary = cli(data, "recall", "payments service")["history"][0]["reason"]["summary"]
    assert f"first change {span[:7]}" in summary and "Switch resolve to the v2 provider" in summary
    assert "Tune other" not in summary and neighbour[:7] not in summary


@pytest.fixture
def world(tmp_path):
    repo = GitRepo(tmp_path / "repo")
    conn = ts.open_store(tmp_path / "data")
    yield conn, repo
    conn.close()


def counting():
    calls = []

    def runner(argv, **kw):
        calls.append(argv[3])
        return v.subprocess_runner(argv, **kw)

    return calls, runner


def test_a_span_change_between_two_neighbour_edits_is_found_with_one_batch_read(world):
    conn, repo = world
    repo.commit({PATH: SVC})
    cid = record(conn, repo, [("symbol_span", PATH, "PaymentService.resolve")])
    repo.commit({PATH: SVC.replace("return 0", "return 1")}, message="neighbour 1")
    span = repo.commit({PATH: SVC.replace("return 0", "return 1").replace('"v1"', '"v2"')}, message="span")
    repo.commit({PATH: SVC.replace("return 0", "return 2").replace('"v1"', '"v2"')}, message="neighbour 2")
    calls, runner = counting()
    res = v.validate(conn, repo.path, cid, runner=runner)
    (f,) = res.detail.findings
    assert res.outcome is Outcome.STALE and f.first_change.commit == span and f.first_change.subject == "span"
    assert calls.count("rev-list") == 1 and calls.count("cat-file") == 3   # batch-check, HEAD blob, one candidate walk


def test_a_single_candidate_needs_no_extra_read(world):
    conn, repo = world
    repo.commit({PATH: SVC})
    cid = record(conn, repo, [("symbol_span", PATH, "PaymentService.resolve")])
    only = repo.commit({PATH: SVC.replace('"v1"', '"v2"')})
    calls, runner = counting()
    (f,) = v.validate(conn, repo.path, cid, runner=runner).detail.findings
    assert f.first_change.commit == only and calls.count("cat-file") == 2


def test_the_first_change_is_kept_when_the_span_later_reverts_and_changes_again(world):
    conn, repo = world
    repo.commit({PATH: SVC})
    cid = record(conn, repo, [("symbol_span", PATH, "PaymentService.resolve")])
    first = repo.commit({PATH: SVC.replace('"v1"', '"v2"')}, message="first")
    repo.commit({PATH: SVC}, message="revert")
    repo.commit({PATH: SVC.replace('"v1"', '"v3"')}, message="again")
    assert v.validate(conn, repo.path, cid).detail.findings[0].first_change.commit == first


def test_a_span_that_cannot_be_located_at_a_candidate_counts_as_changed(world):
    conn, repo = world
    repo.commit({PATH: SVC})
    cid = record(conn, repo, [("symbol_span", PATH, "PaymentService.resolve")])
    repo.commit({PATH: "x = 1\n"}, message="file rewritten")
    gone = repo.git("rev-parse", "HEAD")
    repo.commit({PATH: SVC.replace('"v1"', '"v9"')}, message="restored with a change")
    assert v.validate(conn, repo.path, cid).detail.findings[0].first_change.commit == gone


def test_the_blob_only_claim_still_names_the_first_commit_touching_the_path(world):
    conn, repo = world
    repo.commit({PATH: SVC})
    cid = record(conn, repo, [("path_blob", PATH)])
    neighbour = repo.commit({PATH: SVC.replace("return 0", "return 1")}, message="Tune other")
    repo.commit({PATH: SVC.replace("return 0", "return 1").replace('"v1"', '"v2"')})
    assert v.validate(conn, repo.path, cid).detail.findings[0].first_change.commit == neighbour


def test_a_missing_recorded_commit_leaves_the_span_first_change_unavailable(world):
    conn, repo = world
    repo.commit({PATH: SVC})
    with ts.write_txn(conn) as tx:
        cid = tx.insert_claim(ts.PreparedClaim(repo_id="r", subject="S", predicate="uses", object="O", author_agent="t",
                                               commit_sha="d" * 40, anchors=(ts.PreparedAnchor(
                                                   "symbol_span", path=PATH, symbol="PaymentService.resolve",
                                                   span_sha=v.span_sha_of(PATH, SVC, "PaymentService.resolve")),))).claim_id
    repo.commit({PATH: SVC.replace('"v1"', '"v2"')})
    (f,) = v.validate(conn, repo.path, cid).detail.findings
    assert f.first_change.commit is None and f.first_change.unavailable is Reason.RECORDED_COMMIT_MISSING
