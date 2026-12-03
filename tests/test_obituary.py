"""The morning obituary (prompt 11): backend/obituary.py, the two routes, and the sweep step. Generated
repositories only; no gateway, no network, no model."""
import filecmp
import json
import os
import subprocess
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

import pytest

from backend import obituary, routes, sweep, trace_store as ts
from backend.trace_store import AnchorInput as A
from tests.gitrepo import GitRepo
from tests.hostfakes import Cron, Request, blob, call, make_ctx, record, world

ONE = "def cited():\n    return 1\n"


def test_deaths_can_be_limited_to_one_repository(env, tmp_path):
    repo, data = env
    here = record(data, repo, "A.here", "1", [blob("src/a.py")])
    other = GitRepo(tmp_path / "other")
    other.commit({"src/a.py": "a = 1\n"})
    there = record(data, other, "A.there", "1", [blob("src/a.py")])
    t0 = now()
    repo.commit({"src/a.py": "a = 2\n"})
    other.commit({"src/a.py": "a = 3\n"})
    check(data, repo, here)
    check(data, other, there)
    t1 = now()
    conn = ts.open_store(data)
    try:
        both = obituary.deaths(conn, t0, t1)
        only_other = obituary.deaths(conn, t0, t1, os.path.realpath(str(other.path)))
    finally:
        conn.close()
    assert {e["claim_id"] for e in both} == {here, there}
    assert [e["claim_id"] for e in only_other] == [there]


def test_this_checkout_ignores_the_obituary_written_into_it():
    """The demo audits this repository, so the file the app writes here must not show up in git status."""
    root = Path(__file__).resolve().parents[1]
    assert obituary.target(root, None) == root / "memory" / "OBITUARY.md"
    ignored = subprocess.run(["git", "-C", str(root), "check-ignore", "-q", "memory/OBITUARY.md"])
    assert ignored.returncode == 0, ".gitignore must ignore the obituary the app writes into this tree"


@pytest.fixture
def env(tmp_path):
    repo = GitRepo(tmp_path / "repo")
    repo.commit({"src/a.py": "a = 1\n", "src/b.py": "b = 1\n", "src/c.py": "c = 1\n", "src/d.py": "d = 1\n",
                 "tests/test_t.py": "def test_t():\n    assert True\n"})
    return repo, world(tmp_path, repo)


def now():
    time.sleep(0.003)
    t = ts.utc_timestamp(datetime.now(timezone.utc))
    time.sleep(0.003)
    return t


def check(data, repo, cid, rerun=False):
    return sweep.revalidate_claim(data, repo.path, cid, rerun)


def deaths(data, since, until):
    conn = ts.open_store(data)
    try:
        return obituary.deaths(conn, since, until)
    finally:
        conn.close()


def render(data, since, until):
    conn = ts.open_store(data)
    try:
        return obituary.render(since, until, conn=conn)
    finally:
        conn.close()


# ---- 1: determinism ---------------------------------------------------------------------
def test_1_the_same_window_renders_the_same_bytes_and_the_file_compares_equal(env, tmp_path):
    repo, data = env
    cid = record(data, repo, "A.value", "1", [blob("src/a.py")])
    t0 = now()
    repo.commit({"src/a.py": "a = 2\n"}, "edit a")
    check(data, repo, cid)
    t1 = now()
    assert render(data, t0, t1) == render(data, t0, t1)
    conn = ts.open_store(data)
    try:
        first = obituary.write(conn, t0, t1, repo_path=repo.path)
        copy = tmp_path / "first.md"
        copy.write_bytes((repo.path / "memory" / "OBITUARY.md").read_bytes())
        second = obituary.write(conn, t0, t1, repo_path=repo.path)
    finally:
        conn.close()
    assert first == second and first["deaths"] == 1
    assert filecmp.cmp(copy, repo.path / "memory" / "OBITUARY.md", shallow=False)


