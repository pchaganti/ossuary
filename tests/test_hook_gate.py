"""The hook handler (.kiro/hooks/ossuary_hook.py), the hook-store installers and the doctor, against generated
repositories and temporary stores. No gateway, no network, no model.

The store-level matcher proof runs the host's own ScriptHookStore under KiroCrew's bundled Python 3.12 when it is
installed; on a machine without it that test is skipped, and the skip is named in the output."""
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from backend import indexer, recall, trace_store, validity
from tests import repo_builder as rb

ROOT = Path(__file__).resolve().parent.parent
HANDLER = ROOT / ".kiro" / "hooks" / "ossuary_hook.py"
HOST_PY = Path("/Applications/KiroCrew.app/Contents/Resources/backend-dist/kirocrew-backend/bin/python3.12")
P = "src/p.py"
EM = "\u2014"
sys.path.insert(0, str(ROOT / "scripts"))
import register_hooks  # noqa: E402


@pytest.fixture
def app(tmp_path):
    """A throwaway app root holding a copy of the handler and the real backend, with repoPath set."""
    h = rb.linear(tmp_path / "repo")
    root = tmp_path / "app"
    (root / ".kiro" / "hooks").mkdir(parents=True)
    shutil.copy(HANDLER, root / ".kiro" / "hooks" / "ossuary_hook.py")
    (root / "backend").symlink_to(ROOT / "backend")
    data = root / "data"
    data.mkdir()
    (data / "config.json").write_text(json.dumps({"repoPath": str(h.repo.path)}))
    conn = trace_store.open_store(data)
    yield h, root, data, conn
    conn.close()


def run(root, mode, event, cwd="/"):
    p = subprocess.run([sys.executable, str(root / ".kiro" / "hooks" / "ossuary_hook.py"), mode],
                       input=event if isinstance(event, str) else json.dumps(event),
                       capture_output=True, text=True, timeout=30, cwd=cwd)
    assert "Traceback" not in p.stderr
    return p.returncode, p.stdout, p.stderr


def record(h, conn, obj="O", anchors=None):
    repo = str(h.repo.path)
    head = trace_store.resolve_head(repo)
    anchors = anchors or [trace_store.AnchorInput("path_blob", path=P),
                          trace_store.AnchorInput("symbol_span", path=P, symbol="cited",
                                                  span_sha=validity.compute_span_sha(repo, head, P, "cited"))]
    ci = trace_store.ClaimInput(repo_id=os.path.realpath(repo), subject="cited()", predicate="returns", object=obj,
                                author_agent="test", anchors=tuple(anchors), scope_paths=(P,))
    return trace_store.record_claim(conn, repo, ci, checker=validity.checker_for(repo)).claim_id


def write_event(path, tool="Write File", cwd="/"):
    return {"hook_event_name": "PreToolUse", "cwd": cwd, "tool_name": tool, "session_key": "dashboard:t",
            "tool_input": {"path": path, "text": "x"}}


# ---- PreToolUse -----------------------------------------------------------------------
def test_a_write_with_no_ticket_blocks_with_the_exact_string(app):
    h, root, _, conn = app
    record(h, conn)
    code, out, err = run(root, "pre-tool-use", write_event(P))
    head = h.repo.head()
    assert code == 2 and out == ""
    assert err.splitlines()[0] == f"BLOCKED: no recall for {P} at {head[:7]} {EM} call recall_claims first"


def test_the_84_character_string_for_a_short_path():
    msg = recall.deny_message("src/payments/service.py", "b02c915" + "0" * 33)
    assert msg == f"BLOCKED: no recall for src/payments/service.py at b02c915 {EM} call recall_claims first"
    assert len(msg) == 84


def test_an_absolute_path_inside_the_repo_is_keyed_relative_and_a_recall_ticket_admits_it(app):
    h, root, _, conn = app
    record(h, conn)
    absolute = str(h.repo.path / P)
    assert run(root, "pre-tool-use", write_event(absolute))[0] == 2
    recall.recall_claims(conn, str(h.repo.path), os.path.realpath(h.repo.path), "cited")
    for path in (absolute, P, "./" + P):
        assert run(root, "pre-tool-use", write_event(path))[0] == 0, path


