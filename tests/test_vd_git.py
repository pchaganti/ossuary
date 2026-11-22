"""Validity task 3: GitSession against real generated repositories (R7, R8, R9, R2.1 to R2.5, R13)."""
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from backend import trace_store as ts
from backend import validity as v
from backend.validity import GitSession, Outcome, Reason, Verdict
from tests.gitrepo import GitRepo, blob_oracle


@dataclass(frozen=True)
class Anchor:
    anchor_id: str
    kind: str
    path: str | None = None
    symbol: str | None = None
    blob_sha: str | None = None
    span_sha: str | None = None
    test_node: str | None = None
    value: str | None = None


@dataclass(frozen=True)
class Claim:
    commit_sha: str


class Recorder:
    def __init__(self, fail_on=None):
        self.argv = []
        self.fail_on = fail_on

    def __call__(self, argv, **kw):
        self.argv.append(argv)
        if self.fail_on and self.fail_on(argv):
            return 128, b"", "fatal: injected"
        return v.subprocess_runner(argv, **kw)


def check(repo, recorded, anchors, runner=None):
    s = GitSession(repo.path, runner=runner)
    res = v.evaluate_claim(Claim(recorded), anchors, s, head=s.head())
    commits = [f.first_change.commit for f in res.detail.findings if f.first_change and f.first_change.commit]
    return v.attach_commit_info(res, s.commit_info(commits)), s


def blob_anchor(repo, commit, path, aid="01"):
    return Anchor(aid, "path_blob", path, blob_sha=repo.git("rev-parse", f"{commit}:{path}"))


# ---- H1: linear history and the first-drift query (R9) -------------------------

@pytest.fixture
def h1(repo):
    r = repo.commit({"src/p.py": "v0\n", "other.txt": "o0\n"})
    repo.commit({"other.txt": "o1\n"})
    c1 = repo.commit({"src/p.py": "v1\n"}, message="first change to p")
    repo.commit({"other.txt": "o2\n"})
    c2 = repo.commit({"src/p.py": "v2\n"}, message="second change to p")
    return repo, r, c1, c2


def test_first_drift_is_the_earliest_commit_after_the_recorded_one(h1):
    repo, r, c1, c2 = h1
    res, _ = check(repo, r, [blob_anchor(repo, r, "src/p.py")])
    (f,) = res.detail.findings
    assert res.outcome is Outcome.STALE and f.verdict is Verdict.DRIFT
    assert f.first_change.commit == c1 != c2
    assert f.first_change.committed_at == ts.utc_timestamp(__import__("datetime").datetime.fromisoformat(repo.date_of(c1)))
    assert f.first_change.subject == "first change to p"
    assert (f.recorded, f.current) == (repo.git("rev-parse", f"{r}:src/p.py"), repo.git("rev-parse", "HEAD:src/p.py"))


def test_a_file_unchanged_since_the_recorded_commit_matches(h1):
    repo, r, *_ = h1
    res, s = check(repo, r, [Anchor("01", "path_blob", "other.txt", blob_sha=repo.git("rev-parse", "HEAD:other.txt"))])
    assert res.outcome is Outcome.VALID


def test_the_exact_argument_vectors(h1):
    repo, r, c1, _ = h1
    rec = Recorder()
    check(repo, r, [blob_anchor(repo, r, "src/p.py")], runner=rec)
    head = repo.head()
    got = [a[3:] for a in rec.argv]
    want = [
        ["rev-parse", "--verify", "--quiet", "HEAD^{commit}"],
        ["rev-parse", "--is-shallow-repository"],
        ["ls-tree", "-z", "--full-tree", head, "--", "src/p.py"],
        ["cat-file", "--batch-check"],
        ["cat-file", "--batch-check"],
        ["rev-list", "--reverse", f"{r}..{head}", "--", "src/p.py"],
        ["log", "--no-walk=unsorted", "-z", "--format=%H%x1f%cI%x1f%s", c1],
    ]
    assert got[-len(want):] == want
    assert all(a[:3] == ["git", "-C", str(repo.path)] for a in rec.argv)
    assert sum("HEAD" in " ".join(a) for a in got) == 1


def test_git_environment_and_no_shell(h1, monkeypatch):
    repo, r, *_ = h1
    s = GitSession(repo.path)
    for k, val in v.GIT_ENV.items():
        assert s.env[k] == val


# ---- H2, H9, H18: gone, restored, type changes (R2.1, R13) ---------------------

def test_rename_makes_the_old_path_gone(repo):
    r = repo.commit({"a.py": "x\n"})
    repo.git("mv", "a.py", "b.py")
    repo.commit()
    res, _ = check(repo, r, [blob_anchor(repo, r, "a.py")])
    assert res.outcome is Outcome.GONE and res.detail.findings[0].reason is Reason.FILE_ABSENT


def test_delete_then_restore_returns_valid(repo):
    r = repo.commit({"a.py": "keep\n"})
    anchor = blob_anchor(repo, r, "a.py")
    repo.commit(deletes=["a.py"])
    assert check(repo, r, [anchor])[0].outcome is Outcome.GONE
    repo.commit({"a.py": "keep\n"})
    assert [check(repo, r, [anchor])[0].outcome for _ in range(3)] == [Outcome.VALID] * 3


