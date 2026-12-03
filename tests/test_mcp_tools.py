"""The MCP server: transport, the five tools, and the properties the prompt-6 acceptance list names.
No network, no model. Repositories come from tests/repo_builder.py."""
import io
import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend import trace_store as ts
from mcp import schemas, server, tools
from tests import repo_builder as rb

ROOT = Path(__file__).resolve().parent.parent
FIVE = {"record_claim", "recall_claims", "validate_claim", "supersede_claim", "get_obligations"}
P = "src/p.py"
BOTH = [{"kind": "path_blob", "path": P}, {"kind": "symbol_span", "path": P, "symbol": "cited"}]


@pytest.fixture
def env(tmp_path):
    h = rb.linear(tmp_path / "repo")
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.json").write_text(json.dumps({"repoPath": str(h.repo.path)}))
    ctx = tools.Context(data)
    yield SimpleNamespace(h=h, ctx=ctx, data=data, repo=h.repo)
    ctx.close()


def call(env, name, **args):
    """(isError, parsed JSON or the error sentence)."""
    res = tools.call_tool(env.ctx, name, args)
    text = res["content"][0]["text"]
    return bool(res.get("isError")), (text if res.get("isError") else json.loads(text))


def ok(env, name, **args):
    err, out = call(env, name, **args)
    assert not err, out
    return out


def rec(env, subject="S", predicate="uses", obj="O", anchors=None, **kw):
    return ok(env, "record_claim", subject=subject, predicate=predicate, object=obj, anchors=anchors or BOTH, **kw)


def count(env, table):
    return env.ctx.conn().execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def snapshot(env):
    return tuple(count(env, t) for t in ("claims", "anchors", "checks", "evidence", "dockets", "tickets"))


