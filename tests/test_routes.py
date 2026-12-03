"""The in-gateway routes and the startup hook, on a fake ctx (prompt 04 tests 1 to 10)."""
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend import hooks, recall as rc, routes, sweep, trace_store as ts, validity as v
from backend.trace_store import AnchorInput as A
from tests.gitrepo import GitRepo
from tests.hostfakes import Cron, Job, LessonServer, Request, blob, call, handlers, make_ctx, record, world

ROOT = Path(__file__).resolve().parent.parent
TAIL = " \u2014 call recall_claims first"
SVC = "def resolve():\n    return 'v1'\n"


@pytest.fixture
def env(tmp_path):
    repo = GitRepo(tmp_path / "repo")
    repo.commit({"src/payments/service.py": SVC, "src/other.py": "o\n",
                 "tests/test_pay.py": "def test_pay():\n    assert True\n"})
    data = world(tmp_path, repo)
    return repo, data


# ---- registration shape --------------------------------------------------------

def test_a_retired_row_sits_directly_after_the_claim_that_replaced_it(env):
    """Newest first puts the replacement above its retired row only when nothing else changed in between.

    On the click checkout five other claims from the same file were re-checked in the same Stop, so the retired row
    landed six positions below its replacement and the pair was not readable as a pair. The route closes the chain:
    a replacement is followed by the row it superseded, and the rest of the list keeps its order.
    """
    repo, data = env
    old = record(data, repo, "Payments.provider", "V1", [blob("src/payments/service.py")])
    new = record(data, repo, "Payments.provider", "V2", [blob("src/payments/service.py")], supersedes=old)
    later = [record(data, repo, f"Other.tail{i}", f"v{i}", [blob("src/other.py")]) for i in range(3)]
    conn = ts.open_store(data)
    try:
        with conn:
            conn.execute("UPDATE dockets SET since = '2026-11-30T09:00:00.000Z' WHERE claim_id = ?", (old,))
            conn.execute("UPDATE dockets SET since = '2026-11-30T11:00:00.000Z' "
                         "WHERE claim_id IN (?, ?, ?, ?)", (new, *later))
    finally:
        conn.close()

    body = call(make_ctx(data), "GET", "/claims", Request(query=[("limit", "50")])).body
    ids = [r["claim_id"] for r in body["claims"]]
    assert ids.index(new) + 1 == ids.index(old), ids
    assert body["total"] == 5 and len(ids) == 5          # pairing reorders, it does not drop or duplicate a row


def test_a_retired_claim_names_its_replacement_in_a_sentence(env):
    """The Inspector's line for a SUPERSEDED row read "Replaced by 01M8QGXW…", a key rather than the claim it means."""
    repo, data = env
    old = record(data, repo, "Payments.provider", "V1", [blob("src/payments/service.py")])
    new = record(data, repo, "Payments.provider", "V2", [blob("src/payments/service.py")], supersedes=old)
    ctx = make_ctx(data)
    detail = call(ctx, "GET", "/claims/{claim_id}", Request(match={"claim_id": old})).body
    rows = call(ctx, "GET", "/claims", Request(query=[("limit", "5")])).body["claims"]
    sentence = next(r["recorded_text"] for r in rows if r["claim_id"] == new)
    assert detail["superseded_by"] == [{"claim_id": new, "recorded_text": sentence}]


def test_register_routes_returns_the_thirteen_routes_with_relative_paths(env):
    repo, data = env
    table = routes.register_routes(make_ctx(data))
    assert [(r.method, r.path) for r in table] == [
        ("POST", "/recall-ticket"), ("GET", "/claims"), ("GET", "/claims/{claim_id}"), ("GET", "/graveyard"),
        ("GET", "/repos"), ("POST", "/recheck"), ("POST", "/sweep"), ("POST", "/claims-for"), ("POST", "/index"),
        ("POST", "/lesson"), ("GET", "/pending-filter"), ("POST", "/obituary"), ("GET", "/obituary")]
    import inspect
    assert all(inspect.iscoroutinefunction(r.handler) for r in table)


