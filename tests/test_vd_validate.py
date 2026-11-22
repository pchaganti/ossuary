"""Validity task 5: validate and validate_many end to end (acceptance 1 to 10; properties 1, 5; V1; R16, R17, R18.2)."""
import json
import random
import subprocess

import pytest
from hypothesis import given, settings, strategies as st

from backend import trace_store as ts
from backend import validity as v
from backend.trace_store import PreparedAnchor, PreparedClaim
from backend.validity import Outcome, Reason
from tests.gitrepo import GitRepo
from tests.test_vd_locator import CLICK


@pytest.fixture
def conn(tmp_path):
    c = ts.open_store(tmp_path / "data")
    yield c
    c.close()


def record(conn, repo, anchors, *, commit=None, subject="S", obj="O"):
    """Insert a claim whose anchors are captured at `commit` (default HEAD), as prepare_claim would."""
    commit = commit or repo.head()
    prepared = []
    for a in anchors:
        kind = a[0]
        if kind == "path_blob":
            prepared.append(PreparedAnchor("path_blob", path=a[1], blob_sha=repo.git("rev-parse", f"{commit}:{a[1]}")))
        elif kind == "symbol_span":
            src = repo.git("cat-file", "blob", f"{commit}:{a[1]}", input=b"")
            prepared.append(PreparedAnchor("symbol_span", path=a[1], symbol=a[2], span_sha=v.span_sha_of(a[1], src, a[2])))
        elif kind == "test_node":
            prepared.append(PreparedAnchor("test_node", test_node=a[1]))
        else:
            prepared.append(PreparedAnchor(kind, value="v"))
    with ts.write_txn(conn) as tx:
        return tx.insert_claim(PreparedClaim(repo_id="r", subject=subject, predicate="uses", object=obj, author_agent="t",
                                             commit_sha=commit, anchors=tuple(prepared))).claim_id


def outcome(conn, repo, cid, **kw):
    return v.validate(conn, repo.path, cid, **kw).outcome


TWO = "def neighbour():\n    return 1\n\n\ndef cited():\n    return 2\n"


# ---- acceptance 2, 9 (the precedence rule, H11) --------------------------------

def test_acceptance_9_span_decides_a_neighbour_edit(conn, repo):
    repo.commit({"m.py": TWO})
    both = record(conn, repo, [("path_blob", "m.py"), ("symbol_span", "m.py", "cited")])
    blob_only = record(conn, repo, [("path_blob", "m.py")])
    assert outcome(conn, repo, both) is Outcome.VALID and outcome(conn, repo, blob_only) is Outcome.VALID
    repo.commit({"m.py": TWO.replace("return 1", "return 10")})
    assert outcome(conn, repo, both) is Outcome.VALID
    assert outcome(conn, repo, blob_only) is Outcome.STALE
    repo.commit({"m.py": TWO.replace("return 2", "return 20")})
    res = v.validate(conn, repo.path, both)
    assert res.outcome is Outcome.STALE and res.detail.decisive == (ts.get_anchors(conn, both)[1].anchor_id,)


# ---- acceptance 10 (H10, Click shape) ------------------------------------------

def test_acceptance_10_cliRunner_init_in_a_generated_history(conn, repo):
    repo.commit({"src/click/testing.py": CLICK})
    cid = record(conn, repo, [("path_blob", "src/click/testing.py"), ("symbol_span", "src/click/testing.py", "CliRunner.__init__")])
    repo.commit({"src/click/testing.py": CLICK.replace("        self._output = output", "        self._output = output  # edited")})
    assert outcome(conn, repo, cid) is Outcome.VALID
    repo.commit({"src/click/testing.py": CLICK.replace("self.env = env or {}", "self.env = dict(env or {})")})
    assert outcome(conn, repo, cid) is Outcome.STALE


# ---- acceptance 4, property 5 (H9) ---------------------------------------------