def test_render_with_no_store_is_zero_deaths(tmp_path):
    text = obituary.render("2026-11-28T00:00:00Z", "2026-11-29T00:00:00Z", data_dir=tmp_path / "nothing")
    assert text == ("# Obituary, 2026-11-28T00:00:00.000Z to 2026-11-29T00:00:00.000Z\n\n"
                    "0 beliefs died in this window. These are dead beliefs, kept as history. None of them is current.\n")


@pytest.mark.parametrize("since,until", [("yesterday", None), ("2026-11-29T00:00:00Z", "2026-11-28T00:00:00Z"),
                                         ("2026-11-28T00:00:00", "2026-11-29T00:00:00Z")])
def test_a_bad_window_is_refused(since, until):
    with pytest.raises(obituary.WindowError):
        obituary.window(since, until)


# ---- 2: the commit that killed it ---------------------------------------------------------------
def test_2_killed_by_is_the_first_drift_commit_and_not_the_commit_the_check_ran_at(env):
    repo, data = env
    recorded = repo.head()
    cid = record(data, repo, "A.value", "1", [blob("src/a.py")])
    t0 = now()
    c1 = repo.commit({"src/a.py": "a = 2\n"}, "C1 touches a")
    repo.commit({"src/b.py": "b = 2\n"}, "other")
    repo.commit({"src/a.py": "a = 3\n"}, "C2 touches a")
    check(data, repo, cid)
    (e,) = deaths(data, t0, now())
    earliest = repo.git("rev-list", "--reverse", f"{recorded}..HEAD", "--", "src/a.py").splitlines()[0]
    assert e["killed_by"] == c1 == earliest and e["killed_by"] != repo.head()
    assert e["killed_by_kind"] == "first_change" and e["state"] == "STALE"
    assert e["reason"] == f"src/a.py changed after {recorded[:7]}"


# ---- 3: died and came back ------------------------------------------------------------------------
def test_3_a_claim_that_dies_and_returns_to_valid_inside_the_window_is_absent(env):
    repo, data = env
    cid = record(data, repo, "A.value", "1", [blob("src/a.py")])
    t0 = now()
    repo.commit({"src/a.py": "a = 2\n"}, "break")
    assert check(data, repo, cid) == "STALE"
    mid = now()
    repo.commit({"src/a.py": "a = 1\n"}, "revert")
    assert check(data, repo, cid) == "VALID"
    t1 = now()
    assert deaths(data, t0, t1) == []
    assert [e["claim_id"] for e in deaths(data, t0, mid)] == [cid]


def test_a_claim_already_dead_before_the_window_is_not_a_new_death(env):
    repo, data = env
    cid = record(data, repo, "A.value", "1", [blob("src/a.py")])
    repo.commit({"src/a.py": "a = 2\n"}, "break")
    check(data, repo, cid)
    t0 = now()
    repo.commit({"src/b.py": "b = 9\n"}, "other")
    check(data, repo, cid)
    assert deaths(data, t0, now()) == []


# ---- 4: ordering --------------------------------------------------------------------------------
def test_4_projection_order_then_first_drift_time_then_id(env):
    repo, data = env
    stale_late = record(data, repo, "A.value", "1", [blob("src/a.py")])
    stale_early = record(data, repo, "C.value", "1", [blob("src/c.py")])
    gone = record(data, repo, "B.value", "1", [blob("src/b.py")])
    unver = record(data, repo, "T.suite", "green", [A("test_node", test_node="tests/test_t.py::test_t")])
    q = record(data, repo, "Q.value", "k", [A("config_key", value="k")])
    t0 = now()
    repo.commit({"src/c.py": "c = 2\n"}, "c first")
    repo.commit({"src/a.py": "a = 2\n", "tests/test_t.py": "def test_other():\n    assert True\n"}, "a second",
                deletes=["src/b.py"])
    for cid in (stale_late, stale_early, gone, unver):
        check(data, repo, cid)
    first = record(data, repo, "D.value", "1", [blob("src/d.py")])
    second = record(data, repo, "D.value", "2", [blob("src/d.py")])
    got = deaths(data, t0, now())
    # The second D claim was CONTRADICTED from its first check and never VALID, so only the first one died.
    assert [(e["state"], e["claim_id"]) for e in got] == [
        ("CONTRADICTED", first), ("GONE", gone), ("STALE", stale_early), ("STALE", stale_late), ("UNVERIFIABLE", unver)]
    assert q not in {e["claim_id"] for e in got}
    by = {e["claim_id"]: e for e in got}
    assert by[gone]["reason"].startswith("src/b.py is absent at ")
    assert by[unver]["reason"] == "tests/test_t.py::test_t cannot be resolved (TEST_NOT_FOUND)"
    assert by[first]["reason"] == f"{first} and {second} record different objects for D.value uses"
    assert by[first]["killed_by_kind"] == "recorded_at"


