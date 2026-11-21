"""Validity task 4: one pytest process per node and its classification (R11.5, R12; history H12, H13)."""
import os
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

from backend import validity as v
from backend.validity import JunitCounts, Outcome, Reason, Verdict

PY = sys.executable  # the venv interpreter, which has pytest


@dataclass(frozen=True)
class Anchor:
    anchor_id: str
    kind: str = "test_node"
    path: str | None = None
    symbol: str | None = None
    blob_sha: str | None = None
    span_sha: str | None = None
    test_node: str | None = None
    value: str | None = None


@dataclass(frozen=True)
class Claim:
    commit_sha: str


H12 = {
    "tests/test_cases.py": '''\
import pytest, time, subprocess, pathlib

@pytest.fixture
def broken():
    raise RuntimeError("fixture failed")

def test_pass():
    assert True

def test_fail():
    assert 1 == 2

def test_setup_error(broken):
    pass

@pytest.mark.skip(reason="not today")
def test_skipped():
    pass

def test_sleeps():
    child = subprocess.Popen(["sleep", "60"])
    pathlib.Path("child.pid").write_text(str(child.pid))
    time.sleep(60)
''',
    "tests/test_syntax.py": "def test_x(:\n    pass\n",
    "tests/test_import.py": "import module_that_does_not_exist\n\ndef test_x():\n    pass\n",
}


@pytest.fixture(scope="module")
def h12(tmp_path_factory):
    from tests.gitrepo import GitRepo
    repo = GitRepo(tmp_path_factory.mktemp("h12") / "repo")
    head = repo.commit(H12)
    return repo, head


def deep(repo, head, nodes, **kw):
    s = v.DeepSession(repo.path, **kw)
    anchors = [Anchor(f"{i:02d}", test_node=n) for i, n in enumerate(nodes)]
    res = v.evaluate_claim(Claim(head), anchors, s, head=s.head(), rerun_tests=True, runs=s.runs)
    s.assert_head_unchanged()
    return res, s


@pytest.mark.parametrize("node,verdict,reason", [
    ("tests/test_cases.py::test_pass", Verdict.PASSED, None),
    ("tests/test_cases.py::test_fail", Verdict.REFUTED, None),
    ("tests/test_cases.py::test_setup_error", Verdict.UNRESOLVED, Reason.TEST_ERROR),
    ("tests/test_cases.py::test_skipped", Verdict.UNRESOLVED, Reason.TEST_SKIPPED),
])
def test_real_pytest_runs_are_classified(h12, node, verdict, reason):
    repo, head = h12
    res, s = deep(repo, head, [node])
    (f,) = res.detail.findings
    assert (f.verdict, f.reason) == (verdict, reason)
    (run,) = res.detail.runs
    assert run.node == node and run.argv == tuple(v.pytest_argv(PY, str(repo.path), node)) and len(run.output_digest) == 64
    assert f.run_ref == run.output_digest and run.output_bytes > 0 and len(run.excerpt) <= v.EXCERPT_CHARS


def test_a_failing_test_is_refuted_and_never_contradicted(h12):
    repo, head = h12
    res, _ = deep(repo, head, ["tests/test_cases.py::test_fail"])
    assert res.outcome is Outcome.REFUTED and res.detail.runs[0].failed == 1 and res.detail.runs[0].exit_code == 1


@pytest.mark.parametrize("node,reason", [
    ("tests/test_syntax.py::test_x", Reason.TEST_NOT_FOUND),             # the static check cannot read it either
    # pytest 9.2.0 exits 4 here and 2 for a file-level run; both map to TEST_COLLECTION_ERROR (design 8.3).
    ("tests/test_import.py::test_x", Reason.TEST_COLLECTION_ERROR),
])
def test_modules_that_do_not_import_are_not_refuted(h12, node, reason):
    repo, head = h12
    res, _ = deep(repo, head, [node])
    assert res.detail.findings[0].reason is reason and res.outcome is Outcome.UNVERIFIABLE


