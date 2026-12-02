"""The index: symbol discovery, the claims it writes, and what they do to recall and the gate.

Generated repositories and temporary stores only. What is asserted here is the whole promise of the index: the
Docket is not empty on a repository nobody has asked an agent about, a moved definition is superseded without
anyone calling a tool, and an observation never gates an edit or crowds a recall answer.
"""
import os

import pytest

from backend import indexer, recall, trace_store, validity
from tests import repo_builder as rb
from tests.gitrepo import GitRepo

PY = "src/p.py"


def rid(repo):
    return os.path.realpath(str(repo.path))


@pytest.fixture
def app(tmp_path):
    h = rb.linear(tmp_path / "repo")
    data = tmp_path / "data"
    conn = trace_store.open_store(data)
    yield h, conn, data
    conn.close()


# ---- discovery --------------------------------------------------------------------------------
def test_discovery_reads_python_defs_and_classes_with_their_methods():
    source = ("class Service:\n    def pay(self):\n        return 1\n\n    async def stop(self):\n        pass\n\n\n"
              "async def helper():\n    def inner():\n        pass\n")
    assert validity.discover_symbols(source, PY) == ["Service", "Service.pay", "Service.stop", "helper"]
    for name in validity.discover_symbols(source, PY):
        assert isinstance(validity.locate(source, "python", name), validity.Located), name


def test_discovery_reads_brace_language_declarations():
    js = "export function pay() {\n  return 1;\n}\nconst helper = () => 1;\nclass Book {\n}\n"
    assert validity.discover_symbols(js, "src/s.js") == ["pay", "helper", "Book"]
    go = "func Pay() int {\n\treturn 1\n}\n"
    assert validity.discover_symbols(go, "src/s.go") == ["Pay"]


def test_discovery_answers_nothing_for_a_language_the_locator_cannot_read():
    assert validity.discover_symbols("def cited():\n    return 1\n", "README.md") == []


# ---- the claims the index writes ---------------------------------------------------------------
def test_index_writes_one_valid_claim_per_definition(app):
    h, conn, _ = app
    out = indexer.index_repo(conn, str(h.repo.path), rid(h.repo))
    assert out["recorded"] == 2 and out["files"] == 1
    rows = conn.execute("SELECT c.claim_text, c.predicate, c.author_agent, d.state FROM claims c "
                        "JOIN dockets d ON d.claim_id = c.claim_id ORDER BY c.subject").fetchall()
    assert [(r["claim_text"], r["state"]) for r in rows] == [
        ("cited lives in src/p.py:1-2", "VALID"), ("neighbour lives in src/p.py:5-6", "VALID")]
    assert {r["predicate"] for r in rows} == {"lives in"} and {r["author_agent"] for r in rows} == {"index"}


def test_an_index_claim_carries_the_blob_and_the_span(app):
    h, conn, _ = app
    indexer.index_repo(conn, str(h.repo.path), rid(h.repo))
    cid = conn.execute("SELECT claim_id FROM claims WHERE subject = 'cited'").fetchone()[0]
    kinds = {a.kind: a for a in trace_store.get_anchors(conn, cid)}
    assert set(kinds) == {"path_blob", "symbol_span"}
    assert kinds["path_blob"].blob_sha == trace_store.git_blob_sha(str(h.repo.path), h.repo.head(), PY)
    assert kinds["symbol_span"].symbol == "cited" and kinds["symbol_span"].path == PY
    assert trace_store.get_claim(conn, cid).scope_paths == (PY,)


def test_a_second_run_changes_nothing(app):
    h, conn, _ = app
    first = indexer.index_repo(conn, str(h.repo.path), rid(h.repo))
    snapshot = conn.execute("SELECT count(*) FROM claims").fetchone()[0]
    second = indexer.index_repo(conn, str(h.repo.path), rid(h.repo))
    assert first["recorded"] == 2 and second["recorded"] == 0 and second["existing"] == 2
    assert conn.execute("SELECT count(*) FROM claims").fetchone()[0] == snapshot


def test_a_class_with_methods_is_claimed_by_its_methods_not_by_itself(tmp_path):
    """One edit must produce one superseded row: a class span moves with every method in its body."""
    repo = GitRepo(tmp_path / "repo")
    repo.commit({"src/s.py": "class Service:\n    def pay(self):\n        return 1\n\n    def stop(self):\n        pass\n"})
    conn = trace_store.open_store(tmp_path / "data")
    try:
        out = indexer.index_repo(conn, str(repo.path), os.path.realpath(str(repo.path)))
        assert out["recorded"] == 2
        assert sorted(r[0] for r in conn.execute("SELECT subject FROM claims")) == ["Service.pay", "Service.stop"]
    finally:
        conn.close()