def test_refuted_names_the_failing_test(env):
    repo, data = env
    cid = record(data, repo, "T.suite", "green", [A("test_node", test_node="tests/test_t.py::test_t")])
    assert check(data, repo, cid, rerun=True) == "VALID"
    t0 = now()
    repo.commit({"tests/test_t.py": "def test_t():\n    assert False\n"}, "break the test")
    assert check(data, repo, cid, rerun=True) == "REFUTED"
    (e,) = deaths(data, t0, now())
    assert e["reason"] == f"tests/test_t.py::test_t failed at {repo.head()[:7]}"
    assert e["killed_by"] == repo.head() and e["killed_by_kind"] == "checked_at"


# ---- 5: what the markdown may hold -------------------------------------------------------------
def test_5_no_em_dash_no_html_no_emoji_and_no_current_field(env):
    repo, data = env
    cid = record(data, repo, "A.value \u2014 <b>bold</b> \U0001F480", "1", [blob("src/a.py")])
    t0 = now()
    repo.commit({"src/a.py": "a = 2\n"}, "edit")
    check(data, repo, cid)
    text = render(data, t0, now())
    assert cid in text and "\u2014" not in text and "<" not in text.replace("\\<", "")
    assert not any(unicodedata.category(ch) == "So" for ch in text)
    assert "claim_text" not in text and "current" not in text.lower().replace("none of them is current", "")
    assert "These are dead beliefs, kept as history." in text


# ---- 6, 7: writing ------------------------------------------------------------------------------
def test_6_the_file_is_written_untracked_and_nothing_is_committed(env):
    repo, data = env
    cid = record(data, repo, "A.value", "1", [blob("src/a.py")])
    repo.commit({"src/a.py": "a = 2\n"}, "edit")
    check(data, repo, cid)
    log_before = repo.git("log", "--format=%H")
    r = call(make_ctx(data), "POST", "/obituary", Request(body={}))
    assert r.status == 200 and r.body["path"] == str(repo.path / "memory" / "OBITUARY.md") and r.body["deaths"] == 1
    assert repo.git("log", "--format=%H") == log_before
    assert repo.git("status", "--porcelain") == "?? memory/"


def test_7_with_no_repository_the_route_writes_to_the_data_dir_and_names_the_path(env):
    repo, data = env
    (data / "config.json").write_text("{}")
    r = call(make_ctx(data), "POST", "/obituary", Request(body={"since": "2026-11-28T00:00:00Z", "until": "2026-11-29T00:00:00Z"}))
    assert r.status == 200 and r.body == {"path": str(data / "OBITUARY.md"), "deaths": 0,
                                          "since": "2026-11-28T00:00:00.000Z", "until": "2026-11-29T00:00:00.000Z"}
    assert (data / "OBITUARY.md").read_text().startswith("# Obituary, 2026-11-28T00:00:00.000Z to 2026-11-29T00:00:00.000Z")


def test_a_bad_window_on_the_route_is_a_400(env):
    repo, data = env
    assert call(make_ctx(data), "POST", "/obituary", Request(body={"since": "soon"})).status == 400
    assert call(make_ctx(data), "GET", "/obituary", Request(query=[("until", "later")])).status == 400