# ---- acceptance 1: the surface ---------------------------------------------------
def test_tools_list_is_exactly_five_and_schemas_match_the_table():
    reply = server.handle(None, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    listed = {t["name"]: t["inputSchema"] for t in reply["result"]["tools"]}
    assert set(listed) == FIVE and len(reply["result"]["tools"]) == 5
    required = {n: set(s.get("required", ())) for n, s in listed.items()}
    props = {n: set(s["properties"]) for n, s in listed.items()}
    assert required == {"record_claim": {"subject", "predicate", "object", "anchors"}, "recall_claims": {"query"},
                        "validate_claim": {"claim_id"}, "supersede_claim": {"old_claim_id", "new_claim_id"},
                        "get_obligations": set()}
    assert props == {"record_claim": {"subject", "predicate", "object", "anchors", "supersedes", "repo"},
                     "recall_claims": {"query", "scope_paths", "limit", "repo"},
                     "validate_claim": {"claim_id", "rerun_tests", "repo"},
                     "supersede_claim": {"old_claim_id", "new_claim_id"}, "get_obligations": {"scope_paths", "repo"}}
    assert all(s["additionalProperties"] is False for s in listed.values())


# ---- one install, any repository ---------------------------------------------------
def test_repo_argument_records_into_that_repository(env, tmp_path):
    other = rb.linear(tmp_path / "repo2")
    out = rec(env, repo=str(other.repo.path))
    assert ts.get_claim(env.ctx.conn(), out["claim_id"]).repo_id == os.path.realpath(str(other.repo.path))


def test_an_absolute_anchor_path_names_the_repository(env, tmp_path):
    other = rb.linear(tmp_path / "repo2")
    out = rec(env, anchors=[{"kind": "path_blob", "path": str(other.repo.path / P)}])
    claim = ts.get_claim(env.ctx.conn(), out["claim_id"])
    assert claim.repo_id == os.path.realpath(str(other.repo.path))
    assert claim.scope_paths == (P,), "the anchor is stored root-relative"


def test_recall_stays_inside_the_named_repository(env, tmp_path):
    other = rb.linear(tmp_path / "repo2")
    mine, theirs = rec(env), rec(env, repo=str(other.repo.path), obj="O2")
    got = ok(env, "recall_claims", query="uses", repo=str(other.repo.path))
    returned = {c["claim_id"] for c in got["current"]} | {c["claim_id"] for c in got["history"]}
    assert theirs["claim_id"] in returned and mine["claim_id"] not in returned


def test_validate_runs_in_the_claims_own_repository(env, tmp_path):
    other = rb.linear(tmp_path / "repo2")
    out = rec(env, repo=str(other.repo.path))
    # repoPath still names the first repository; a commit there must not make this belief read stale.
    env.repo.commit({P: rb.PY_BODY.format(n=42)}, "drift in the configured repository")
    assert ok(env, "validate_claim", claim_id=out["claim_id"])["state"] == "VALID"


def test_a_repo_that_is_not_a_work_tree_is_an_error(env, tmp_path):
    err, text = call(env, "recall_claims", query="uses", repo=str(tmp_path / "nowhere"))
    assert err and "git work tree" in text


# ---- record_claim ----------------------------------------------------------------
def test_record_returns_the_projection_state_and_writes_no_ticket(env):
    out = rec(env)
    assert set(out) == {"claim_id", "state"}
    assert out["state"] == ts.get_docket(env.ctx.conn(), out["claim_id"]).state == "VALID"
    assert ts.get_ticket(env.ctx.conn(), ts.path_hash(P)) is None, "only recall_claims may write a ticket"


def test_record_a_claim_with_only_unresolvable_anchors_is_quarantined(env):
    out = rec(env, anchors=[{"kind": "config_key", "value": "PAYMENTS_URL"}])
    assert out["state"] == "QUARANTINED"


def test_record_sets_retrieval_scope_from_the_anchored_files(env):
    out = rec(env)
    assert ts.get_claim(env.ctx.conn(), out["claim_id"]).scope_paths == (P,)
    scoped = ok(env, "recall_claims", query="uses", scope_paths=["src"])
    assert [c["claim_id"] for c in scoped["current"]] == [out["claim_id"]]


def test_record_an_unlocatable_symbol_is_an_error_that_names_the_fix(env):
    err, text = call(env, "record_claim", subject="S", predicate="p", object="o",
                     anchors=[{"kind": "symbol_span", "path": P, "symbol": "nope"}])
    assert err and "nope" in text and "path_blob" in text
    assert count(env, "claims") == 0


@pytest.mark.parametrize("config", ["{}", '{"repoPath": "/tmp"}'])
def test_record_with_no_repository_writes_nothing_and_names_the_setting(env, config):
    (env.data / "config.json").write_text(config)
    err, text = call(env, "record_claim", subject="S", predicate="p", object="o", anchors=BOTH)
    assert err and "repoPath" in text
    assert count(env, "claims") == 0


# ---- recall_claims: the envelope --------------------------------------------------
def walk(node, found):
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "claim_text":
                found.append(node)
            walk(v, found)
    elif isinstance(node, list):
        for v in node:
            walk(v, found)


def test_recall_serves_a_non_valid_claim_with_state_and_reason_and_never_as_current(env):
    cid = rec(env)["claim_id"]
    fresh = ok(env, "recall_claims", query="uses")
    assert [c["claim_id"] for c in fresh["current"]] == [cid] and fresh["current"][0]["state"] == "VALID"
    assert ts.get_ticket(env.ctx.conn(), ts.path_hash(P)) is not None
    env.repo.commit({P: rb.PY_BODY.format(n=99)}, "edit cited")
    stale = ok(env, "recall_claims", query="uses")
    assert stale["current"] == []
    (entry,) = stale["history"]
    assert entry["claim_id"] == cid and entry["state"] == "STALE" and entry["reason"]["summary"]
    carriers = []
    walk(stale, carriers)
    assert carriers == [], "claim_text may appear only inside current"
    assert "recorded_text" in entry


# ---- validate_claim ---------------------------------------------------------------
def test_validate_reports_drift_and_the_docket_state(env):
    cid = rec(env)["claim_id"]
    env.repo.commit({P: rb.PY_BODY.format(n=99)}, "edit cited")
    out = ok(env, "validate_claim", claim_id=cid)
    assert set(out) == {"state", "drift", "checked_at"} and out["state"] == "STALE"
    # the span decides when both anchor one file (validity R6), so the blob is context and not drift
    assert {d["kind"] for d in out["drift"]} == {"symbol_span"} and out["checked_at"]


def test_validate_unknown_claim_is_an_error(env):
    err, text = call(env, "validate_claim", claim_id="01NOPE")
    assert err and "01NOPE" in text


def test_rerun_tests_false_never_runs_a_test_and_true_runs_one_invocation(env, tmp_path):
    marker = tmp_path / "marker.txt"
    env.repo.commit({"tests/test_m.py": f"def test_m():\n    open({str(marker)!r}, 'a').write('x\\n')\n"}, "add test")
    cid = rec(env, anchors=[{"kind": "test_node", "test_node": "tests/test_m.py::test_m"}])["claim_id"]
    ok(env, "validate_claim", claim_id=cid, rerun_tests=False)
    assert not marker.exists()
    ok(env, "validate_claim", claim_id=cid, rerun_tests=True)
    assert marker.read_text() == "x\n"


# ---- supersede_claim --------------------------------------------------------------
def test_supersede_needs_the_link_is_idempotent_and_writes_nothing_on_error(env):
    old = rec(env)["claim_id"]
    other = rec(env, subject="S2")["claim_id"]
    before = snapshot(env)
    for args in ({"old_claim_id": old, "new_claim_id": other},       # no link
                 {"old_claim_id": old, "new_claim_id": "01NOPE"},     # unknown
                 {"old_claim_id": "01NOPE", "new_claim_id": old}):
        err, text = call(env, "supersede_claim", **args)
        assert err and text.endswith(".")
    assert snapshot(env) == before
    new = rec(env, obj="O2", supersedes=old)["claim_id"]
    assert ts.get_docket(env.ctx.conn(), old).state == "SUPERSEDED"
    after_record = snapshot(env)
    assert ok(env, "supersede_claim", old_claim_id=old, new_claim_id=new) == {"ok": True}
    assert ok(env, "supersede_claim", old_claim_id=old, new_claim_id=new) == {"ok": True}
    assert snapshot(env) == after_record
    err, text = call(env, "supersede_claim", old_claim_id=new, new_claim_id=old)
    assert err and "other way" in text


def test_supersede_repairs_a_docket_that_disagrees_with_the_link(env):
    old = rec(env)["claim_id"]
    new = rec(env, obj="O2", supersedes=old)["claim_id"]
    conn = env.ctx.conn()
    with ts.write_txn(conn) as tx:  # dockets is the one mutable table; simulate a lost refresh
        tx.conn.execute("UPDATE dockets SET state = 'VALID' WHERE claim_id = ?", (old,))
    assert ok(env, "supersede_claim", old_claim_id=old, new_claim_id=new) == {"ok": True}
    assert ts.get_docket(conn, old).state == "SUPERSEDED"


# ---- get_obligations ---------------------------------------------------------------

def test_obligations_never_include_an_index_claim(env):
    """An observation the index keeps current is not a question for a person, even when it is stale."""
    from backend import indexer
    repo_id = os.path.realpath(str(env.repo.path))
    indexer.index_repo(env.ctx.conn(), str(env.repo.path), repo_id)
    env.repo.commit({P: rb.PY_BODY.format(n=77)}, "cited changes")
    assert indexer.revalidate(env.ctx.conn(), str(env.repo.path), repo_id) == 2
    assert ts.get_docket(env.ctx.conn(), env.ctx.conn().execute(
        "SELECT claim_id FROM claims WHERE subject = 'cited'").fetchone()[0]).state == "STALE"
    assert ok(env, "get_obligations") == []

def test_obligations_exclude_valid_quarantined_superseded_and_order_by_projection_then_id(env):
    files = {"src/a.py": "A = 1\n", "src/b.py": "B = 1\n", "src/d.py": "D = 1\n", "src/e.py": "E = 1\n",
             "tests/test_f.py": "def test_f():\n    assert False\n"}
    env.repo.commit(files, "zoo files")
    pb = lambda p: [{"kind": "path_blob", "path": p}]
    stale = rec(env, subject="a", anchors=pb("src/a.py"))["claim_id"]
    gone = rec(env, subject="b", anchors=pb("src/b.py"))["claim_id"]
    c1 = rec(env, subject="d", predicate="is", obj="1", anchors=pb("src/d.py"))["claim_id"]
    c2 = rec(env, subject="d", predicate="is", obj="2", anchors=pb("src/d.py"))["claim_id"]
    refuted = rec(env, subject="f", anchors=[{"kind": "test_node", "test_node": "tests/test_f.py::test_f"}])["claim_id"]
    unver = rec(env, subject="u", anchors=[{"kind": "test_node", "test_node": "tests/test_f.py::missing"}])["claim_id"]
    old = rec(env, subject="e", anchors=pb("src/e.py"))["claim_id"]
    rec(env, subject="e", obj="newer", anchors=pb("src/e.py"), supersedes=old)
    rec(env, subject="q", anchors=[{"kind": "config_key", "value": "K"}])
    rec(env, subject="v", anchors=pb(P))
    env.repo.commit({"src/a.py": "A = 2\n"}, "edit a", deletes=["src/b.py"])
    ok(env, "validate_claim", claim_id=stale)
    ok(env, "validate_claim", claim_id=gone)
    ok(env, "validate_claim", claim_id=refuted, rerun_tests=True)
    before = snapshot(env)
    out = ok(env, "get_obligations")
    assert snapshot(env) == before, "get_obligations is read-only"
    assert [(o["state"], o["claim_id"]) for o in out] == [
        ("CONTRADICTED", min(c1, c2)), ("CONTRADICTED", max(c1, c2)), ("GONE", gone), ("REFUTED", refuted),
        ("STALE", stale), ("UNVERIFIABLE", unver)]
    assert all(set(o) == {"claim_id", "obligation", "state", "blocks"} for o in out)
    by_state = {o["state"]: o for o in out}
    assert by_state["STALE"]["blocks"] == ["src/a.py"] and "src/a.py" in by_state["STALE"]["obligation"]
    assert by_state["GONE"]["blocks"] == ["src/b.py"]
    assert by_state["REFUTED"]["blocks"] == ["tests/test_f.py::test_f"]
    assert max(c1, c2) in by_state["CONTRADICTED"]["obligation"] or min(c1, c2) in by_state["CONTRADICTED"]["obligation"]
    assert [o["claim_id"] for o in ok(env, "get_obligations", scope_paths=["src/a.py"])] == [stale]
    assert ok(env, "get_obligations", scope_paths=["docs"]) == []
    assert out == ok(env, "get_obligations")


# ---- acceptance 7: malformed arguments --------------------------------------------
BAD = [
    ("record_claim", {}), ("record_claim", {"subject": "s", "predicate": "p", "object": "o", "anchors": []}),
    ("record_claim", {"subject": " ", "predicate": "p", "object": "o", "anchors": BOTH}),
    ("record_claim", {"subject": "s", "predicate": "p", "object": "o", "anchors": [{"kind": "blob", "path": P}]}),
    ("record_claim", {"subject": "s", "predicate": "p", "object": "o", "anchors": [{"kind": "path_blob"}]}),
    ("record_claim", {"subject": "s", "predicate": "p", "object": "o", "anchors": BOTH, "extra": 1}),
    ("recall_claims", {"query": ""}), ("recall_claims", {"query": "x", "limit": "3"}),
    ("recall_claims", {"query": "x", "limit": 0}), ("recall_claims", {"query": "x", "scope_paths": "src"}),
    ("recall_claims", {"query": "x", "scope_paths": ["../outside"]}),
    ("validate_claim", {"claim_id": 5}), ("validate_claim", {"claim_id": "x", "rerun_tests": "yes"}),
    ("supersede_claim", {"old_claim_id": "x"}), ("get_obligations", {"scope_paths": [1]}),
]


@pytest.mark.parametrize("name,args", BAD)
def test_malformed_arguments_are_one_actionable_sentence(env, name, args):
    err, text = call(env, name, **args)
    assert err and text.strip() and "\n" not in text and "Traceback" not in text
    assert count(env, "claims") == 0


def test_server_keeps_serving_after_a_bad_request(env):
    lines = [
        '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"record_claim","arguments":{}}}',
        "not json at all",
        '{"jsonrpc":"2.0","id":2,"method":"nope"}',
        '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"sixth_tool","arguments":{}}}',
        '{"jsonrpc":"2.0","id":4,"method":"ping"}',
    ]
    out = io.StringIO()
    server.serve(env.ctx, io.StringIO("\n".join(lines) + "\n"), out)
    replies = [json.loads(x) for x in out.getvalue().splitlines()]
    assert replies[0]["result"]["isError"] is True
    assert replies[1]["error"]["code"] == server.PARSE_ERROR
    assert replies[2]["error"]["code"] == server.METHOD_NOT_FOUND
    assert replies[3]["error"]["code"] == server.INVALID_PARAMS
    assert replies[4] == {"jsonrpc": "2.0", "id": 4, "result": {}}


def test_protocol_version_is_echoed_only_when_supported():
    ask = lambda v: server.handle(None, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                         "params": {"protocolVersion": v}})["result"]["protocolVersion"]
    assert ask("2024-11-05") == "2024-11-05" and ask("2025-06-18") == "2025-06-18"
    assert ask("2099-01-01") == server.LATEST_VERSION
    assert server.handle(None, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


# ---- acceptance 8 and 9: a real process, started from /tmp ---------------------------
def test_process_started_from_tmp_serves_tools_and_prints_only_json(env):
    rec(env)
    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "recall_claims", "arguments": {"query": "uses"}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "validate_claim", "arguments": {}}},
    ]
    p = subprocess.run([sys.executable, str(ROOT / "mcp" / "server.py"), "--data-dir", str(env.data)],
                       input="".join(json.dumps(r) + "\n" for r in reqs) + "garbage\n", capture_output=True, text=True,
                       cwd="/tmp", timeout=60)
    assert p.returncode == 0, p.stderr
    replies = {}
    for line in p.stdout.splitlines():
        msg = json.loads(line)  # a non-JSON line fails here
        replies[msg["id"]] = msg
    assert {t["name"] for t in replies[2]["result"]["tools"]} == FIVE
    assert json.loads(replies[3]["result"]["content"][0]["text"])["current"][0]["state"] == "VALID"
    assert replies[4]["result"]["isError"] is True and "ossuary-mcp: validate_claim" in p.stderr
    assert None in replies, "the parse error for the garbage line is a JSON-RPC error on stdout"