def test_a_ticket_from_an_old_head_blocks_after_a_commit(app):
    h, root, _, conn = app
    record(h, conn)
    recall.recall_claims(conn, str(h.repo.path), os.path.realpath(h.repo.path), "cited")
    assert run(root, "pre-tool-use", write_event(P))[0] == 0
    h.repo.commit({"other/n.txt": "n\n"}, "move HEAD")
    assert run(root, "pre-tool-use", write_event(P))[0] == 2


@pytest.mark.parametrize("tool", ["write", "fs_write", "str_replace", "Write File"])
def test_every_write_title_is_gated(app, tool):
    h, root, _, conn = app
    record(h, conn)
    assert run(root, "pre-tool-use", write_event(P, tool))[0] == 2


def test_a_write_to_a_path_with_no_claim_passes_silently(app):
    """The common case must not write to stderr: one line per unclaimed write is noise, and on a host that shows
    hook output it puts the app's name in a turn that has nothing to do with it."""
    h, root, _, conn = app
    record(h, conn)
    assert run(root, "pre-tool-use", write_event("new/file.py")) == (0, "", "")


@pytest.mark.parametrize("tool", ["Read File", "read", "fs_read", "execute_bash", "@ossuary:ossuary/recall_claims"])
def test_a_read_or_any_other_tool_passes_untouched(app, tool):
    _, root, _, _ = app
    code, out, err = run(root, "pre-tool-use", write_event(P, tool))
    assert (code, out, err) == (0, "", "")


def test_a_write_with_no_path_exits_0_with_one_stderr_line(app):
    _, root, _, _ = app
    event = {"hook_event_name": "PreToolUse", "tool_name": "Write File", "session_key": "dashboard:t"}
    code, out, err = run(root, "pre-tool-use", event)
    assert code == 0 and out == "" and err.strip().splitlines() == ["ossuary: Write File carried no path; left to the Stop hook"]


@pytest.mark.parametrize("bad", ["../escape.py", "src/../../escape.py"])
def test_a_path_that_climbs_out_blocks(app, bad):
    _, root, _, _ = app
    assert run(root, "pre-tool-use", write_event(bad))[0] == 2


def test_an_absolute_path_outside_the_repo_passes(app, tmp_path):
    _, root, _, _ = app
    assert run(root, "pre-tool-use", write_event(str(tmp_path / "elsewhere.txt")))[0] == 0


def test_an_empty_event_blocks_and_another_event_name_passes(app):
    _, root, _, _ = app
    assert run(root, "pre-tool-use", "")[0] == 2
    assert run(root, "pre-tool-use", "not json")[0] == 2
    assert run(root, "pre-tool-use", {"hook_event_name": "PostToolUse", "tool_name": "Write File"})[0] == 0


def test_no_store_yet_blocks_a_repo_write(app):
    h, root, data, conn = app
    conn.close()
    for f in (data / "ledger").iterdir():
        f.unlink()
    assert run(root, "pre-tool-use", write_event(P))[0] == 2


def test_handler_works_from_another_working_directory_and_writes_nothing_on_pre_tool_use(app, tmp_path):
    h, root, data, conn = app
    record(h, conn)
    before = sorted(p.name for p in data.rglob("*"))
    assert run(root, "pre-tool-use", write_event(P), cwd=str(tmp_path))[0] == 2
    assert sorted(p.name for p in data.rglob("*")) == before


# ---- Stop ------------------------------------------------------------------------------------
def stop_event(session="dashboard:a", cwd="/"):
    return {"hook_event_name": "Stop", "cwd": cwd, "session_key": session, "hook_continuation_count": 0}


def test_stop_refuses_once_per_session_and_head_and_keeps_every_pair(app):
    h, root, data, conn = app
    record(h, conn)
    assert run(root, "stop", stop_event())[1] == ""        # nothing drifted
    h.repo.commit({P: rb.PY_BODY.format(n=99)}, "drift")
    code, out, _ = run(root, "stop", stop_event("dashboard:a"))
    assert code == 0 and json.loads(out) == {"decision": "block", "reason": f"{P} changed; record the belief or say why not"}
    assert run(root, "stop", stop_event("dashboard:a"))[1] == ""     # same pair: once
    assert json.loads(run(root, "stop", stop_event("dashboard:b"))[1])["decision"] == "block"
    pairs = json.loads((data / "stop-refusal.json").read_text())
    head, repo = h.repo.head(), os.path.realpath(str(h.repo.path))
    assert pairs == {f"dashboard:a|{repo}|{head}": head, f"dashboard:b|{repo}|{head}": head}