def test_property_5_delete_and_restore_returns_valid_and_repeats_do_not_change_it(conn, repo):
    repo.commit({"a.py": "keep\n"})
    cid = record(conn, repo, [("path_blob", "a.py")])
    repo.commit(deletes=["a.py"])
    assert outcome(conn, repo, cid) is Outcome.GONE
    repo.commit({"a.py": "keep\n"})
    first = v.validate(conn, repo.path, cid)
    assert first.outcome is Outcome.VALID
    assert [v.validate(conn, repo.path, cid) for _ in range(2)] == [first, first]


def test_a_reverted_symbol_edit_matches_again(conn, repo):
    repo.commit({"m.py": TWO})
    cid = record(conn, repo, [("symbol_span", "m.py", "cited")])
    repo.commit({"m.py": TWO.replace("return 2", "return 3")})
    assert outcome(conn, repo, cid) is Outcome.STALE
    repo.commit({"m.py": TWO})
    assert outcome(conn, repo, cid) is Outcome.VALID


# ---- acceptance 3, property 1 --------------------------------------------------

@settings(max_examples=12)
@given(st.lists(st.sampled_from(["u1.txt", "u2.py", "docs/u3.md", "m.py"]), min_size=1, max_size=4), st.data())
def test_property_1_editing_an_unanchored_file_never_changes_the_outcome(tmp_path_factory, edits, data):
    base = tmp_path_factory.mktemp("p1")
    repo = GitRepo(base / "repo")
    repo.commit({"m.py": TWO, "a.py": "x\n", "u1.txt": "u\n", "u2.py": "def f():\n    pass\n", "docs/u3.md": "d\n"})
    conn = ts.open_store(base / "data")
    anchored = data.draw(st.sampled_from([[("path_blob", "a.py")], [("symbol_span", "m.py", "cited")],
                                          [("path_blob", "a.py"), ("symbol_span", "m.py", "cited")]]))
    cid = record(conn, repo, anchored)
    before = outcome(conn, repo, cid)
    anchored_paths = {a[1] for a in anchored}
    for i, path in enumerate(edits):
        if path in anchored_paths:
            continue
        repo.commit({path: f"edit {i}\n"})
        assert outcome(conn, repo, cid) is before
    conn.close()


def test_scope_paths_are_never_read(conn, repo):
    repo.commit({"a.py": "x\n"})
    with ts.write_txn(conn) as tx:
        cid = tx.insert_claim(PreparedClaim(repo_id="r", subject="s", predicate="p", object="o", author_agent="t",
                                            commit_sha=repo.head(), scope_paths=("nowhere/at/all",),
                                            anchors=(PreparedAnchor("path_blob", path="a.py", blob_sha=repo.git("rev-parse", "HEAD:a.py")),))).claim_id
    assert outcome(conn, repo, cid) is Outcome.VALID


def test_only_the_claims_paths_are_asked_of_the_tree(conn, repo):
    repo.commit({"a.py": "x\n", "tests/t.py": "def test_t():\n    pass\n", "z.py": "z\n"})
    cid = record(conn, repo, [("path_blob", "a.py"), ("test_node", "tests/t.py::test_t")])
    rec = []

    def runner(argv, **kw):
        rec.append(argv)
        return v.subprocess_runner(argv, **kw)

    v.validate(conn, repo.path, cid, runner=runner)
    asked = [a[a.index("--") + 1:] for a in rec if a[3] == "ls-tree"]
    assert sorted(p for chunk in asked for p in chunk) == ["a.py", "tests/t.py"]


# ---- acceptance 1, 2, 5, 6, 7, 8 -----------------------------------------------

def test_acceptance_5_deleted_test_node_is_unverifiable(conn, repo):
    repo.commit({"tests/t.py": "def test_a():\n    pass\n"})
    cid = record(conn, repo, [("test_node", "tests/t.py::test_a")])
    assert outcome(conn, repo, cid) is Outcome.VALID
    repo.commit({"tests/t.py": "def test_b():\n    pass\n"})
    assert outcome(conn, repo, cid) is Outcome.UNVERIFIABLE
    assert outcome(conn, repo, cid, rerun_tests=True) is Outcome.UNVERIFIABLE


