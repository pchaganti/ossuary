"""The nightly sweep and its script entry point (prompt 04 tests 11 to 17)."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from backend import sweep, trace_store as ts, validity as v
from backend.trace_store import AnchorInput as A
from tests.gitrepo import GitRepo
from tests.hostfakes import blob, record, world

ROOT = Path(__file__).resolve().parent.parent
PASSING = "def test_pay():\n    assert True\n"
FAILING = "def test_pay():\n    assert False\n"


@pytest.fixture
def env(tmp_path):
    repo = GitRepo(tmp_path / "repo")
    repo.commit({"src/a.py": "a = 1\n", "src/b.py": "b = 1\n", "src/c.py": "c = 1\n", "tests/test_pay.py": PASSING})
    data = world(tmp_path, repo)
    return repo, data


def rows(data, sql, params=()):
    c = ts.open_store(data)
    try:
        return [tuple(r) for r in c.execute(sql, params)]
    finally:
        c.close()


def checks_at(data, cid, head):
    return rows(data, "SELECT reran_tests FROM checks WHERE claim_id = ? AND head_at_check = ? ORDER BY check_id", (cid, head))


def go(data, repo):
    return sweep.run_sweep(ts.store_path(data), repo.path, data)


def test_a_second_repository_is_checked_in_its_own_tree(env, tmp_path):
    """repoPath names the first repository. A belief about the second must not be measured against it."""
    repo, data = env
    mine = record(data, repo, "A.value", "1", [blob("src/a.py")])
    other = GitRepo(tmp_path / "other")
    other.commit({"src/a.py": "a = 1\n"})
    theirs = record(data, other, "A.value", "1", [blob("src/a.py")])
    repo.commit({"src/a.py": "a = 2\n"})          # drift in the configured repository only
    s = go(data, repo)
    assert s["errors"] == {} and s["checked"] == 2
    assert s["heads"][os.path.realpath(str(other.path))] == other.head()
    conn = ts.open_store(data)
    try:
        assert ts.get_docket(conn, mine).state == "STALE"
        assert ts.get_docket(conn, theirs).state == "VALID", "the second repository did not change"
    finally:
        conn.close()


# ---- 11, 12 --------------------------------------------------------------------

def test_11_every_live_claim_is_checked_at_head_once_and_lifecycle_claims_are_skipped(env):
    repo, data = env
    live = record(data, repo, "A.value", "1", [blob("src/a.py")])
    old = record(data, repo, "B.value", "1", [blob("src/b.py")])
    record(data, repo, "B.value", "2", [blob("src/b.py")], supersedes=old)
    q = record(data, repo, "Q.value", "k", [A("config_key", value="k=1")])
    repo.commit({"notes.txt": "moves HEAD\n"})
    s = go(data, repo)
    head = repo.head()
    assert s["head"] == head and s["checked"] == 2 and s["deep_checked"] == 0 and s["errors"] == {}
    assert checks_at(data, live, head) == [(0,)]
    assert checks_at(data, old, head) == [] and checks_at(data, q, head) == []
    summary = json.loads((data / sweep.SUMMARY_FILE).read_text())
    assert summary == s and summary["started_at"] <= summary["finished_at"]


def test_12_a_file_edit_reads_stale_and_a_second_run_appends_no_check_row(env):
    repo, data = env
    cid = record(data, repo, "A.value", "1", [blob("src/a.py")])
    repo.commit({"src/a.py": "a = 2\n"})
    go(data, repo)
    assert ts.get_docket(ts.open_store(data), cid).state == "STALE"
    n = rows(data, "SELECT count(*) FROM checks")[0][0]
    go(data, repo)
    assert rows(data, "SELECT count(*) FROM checks")[0][0] == n


# ---- 13 ------------------------------------------------------------------------

def test_13_a_deep_check_runs_only_for_a_claim_whose_test_file_changed(env, monkeypatch):
    repo, data = env
    changed = record(data, repo, "Suite.pay", "green", [A("test_node", test_node="tests/test_pay.py::test_pay")])
    repo.commit({"tests/test_other.py": "def test_o():\n    assert True\n"})
    untouched = record(data, repo, "Suite.other", "green", [A("test_node", test_node="tests/test_other.py::test_o")])
    blob_only = record(data, repo, "A.value", "1", [blob("src/a.py")])
    repo.commit({"tests/test_pay.py": PASSING + "\n# touched\n"})
    ran = []
    real = v.run_pytest

    def spy(repo_, node, **kw):
        ran.append(node)
        return real(repo_, node, **kw)

    monkeypatch.setattr(v, "run_pytest", spy)
    s = go(data, repo)
    assert ran == ["tests/test_pay.py::test_pay"] and s["deep_checked"] == 1
    head = repo.head()
    assert checks_at(data, changed, head) == [(0,), (1,)]
    assert checks_at(data, untouched, head) == [(0,)] and checks_at(data, blob_only, head) == [(0,)]


# ---- 14 ------------------------------------------------------------------------

def test_14_a_newly_refuted_claim_gets_exactly_one_lesson_and_a_second_run_writes_none(env):
    repo, data = env
    cid = record(data, repo, "Suite.pay", "green", [A("test_node", test_node="tests/test_pay.py::test_pay")])
    repo.commit({"tests/test_pay.py": FAILING}, message="Break test_pay")
    s1 = go(data, repo)
    assert s1["died"] == [cid] and s1["lessons_written"] == [cid]
    s2 = go(data, repo)
    assert s2["died"] == [] and s2["lessons_written"] == []
    lines = [json.loads(x) for x in (data / sweep.LESSONS_FILE).read_text().splitlines()]
    assert [(l["kind"], l["claim_id"]) for l in lines] == [("lesson", cid)] and cid in lines[0]["rule"]


def test_14_a_newly_contradicted_pair_gets_one_lesson_each(env):
    repo, data = env
    a = record(data, repo, "Money.currency", "USD", [blob("src/a.py")])
    b = record(data, repo, "Money.currency", "EUR", [blob("src/b.py")])
    repo.commit({"src/b.py": "b = 2\n"})
    go(data, repo)                                                    # b goes STALE: the contradiction dissolves
    repo.commit({"src/b.py": "b = 1\n"})                              # b is restored: both VALID, so CONTRADICTED
    s = go(data, repo)
    assert s["died"] == sorted([a, b]) and sorted(s["lessons_written"]) == sorted([a, b])
    assert go(data, repo)["lessons_written"] == []
    assert [json.loads(x)["claim_id"] for x in (data / sweep.LESSONS_FILE).read_text().splitlines()] == s["lessons_written"]


# ---- 15 ------------------------------------------------------------------------

def test_15_one_claim_that_raises_is_recorded_and_does_not_stop_the_others(env, monkeypatch):
    repo, data = env
    good = record(data, repo, "A.value", "1", [blob("src/a.py")])
    bad = record(data, repo, "C.value", "1", [blob("src/c.py")])
    repo.commit({"src/a.py": "a = 2\n", "src/c.py": "c = 2\n"})
    real_claim, real_many = v.check_claim, v.check_many

    def many(conn, repo_, ids, *a, **k):          # the batch fails; check_claim's own one-id call still works
        if len(ids) > 1:
            raise v.GitError("batch failed")
        return real_many(conn, repo_, ids, *a, **k)

    def one(conn, repo_, cid, *a, **k):
        if cid == bad:
            raise v.GitError("cannot read c.py")
        return real_claim(conn, repo_, cid, *a, **k)

    monkeypatch.setattr(v, "check_many", many)
    monkeypatch.setattr(v, "check_claim", one)
    s = go(data, repo)
    assert list(s["errors"]) == [bad] and "cannot read c.py" in s["errors"][bad] and s["checked"] == 1
    assert ts.get_docket(ts.open_store(data), good).state == "STALE"


def test_15_an_unreadable_head_checks_nothing_and_writes_no_check_row(env, tmp_path):
    repo, data = env
    record(data, repo, "A.value", "1", [blob("src/a.py")])
    n = rows(data, "SELECT count(*) FROM checks")[0][0]
    empty = GitRepo(tmp_path / "unborn")
    with pytest.raises(sweep.SweepError, match="HEAD"):
        sweep.run_sweep(ts.store_path(data), empty.path, data)
    with pytest.raises(sweep.SweepError):
        sweep.run_sweep(ts.store_path(data), tmp_path / "no-such-repo", data)
    assert rows(data, "SELECT count(*) FROM checks")[0][0] == n
    assert not (data / sweep.SUMMARY_FILE).exists()


# ---- 16: the script entry point ------------------------------------------------

STUB = """
import importlib.util, sys, types
mod = types.ModuleType("kiro_crew.cron_script")
class Report(Exception): pass
class Skip(Exception): pass
mod.Report, mod.Skip = Report, Skip
pkg = types.ModuleType("kiro_crew"); pkg.cron_script = mod
sys.modules["kiro_crew"], sys.modules["kiro_crew.cron_script"] = pkg, mod
spec = importlib.util.spec_from_file_location("_cron_script", sys.argv[1])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
try:
    m.run(types.SimpleNamespace(job=types.SimpleNamespace(id="j1", message="")))
    print("RETURNED")