def test_a_deleted_test_node_starts_no_pytest_process(h12):
    repo, head = h12
    calls = []
    res, _ = deep(repo, head, ["tests/test_cases.py::test_deleted"], pytest_runner=lambda *a, **k: calls.append(a))
    assert calls == [] and res.outcome is Outcome.UNVERIFIABLE
    assert res.detail.findings[0].reason is Reason.TEST_NOT_FOUND


def test_a_timeout_kills_the_whole_process_group(h12):
    repo, head = h12
    pidfile = repo.path / "child.pid"
    t0 = time.monotonic()
    res, _ = deep(repo, head, ["tests/test_cases.py::test_sleeps"], test_timeout=3)
    assert time.monotonic() - t0 < 20
    f, run = res.detail.findings[0], res.detail.runs[0]
    assert (f.verdict, f.reason, run.timed_out, run.exit_code) == (Verdict.UNRESOLVED, Reason.TEST_TIMEOUT, True, None)
    pid = int(pidfile.read_text())
    pidfile.unlink()
    time.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_an_interpreter_without_pytest_or_missing_is_unverifiable(h12, tmp_path):
    repo, head = h12
    bare = tmp_path / "bare-python"
    bare.write_text(f"#!/bin/sh\nexec {sys.executable} -S -I \"$@\"\n")
    bare.chmod(bare.stat().st_mode | stat.S_IEXEC)
    res, _ = deep(repo, head, ["tests/test_cases.py::test_pass"], python=str(bare))
    assert res.detail.findings[0].reason is Reason.TEST_NO_REPORT and res.outcome is Outcome.UNVERIFIABLE
    res, _ = deep(repo, head, ["tests/test_cases.py::test_pass"], python=str(tmp_path / "no-such-python"))
    assert res.detail.findings[0].reason is Reason.TEST_INTERPRETER


def test_missing_plugin_and_deselection_by_repository_config(tmp_path):
    from tests.gitrepo import GitRepo
    plug = GitRepo(tmp_path / "plug")
    h = plug.commit({"pytest.ini": "[pytest]\naddopts = -p plugin_that_does_not_exist\n",
                     "tests/test_a.py": "def test_a():\n    pass\n"})
    res, _ = deep(plug, h, ["tests/test_a.py::test_a"])
    assert res.detail.findings[0].verdict is Verdict.UNRESOLVED and res.outcome is Outcome.UNVERIFIABLE
    desel = GitRepo(tmp_path / "desel")
    h = desel.commit({"pytest.ini": "[pytest]\nmarkers = slow\naddopts = -m 'not slow'\n",
                      "tests/test_a.py": "import pytest\n\n@pytest.mark.slow\ndef test_a():\n    pass\n"})
    res, _ = deep(desel, h, ["tests/test_a.py::test_a"])
    assert res.detail.findings[0].reason is Reason.TEST_NOT_COLLECTED


def test_one_run_per_node_per_session(h12):
    repo, head = h12
    calls = []

    def fake(repo_, node, **kw):
        calls.append(node)
        return Verdict.PASSED, None, v.TestRun(node, (), 0, 1, 0, 0, 0, 1, False, "e" * 64, 1, "")

    s = v.DeepSession(repo.path, pytest_runner=fake)
    for _ in range(3):
        v.evaluate_claim(Claim(head), [Anchor("01", test_node="tests/test_cases.py::test_pass")], s, head=s.head(),
                         rerun_tests=True, runs=s.runs)
    assert calls == ["tests/test_cases.py::test_pass"]


# ---- R12.8, R12.9: guards ------------------------------------------------------