def test_a_name_that_two_files_share_is_not_claimed(tmp_path):
    repo = GitRepo(tmp_path / "repo")
    repo.commit({"src/a.py": "def run():\n    return 1\n", "src/b.py": "def run():\n    return 2\n",
                 "src/c.py": "def unique():\n    return 3\n"})
    conn = trace_store.open_store(tmp_path / "data")
    try:
        out = indexer.index_repo(conn, str(repo.path), os.path.realpath(str(repo.path)))
        assert out["recorded"] == 1 and out["ambiguous"] == 2
        assert [r[0] for r in conn.execute("SELECT subject FROM claims")] == ["unique"]
    finally:
        conn.close()


def test_build_output_under_dist_is_not_indexed(tmp_path):
    repo = GitRepo(tmp_path / "repo")
    repo.commit({"src/app.mjs": "export function real() {\n  return 1;\n}\n",
                 "dist/bundle.mjs": "export function bundled() {\n  return 1;\n}\n"})
    conn = trace_store.open_store(tmp_path / "data")
    try:
        out = indexer.index_repo(conn, str(repo.path), os.path.realpath(str(repo.path)))
        assert out["recorded"] == 1 and out["files"] == 1
        assert [r[0] for r in conn.execute("SELECT subject FROM claims")] == ["real"]
    finally:
        conn.close()


# ---- the test a definition is cited to --------------------------------------------------------
def test_a_definition_named_by_exactly_one_test_is_cited_to_it(tmp_path):
    repo = GitRepo(tmp_path / "repo")
    repo.commit({"src/m.py": "def widget(height):\n    return height\n",
                 "tests/test_m.py": "def test_widget():\n    assert widget(2) == 2\n\n\ndef test_other():\n    assert True\n"})
    conn = trace_store.open_store(tmp_path / "data")
    try:
        out = indexer.index_repo(conn, str(repo.path), os.path.realpath(str(repo.path)))
        assert out["cited"] == 1
        cid = conn.execute("SELECT claim_id FROM claims WHERE subject = 'widget'").fetchone()[0]
        kinds = {a.kind: a for a in trace_store.get_anchors(conn, cid)}
        assert kinds["test_node"].test_node == "tests/test_m.py::test_widget"
        # A citation is a selector, and it resolves, so the claim stays VALID and is still an observation.
        assert trace_store.get_docket(conn, cid).state == "VALID"
        assert trace_store.get_claim(conn, cid).author_agent == "index"
        # A test function is not cited to itself just because its own body writes its name.
        own = conn.execute("SELECT claim_id FROM claims WHERE subject = 'test_other'").fetchone()[0]
        assert {a.kind for a in trace_store.get_anchors(conn, own)} == {"path_blob", "symbol_span"}
    finally:
        conn.close()


def test_a_test_that_merely_writes_the_name_does_not_cite_it(tmp_path):
    """`assert "widget" in out` names the definition without calling it; on a real repository that rule cited
    `Context.exit` to a test writing `sys.exit(` and `FakeClock.time` to any test with the word `time`."""
    repo = GitRepo(tmp_path / "repo")
    repo.commit({"src/m.py": "def widget(height):\n    return height\n",
                 "tests/test_m.py": "def test_message():\n    assert 'widget' in str(widget)\n"})
    conn = trace_store.open_store(tmp_path / "data")
    try:
        out = indexer.index_repo(conn, str(repo.path), os.path.realpath(str(repo.path)))
        assert out["cited"] == 0
    finally:
        conn.close()


def test_a_method_is_not_cited_because_a_bare_name_would_match_too_much(tmp_path):
    repo = GitRepo(tmp_path / "repo")
    repo.commit({"src/m.py": "class Box:\n    def open(self):\n        return 1\n",
                 "tests/test_m.py": "def test_it():\n    open('x')\n"})
    conn = trace_store.open_store(tmp_path / "data")
    try:
        out = indexer.index_repo(conn, str(repo.path), os.path.realpath(str(repo.path)))
        assert out["recorded"] == 2 and out["cited"] == 0
        cid = conn.execute("SELECT claim_id FROM claims WHERE subject = 'Box.open'").fetchone()[0]
        assert {a.kind for a in trace_store.get_anchors(conn, cid)} == {"path_blob", "symbol_span"}
    finally:
        conn.close()