def test_stop_is_quiet_once_a_claim_is_recorded_at_head(app):
    h, root, _, conn = app
    record(h, conn)
    h.repo.commit({P: rb.PY_BODY.format(n=99)}, "drift")
    record(h, conn, obj="99")
    assert run(root, "stop", stop_event())[1] == ""


def test_stop_at_a_new_head_counts_only_drift_since_this_sessions_last_refusal(app):
    h, root, _, conn = app
    record(h, conn)
    h.repo.commit({P: rb.PY_BODY.format(n=99)}, "drift")
    assert json.loads(run(root, "stop", stop_event())[1])["decision"] == "block"
    h.repo.commit({"other/n.txt": "n\n"}, "unrelated")
    assert run(root, "stop", stop_event())[1] == ""       # P did not change after the refused HEAD
    assert json.loads(run(root, "stop", stop_event("dashboard:new"))[1])["decision"] == "block"


def test_a_claim_from_another_repository_in_the_same_store_cannot_refuse_this_turn(app, tmp_path):
    """A store can hold two repositories, and a path is not unique across them.

    This is not hypothetical: a fixture repository once lived at the same directory as a click checkout, so its
    claim on `tests/test_service.py` refused a Stop in a repository that has no such file, on a turn where nothing
    had changed. The drift scan is scoped by repo_id for that reason.
    """
    h, root, _, conn = app
    other = rb.linear(tmp_path / "other")
    record(other, conn)          # a belief about a different repository, anchored at the same relative path
    code, out, err = run(root, "stop", stop_event())
    assert (code, out, err) == (0, "", ""), "a claim about another repository must not refuse this turn"
    # ... and this repository's own beliefs still refuse, so the scope did not simply disable the hook
    record(h, conn)
    h.repo.commit({P: rb.PY_BODY.format(n=99)}, "drift here")
    assert json.loads(run(root, "stop", stop_event("dashboard:scoped"))[1])["decision"] == "block"


def test_stop_on_an_empty_ledger_writes_nothing(app):
    """Seeding the index belongs to the panel; a turn never spends its ten seconds reading a repository."""
    h, root, _, _ = app
    code, out, err = run(root, "stop", stop_event())
    assert (code, out, err) == (0, "", "")
    conn = trace_store.open_store(root / "data")
    try:
        assert conn.execute("SELECT count(*) FROM claims").fetchone()[0] == 0
    finally:
        conn.close()


def test_a_commit_is_rechecked_and_the_index_follows_it_without_a_refusal(app):
    """An observation is kept current by the hook itself; it is never a reason to refuse the turn."""
    h, root, _, _ = app
    conn = trace_store.open_store(root / "data")
    try:
        indexer.index_repo(conn, str(h.repo.path), os.path.realpath(str(h.repo.path)))
    finally:
        conn.close()
    h.repo.commit({P: rb.PY_BODY.format(n=99)}, "drift")
    code, out, err = run(root, "stop", stop_event("dashboard:second"))
    assert code == 0 and out == ""
    assert "re-checked" in err and "refreshed 1" in err
    conn = trace_store.open_store(root / "data")
    try:
        states = sorted(r[0] for r in conn.execute(
            "SELECT d.state FROM claims c JOIN dockets d ON d.claim_id = c.claim_id WHERE c.subject = 'cited'"))
        assert states == ["SUPERSEDED", "VALID"]
    finally:
        conn.close()


# A body whose span is one line longer than rb.PY_BODY, so the recorded object changes with the edit, not just the
# span hash: a refresh that did nothing would be indistinguishable on the object alone.
EDITED = "def cited():\n    x = {n}\n    return x\n\n\ndef neighbour():\n    return 1\n"