def test_acceptance_5_failing_test_with_rerun_is_refuted(conn, repo):
    repo.commit({"tests/t.py": "def test_a():\n    assert True\n"})
    cid = record(conn, repo, [("test_node", "tests/t.py::test_a")])
    repo.commit({"tests/t.py": "def test_a():\n    assert False\n"})
    assert outcome(conn, repo, cid) is Outcome.VALID           # shallow: the node still resolves (Disagreement 3)
    assert outcome(conn, repo, cid, rerun_tests=True) is Outcome.REFUTED
    assert v.needs_rerun(conn, repo.path, cid) is True


def test_needs_rerun_runs_one_rev_list_per_test_file_not_per_anchor(conn, repo):
    repo.commit({"tests/t.py": "def test_a():\n    pass\ndef test_b():\n    pass\n"})
    cid = record(conn, repo, [("test_node", "tests/t.py::test_a"), ("test_node", "tests/t.py::test_b")])
    calls = []

    def runner(argv, **k):
        calls.append(argv)
        return v.subprocess_runner(argv, **k)

    assert v.needs_rerun(conn, repo.path, cid, runner=runner) is False
    assert sum(1 for a in calls if "rev-list" in a) == 1


def test_needs_rerun_is_false_when_the_test_file_is_untouched(conn, repo):
    repo.commit({"tests/t.py": "def test_a():\n    pass\n", "a.py": "x"})
    cid = record(conn, repo, [("test_node", "tests/t.py::test_a")])
    repo.commit({"a.py": "y"})
    assert v.needs_rerun(conn, repo.path, cid) is False


def test_acceptance_6_shallow_clone(conn, repo, tmp_path):
    repo.commit({"a.py": "x\n", "tests/t.py": "def test_a():\n    pass\n"})
    blob = record(conn, repo, [("path_blob", "a.py")])
    tests_only = record(conn, repo, [("test_node", "tests/t.py::test_a")])
    from tests.gitrepo import ISOLATED
    import os
    dest = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{repo.path}", str(dest)], check=True, capture_output=True,
                   env=dict(os.environ, **ISOLATED))
    assert v.validate(conn, dest, blob).outcome is Outcome.UNVERIFIABLE
    assert v.validate(conn, dest, tests_only).outcome is Outcome.VALID


def test_acceptance_7_first_drift_commit_and_date(conn, repo):
    repo.commit({"p.py": "0\n", "o.txt": "0"})
    cid = record(conn, repo, [("path_blob", "p.py")])
    repo.commit({"o.txt": "1"})
    c1 = repo.commit({"p.py": "1\n"}, message="first")
    repo.commit({"p.py": "2\n"}, message="second")
    (f,) = v.validate(conn, repo.path, cid).detail.findings
    assert f.first_change.commit == c1 and f.first_change.subject == "first"
    assert f.first_change.committed_at.endswith("Z")


def test_acceptance_8_pruned_object_is_not_valid_even_when_hashes_match(conn, repo):
    repo.commit({"a.py": "pruned\n"})
    cid = record(conn, repo, [("path_blob", "a.py")])
    sha = ts.get_anchors(conn, cid)[0].blob_sha
    (repo.path / ".git" / "objects" / sha[:2] / sha[2:]).unlink()
    res = v.validate(conn, repo.path, cid)
    assert res.outcome is Outcome.UNVERIFIABLE and res.detail.findings[0].reason is Reason.RECORDED_OBJECT_MISSING


def test_evidence_free_claim_reaches_validate_as_unverifiable(conn, repo):
    repo.commit({"a.py": "x"})
    cid = record(conn, repo, [("config_key",), ("external",)])
    assert outcome(conn, repo, cid) is Outcome.UNVERIFIABLE