# ---- one install, any repository --------------------------------------------------
def test_repos_lists_the_configured_repository_and_every_repository_with_claims(env, tmp_path):
    repo, data = env
    second = GitRepo(tmp_path / "second")
    second.commit({"src/other.py": "o\n"})
    record(data, repo, "Mine.one", "v", [blob("src/other.py")])
    record(data, second, "Theirs.one", "v", [blob("src/other.py")])
    body = call(make_ctx(data), "GET", "/repos").body
    assert {r["repo_id"]: r["claims"] for r in body["repos"]} == {
        os.path.realpath(str(repo.path)): 1, os.path.realpath(str(second.path)): 1}
    assert body["configured"] == os.path.realpath(str(repo.path))


def test_a_named_repository_scopes_both_listings(env, tmp_path):
    repo, data = env
    second = GitRepo(tmp_path / "second")
    second.commit({"src/other.py": "o\n"})
    record(data, repo, "Mine.one", "v", [blob("src/other.py")])
    theirs = record(data, second, "Theirs.one", "v", [blob("src/other.py")])
    second.commit({"src/other.py": "changed\n"})
    conn = ts.open_store(data)
    try:
        v.check_claim(conn, second.path, theirs)      # the second repository's belief settles as STALE
    finally:
        conn.close()
    ctx, query = make_ctx(data), Request(query=[("repo", str(second.path))])
    claims, graves = call(ctx, "GET", "/claims", query).body, call(ctx, "GET", "/graveyard", query).body
    assert [c["claim_id"] for c in claims["claims"]] == [theirs]
    assert [c["claim_id"] for c in graves["claims"]] == [theirs]
    # No parameter means repoPath, so the other repository's claim is not in the default view.
    default = call(ctx, "GET", "/claims", Request(query=[("limit", "10")])).body
    assert default["total"] == 1 and [c["claim_id"] for c in default["claims"]] != [theirs]


def test_the_obituary_can_name_a_repository(env, tmp_path):
    repo, data = env
    here = record(data, repo, "Payments.provider", "V1", [blob("src/payments/service.py")])
    second = GitRepo(tmp_path / "second")
    second.commit({"src/other.py": "o\n"})
    there = record(data, second, "Other.value", "1", [blob("src/other.py")])
    repo.commit({"src/payments/service.py": "def resolve():\n    return 'v2'\n"})
    second.commit({"src/other.py": "o2\n"})
    conn = ts.open_store(data)
    try:
        v.check_claim(conn, repo.path, here)
        v.check_claim(conn, second.path, there)
    finally:
        conn.close()
    ctx = make_ctx(data)
    # No parameter means repoPath, as it does on /claims and /graveyard.
    assert [d["claim_id"] for d in call(ctx, "GET", "/obituary").body] == [here]
    only = call(ctx, "GET", "/obituary", Request(query=[("repo", str(second.path))])).body
    assert [d["claim_id"] for d in only] == [there]


def test_a_repo_that_is_not_a_work_tree_is_refused(env, tmp_path):
    repo, data = env
    nowhere = tmp_path / "nowhere"
    ctx = make_ctx(data)
    claims = call(ctx, "GET", "/claims", Request(query=[("repo", str(nowhere))]))
    assert claims.status == 400 and "git work tree" in claims.body["error"]
    assert call(ctx, "GET", "/graveyard", Request(query=[("repo", str(nowhere))])).status == 400


def test_index_accepts_a_repository(env, tmp_path):
    repo, data = env
    second = GitRepo(tmp_path / "second")
    second.commit({"src/other.py": "def other():\n    return 1\n"})
    assert call(make_ctx(data), "POST", "/index", Request(body={"repo": str(second.path)})).status == 200
    conn = ts.open_store(data)
    try:
        assert {r[0] for r in conn.execute("SELECT DISTINCT repo_id FROM claims")} == {os.path.realpath(str(second.path))}
    finally:
        conn.close()


# ---- the index: the Docket's own button, and the recovery path when enable ran first ------