def test_a_reset_and_one_stop_bring_the_docket_back_to_the_restored_span(app):
    """The re-index path. `POST /index` records nothing on a store that is not empty, so a `git reset --hard` on
    its own leaves the discarded edit's span on top, still VALID. One turn ends with the `Stop` that re-checks
    and the index follows it back."""
    h, root, _, _ = app
    repo = str(h.repo.path)

    def spans():
        conn = trace_store.open_store(root / "data")
        try:
            return [tuple(r) for r in conn.execute(
                "SELECT c.object, d.state FROM claims c JOIN dockets d ON d.claim_id = c.claim_id "
                "WHERE c.subject = 'cited' ORDER BY c.written_at DESC, c.claim_id DESC")]
        finally:
            conn.close()

    conn = trace_store.open_store(root / "data")
    try:
        indexer.index_repo(conn, repo, os.path.realpath(repo))
    finally:
        conn.close()
    assert spans() == [("src/p.py:1-2", "VALID")]

    h.repo.commit({P: EDITED.format(n=99)}, "the edit")
    assert run(root, "stop", stop_event("take"))[1] == ""
    assert spans()[:2] == [("src/p.py:1-3", "VALID"), ("src/p.py:1-2", "SUPERSEDED")]

    h.repo.git("reset", "--hard", "HEAD~1")     # the discarded take, off camera
    assert spans()[0] == ("src/p.py:1-3", "VALID")  # ... and the store still says the edit is the truth
    assert run(root, "stop", stop_event("retake"))[1] == ""
    assert spans()[:3] == [("src/p.py:1-2", "VALID"), ("src/p.py:1-3", "SUPERSEDED"),
                           ("src/p.py:1-2", "SUPERSEDED")]


def test_stop_without_a_session_key_or_head_does_not_refuse(app):
    h, root, data, conn = app
    record(h, conn)
    h.repo.commit({P: rb.PY_BODY.format(n=99)}, "drift")
    assert run(root, "stop", {"hook_event_name": "Stop"})[:2] == (0, "")
    (data / "config.json").write_text(json.dumps({"repoPath": str(data)}))   # not a git work tree
    assert run(root, "stop", stop_event())[:2] == (0, "")
    assert not (data / "stop-refusal.json").exists()


# ---- one install, any repository ------------------------------------------------------------
def record_in(h, conn, path=P, obj="O"):
    """A belief in `h`'s own repository, recorded into the store the hook reads."""
    repo = str(h.repo.path)
    ci = trace_store.ClaimInput(repo_id=os.path.realpath(repo), subject="cited()", predicate="returns", object=obj,
                                author_agent="test",
                                anchors=(trace_store.AnchorInput("path_blob", path=path),), scope_paths=(path,))
    return trace_store.record_claim(conn, repo, ci, checker=validity.checker_for(repo)).claim_id


def test_the_gate_answers_for_the_repository_the_write_lands_in(app, tmp_path):
    """repoPath still names the first repository; a write in a second one is judged against the second."""
    h, root, _, conn = app
    record(h, conn)
    other = rb.linear(tmp_path / "repo2")
    record_in(other, conn)
    target = str(other.repo.path / P)
    code, _, err = run(root, "pre-tool-use", write_event(target, cwd=str(other.repo.path)), cwd=str(other.repo.path))
    assert code == 2, err
    assert "call recall_claims first" in err and P in err
    # The configured repository still answers for its own path.
    assert run(root, "pre-tool-use", write_event(str(h.repo.path / P)))[0] == 2


def test_stop_rechecks_the_repository_of_the_turn(app, tmp_path):
    h, root, data, conn = app
    other = rb.linear(tmp_path / "repo2")
    record_in(other, conn)
    other.repo.commit({P: rb.PY_BODY.format(n=99)}, "drift in the second repository")
    code, out, err = run(root, "stop", stop_event(cwd=str(other.repo.path)), cwd=str(other.repo.path))
    assert code == 0 and "src/p.py changed" in out, (out, err)
    assert json.loads(out)["decision"] == "block"
    entries = json.loads((data / "stop-refusal.json").read_text())
    assert entries and all(str(other.repo.path) in k for k in entries)


def test_without_a_work_tree_and_without_config_the_hooks_allow(app, tmp_path):
    h, root, data, conn = app
    record(h, conn)
    (data / "config.json").unlink()
    outside = tmp_path / "outside"
    outside.mkdir()
    assert run(root, "pre-tool-use", write_event(str(outside / "a.py"), cwd=str(outside)), cwd=str(outside))[0] == 0
    assert run(root, "stop", stop_event(cwd=str(outside)), cwd=str(outside))[0] == 0