# ---- 8: failure ----------------------------------------------------------------------------------
def test_8_a_failed_write_leaves_no_partial_file_and_answers_500(env, monkeypatch):
    repo, data = env

    def broken(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(obituary.os, "replace", broken)
    r = call(make_ctx(data), "POST", "/obituary", Request(body={}))
    assert r.status == 500 and "disk full" in r.body["error"]
    assert not (repo.path / "memory").exists() or list((repo.path / "memory").iterdir()) == []


# ---- 9: one implementation, two shapes ---------------------------------------------------------
def test_9_get_and_the_file_list_the_same_deaths(env):
    repo, data = env
    a = record(data, repo, "A.value", "1", [blob("src/a.py")])
    b = record(data, repo, "B.value", "1", [blob("src/b.py")])
    t0 = now()
    repo.commit({"src/a.py": "a = 2\n"}, "edit", deletes=["src/b.py"])
    check(data, repo, a)
    check(data, repo, b)
    t1 = now()
    window = {"since": t0, "until": t1}
    got = call(make_ctx(data), "GET", "/obituary", Request(query=list(window.items())))
    assert got.status == 200
    assert [set(r) for r in got.body] == [{"claim_id", "recorded_text", "state", "killed_by", "reason", "first_seen"}] * 2
    posted = call(make_ctx(data), "POST", "/obituary", Request(body=window))
    text = (repo.path / "memory" / "OBITUARY.md").read_text()
    listed = [line.split("`")[1] for line in text.splitlines() if line.startswith("- `")]
    assert listed == [r["claim_id"] for r in got.body] == [b, a] and posted.body["deaths"] == 2


# ---- the sweep step -------------------------------------------------------------------------------
def test_the_sweep_renders_after_its_summary_with_the_window_from_the_previous_start(env):
    repo, data = env
    cid = record(data, repo, "A.value", "1", [blob("src/a.py")])
    first = sweep.run_sweep(ts.store_path(data), repo.path, data)
    assert first["obituary"]["deaths"] == 0 and first["obituary"]["until"] == first["finished_at"]
    repo.commit({"src/a.py": "a = 2\n"}, "edit")
    second = sweep.run_sweep(ts.store_path(data), repo.path, data)
    assert second["obituary"]["since"] == first["started_at"] and second["obituary"]["deaths"] == 1
    assert json.loads((data / sweep.SUMMARY_FILE).read_text()) == second
    assert cid in (repo.path / "memory" / "OBITUARY.md").read_text()


def test_a_render_failure_is_in_the_summary_and_the_sweep_still_finishes(env, monkeypatch):
    repo, data = env
    cid = record(data, repo, "A.value", "1", [blob("src/a.py")])
    repo.commit({"src/a.py": "a = 2\n"}, "edit")

    def broken(*a, **k):
        raise RuntimeError("render broke")
    monkeypatch.setattr(obituary, "write", broken)
    s = sweep.run_sweep(ts.store_path(data), repo.path, data)
    assert s["obituary"]["error"] == "RuntimeError: render broke" and s["checked"] == 1 and s["errors"] == {}
    assert ts.get_docket(ts.open_store(data), cid).state == "STALE"
    assert json.loads((data / sweep.SUMMARY_FILE).read_text())["obituary"]["error"] == "RuntimeError: render broke"
    assert not (repo.path / "memory").exists()


# ---- the carried T04 fix ----------------------------------------------------------------------
def test_run_sweep_now_finds_the_job_under_the_hosts_namespaced_name(env):
    repo, data = env
    bare = Cron(jobs=[type("J", (), {"id": "j0", "name": "nightly-revalidation"})()])
    r = call(make_ctx(data, cron=bare), "POST", "/sweep")
    assert r.status == 409 and r.body["error"] == "the ossuary/nightly-revalidation job is not registered"
    hosted = Cron(jobs=[type("J", (), {"id": "j1", "name": "ossuary/nightly-revalidation"})()])
    assert call(make_ctx(data, cron=hosted), "POST", "/sweep").status == 200 and hosted.ran == ["j1"]
    assert routes.HOST_SWEEP_JOB == "ossuary/nightly-revalidation"