def test_claims_are_listed_by_the_latest_change_not_by_claim_id(env):
    """The Docket shows what just moved. On a store with an index, ordering by claim id would hide the retired row."""
    repo, data = env
    older = record(data, repo, "A.old", "one", [blob("src/payments/service.py")])
    record(data, repo, "B.new", "one", [blob("src/other.py")])
    repo.commit({"src/payments/service.py": "def resolve():\n    return 'v2'\n"})
    conn = ts.open_store(data)
    try:
        v.check_claim(conn, repo.path, older)      # the older claim is the one whose docket moves
    finally:
        conn.close()
    listed = call(make_ctx(data), "GET", "/claims", Request(query=[("limit", "10")]))
    assert [c["subject"] for c in listed.body["claims"]][:2] == ["A.old", "B.new"]


def test_post_index_fills_the_ledger_from_the_repository_and_a_second_call_adds_nothing(tmp_path):
    repo = GitRepo(tmp_path / "repo")
    repo.commit({"src/p.py": "def cited():\n    return 1\n\ndef neighbour():\n    return 2\n"})
    data = world(tmp_path, repo)
    ctx = make_ctx(data)
    first = call(ctx, "POST", "/index", Request({}))
    assert first.status == 200 and first.body["recorded"] == 2 and first.body["files"] == 1
    second = call(ctx, "POST", "/index", Request({}))
    assert second.status == 200 and second.body["recorded"] == 0
    listed = call(ctx, "GET", "/claims", Request())
    assert listed.body["total"] == 2


def test_post_index_without_a_repository_answers_409(tmp_path):
    data = world(tmp_path, GitRepo(tmp_path / "repo"))
    (data / "config.json").write_text(json.dumps({}))
    r = call(make_ctx(data), "POST", "/index", Request({}))
    assert r.status == 409 and "no repository is configured" in r.body["error"]


# ---- 1, 6: recall-ticket and its refusal path ----------------------------------

def test_1_unknown_path_is_404_carrying_the_block_string(env):
    repo, data = env
    ctx = make_ctx(data)
    r = call(ctx, "POST", "/recall-ticket", Request({"path": "src/unknown.py"}))
    assert r.status == 404
    assert r.body["message"] == f"BLOCKED: no recall for src/unknown.py at {repo.head()[:7]}{TAIL}"
    assert r.body["message"] == rc.deny_message("src/unknown.py", repo.head())


def test_a_valid_recall_answers_commit_and_checked_at_and_staleness_refuses(env):
    repo, data = env
    record(data, repo, "Payments.provider", "V1", [blob("src/payments/service.py")])
    conn = ts.open_store(data)
    rc.recall_claims(conn, repo.path, os.path.realpath(str(repo.path)), "payments")
    conn.close()
    ctx = make_ctx(data)
    ok = call(ctx, "POST", "/recall-ticket", Request({"path": "src/payments/service.py"}))
    assert ok.status == 200 and ok.body["commit"] == repo.head() and ok.body["checked_at"].endswith("Z")
    repo.commit({"src/other.py": "moved\n"})
    stale = call(ctx, "POST", "/recall-ticket", Request({"path": "src/payments/service.py"}))
    assert stale.status == 404 and stale.body["message"].endswith(TAIL)


def test_6_the_audit_row_is_written_before_the_404_is_answered(env):
    repo, data = env
    ctx = make_ctx(data)
    h = handlers(ctx)[("POST", "/recall-ticket")]
    import asyncio

    async def go():
        r = await h(Request({"path": "src/unknown.py"}), ctx)
        ctx.log.append(("answered", r.status))
        return r

    asyncio.run(go())
    assert ctx.log == [("audit", "recall_ticket", "refused"), ("answered", 404)]
    assert ctx.audit.rows[0][2] == "src/unknown.py"


def test_audit_failure_still_blocks_and_is_logged(env, caplog):
    repo, data = env
    ctx = make_ctx(data, audit_fails=True)
    with caplog.at_level(logging.ERROR):
        r = call(ctx, "POST", "/recall-ticket", Request({"path": "src/unknown.py"}))
    assert r.status == 404 and r.body["message"].endswith(TAIL)
    assert ctx.log == [("audit", "recall_ticket", "refused")]
    assert "audit.record failed" in caplog.text


