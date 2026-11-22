"""Recall task 4: the gate decision and the deny message (R15, R16; RP4)."""
import subprocess
from datetime import datetime, timedelta, timezone

import pytest
from hypothesis import given, strategies as st

from backend import recall as rc
from backend import trace_store as ts
from backend import validity as v
from backend.trace_store import AnchorInput as A, ClaimInput
from tests.gitrepo import GitRepo

QUOTED = "BLOCKED: no recall for src/payments/service.py at b02c915 \u2014 call recall_claims first"
TAIL = " \u2014 call recall_claims first"


# ---- R16: the message ----------------------------------------------------------

def test_the_dossier_string_character_for_character():
    assert rc.deny_message("src/payments/service.py", "b02c915" + "0" * 33) == QUOTED
    assert "\u2014" in QUOTED and QUOTED.count("\u2014") == 1 and "--" not in QUOTED
    assert len(QUOTED) == 84


def test_fixed_part_sizes_and_the_path_budget():
    empty = rc.DENY_PREFIX + " at b02c915" + rc.DENY_SUFFIX
    assert (len(empty), len(empty.encode()), rc.PATH_BUDGET) == (61, 63, 137)


def check_budget(path, head="b02c915" + "0" * 33):
    m = rc.deny_message(path, head)
    assert len(m) <= 200 and len(m.encode("utf-8")) <= 200, (len(m), len(m.encode()))
    assert m.startswith("BLOCKED: no recall for ") and m.endswith(TAIL) and f" at {head[:7]} " in m
    return m


def seg_path(nbytes, name="service.py"):
    """'src/<one long directory>/<name>' of exactly nbytes UTF-8 bytes."""
    return "src/" + "d" * (nbytes - len("src/") - 1 - len(name)) + "/" + name


@pytest.mark.parametrize("n", [137, 138, 139])
def test_rp4_boundary_lengths(n):
    p = seg_path(n)
    assert len(p.encode()) == n
    m = check_budget(p)
    if n <= 137:
        assert m == f"BLOCKED: no recall for {p} at b02c915{TAIL}"
    else:
        shown = m[len("BLOCKED: no recall for "):m.index(" at b02c915")]
        assert shown.startswith(".../") and p.endswith(shown[3:]) and shown.endswith("/service.py")


def test_rp4_multibyte_path_of_137_bytes_is_shown_whole():
    p = "src/" + "é" * 61 + "/a.py"                 # 4 + 122 + 5 + 1 bytes
    p = p + "x" * (137 - len(p.encode()))
    assert len(p.encode()) == 137
    assert check_budget(p) == f"BLOCKED: no recall for {p} at b02c915{TAIL}"


def test_rp4_multibyte_path_over_budget_is_never_cut_inside_a_character():
    p = "src/" + "é" * 80 + "/" + "ü" * 30 + ".py"
    m = check_budget(p)
    m.encode("utf-8").decode("utf-8")
    assert "\ufffd" not in m


def test_rp4_a_file_name_longer_than_the_budget_keeps_its_end():
    name = "n" * 136 + ".py.x"                       # 141 bytes
    m = check_budget("src/" + name)
    shown = m[len("BLOCKED: no recall for "):m.index(" at b02c915")]
    assert shown.startswith("...n") and name.endswith(shown[3:]) and len(shown.encode()) == 137


def test_rp4_the_fixture_repositorys_longest_path(tmp_path):
    repo = GitRepo(tmp_path / "r")
    longest = "src/" + "/".join(["very_long_directory_name_segment"] * 4) + "/and_a_long_module_name_for_the_gate_test.py"
    assert len(longest) >= 160
    repo.commit({longest: "x\n", "short.py": "y\n"})
    paths = repo.git("ls-tree", "-r", "--name-only", "HEAD").split("\n")
    worst = max(paths, key=lambda p: len(p.encode()))
    m = check_budget(worst, repo.head())
    assert m.endswith(TAIL) and repo.head()[:7] in m


@given(st.text(alphabet=st.characters(blacklist_categories=("Cs",)), min_size=1, max_size=400))
def test_rp4_any_path_fits(path):
    check_budget(path)


def test_unknown_head_is_spelled_unknown():
    assert rc.deny_message("a.py", None) == f"BLOCKED: no recall for a.py at unknown{TAIL}"


# ---- R15: the decision ---------------------------------------------------------

@pytest.fixture
def world(tmp_path):
    repo = GitRepo(tmp_path / "repo")
    conn = ts.open_store(tmp_path / "data")
    repo.commit({"src/payments/service.py": "def f():\n    return 1\n", "other.py": "o\n"})
    cid = ts.record_claim(conn, repo.path, ClaimInput("r", "Payments.provider", "uses", "V1", "a",
                                                      anchors=(A("path_blob", path="src/payments/service.py"),)),
                          checker=v.checker_for(repo.path)).claim_id
    yield conn, repo, cid
    conn.close()