# ---- concurrent writers --------------------------------------------------------------
WRITER = textwrap.dedent("""
    import json, sys, time
    sys.path.insert(0, sys.argv[1])
    from mcp import tools
    ctx = tools.Context(sys.argv[2])
    time.sleep(max(0, float(sys.argv[3]) - time.time()))
    out = []
    for i in range(5):
        r = tools.call_tool(ctx, "record_claim", {"subject": f"w{sys.argv[4]}-{i}", "predicate": "uses", "object": "o",
            "anchors": [{"kind": "path_blob", "path": "src/p.py"}, {"kind": "symbol_span", "path": "src/p.py", "symbol": "cited"}]})
        out.append(bool(r.get("isError")))
    print(json.dumps(out))
""")


def test_two_processes_record_at_once_and_neither_loses_an_anchor(env):
    start = time.time() + 3
    procs = [subprocess.Popen([sys.executable, "-c", WRITER, str(ROOT), str(env.data), str(start), str(n)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for n in (1, 2)]
    results = [p.communicate(timeout=120) for p in procs]
    assert [json.loads(o) for o, _ in results] == [[False] * 5, [False] * 5], [e for _, e in results]
    conn = env.ctx.conn()
    assert count(env, "claims") == 10 and count(env, "anchors") == 20
    assert {r[0] for r in conn.execute("SELECT count(*) FROM anchors GROUP BY claim_id")} == {2}
    assert ts.verify_integrity(conn).ok


def test_schema_module_names_five_tools_in_one_place():
    assert set(schemas.TOOL_NAMES) == FIVE == {t["name"] for t in schemas.TOOLS} == set(tools.BODIES)