except Report as exc:
    print("REPORT", exc)
except Skip:
    print("SKIP")
"""


def app_copy(tmp_path):
    app = tmp_path / "app"
    shutil.copytree(ROOT / "backend", app / "backend", ignore=shutil.ignore_patterns("__pycache__"))
    (app / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "nightly_sweep.py", app / "scripts" / "nightly_sweep.py")
    (app / "data").mkdir()
    return app


def run_script(app):
    p = subprocess.run([sys.executable, "-c", STUB, str(app / "scripts" / "nightly_sweep.py")], cwd="/tmp",
                       env={"PATH": os.environ["PATH"]}, capture_output=True, text=True, timeout=120)
    return p.returncode, p.stdout.strip(), p.stderr


def test_16_the_script_finds_its_config_from_file_and_reports_only_a_death(tmp_path):
    app = app_copy(tmp_path)
    assert run_script(app)[1] == "SKIP"                               # no config.json: an unconfigured install
    (app / "data" / "config.json").write_text(json.dumps({"repoPath": ""}))
    assert run_script(app)[1] == "SKIP"
    repo = GitRepo(tmp_path / "repo")
    repo.commit({"src/a.py": "a = 1\n", "tests/test_pay.py": PASSING})
    (app / "data" / "config.json").write_text(json.dumps({"repoPath": str(repo.path)}))
    ts.open_store(app / "data").close()
    record(app / "data", repo, "A.value", "1", [blob("src/a.py")])
    code, out, err = run_script(app)
    assert (code, out) == (0, "RETURNED"), err                       # a quiet night sends nothing
    cid = record(app / "data", repo, "Suite.pay", "green", [A("test_node", test_node="tests/test_pay.py::test_pay")])
    repo.commit({"tests/test_pay.py": FAILING})
    code, out, err = run_script(app)
    assert code == 0 and out.startswith("REPORT Ossuary nightly sweep") and cid in out, err
    assert (app / "data" / sweep.SUMMARY_FILE).exists()


def test_16_an_unreadable_head_makes_run_raise(tmp_path):
    app = app_copy(tmp_path)
    (app / "data" / "config.json").write_text(json.dumps({"repoPath": str(tmp_path / "missing")}))
    code, out, err = run_script(app)
    assert code != 0 and "SweepError" in err and out == ""


def test_16_no_kiro_crew_in_backend_sweep():
    assert "kiro_crew" not in (ROOT / "backend" / "sweep.py").read_text()
    script = (ROOT / "scripts" / "nightly_sweep.py").read_text()
    assert script.count("from kiro_crew.cron_script import Report, Skip") == 1


# ---- 17 ------------------------------------------------------------------------

def test_17_the_sweep_and_a_recheck_on_one_claim_together_leave_one_row_per_mode(env, monkeypatch):
    repo, data = env
    cid = record(data, repo, "Suite.pay", "green", [A("test_node", test_node="tests/test_pay.py::test_pay")])
    repo.commit({"tests/test_pay.py": PASSING + "\n# touched\n"})

    def slow_pass(repo_, node, **kw):
        time.sleep(0.3)
        return v.Verdict.PASSED, None, v.TestRun(node, ("python",), 0, 1, 0, 0, 0, 300, False, "a" * 64, 1, "ok")

    monkeypatch.setattr(v, "run_pytest", slow_pass)
    done, errors = [], []

    def run(fn):
        try:
            done.append(fn())
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(lambda: go(data, repo),)),
               threading.Thread(target=run, args=(lambda: sweep.revalidate_claim(data, repo.path, cid, True),))]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    assert errors == [] and len(done) == 2
    head = repo.head()
    modes = [m for (m,) in checks_at(data, cid, head)]
    assert sorted(modes) == [0, 1]                                    # one plain row, one deep row, no duplicate
    assert rows(data, "SELECT count(*) FROM evidence WHERE claim_id = ?", (cid,))[0][0] == 1