@pytest.mark.parametrize("req", [Request(), Request({"path": 5}), Request(raw="not json"), Request({"path": "../x"})])
def test_the_ticket_route_never_raises_and_fails_closed(env, req):
    repo, data = env
    r = call(make_ctx(data), "POST", "/recall-ticket", req)
    assert r.status == 404 and r.body["message"].endswith(TAIL)


def test_no_store_or_no_config_is_a_404_not_a_raise(tmp_path):
    r = call(make_ctx(tmp_path / "empty"), "POST", "/recall-ticket", Request({"path": "a.py"}))
    assert r.status == 404 and "RepoNotConfigured" in r.body["reason"]


def test_the_ticket_reader_is_one_read_only_connection_per_process(env):
    repo, data = env
    ctx = make_ctx(data)
    table = handlers(ctx)
    import asyncio
    for _ in range(3):
        asyncio.run(table[("POST", "/recall-ticket")](Request({"path": "a.py"}), ctx))
    deps_conn = table[("POST", "/recall-ticket")].__closure__
    conns = [c.cell_contents for c in deps_conn if isinstance(c.cell_contents, routes._Deps)]
    (deps,) = conns
    with pytest.raises(Exception, match="readonly"):
        deps.ro.execute("INSERT INTO tickets VALUES ('x', 'y', 'z', 'w')")


# ---- 2, 3: recheck -------------------------------------------------------------

def test_2_recheck_starts_one_job_with_kind_dedupe_key_and_string_params(env):
    repo, data = env
    cid = record(data, repo, "Payments.provider", "V1", [blob("src/payments/service.py")])
    job = Job()
    r = call(make_ctx(data, job=job), "POST", "/recheck", Request({"claim_id": cid}))
    assert (r.status, r.body) == (200, {"job_id": "run-0001"})
    assert job.started == [("revalidate", cid, {"claim": cid, "rerun_tests": "true"})]
    (_, _, params) = job.started[0]
    assert len(params) <= 16 and all(isinstance(x, str) and len(x) <= 512 for x in params.values())


def test_3_recheck_without_a_job_sdk_runs_inline_and_returns_a_state(env, monkeypatch):
    repo, data = env
    cid = record(data, repo, "Payments.suite", "green", [A("test_node", test_node="tests/test_pay.py::test_pay")])
    before = set(sys.modules)
    r = call(make_ctx(data, job=None), "POST", "/recheck", Request({"claim_id": cid}))
    assert (r.status, r.body) == (200, {"state": "VALID"})
    assert not any(m.startswith("kiro_crew") for m in set(sys.modules) - before)
    conn = ts.open_store(data)
    assert ts.get_latest_check(conn, cid).reran_tests == 1           # the inline path is the deep path


def test_recheck_unknown_or_missing_claim(env):
    repo, data = env
    assert call(make_ctx(data, job=Job()), "POST", "/recheck", Request({"claim_id": "01NOPE"})).status == 404
    assert call(make_ctx(data, job=Job()), "POST", "/recheck", Request({})).status == 400


# ---- 4: sweep ------------------------------------------------------------------

def test_4_sweep_409_when_the_job_is_missing_or_busy_or_not_owned_and_200_when_started(env):
    repo, data = env
    job = SimpleNamespace(id="a1b2c3d4", name="ossuary/nightly-revalidation")
    assert call(make_ctx(data, cron=None), "POST", "/sweep").status == 409
    missing = call(make_ctx(data, cron=Cron(jobs=[])), "POST", "/sweep")
    assert missing.status == 409 and "not registered" in missing.body["error"]
    busy = call(make_ctx(data, cron=Cron(jobs=[job], result=False)), "POST", "/sweep")
    assert busy.status == 409 and "in flight" in busy.body["error"]
    owned = call(make_ctx(data, cron=Cron(jobs=[job], raises=PermissionError("created_by app:other"))), "POST", "/sweep")
    assert owned.status == 409 and "does not own" in owned.body["error"]
    cron = Cron(jobs=[job])
    ok = call(make_ctx(data, cron=cron), "POST", "/sweep")
    assert (ok.status, ok.body["started"], cron.ran) == (200, True, ["a1b2c3d4"])