# ---- the store installers --------------------------------------------------------------------
def test_upsert_twice_changes_nothing_and_keeps_foreign_keys_and_hooks(tmp_path):
    store = tmp_path / "hooks.json"
    foreign = {"id": "someone-else", "event": "Stop", "command": "true"}
    store.write_text(json.dumps({"hooks": [foreign], "webhook-ctx-1": {"secret": "s"}}))
    first = register_hooks.upsert_hooks(store, register_hooks.hook_entries())
    snapshot = store.read_bytes()
    second = register_hooks.upsert_hooks(store, register_hooks.hook_entries())
    assert [a for _, a in first] == ["installed", "installed"] and [a for _, a in second] == ["unchanged", "unchanged"]
    assert store.read_bytes() == snapshot
    data = json.loads(store.read_text())
    assert data["webhook-ctx-1"] == {"secret": "s"} and data["hooks"][0] == foreign
    assert [h["id"] for h in data["hooks"]] == ["someone-else", *register_hooks.HOOK_IDS]
    removed = register_hooks.remove_hooks(store)
    assert [a for _, a in removed] == ["removed", "removed"]
    assert json.loads(store.read_text()) == {"hooks": [foreign], "webhook-ctx-1": {"secret": "s"}}
    assert [a for _, a in register_hooks.remove_hooks(store)] == ["absent", "absent"]


def test_installed_commands_are_absolute_and_use_this_interpreter():
    for e in register_hooks.hook_entries():
        argv = e["command"].split()
        assert Path(argv[0]).is_absolute() and argv[0] == sys.executable
        assert Path(argv[1]) == HANDLER and argv[2] in ("pre-tool-use", "stop")
    assert [e["matcher"] for e in register_hooks.hook_entries()] == ["*", ""]


def test_an_unreadable_store_is_never_overwritten(tmp_path):
    store = tmp_path / "hooks.json"
    store.write_text("{broken")
    with pytest.raises(ValueError):
        register_hooks.upsert_hooks(store, register_hooks.hook_entries())
    assert store.read_text() == "{broken"


def test_repo_hook_file_has_both_entries_on_the_same_handler():
    data = json.loads((ROOT / ".kiro" / "hooks" / "recall-gate.json").read_text())
    assert data["version"] == "v1"
    assert [(h["trigger"], h.get("matcher")) for h in data["hooks"]] == [("PreToolUse", "*"), ("Stop", None)]
    assert all(h["action"]["command"].endswith(("ossuary_hook.py pre-tool-use", "ossuary_hook.py stop")) for h in data["hooks"])


# ---- the matcher, through the host's own store --------------------------------------------------
PROOF = textwrap.dedent("""
    import asyncio, json, sys
    from pathlib import Path
    from kiro_crew.hooks import ScriptHookStore
    store = ScriptHookStore(config_dir=Path(sys.argv[1]))
    path = sys.argv[2]
    async def fire(tool):
        rs = await store.fire("PreToolUse", tool_name=tool, tool_input={"path": path, "text": "x"},
                              session_key="dashboard:proof")
        return [{"id": r.hook_id, "exit": r.exit_code, "blocked": r.blocked, "stderr": r.stderr.strip()} for r in rs]
    print(json.dumps({t: asyncio.run(fire(t)) for t in ("Write File", "Read File", "write")}))
""")


@pytest.mark.skipif(not HOST_PY.exists(), reason="KiroCrew 0.13.0 bundled Python 3.12 is not installed")
def test_store_level_a_write_blocks_and_a_read_passes_and_a_matcher_that_misses_fires_nothing(app, tmp_path):
    """The entry's matcher decides whether it runs at all; the tool names are then decided in code.

    0.13.0 read `write|fs_write|str_replace` as one fnmatch literal, so this used to double as proof that a pipe
    is not alternation. 0.14.0 reads it as three patterns, which is a host change, not a product one: the shipped
    entry keeps matcher `*`, so what is asserted here is the part that has to hold on either version, a matcher
    that does not cover the tool fires nothing.
    """
    h, root, _, conn = app
    record(h, conn)
    crew = tmp_path / "crew"
    handler = root / ".kiro" / "hooks" / "ossuary_hook.py"
    entries = [{**e, "command": e["command"].replace(str(HANDLER), str(handler))} for e in register_hooks.hook_entries()]
    other = {**entries[0], "id": "other-matcher", "matcher": "str_replace"}
    register_hooks.upsert_hooks(crew / "hooks.json", [*entries, other])
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV")}
    env["KIROCREW_HOME"] = str(crew)
    p = subprocess.run([str(HOST_PY), "-c", PROOF, str(crew), str(h.repo.path / P)], capture_output=True, text=True,
                       timeout=120, env=env, cwd=str(tmp_path))
    assert p.returncode == 0, p.stderr[-2000:]
    got = json.loads(p.stdout.strip().splitlines()[-1])
    print("\nstore-level fire:", json.dumps(got))
    write = {r["id"]: r for r in got["Write File"]}
    assert set(write) == {"ossuary-recall-gate"}, "an entry whose matcher misses the tool must not fire"
    assert write["ossuary-recall-gate"]["blocked"] and write["ossuary-recall-gate"]["exit"] == 2
    assert write["ossuary-recall-gate"]["stderr"].startswith(f"BLOCKED: no recall for {P} at ")
    assert [(r["id"], r["exit"], r["blocked"]) for r in got["Read File"]] == [("ossuary-recall-gate", 0, False)]
    assert {r["id"] for r in got["write"]} == {"ossuary-recall-gate"}