def gate(conn, repo, path="src/payments/service.py", head=None):
    return rc.gate_decision(conn, repo.path, path, head or repo.head())


def test_no_ticket_denies_with_the_sentence(world):
    conn, repo, _ = world
    d = gate(conn, repo)
    assert d == rc.GateDecision(False, f"BLOCKED: no recall for src/payments/service.py at {repo.head()[:7]}{TAIL}")


def test_a_valid_recall_allows_and_a_new_commit_denies(world):
    conn, repo, _ = world
    rc.recall_claims(conn, repo.path, "r", "payments")
    assert gate(conn, repo) == rc.GateDecision(True, None)
    assert gate(conn, repo, "./src//payments/service.py").allow
    repo.commit({"other.py": "moved\n"})
    assert not gate(conn, repo).allow                  # the ticket is at the old commit, however recent


def test_a_claim_that_stops_being_valid_at_the_same_head_denies(world):
    conn, repo, cid = world
    rc.recall_claims(conn, repo.path, "r", "payments")
    assert gate(conn, repo).allow
    ts.record_claim(conn, repo.path, ClaimInput("r", "Payments.provider", "uses", "V2", "a",
                                                anchors=(A("path_blob", path="other.py"),)), checker=v.checker_for(repo.path))
    assert ts.get_docket(conn, cid).state == "CONTRADICTED"
    assert not gate(conn, repo).allow


def test_a_docket_whose_check_is_at_another_commit_denies(world):
    conn, repo, cid = world
    rc.recall_claims(conn, repo.path, "r", "payments")
    head = repo.head()
    conn.execute("UPDATE tickets SET commit_sha = ?", ("9" * 40,))
    assert not rc.gate_decision(conn, repo.path, "src/payments/service.py", "9" * 40).allow
    conn.execute("UPDATE tickets SET commit_sha = ?", (head,))
    assert rc.gate_decision(conn, repo.path, "src/payments/service.py", head).allow


@pytest.mark.parametrize("path,head", [("src/payments/service.py", None), ("src/payments/service.py", ""),
                                       ("../etc/passwd", "x" * 40), ("/abs/path.py", "x" * 40), (None, "x" * 40), (5, "x" * 40)])
def test_bad_inputs_deny_and_never_raise(world, path, head):
    conn, repo, _ = world
    d = rc.gate_decision(conn, repo.path, path, head)
    assert d.allow is False and d.message.endswith(TAIL)


def test_a_store_error_denies(world, monkeypatch):
    conn, repo, _ = world
    rc.recall_claims(conn, repo.path, "r", "payments")

    def busy(*a, **k):
        raise ts.StoreBusy("locked")

    monkeypatch.setattr(ts, "get_ticket", busy)
    assert gate(conn, repo) == rc.GateDecision(False, rc.deny_message("src/payments/service.py", repo.head()))


def test_no_wall_clock_expiry(world, monkeypatch):
    conn, repo, _ = world
    rc.recall_claims(conn, repo.path, "r", "payments")
    real = datetime

    class Later(real):
        @classmethod
        def now(cls, tz=None):
            return real.now(tz) + timedelta(days=365)

    monkeypatch.setattr(ts, "datetime", Later)
    assert gate(conn, repo).allow


def test_the_gate_writes_nothing_and_starts_no_process(world, monkeypatch):
    conn, repo, _ = world
    rc.recall_claims(conn, repo.path, "r", "payments")
    head = repo.head()
    before = conn.total_changes

    def refuse(*a, **k):
        raise AssertionError("the gate started a process")

    monkeypatch.setattr(subprocess, "run", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    assert rc.gate_decision(conn, repo.path, "src/payments/service.py", head).allow
    assert conn.total_changes == before


def test_path_is_covered(world):
    conn, repo, _ = world
    assert rc.path_is_covered(conn, "r", "src/payments/service.py")
    assert not rc.path_is_covered(conn, "r", "other.py")
    ts.record_claim(conn, repo.path, ClaimInput("r", "Q", "uses", "k", "a", anchors=(A("config_key", value="v"),)),
                    checker=v.checker_for(repo.path))
    assert not rc.path_is_covered(conn, "r", "nowhere.py")


def test_a_lone_surrogate_in_the_path_denies_without_raising(tmp_path):
    bad = "a\ud800b.py"
    msg = rc.deny_message(bad, "b02c915" + "0" * 33)
    assert msg.startswith("BLOCKED: no recall for ") and msg.endswith(TAIL)
    msg.encode("utf-8")  # the message itself must be printable
    conn = ts.open_store(tmp_path / "data")
    try:
        decision = rc.gate_decision(conn, "/repo", bad, "b02c915" + "0" * 33)
    finally:
        conn.close()
    assert decision.allow is False