def test_a_dirty_tracked_tree_refuses_before_any_pytest_process(tmp_path):
    from tests.gitrepo import GitRepo
    repo = GitRepo(tmp_path / "dirty")
    h = repo.commit({"tests/test_a.py": "def test_a():\n    pass\n"})
    repo.write("untracked.txt", "fine")
    calls = []
    fake = lambda *a, **k: calls.append(a) or (Verdict.PASSED, None, None)
    res, _ = deep(repo, h, ["tests/test_a.py::test_a"], pytest_runner=fake)
    assert calls and res.outcome is Outcome.VALID
    repo.write("tests/test_a.py", "def test_a():\n    assert False\n")
    calls.clear()
    with pytest.raises(v.WorktreeDirty):
        deep(repo, h, ["tests/test_a.py::test_a"], pytest_runner=fake)
    assert calls == []


def test_head_moving_during_the_runs_is_refused(tmp_path):
    from tests.gitrepo import GitRepo
    repo = GitRepo(tmp_path / "moving")
    h = repo.commit({"tests/test_a.py": "def test_a():\n    pass\n"})

    def moves(repo_, node, **kw):
        repo.commit({"other.txt": "moved"})
        return Verdict.PASSED, None, None

    with pytest.raises(v.HeadMoved):
        deep(repo, h, ["tests/test_a.py::test_a"], pytest_runner=moves)


# ---- classification table, design 8.3 -----------------------------------------

@pytest.mark.parametrize("started,timed_out,code,counts,want", [
    (False, False, None, None, (Verdict.UNRESOLVED, Reason.TEST_INTERPRETER)),
    (True, True, None, None, (Verdict.UNRESOLVED, Reason.TEST_TIMEOUT)),
    (True, False, 5, None, (Verdict.UNRESOLVED, Reason.TEST_NOT_COLLECTED)),
    (True, False, 4, None, (Verdict.UNRESOLVED, Reason.TEST_COLLECTION_ERROR)),
    (True, False, 3, None, (Verdict.UNRESOLVED, Reason.TEST_INTERNAL_ERROR)),
    (True, False, 2, JunitCounts(1, 1, 0, 0), (Verdict.UNRESOLVED, Reason.TEST_COLLECTION_ERROR)),
    (True, False, 1, None, (Verdict.UNRESOLVED, Reason.TEST_NO_REPORT)),
    (True, False, 1, JunitCounts(2, 1, 1, 0), (Verdict.REFUTED, None)),
    (True, False, 1, JunitCounts(1, 0, 1, 0), (Verdict.UNRESOLVED, Reason.TEST_ERROR)),
    (True, False, 0, JunitCounts(2, 0, 0, 1), (Verdict.PASSED, None)),
    (True, False, 0, JunitCounts(1, 0, 0, 1), (Verdict.UNRESOLVED, Reason.TEST_SKIPPED)),
    (True, False, 0, JunitCounts(0, 0, 0, 0), (Verdict.UNRESOLVED, Reason.TEST_NOT_COLLECTED)),
    (True, False, 139, JunitCounts(1, 0, 0, 0), (Verdict.UNRESOLVED, Reason.TEST_INTERNAL_ERROR)),
])
def test_classification_table(started, timed_out, code, counts, want):
    assert v.classify_pytest(started=started, timed_out=timed_out, exit_code=code, counts=counts) == want


def test_exits_2_and_4_share_one_verdict_and_label():
    for counts in (None, JunitCounts(1, 1, 0, 0)):
        assert v.classify_pytest(started=True, timed_out=False, exit_code=2, counts=counts) == \
            v.classify_pytest(started=True, timed_out=False, exit_code=4, counts=counts) == \
            (Verdict.UNRESOLVED, Reason.TEST_COLLECTION_ERROR)
    assert not hasattr(Reason, "TEST_USAGE_ERROR")


def test_junit_parsing():
    xml = b'<testsuites><testsuite><testcase name="a"/><testcase name="b"><failure/></testcase>' \
          b'<testcase name="c"><error/></testcase><testcase name="d"><skipped/></testcase></testsuite></testsuites>'
    c = v.parse_junit(xml)
    assert (c.cases, c.failures, c.errors, c.skipped, c.passed) == (4, 1, 1, 1, 1)
    assert v.parse_junit(b"") is None and v.parse_junit(b"<not xml") is None