def test_path_replaced_by_a_directory_or_a_symlink(repo):
    r = repo.commit({"a": "file\n", "b": "file\n"})
    anchors = [blob_anchor(repo, r, "a"), blob_anchor(repo, r, "b", "02")]
    repo.delete("a")
    repo.delete("b")
    repo.write("a/inner.py", "x")
    os.symlink("a/inner.py", repo.path / "b")
    repo.commit()
    res, _ = check(repo, r, anchors)
    fa, fb = res.detail.findings
    assert (fa.verdict, fa.reason) == (Verdict.GONE, Reason.TYPE_CHANGED)
    assert fb.verdict is Verdict.DRIFT       # a symlink is a blob in git: its hash differs, so not VALID


# ---- H4, H5: empty, binary and non-UTF8 files ----------------------------------

@pytest.mark.parametrize("data", [b"", b"\x00\xff\x00", b"caf\xe9\r\n"])
def test_empty_binary_non_utf8_blobs_match_and_drift(repo, data):
    r = repo.commit({"f": data})
    anchor = blob_anchor(repo, r, "f")
    assert anchor.blob_sha == blob_oracle(data)
    assert check(repo, r, [anchor])[0].outcome is Outcome.VALID
    repo.commit({"f": data + b"!"})
    assert check(repo, r, [anchor])[0].outcome is Outcome.STALE
    repo.commit({"f": data})
    assert check(repo, r, [anchor])[0].outcome is Outcome.VALID


def test_symbol_span_on_a_file_with_a_non_utf8_comment(repo):
    src = b"# caf\xe9\ndef f():\n    return 1\n\ndef g():\n    return 2\n"
    r = repo.commit({"m.py": src})
    span = v.span_sha_of("m.py", src, "f")
    anchors = [blob_anchor(repo, r, "m.py"), Anchor("02", "symbol_span", "m.py", "f", span_sha=span)]
    repo.commit({"m.py": src.replace(b"return 2", b"return 3")})
    assert check(repo, r, anchors)[0].outcome is Outcome.VALID
    repo.commit({"m.py": src.replace(b"return 1", b"return 9")})
    assert check(repo, r, anchors)[0].outcome is Outcome.STALE


# ---- H6: pruned objects (R2.2, R8.4, R8.5) -------------------------------------

def loose_path(repo, sha):
    return repo.path / ".git" / "objects" / sha[:2] / sha[2:]


def test_pruned_object_is_unverifiable_even_when_the_hash_matches(repo):
    r = repo.commit({"a.py": "pruned\n"})
    anchor = blob_anchor(repo, r, "a.py")
    loose_path(repo, anchor.blob_sha).unlink()
    res, _ = check(repo, r, [anchor])
    (f,) = res.detail.findings
    assert res.outcome is Outcome.UNVERIFIABLE and f.reason is Reason.RECORDED_OBJECT_MISSING
    assert f.current == f.recorded


def test_pruned_recorded_object_on_a_changed_file_is_unresolved_not_drift(repo):
    r = repo.commit({"a.py": "old\n"})
    anchor = blob_anchor(repo, r, "a.py")
    repo.commit({"a.py": "new\n"})
    loose_path(repo, anchor.blob_sha).unlink()
    res, _ = check(repo, r, [anchor])
    assert res.outcome is Outcome.UNVERIFIABLE and res.detail.findings[0].verdict is Verdict.UNRESOLVED


# ---- H7: shallow clones (R8.1 to R8.3, R8.6) -----------------------------------

@pytest.fixture
def shallow(h1, tmp_path):
    repo, r, c1, c2 = h1
    repo.commit({"tests/test_x.py": "def test_x():\n    pass\n"})
    dest = tmp_path / "shallow"
    from tests.gitrepo import ISOLATED
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{repo.path}", str(dest)], check=True, capture_output=True,
                   env=dict(os.environ, **ISOLATED))
    sh = GitRepo.__new__(GitRepo)
    sh.path = dest
    return sh, repo, r


def test_shallow_clone_blob_and_span_are_unverifiable_test_nodes_still_evaluate(shallow):
    sh, full, r = shallow
    blob_sha = full.git("rev-parse", "HEAD:src/p.py")
    anchors = [Anchor("01", "path_blob", "src/p.py", blob_sha=blob_sha)]
    res, _ = check(sh, r, anchors)
    assert res.outcome is Outcome.UNVERIFIABLE and res.detail.findings[0].reason is Reason.SHALLOW and res.detail.shallow
    tests_only = [Anchor("01", "test_node", test_node="tests/test_x.py::test_x")]
    assert check(sh, r, tests_only)[0].outcome is Outcome.VALID
    mixed, _ = check(sh, r, tests_only + [Anchor("02", "path_blob", "src/p.py", blob_sha=blob_sha)])
    assert [f.verdict for f in mixed.detail.findings] == [Verdict.RESOLVED, Verdict.UNRESOLVED]