# ---- the doctor ----------------------------------------------------------------------------------
def _indexed_claim(app, path):
    """One claim of the shape the indexer writes, so a configured repository reads as indexed."""
    conn = trace_store.open_store(app / "data")
    try:
        with trace_store.write_txn(conn) as tx:
            tx.insert_claim(trace_store.PreparedClaim(
                repo_id="/tmp/installed-repo", subject=path, predicate="lives in", object=f"{path}:1-1",
                author_agent="index", commit_sha="0" * 40, scope_paths=(path,),
                anchors=(trace_store.PreparedAnchor("path_blob", path=path, blob_sha="0" * 40),)))
    finally:
        conn.close()


def test_doctor_fails_when_a_configured_repository_has_no_claims(tmp_path):
    """The CLI enable prints no indexer line, so the claim count is the proof that onEnable indexed."""
    crew = tmp_path / "crew"
    app = crew / "apps" / "ossuary"
    (app / "data").mkdir(parents=True)
    (app / "app.json").write_text(json.dumps({"name": "ossuary"}))
    (app / "data" / "config.json").write_text(json.dumps({"repoPath": "/tmp/empty-repo"}))
    trace_store.open_store(app / "data").close()
    env = dict(os.environ, HOME=str(tmp_path), KIROCREW_HOME=str(crew))
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "doctor.py")], capture_output=True, text=True,
                       env=env, timeout=120)
    assert p.returncode == 1, p.stdout[-1500:]
    assert "holds no claims: the enable's indexer failed" in p.stdout, p.stdout[-1500:]


def test_doctor_fails_when_a_configured_repository_has_no_ledger(tmp_path):
    crew = tmp_path / "crew"
    app = crew / "apps" / "ossuary"
    (app / "data").mkdir(parents=True)
    (app / "app.json").write_text(json.dumps({"name": "ossuary"}))
    (app / "data" / "config.json").write_text(json.dumps({"repoPath": "/tmp/unindexed-repo"}))
    env = dict(os.environ, HOME=str(tmp_path), KIROCREW_HOME=str(crew))
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "doctor.py")], capture_output=True, text=True,
                       env=env, timeout=120)
    assert p.returncode == 1, p.stdout[-1500:]
    assert "the enable's indexer never ran" in p.stdout, p.stdout[-1500:]


def test_onEnable_indexes_before_it_registers_hooks():
    """A git install carries no data/, so a register-first onEnable fails the doctor's ledger check and aborts
    the enable before index_repo can run. Path installs hid that by copying their ledger along."""
    setup = json.loads((ROOT / "app.json").read_text(encoding="utf-8"))["setup"]
    cmd = setup["onEnable"]
    assert "index_repo.py" in cmd and "register_hooks.py" in cmd
    assert cmd.index("index_repo.py") < cmd.index("register_hooks.py"), cmd