def test_an_exception_in_sweep_is_a_500_with_a_timestamp(env):
    repo, data = env

    class Broken(Cron):
        def list_jobs(self):
            raise RuntimeError("cron store locked")

    r = call(make_ctx(data, cron=Broken()), "POST", "/sweep")
    assert r.status == 500 and r.body["at"].endswith("Z")


# ---- 5: claims-for and pending-filter ------------------------------------------

def test_5_claims_for_stores_the_filter_and_pending_filter_returns_it_once(env):
    repo, data = env
    ctx = make_ctx(data, origin="http://127.0.0.1:5476")
    r = call(ctx, "POST", "/claims-for", Request({"path": str(repo.path / "src/payments/service.py")}))
    assert r.status == 200 and r.body["url"] == "http://127.0.0.1:5476/apps/ossuary"
    assert "src/payments/service.py" in r.body["message"]
    first = call(ctx, "GET", "/pending-filter")
    assert first.body == {"path": "src/payments/service.py"}
    assert call(ctx, "GET", "/pending-filter").body == {"path": None}


def test_claims_for_without_a_data_dir_is_503_and_logs_once(env, caplog):
    repo, data = env
    ctx = make_ctx(None)
    table = handlers(ctx)
    import asyncio
    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            r = asyncio.run(table[("POST", "/claims-for")](Request({"path": "a.py"}), ctx))
            assert r.status == 503
    assert caplog.text.count("ctx.data_dir is absent") == 1


def test_claims_for_rejects_a_path_outside_the_repository(env):
    repo, data = env
    r = call(make_ctx(data), "POST", "/claims-for", Request({"path": "../etc/passwd"}))
    assert r.status == 400 and not (data / routes.PENDING_FILE).exists()


# ---- 8: every handler answers JSON ---------------------------------------------

def test_8_every_handler_answers_json_including_error_paths(tmp_path):
    ctx = make_ctx(tmp_path / "nothing", cron=None)
    for (method, path), h in handlers(ctx).items():
        import asyncio
        r = asyncio.run(h(Request(raw="{broken", match={"claim_id": "x"}), ctx))
        assert isinstance(r.body, (dict, list)), (method, path)  # GET /obituary answers a JSON list
        json.dumps(r.body)


# ---- 9: lessons ----------------------------------------------------------------

@pytest.fixture
def server():
    s = LessonServer()
    yield s
    s.close()


def refuted(data, repo):
    cid = record(data, repo, "Payments.suite", "green", [A("test_node", test_node="tests/test_pay.py::test_pay")])
    repo.commit({"tests/test_pay.py": "def test_pay():\n    assert False\n"}, message="Break test_pay")
    assert sweep.revalidate_claim(data, repo.path, cid, True) == "REFUTED"
    return cid


def lesson_lines(data):
    p = data / sweep.LESSONS_FILE
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def test_9_lesson_appends_once_flushes_and_marks_sent(env, server):
    repo, data = env
    cid = refuted(data, repo)                                       # revalidate_claim already wrote the line
    assert [l["kind"] for l in lesson_lines(data)] == ["lesson"]
    ctx = make_ctx(data, origin=server.origin, token="tok-1")
    r1 = call(ctx, "POST", "/lesson", Request({"claim_id": cid}))
    r2 = call(ctx, "POST", "/lesson", Request({"claim_id": cid}))
    assert (r1.status, r1.body) == (200, {"written": False, "sent": 1})
    assert (r2.status, r2.body) == (200, {"written": False, "sent": 0})
    assert [l["kind"] for l in lesson_lines(data)] == ["lesson", "sent"]
    (body,) = server.bodies
    assert cid in body["rule"] and body["category"] == "knowledge" and body["repo_scope"] == "repo"
    assert server.queries == ["/api/lessons?token=tok-1"]


