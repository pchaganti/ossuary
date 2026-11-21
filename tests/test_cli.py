"""The kill-gate CLI: record, validate and recall from a terminal (recall-policy task 5)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.gitrepo import GitRepo

CLI = Path(__file__).resolve().parent.parent / "scripts" / "ossuary_cli.py"
SVC = "class PaymentService:\n    def resolve(self):\n        return 'v1'\n\n    def other(self):\n        return 0\n"


@pytest.fixture
def env(tmp_path):
    repo = GitRepo(tmp_path / "repo")
    repo.commit({"src/payments/service.py": SVC, "tests/test_pay.py": "def test_pay():\n    assert True\n"})
    data = tmp_path / "data"
    return repo, data


def run(env, *args, config=False):
    repo, data = env
    base = [sys.executable, str(CLI), "--data-dir", str(data)]
    if not config:
        base += ["--repo", str(repo.path)]
    p = subprocess.run(base + list(args), capture_output=True, text=True, timeout=120)
    return p.returncode, (json.loads(p.stdout) if p.stdout.strip() else None), p.stderr


def record(env, *extra):
    return run(env, "record", "--subject", "PaymentService.provider", "--predicate", "uses", "--object", "PaymentProviderV1",
               *extra)


def test_record_prints_claim_id_and_state(env):
    code, out, err = record(env, "--anchor", "path_blob:src/payments/service.py",
                            "--anchor", "symbol_span:src/payments/service.py::PaymentService.resolve")
    assert code == 0, err
    assert set(out) == {"claim_id", "state"} and out["state"] == "VALID" and len(out["claim_id"]) == 26


def test_record_quarantines_an_evidence_free_claim(env):
    code, out, _ = record(env, "--anchor", "config_key:retries=3")
    assert (code, out["state"]) == (0, "QUARANTINED")


def test_validate_reports_drift_with_its_first_change(env):
    repo, _ = env
    _, out, _ = record(env, "--anchor", "path_blob:src/payments/service.py")
    cid = out["claim_id"]
    c1 = repo.commit({"src/payments/service.py": SVC.replace("'v1'", "'v2'")}, message="Switch to the v2 provider")
    code, got, err = run(env, "validate", cid)
    assert code == 0, err
    assert got["state"] == "STALE" and got["checked_at"].endswith("Z")
    (d,) = got["drift"]
    assert d["path"] == "src/payments/service.py" and d["first_change"]["commit"] == c1
    assert d["first_change"]["subject"] == "Switch to the v2 provider"


def test_validate_neighbour_edit_keeps_a_span_claim_valid(env):
    repo, _ = env
    _, out, _ = record(env, "--anchor", "path_blob:src/payments/service.py",
                       "--anchor", "symbol_span:src/payments/service.py::PaymentService.resolve")
    repo.commit({"src/payments/service.py": SVC.replace("return 0", "return 1")})
    code, got, _ = run(env, "validate", out["claim_id"])
    assert (code, got["state"], got["drift"]) == (0, "VALID", [])


def test_recall_returns_the_envelope_and_a_stale_claim_comes_back_labelled(env):
    repo, _ = env
    record(env, "--anchor", "path_blob:src/payments/service.py")
    code, j, err = run(env, "recall", "payments service")
    assert code == 0, err
    assert list(j) == ["head", "query", "current", "history", "contradictions", "completeness"]
    assert [c["claim_text"] for c in j["current"]] == ["PaymentService.provider uses PaymentProviderV1"]
    repo.commit({"src/payments/service.py": SVC.replace("'v1'", "'v2'")})
    _, j, _ = run(env, "recall", "payments service")
    assert j["current"] == [] and [h["state"] for h in j["history"]] == ["STALE"]
    assert "claim_text" not in j["history"][0]


def test_repo_path_from_config_json(env):
    repo, data = env
    data.mkdir(parents=True, exist_ok=True)
    (data / "config.json").write_text(json.dumps({"repoPath": str(repo.path)}))
    code, out, err = run(env, "record", "--subject", "S", "--predicate", "uses", "--object", "O",
                         "--anchor", "path_blob:src/payments/service.py", config=True)
    assert code == 0, err
    assert out["state"] == "VALID"


@pytest.mark.parametrize("args,error", [
    (["record", "--subject", " ", "--predicate", "uses", "--object", "O", "--anchor", "path_blob:src/payments/service.py"], "InvalidClaim"),
    (["record", "--subject", "S", "--predicate", "uses", "--object", "O", "--anchor", "path_blob:../outside.py"], "InvalidAnchorPath"),
    (["record", "--subject", "S", "--predicate", "uses", "--object", "O", "--anchor", "symbol_span:src/payments/service.py::Nope"], "AnchorNotFound"),
    (["validate", "01NOSUCHCLAIM0000000000000"], "UnknownClaim"),
    (["recall", "a b"], "InvalidQuery"),
])
def test_errors_are_json_on_stderr_with_exit_1(env, args, error):
    code, out, err = run(env, *args)
    assert code == 1 and out is None and json.loads(err)["error"] == error


def test_missing_config_is_reported(env):
    code, _, err = run(env, "recall", "payments", config=True)
    assert code == 1 and json.loads(err)["error"] == "RepoNotConfigured"