def test_unknown_claim_raises_before_git(conn, repo):
    repo.commit({"a.py": "x"})
    calls = []
    with pytest.raises(ts.UnknownClaim):
        v.validate_many(conn, repo.path, ["01NOPE0000000000000000000"], runner=lambda *a, **k: calls.append(a))
    assert calls == []


def test_r12_13_no_process_but_git_without_rerun(conn, repo, monkeypatch):
    repo.commit({"a.py": "x\n", "tests/t.py": "def test_a():\n    pass\n"})
    cid = record(conn, repo, [("path_blob", "a.py"), ("test_node", "tests/t.py::test_a")])
    seen = []
    real = subprocess.Popen

    class Spy(real):
        def __init__(self, argv, *a, **k):
            seen.append(argv[0])
            super().__init__(argv, *a, **k)

    monkeypatch.setattr(subprocess, "Popen", Spy)
    v.validate(conn, repo.path, cid)
    assert seen and set(seen) == {"git"}


# ---- R16: batch ----------------------------------------------------------------

@pytest.fixture
def screen(tmp_path):
    """The fixture screen: 50 claims, 40 distinct paths, 10 drifted, 5 distinct recorded commits."""
    repo = GitRepo(tmp_path / "screen")
    conn = ts.open_store(tmp_path / "sdata")
    files = {f"src/m{i:02d}.py": f"def f{i}():\n    return {i}\n" for i in range(40)}
    repo.commit(files)
    ids = []
    for c in range(5):
        commit = repo.commit({f"notes/{c}.txt": str(c)})
        for k in range(10):
            i = c * 8 + (k % 8)          # 40 distinct paths; two claims per commit reuse a path at that commit
            anchors = [("path_blob", f"src/m{i:02d}.py")]
            if k % 3 == 0:
                anchors.append(("symbol_span", f"src/m{i:02d}.py", f"f{i}"))
            ids.append(record(conn, repo, anchors, commit=commit, subject=f"S{c}{k}"))
    repo.commit({f"src/m{i:02d}.py": f"def f{i}():\n    return {i + 100}\n" for i in range(0, 40, 4)})
    return conn, repo, ids


def test_r16_fixture_screen_stays_within_25_git_processes(screen):
    conn, repo, ids = screen
    rec = []

    def runner(argv, **kw):
        rec.append(argv[3])
        return v.subprocess_runner(argv, **kw)

    results = v.validate_many(conn, repo.path, ids, runner=runner)
    assert len(results) == 50 and {r.outcome for r in results} == {Outcome.VALID, Outcome.STALE}
    work = [a for a in rec if a != "--version"]
    assert len(work) <= 25, work
    assert work.count("ls-tree") == 1 and work.count("rev-parse") == 2 and work.count("log") == 1
    assert sum(1 for r in results if r.outcome is Outcome.STALE) == 15     # k in {0, 4, 8} at each of 5 commits
    assert work.count("rev-list") == 10 and work.count("merge-base") == 5
    print("git processes for the fixture screen:", len(work), dict((k, work.count(k)) for k in sorted(set(work))))


def test_v1_batch_results_do_not_depend_on_order_and_equal_single_calls(screen):
    conn, repo, ids = screen
    want = v.validate_many(conn, repo.path, ids)
    shuffled = list(ids) + ids[:5]
    random.Random(7).shuffle(shuffled)
    assert v.validate_many(conn, repo.path, shuffled) == want
    assert [r.claim_id for r in want] == sorted(ids)
    for r in want[:8]:
        single = v.validate(conn, repo.path, r.claim_id)
        assert (single.outcome, single.detail) == (r.outcome, r.detail)


def test_r18_2_the_same_state_gives_byte_identical_detail(screen):
    conn, repo, ids = screen
    a = [json.dumps(r.detail.to_json(r.outcome), sort_keys=True) for r in v.validate_many(conn, repo.path, ids)]
    b = [json.dumps(r.detail.to_json(r.outcome), sort_keys=True) for r in v.validate_many(conn, repo.path, ids)]
    assert a == b