def test_two_tests_naming_a_definition_leave_it_uncited(tmp_path):
    repo = GitRepo(tmp_path / "repo")
    repo.commit({"src/m.py": "def widget(height):\n    return height\n",
                 "tests/test_m.py": "def test_one():\n    assert widget(1) == 1\n\n\ndef test_two():\n    assert widget(2) == 2\n"})
    conn = trace_store.open_store(tmp_path / "data")
    try:
        out = indexer.index_repo(conn, str(repo.path), os.path.realpath(str(repo.path)))
        assert out["cited"] == 0
        cid = conn.execute("SELECT claim_id FROM claims WHERE subject = 'widget'").fetchone()[0]
        assert {a.kind for a in trace_store.get_anchors(conn, cid)} == {"path_blob", "symbol_span"}
    finally:
        conn.close()


def test_a_superseded_claim_keeps_its_citation_when_the_test_still_resolves(tmp_path):
    repo = GitRepo(tmp_path / "repo")
    repo.commit({"src/m.py": "def widget(height):\n    return height\n",
                 "tests/test_m.py": "def test_widget():\n    assert widget(2) == 2\n"}, "R: record")
    conn = trace_store.open_store(tmp_path / "data")
    try:
        indexer.index_repo(conn, str(repo.path), os.path.realpath(str(repo.path)))
        old = conn.execute("SELECT claim_id FROM claims WHERE subject = 'widget'").fetchone()[0]
        repo.commit({"src/m.py": "def widget(height):\n    return height + 1\n"}, "C: widget moves")
        indexer.maintain(conn, str(repo.path), repo_id=os.path.realpath(str(repo.path)))
        new = conn.execute("SELECT claim_id FROM claims WHERE subject = 'widget' AND claim_id != ?",
                           (old,)).fetchone()[0]
        assert trace_store.get_claim(conn, new).supersedes == old
        kinds = {a.kind: a for a in trace_store.get_anchors(conn, new)}
        assert kinds["test_node"].test_node == "tests/test_m.py::test_widget"
    finally:
        conn.close()


# ---- following the repository -----------------------------------------------------------------
def test_a_moved_definition_is_rechecked_then_superseded_by_what_is_there_now(app):
    h, conn, _ = app
    indexer.index_repo(conn, str(h.repo.path), rid(h.repo))
    old = conn.execute("SELECT claim_id FROM claims WHERE subject = 'cited'").fetchone()[0]
    h.repo.commit({PY: rb.PY_BODY.format(n=99)}, "cited changes")

    counts = indexer.maintain(conn, str(h.repo.path), repo_id=rid(h.repo))
    assert counts["checked"] == 2 and counts["refreshed"] == 1

    docket = trace_store.get_docket(conn, old)
    assert docket.state == "SUPERSEDED"
    # The evidence of the drift survives the supersession: the old claim's last check is the STALE one.
    assert trace_store.get_latest_check(conn, old).outcome == "STALE"
    new = conn.execute("SELECT claim_id FROM claims WHERE subject = 'cited' AND claim_id != ?", (old,)).fetchone()[0]
    assert trace_store.get_docket(conn, new).state == "VALID"
    assert trace_store.get_claim(conn, new).supersedes == old
    # Only the definition that changed is replaced; its neighbour keeps its claim.
    assert conn.execute("SELECT count(*) FROM claims WHERE subject = 'neighbour'").fetchone()[0] == 1


def test_a_definition_that_disappears_is_left_for_a_person_and_replaced_by_nothing(app):
    """The locator cannot tell a deleted definition from one it can no longer read, so the claim reads
    UNVERIFIABLE and the refresh leaves it alone. Recording a replacement would be inventing an answer."""
    h, conn, _ = app
    indexer.index_repo(conn, str(h.repo.path), rid(h.repo))
    h.repo.commit({PY: "def neighbour():\n    return 1\n"}, "cited is removed")
    indexer.maintain(conn, str(h.repo.path), repo_id=rid(h.repo))
    rows = conn.execute("SELECT d.state FROM claims c JOIN dockets d ON d.claim_id = c.claim_id "
                        "WHERE c.subject = 'cited'").fetchall()
    assert [r[0] for r in rows] == ["UNVERIFIABLE"]
    assert conn.execute("SELECT count(*) FROM claims WHERE subject = 'cited'").fetchone()[0] == 1