def test_9_a_refusal_leaves_lines_pending_and_is_reported(env, server):
    repo, data = env
    cid = refuted(data, repo)
    server.refuse = (403, {"error": "Lesson was NOT saved", "code": "writes_disabled"})
    ctx = make_ctx(data, origin=server.origin)
    r = call(ctx, "POST", "/lesson", Request({}))                   # the panel's on-mount flush
    assert (r.status, r.body) == (200, {"written": False, "sent": 0, "refused": "writes_disabled"})
    assert [l["kind"] for l in lesson_lines(data)] == ["lesson"]
    server.refuse = None
    assert call(ctx, "POST", "/lesson", Request({})).body == {"written": False, "sent": 1}


def test_9_a_route_written_lesson_for_a_dead_claim_without_a_line(env, server):
    repo, data = env
    cid = refuted(data, repo)
    (data / sweep.LESSONS_FILE).unlink()
    r = call(make_ctx(data, origin=server.origin), "POST", "/lesson", Request({"claim_id": cid}))
    assert r.body == {"written": True, "sent": 1}
    live = record(data, repo, "Other.thing", "x", [blob("src/other.py")])
    assert call(make_ctx(data, origin=server.origin), "POST", "/lesson", Request({"claim_id": live})).body["written"] is False


def test_9_a_dead_gateway_is_a_refusal_not_an_error(env, monkeypatch):
    import urllib.error
    repo, data = env
    cid = refuted(data, repo)

    def down(*a, **k):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr("urllib.request.urlopen", down)
    r = call(make_ctx(data, origin="http://127.0.0.1:9", token="tok-1"), "POST", "/lesson", Request({}))
    assert r.status == 200
    assert r.body == {"written": False, "sent": 0, "refused": "URLError: <urlopen error connection refused>"}
    assert [l["kind"] for l in lesson_lines(data)] == ["lesson"]