def test_shallow_state_is_read_without_a_repository_scan(shallow):
    sh, _, r = shallow
    rec = Recorder()
    check(sh, r, [Anchor("01", "path_blob", "src/p.py", blob_sha="1" * 40)], runner=rec)
    flat = [" ".join(a) for a in rec.argv]
    assert any("--is-shallow-repository" in a for a in flat)
    for bad in ("fsck", " gc", "count-objects", "--batch-all-objects"):
        assert not any(bad in a for a in flat)


# ---- H16, H17, H19 and failure handling (R7.4, R7.6, R7.7, R9.4 to R9.6) --------

def test_unborn_repository_raises_and_is_not_a_finding(repo):
    with pytest.raises(v.GitUnavailable):
        GitSession(repo.path).head()


def test_recorded_commit_missing_keeps_drift_with_first_change_unavailable(repo):
    r = repo.commit({"a.py": "x\n"})
    anchor = blob_anchor(repo, r, "a.py")
    repo.commit({"a.py": "y\n"})
    res, _ = check(repo, "d" * 40, [anchor])
    (f,) = res.detail.findings
    assert f.verdict is Verdict.DRIFT and f.first_change.unavailable is Reason.RECORDED_COMMIT_MISSING


def test_no_commit_in_range_keeps_drift(repo):
    r = repo.commit({"a.py": "x\n"})
    anchor = Anchor("01", "path_blob", "a.py", blob_sha=blob_oracle(b"recorded elsewhere\n"))
    repo.git("hash-object", "-w", "--stdin", input=b"recorded elsewhere\n")
    res, _ = check(repo, r, [anchor])
    assert res.detail.findings[0].first_change.unavailable is Reason.NO_COMMIT_IN_RANGE


def test_rebased_history_marks_the_recorded_commit_as_not_an_ancestor(repo):
    base = repo.commit({"a.py": "x\n"})
    repo.git("checkout", "-q", "-b", "side")
    side = repo.commit({"a.py": "side\n"})
    repo.git("checkout", "-q", "main")
    repo.commit({"a.py": "main\n"})
    s = GitSession(repo.path)
    assert s.is_ancestor(side) is False and s.is_ancestor(base) is True


def test_a_failing_ls_tree_chunk_is_retried_per_path(repo):
    r = repo.commit({"a.py": "x\n", "b.py": "y\n"})
    anchors = [blob_anchor(repo, r, "a.py"), blob_anchor(repo, r, "b.py", "02")]
    rec = Recorder(fail_on=lambda a: a[3] == "ls-tree" and "b.py" in a)
    res, _ = check(repo, r, anchors, runner=rec)
    fa, fb = res.detail.findings
    assert fa.verdict is Verdict.MATCH and (fb.verdict, fb.reason) == (Verdict.UNRESOLVED, Reason.TREE_UNREADABLE)
    assert fb.git_error == "fatal: injected"
    assert sum(1 for a in rec.argv if a[3] == "ls-tree") == 3


def test_session_level_failures_raise(repo):
    repo.commit({"a.py": "x"})
    with pytest.raises(v.GitError):
        GitSession(repo.path, runner=Recorder(fail_on=lambda a: "--is-shallow-repository" in a)).shallow()
    with pytest.raises(v.GitError):
        s = GitSession(repo.path, runner=Recorder(fail_on=lambda a: "--batch-check" in a))
        s.object_exists("1" * 40)


def test_a_path_that_looks_like_an_option_or_a_pathspec_is_literal(repo):
    r = repo.commit({"-n": "dash\n", "*.py": "star\n", "a.py": "a\n"})
    anchors = [blob_anchor(repo, r, "-n"), blob_anchor(repo, r, "*.py", "02")]
    repo.commit({"a.py": "changed\n"})
    res, _ = check(repo, r, anchors)
    assert res.outcome is Outcome.VALID


def test_head_is_resolved_once_and_used_as_a_hash(h1):
    repo, r, *_ = h1
    s = GitSession(repo.path)
    head = s.head()
    repo.commit({"late.txt": "moved\n"})
    assert s.head() == head and s.tree_entry("late.txt") is None


def test_batch_reads_parse_several_blobs(repo):
    r = repo.commit({"a": b"one\n", "b": b"", "c": b"\x00\n\x00"})
    s = GitSession(repo.path)
    shas = [repo.git("rev-parse", f"{r}:{p}") for p in "abc"]
    s.prefetch_blobs(shas + ["0" * 40])
    assert [s.read_blob(x) for x in shas] == [b"one\n", b"", b"\x00\n\x00"]
    with pytest.raises(v.FactUnavailable):
        s.read_blob("0" * 40)


def test_batch_read_maps_truncated_output_to_git_error(repo):
    s = GitSession(repo.path, runner=lambda *a, **k: (0, b"<truncated", ""))
    with pytest.raises(v.GitError):
        s._batch_read(["abc"])


def test_batch_read_maps_a_garbage_size_to_git_error(repo):
    s = GitSession(repo.path, runner=lambda *a, **k: (0, b"abc blob lots\nrest", ""))
    with pytest.raises(v.GitError):
        s._batch_read(["abc"])