def test_a_fresh_install_with_no_ledger_still_enables(tmp_path):
    """A URL install ships no data/, and the doctor that register_hooks runs fails a configured repo with no
    ledger. The install enables only because index_repo runs first; this runs the two steps in that order."""
    h = rb.linear(tmp_path / "repo")
    app = tmp_path / "app"
    shutil.copytree(ROOT, app, ignore=shutil.ignore_patterns(
        ".git", "data", ".venv", "build-notes", "out", "node_modules", "__pycache__", ".hypothesis",
        ".pytest_cache", ".freebuff", ".ruff_cache"))
    data = app / "data"
    data.mkdir()
    (data / "config.json").write_text(json.dumps({"repoPath": str(h.repo.path)}))
    agents = tmp_path / ".kiro" / "agents"
    agents.mkdir(parents=True)
    (agents / "kirocrew.json").write_text(json.dumps({"mcpServers": {"ossuary:ossuary": {
        "command": sys.executable, "args": ["-s", str(app / "mcp" / "server.py")]}}}))
    env = {**os.environ, "HOME": str(tmp_path), "KIROCREW_HOME": str(tmp_path / "crew")}
    for step in ("index_repo.py", "register_hooks.py"):
        p = subprocess.run([sys.executable, str(app / "scripts" / step)], capture_output=True, text=True,
                           env=env, timeout=180)
        assert p.returncode == 0, f"{step}: {p.stdout[-3000:]}\n{p.stderr[-2000:]}"
    hooks = json.loads((tmp_path / "crew" / "hooks.json").read_text(encoding="utf-8"))
    assert [x["id"] for x in hooks["hooks"]] == list(register_hooks.HOOK_IDS)
    p = subprocess.run([sys.executable, str(app / "scripts" / "doctor.py")], capture_output=True, text=True,
                       env=env, timeout=180)
    assert p.returncode == 0, p.stdout[-3000:]
    assert "holds 0 claim(s)" not in p.stdout


def test_doctor_reports_the_installed_copy_s_repository_not_the_checkouts(tmp_path):
    """The doctor is run from a source tree but inspects the app the gateway registered.

    It used to read the source tree's own `data/config.json`, so a leftover path from a discarded run was
    printed as the repository the app audits: a clean report about the wrong app.
    """
    crew = tmp_path / "crew"
    app = crew / "apps" / "ossuary"
    (app / "data").mkdir(parents=True)
    (app / "app.json").write_text(json.dumps({"name": "ossuary"}))
    (app / "data" / "config.json").write_text(json.dumps({"repoPath": "/tmp/installed-repo"}))
    _indexed_claim(app, "a.py")
    env = dict(os.environ, HOME=str(tmp_path), KIROCREW_HOME=str(crew))
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "doctor.py")], capture_output=True, text=True,
                       env=env, timeout=120)
    assert "/tmp/installed-repo" in p.stdout, p.stdout[-1500:]
    assert f"the installed app at {app}" in p.stdout