def test_9_a_lesson_write_that_raises_is_logged_and_fails_nothing(env, server, monkeypatch, caplog):
    repo, data = env
    cid = record(data, repo, "Payments.suite", "green", [A("test_node", test_node="tests/test_pay.py::test_pay")])
    repo.commit({"tests/test_pay.py": "def test_pay():\n    assert False\n"})

    def broken(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(sweep, "write_lesson", broken)
    with caplog.at_level(logging.ERROR):
        assert sweep.revalidate_claim(data, repo.path, cid, True) == "REFUTED"          # the Re-check is unaffected
        summary = sweep.run_sweep(ts.store_path(data), repo.path, data)
        r = call(make_ctx(data, origin=server.origin), "POST", "/lesson", Request({"claim_id": cid}))
    assert summary["errors"] == {}
    assert r.status == 200 and r.body["written"] is False and "OSError" in r.body["error"]
    assert "writing the lesson" in caplog.text and "POST lesson failed" in caplog.text
    job = SimpleNamespace(id="j1", name="ossuary/nightly-revalidation")
    assert call(make_ctx(data, cron=Cron(jobs=[job])), "POST", "/sweep").status == 200


def test_no_token_or_origin_leaves_lines_pending(env, server):
    repo, data = env
    refuted(data, repo)
    assert call(make_ctx(data, origin=server.origin, token=""), "POST", "/lesson").body["refused"].startswith("no app token")
    assert call(make_ctx(data, origin=""), "POST", "/lesson").body["refused"] == "the gateway origin is unknown"
    assert server.bodies == []


# ---- 10: the reads -------------------------------------------------------------

def test_10_claims_filters_by_state_and_path_and_never_writes(env):
    repo, data = env
    a = record(data, repo, "Payments.provider", "V1", [blob("src/payments/service.py")])
    b = record(data, repo, "Other.thing", "x", [blob("src/other.py")])
    repo.commit({"src/other.py": "changed\n"})
    conn = ts.open_store(data)
    v.check_many(conn, repo.path, [a, b])
    before = conn.total_changes
    conn.close()
    seals_before = ts.open_store(data).execute("SELECT count(*) FROM ledger_seals").fetchone()[0]
    ctx = make_ctx(data)
    allc = call(ctx, "GET", "/claims")
    assert [c["claim_id"] for c in allc.body["claims"]] == [b, a] and allc.body["total"] == 2
    stale = call(ctx, "GET", "/claims", Request(query=[("state", "STALE")]))
    assert [c["claim_id"] for c in stale.body["claims"]] == [b]
    by_path = call(ctx, "GET", "/claims", Request(query=[("scope_paths", "src/payments")]))
    assert [c["claim_id"] for c in by_path.body["claims"]] == [a]
    limited = call(ctx, "GET", "/claims", Request(query=[("limit", "1")]))
    assert len(limited.body["claims"]) == 1 and limited.body["total"] == 2
    assert call(ctx, "GET", "/claims", Request(query=[("state", "MOSTLY")])).status == 400
    assert ts.open_store(data).execute("SELECT count(*) FROM ledger_seals").fetchone()[0] == seals_before


def test_10_claim_by_id_has_anchors_checks_and_drift_and_404s_unknown(env):
    repo, data = env
    a = record(data, repo, "Payments.provider", "V1", [blob("src/payments/service.py")])
    repo.commit({"src/payments/service.py": "def resolve():\n    return 'v2'\n"}, message="Switch to v2")
    conn = ts.open_store(data)
    v.check_claim(conn, repo.path, a)
    conn.close()
    ctx = make_ctx(data)
    r = call(ctx, "GET", "/claims/{claim_id}", Request(match={"claim_id": a}))
    assert r.status == 200 and r.body["state"] == "STALE" and len(r.body["checks"]) == 2
    assert r.body["anchors"][0]["kind"] == "path_blob"
    (d,) = r.body["drift"]
    assert d["first_change"]["subject"] == "Switch to v2"
    assert call(ctx, "GET", "/claims/{claim_id}", Request(match={"claim_id": "01NOPE"})).status == 404


def test_10_graveyard_excludes_valid_and_quarantined_and_shows_the_replacement(env):
    repo, data = env
    old = record(data, repo, "Payments.provider", "V1", [blob("src/payments/service.py")])
    new = record(data, repo, "Payments.provider", "V2", [blob("src/payments/service.py")], supersedes=old)
    q = record(data, repo, "Secret.thing", "k", [A("config_key", value="x=1")])
    gone = record(data, repo, "Other.thing", "x", [blob("src/other.py")])
    repo.commit(deletes=["src/other.py"])
    conn = ts.open_store(data)
    v.check_claim(conn, repo.path, gone)
    conn.close()
    r = call(make_ctx(data), "GET", "/graveyard")
    by = {c["claim_id"]: c for c in r.body["claims"]}
    assert set(by) == {old, gone}                                    # VALID `new` and QUARANTINED `q` are absent
    assert by[old]["state"] == "SUPERSEDED" and by[old]["replaced_by"]["claim_id"] == new
    assert by[old]["replaced_by"]["object"] == "V2"
    assert by[gone]["state"] == "GONE" and by[gone]["settled_commit"] == repo.head()


# ---- 7: no host SDK outside the hook modules -----------------------------------

def test_7_no_kiro_crew_in_the_engine_or_store():
    for name in ("api.py", "validity.py", "trace_store.py", "recall.py", "sweep.py", "obituary.py", "routes.py", "hooks.py"):
        p = ROOT / "backend" / name
        if p.exists():
            assert "kiro_crew" not in p.read_text(), name
    assert not (ROOT / "backend" / "api.py").exists()
    out = subprocess.run(["grep", "-R", "kiro_crew", "backend/validity.py", "backend/trace_store.py"], cwd=ROOT,
                         capture_output=True, text=True)
    assert out.stdout == ""


def test_no_fastapi_or_engine_port_in_the_hook_modules():
    for name in ("routes.py", "hooks.py"):
        text = (ROOT / "backend" / name).read_text()
        assert "fastapi" not in text.lower() and "localhost:" not in text and "entryPoint" not in text


# ---- on_startup ----------------------------------------------------------------

def test_on_startup_registers_the_kind_once_with_retention_50(env):
    repo, data = env
    job = Job()
    ctx = make_ctx(data, job=job)
    hooks.on_startup(ctx)
    hooks.on_startup(ctx)
    assert [(k, r) for k, _, r in job.registered] == [("revalidate", 50)]


def test_on_startup_logs_a_registration_failure_and_does_not_raise(env, caplog):
    repo, data = env

    class Refusing(Job):
        def register(self, *a, **k):
            raise ValueError("kind already registered")

    with caplog.at_level(logging.ERROR):
        hooks.on_startup(make_ctx(data, job=Refusing()))
    assert "registering the revalidate job kind failed" in caplog.text
    hooks.on_startup(make_ctx(data, job=None))


def test_the_job_runner_revalidates_in_process(env):
    repo, data = env
    cid = record(data, repo, "Payments.provider", "V1", [blob("src/payments/service.py")])
    repo.commit({"src/payments/service.py": "def resolve():\n    return 'v9'\n"})
    run = hooks.make_runner(data)
    run(SimpleNamespace(params={"claim": cid, "rerun_tests": "false"}))
    assert ts.get_docket(ts.open_store(data), cid).state == "STALE"


def test_undecided_2_two_concurrent_revalidations_of_different_claims_both_complete(env):
    repo, data = env
    a = record(data, repo, "Payments.provider", "V1", [blob("src/payments/service.py")])
    b = record(data, repo, "Other.thing", "x", [blob("src/other.py")])
    repo.commit({"src/other.py": "changed\n", "src/payments/service.py": "def resolve():\n    return 'v3'\n"})
    results, errors = {}, []

    def go(cid):
        try:
            results[cid] = sweep.revalidate_claim(data, repo.path, cid, False)
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=go, args=(c,)) for c in (a, b)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    assert errors == [] and results == {a: "STALE", b: "STALE"}