def test_revalidation_follows_the_commit_not_the_claim_order(tmp_path):
    """A changed definition must be found even when it is last in claim order and the run is capped."""
    repo = GitRepo(tmp_path / "repo")
    files = {f"src/m{i}.py": f"def f{i}():\n    return {i}\n" for i in range(10)}
    repo.commit(files)
    conn = trace_store.open_store(tmp_path / "data")
    try:
        indexer.index_repo(conn, str(repo.path), os.path.realpath(str(repo.path)))
        before = conn.execute("SELECT count(*) FROM checks").fetchone()[0]
        repo.commit({"src/m9.py": "def f9():\n    return 99\n"}, "the last file changes")
        checked = indexer.revalidate(conn, str(repo.path), os.path.realpath(str(repo.path)), max_claims=2)
        assert checked == 1
        assert conn.execute("SELECT count(*) FROM checks").fetchone()[0] == before + 1
        states = dict(conn.execute("SELECT c.subject, d.state FROM claims c JOIN dockets d ON d.claim_id = c.claim_id"))
        assert states["f9"] == "STALE" and states["f0"] == "VALID"
    finally:
        conn.close()


def test_revalidate_leaves_a_claim_whose_file_did_not_move_alone(app):
    h, conn, _ = app
    indexer.index_repo(conn, str(h.repo.path), rid(h.repo))
    before = {r[0] for r in conn.execute("SELECT claim_id FROM checks")}
    h.repo.commit({"other/f0.txt": "unrelated\n"}, "unrelated work")
    indexer.revalidate(conn, str(h.repo.path), rid(h.repo))
    after = {r[0] for r in conn.execute("SELECT claim_id FROM checks")}
    # Every claim is re-read once at the new HEAD; nothing is left unvalidated, and no claim is replaced.
    assert len(after) == 2 and len(before) == 2
    assert {r[0] for r in conn.execute("SELECT state FROM dockets")} == {"VALID"}


# ---- what an observation must not do -----------------------------------------------------------
def test_recall_does_not_serve_index_claims(app):
    h, conn, _ = app
    indexer.index_repo(conn, str(h.repo.path), rid(h.repo))
    env = recall.recall_claims(conn, str(h.repo.path), rid(h.repo), "cited")
    assert env["current"] == [] and env["history"] == []
    assert env["completeness"]["matched"] == 0


def test_an_index_claim_does_not_cover_a_path_for_the_gate(app):
    h, conn, _ = app
    indexer.index_repo(conn, str(h.repo.path), rid(h.repo))
    assert recall.path_is_covered(conn, rid(h.repo), PY) is False


def test_an_agents_belief_about_a_definition_does_not_suppress_the_observation(app):
    """Two sentences about one symbol, one belief and one observation: neither hides the other."""
    h, conn, _ = app
    repo = str(h.repo.path)
    head = trace_store.resolve_head(repo)
    ci = trace_store.ClaimInput(
        repo_id=rid(h.repo), subject="cited", predicate="returns", object="1", author_agent="archivist",
        anchors=(trace_store.AnchorInput("symbol_span", path=PY, symbol="cited",
                                         span_sha=validity.compute_span_sha(repo, head, PY, "cited")),),
        scope_paths=(PY,))
    trace_store.record_claim(conn, repo, ci, checker=validity.checker_for(repo))
    assert indexer.index_repo(conn, repo, rid(h.repo))["recorded"] == 2
    assert sorted(r[0] for r in conn.execute("SELECT subject FROM claims WHERE predicate = 'lives in'")) == [
        "cited", "neighbour"]


def test_a_belief_the_agent_recorded_still_covers_the_path_and_is_still_served(app):
    h, conn, _ = app
    repo = str(h.repo.path)
    indexer.index_repo(conn, repo, rid(h.repo))
    head = trace_store.resolve_head(repo)
    ci = trace_store.ClaimInput(
        repo_id=rid(h.repo), subject="cited", predicate="returns", object="1", author_agent="archivist",
        anchors=(trace_store.AnchorInput("symbol_span", path=PY, symbol="cited",
                                         span_sha=validity.compute_span_sha(repo, head, PY, "cited")),),
        scope_paths=(PY,))
    trace_store.record_claim(conn, repo, ci, checker=validity.checker_for(repo))
    assert recall.path_is_covered(conn, rid(h.repo), PY) is True
    env = recall.recall_claims(conn, repo, rid(h.repo), "cited")
    assert [e["claim_text"] for e in env["current"]] == ["cited returns 1"]