def test_doctor_flags_hooks_written_after_the_gateway_started():
    """A running gateway loads hooks.json once at start, so an enable that writes it later leaves the gate inert."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import doctor
    assert doctor.hooks_after_start(200.0, 100.0) is True
    assert doctor.hooks_after_start(100.0, 200.0) is False
    assert doctor.hooks_after_start(100.0, 100.0) is False
    assert doctor.hooks_after_start(None, 100.0) is False
    assert doctor.hooks_after_start(200.0, None) is False


def test_doctor_names_the_missing_server_and_the_repair_and_exits_1(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path), KIROCREW_HOME=str(tmp_path / "crew"))
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "doctor.py")], capture_output=True, text=True,
                       timeout=60, env=env)
    assert p.returncode == 1
    assert "FAIL  MCP server ossuary:" in p.stdout and "ossuary:ossuary" in p.stdout
    assert "repair: python3 scripts/register_hooks.py" in p.stdout
    assert "ok    hook handler exits 2 on an empty PreToolUse event" in p.stdout
    assert "ok    10 declared paths exist" in p.stdout


def test_doctor_passes_with_hooks_and_a_resolvable_entry(tmp_path):
    """Green with hooks registered, an MCP entry that answers and a ledger that holds claims.

    The installed copy is built here on purpose. `data_dir` prefers `~/.kiro/crew/apps/<name>`, and without one the
    doctor falls back to this checkout's own `data/config.json`, so a developer whose `data/ledger/` was emptied
    failed this test for local state that has nothing to do with the behaviour it covers.
    """
    crew, agents = tmp_path / "crew", tmp_path / ".kiro" / "agents"
    agents.mkdir(parents=True)
    (agents / "kirocrew.json").write_text(json.dumps({"mcpServers": {"ossuary:ossuary": {
        "command": sys.executable, "args": ["-s", str(ROOT / "mcp" / "server.py")]}}}))
    register_hooks.upsert_hooks(crew / "hooks.json", register_hooks.hook_entries(register_hooks.preferred()))
    app = crew / "apps" / "ossuary"
    (app / "data").mkdir(parents=True)
    (app / "app.json").write_text(json.dumps({"name": "ossuary"}))
    (app / "data" / "config.json").write_text(json.dumps({"repoPath": "/tmp/installed-repo"}))
    _indexed_claim(app, "a.py")
    env = dict(os.environ, HOME=str(tmp_path), KIROCREW_HOME=str(crew))
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "doctor.py")], capture_output=True, text=True,
                       timeout=60, env=env)
    assert p.returncode == 0, p.stdout
    assert "MCP server ossuary answered from /tmp with 5 tools" in p.stdout


def test_doctor_notes_a_claim_anchored_in_build_output(tmp_path):
    """The index skips `dist/` now, and the append-only store keeps what was written before that rule.

    The note is how an operator learns that the two bundle rows in the Docket are history, not a live defect, and
    that only a rebuilt ledger removes them.
    """
    crew = tmp_path / "crew"
    app = crew / "apps" / "ossuary"
    (app / "data").mkdir(parents=True)
    (app / "app.json").write_text(json.dumps({"name": "ossuary"}))
    conn = trace_store.open_store(app / "data")
    try:
        with trace_store.write_txn(conn) as tx:
            tx.insert_claim(trace_store.PreparedClaim(
                repo_id="/tmp/repo", subject="bundle", predicate="lives in", object="ui/dist/bundle.mjs:1-2",
                author_agent="index", commit_sha="0" * 40, scope_paths=("ui/dist/bundle.mjs",),
                anchors=(trace_store.PreparedAnchor("path_blob", path="ui/dist/bundle.mjs", blob_sha="0" * 40),)))
    finally:
        conn.close()
    env = dict(os.environ, HOME=str(tmp_path), KIROCREW_HOME=str(crew))
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "doctor.py")], capture_output=True, text=True,
                       timeout=120, env=env)
    assert "anchor a file under dist/, which the index skips now" in p.stdout, p.stdout[-1500:]
    assert "1 claim(s)" in p.stdout


def _tree_install(tmp_path, extra=(), replace=None):
    """A source checkout with two tracked files and an install of them that records that source."""
    src = tmp_path / "checkout"
    src.mkdir()
    (src / "app.json").write_text(json.dumps({"name": "ossuary"}))
    (src / "a.py").write_text("x = 1\n")
    for args in (["init", "-q"], ["add", "-A"],
                 ["-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "source"]):
        subprocess.run(["git", "-C", str(src), *args], check=True, capture_output=True, timeout=60)
    app = tmp_path / "crew" / "apps" / "ossuary"
    (app / "data").mkdir(parents=True)
    for name in ("app.json", "a.py"):
        shutil.copy(src / name, app / name)
    (app / "installed.json").write_text(json.dumps({"name": "ossuary", "source": str(src)}))
    for rel in extra:
        (app / rel).parent.mkdir(parents=True, exist_ok=True)
        (app / rel).write_text("private\n")
    if replace:
        (app / replace[0]).write_text(replace[1])
    return {**os.environ, "HOME": str(tmp_path), "KIROCREW_HOME": str(tmp_path / "crew")}


def test_doctor_passes_the_tree_check_when_the_install_matches_its_source(tmp_path):
    """The recorded source is the list of files the install should hold, and the bytes it should hold."""
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "doctor.py")], capture_output=True, text=True,
                       env=_tree_install(tmp_path), timeout=120)
    assert "matches its source" in p.stdout and "2 files, same bytes" in p.stdout, p.stdout[-1500:]


def test_doctor_fails_when_the_install_carries_a_file_its_source_does_not(tmp_path):
    """A path install copies ignored folders, and nothing above said so: the tree comparison is that report."""
    env = _tree_install(tmp_path, extra=("AGENTS.md", "build-notes/notes.md"))
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "doctor.py")], capture_output=True, text=True,
                       env=env, timeout=120)
    assert "are not in its source" in p.stdout, p.stdout[-1500:]
    assert "AGENTS.md" in p.stdout and "build-notes/notes.md" in p.stdout
    assert "install from the git URL" in p.stdout


def test_doctor_fails_when_the_install_predates_its_source(tmp_path):
    """Both trees have the same names there, so only the bytes say the install is serving the old code."""
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "doctor.py")], capture_output=True, text=True,
                       env=_tree_install(tmp_path, replace=("a.py", "x = 2\n")), timeout=120)
    assert "differ from" in p.stdout and "a.py" in p.stdout, p.stdout[-1500:]
    assert "kirocrew app update ossuary" in p.stdout