# ---- the gateway's interpreter -------------------------------------------------

GATEWAY_PY = Path("/Applications/KiroCrew.app/Contents/Resources/backend-dist/kirocrew-backend/bin/python3.12")


@pytest.mark.skipif(not GATEWAY_PY.exists(), reason="the KiroCrew gateway interpreter is not installed here")
def test_the_hook_modules_import_under_the_gateway_interpreter(tmp_path):
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import importlib\n"
            "for m in ('backend.trace_store', 'backend.validity', 'backend.recall', 'backend.sweep', 'backend.routes',"
            " 'backend.hooks'): importlib.import_module(m)\n"
            "from backend import routes; print(sys.version.split()[0], len(routes.register_routes(object())))\n")
    out = subprocess.run([str(GATEWAY_PY), "-I", "-c", code, str(ROOT)], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["3.12.16", "13"]


# ---- B1: the shared read connection --------------------------------------------

def _empty_store(data_dir):
    store = ts.store_path(data_dir)
    store.parent.mkdir(parents=True, exist_ok=True)
    store.touch()
    return data_dir


def test_read_conn_reuses_the_handle_for_one_store_and_closes_it_when_the_store_moves(tmp_path):
    from types import SimpleNamespace as NS
    a = _empty_store(tmp_path / "a")
    b = _empty_store(tmp_path / "b")
    deps = routes._Deps(respond=None)
    first = routes._read_conn(deps, NS(data_dir=a))
    assert routes._read_conn(deps, NS(data_dir=a)) is first
    second = routes._read_conn(deps, NS(data_dir=b))
    assert second is not first
    with pytest.raises(sqlite3.ProgrammingError):
        first.execute("SELECT 1")
    assert routes._read_conn(deps, NS(data_dir=b)) is second


def test_read_conn_fails_closed_without_serialized_sqlite(tmp_path, monkeypatch):
    from types import SimpleNamespace as NS
    monkeypatch.setattr(sqlite3, "threadsafety", 1)
    deps = routes._Deps(respond=None)
    with pytest.raises(RuntimeError, match="threadsafety"):
        routes._read_conn(deps, NS(data_dir=_empty_store(tmp_path / "c")))
    assert deps.ro is None
