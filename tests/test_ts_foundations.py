"""Trace store task 1: ULIDs, timestamps, paths, static import rules (R1, R4, R6.1)."""
import ast
import importlib.util
import json
import os
import re
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from hypothesis import given, strategies as st

from backend import trace_store as ts

SRC = Path(ts.__file__)
ULID_RE = re.compile(r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$")


# ---- ULIDs (store property S1) -------------------------------------------------

def test_alphabet_and_length():
    f = ts.UlidFactory()
    assert all(ULID_RE.match(f.new()) for _ in range(10_000))


@given(st.integers(min_value=0, max_value=2 ** 48 - 1))
def test_time_round_trip(t):
    assert ts.ulid_time_ms(ts.UlidFactory().new(ms=t)) == t


@given(st.integers(0, 2 ** 48 - 2), st.integers(1, 10 ** 6))
def test_order_across_milliseconds(t1, gap):
    t2 = min(t1 + gap, 2 ** 48 - 1)
    f = ts.UlidFactory()
    a = f.new(ms=t1, rand=lambda: 2 ** 80 - 1)
    b = f.new(ms=t2, rand=lambda: 0)
    assert a < b


def test_monotonic_within_a_millisecond():
    f = ts.UlidFactory()
    ids = [f.new(ms=1_700_000_000_000) for _ in range(20_000)]
    assert all(x < y for x, y in zip(ids, ids[1:]))


def test_backwards_clock_never_decreases():
    f = ts.UlidFactory()
    a = f.new(ms=1000 + 5)
    b = f.new(ms=1000)
    assert b > a


def test_random_overflow_carries_into_time():
    f = ts.UlidFactory()
    pin = lambda: 2 ** 80 - 1
    a = f.new(ms=5000, rand=pin)
    b = f.new(ms=5000, rand=pin)
    assert b > a and ts.ulid_time_ms(b) == 5001


def test_time_out_of_range():
    with pytest.raises(ValueError):
        ts.UlidFactory().new(ms=2 ** 48)


def test_thread_safety_no_duplicates():
    f, out = ts.UlidFactory(), []

    def work():
        out.extend(f.new() for _ in range(2_000))

    threads = [threading.Thread(target=work) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(out) == len(set(out)) == 16_000


def test_module_level_new_ulid_matches_shape():
    assert ULID_RE.match(ts.new_ulid())


# ---- timestamps (R4.8) ---------------------------------------------------------

def test_utc_timestamp_format_and_zone():
    dt = datetime(2026, 11, 20, 9, 14, 2, 113999, tzinfo=timezone(timedelta(hours=2)))
    assert ts.utc_timestamp(dt) == "2026-11-20T07:14:02.113Z"
    assert ts.check_timestamp(ts.utc_timestamp())


@pytest.mark.parametrize("bad", ["2026-11-20T07:14:02Z", "2026-11-20T07:14:02.113+00:00", "2026-11-20 07:14:02.113Z", 5, None])
def test_bad_timestamps_rejected(bad):
    with pytest.raises(ValueError):
        ts.check_timestamp(bad)


# ---- paths (store property S5, R6.1) -------------------------------------------

@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    base = tmp_path_factory.mktemp("paths")
    root, outside = base / "repo", base / "outside"
    (root / "src").mkdir(parents=True)
    outside.mkdir()
    (root / "src" / "a.py").write_text("x")
    os.symlink(outside, root / "escape")
    os.symlink(root / "src", root / "inside")
    return root


@pytest.mark.parametrize("raw,want", [("./src/a.py", "src/a.py"), ("src//a.py", "src/a.py"), ("src/a.py/", "src/a.py"),
                                      ("src\\a.py", "src/a.py"), ("inside/a.py", "inside/a.py"), ("new/missing.py", "new/missing.py")])
def test_normalisation_examples(tree, raw, want):
    assert ts.normalize_repo_path(tree, raw) == want


@pytest.mark.parametrize("raw", ["", ".", "./", "/etc/passwd", "C:\\x", "\\\\host\\share", "../x", "a/../b", "a\\..\\b",
                                 "a\0b", "escape/x", "escape", None, 5])
def test_rejected_paths(tree, raw):
    with pytest.raises(ts.InvalidAnchorPath):
        ts.normalize_repo_path(tree, raw)


@given(st.text(alphabet=st.sampled_from(list("ab./\\ -_:*")), max_size=14))
def test_normalisation_is_idempotent_and_stays_inside(tree, raw):
    try:
        once = ts.normalize_repo_path(tree, raw)
    except ts.InvalidAnchorPath:
        return
    assert ts.normalize_repo_path(tree, once) == once
    assert not once.startswith("/") and ".." not in once.split("/")
    real = os.path.realpath(tree / once)
    assert real == str(tree.resolve()) or real.startswith(str(tree.resolve()) + os.sep)


# ---- locations (R1.1, R1.2, R1.5) ----------------------------------------------

def test_store_path(tmp_path):
    assert ts.store_path(tmp_path / "data") == tmp_path / "data" / "ledger" / "ossuary.db"


def test_data_dir_for_follows_symlinks(tmp_path):
    root = tmp_path / "app"
    (root / "backend").mkdir(parents=True)
    (root / "data").mkdir()
    (root / "backend" / "m.py").write_text("")
    link = tmp_path / "link"
    os.symlink(root, link)
    assert ts.data_dir_for(link / "backend" / "m.py") == (root / "data").resolve()


def test_data_dir_for_levels(tmp_path):
    root = tmp_path / "app"
    (root / "scripts" / "nightly").mkdir(parents=True)
    f = root / "scripts" / "nightly" / "sweep.py"
    f.write_text("")
    assert ts.data_dir_for(f, levels=2) == (root / "data").resolve()


def test_load_repo_path(tmp_path, repo):
    data = tmp_path / "data"
    data.mkdir()
    with pytest.raises(ts.RepoNotConfigured):
        ts.load_repo_path(data)
    (data / "config.json").write_text("{not json")
    with pytest.raises(ts.RepoNotConfigured):
        ts.load_repo_path(data)
    (data / "config.json").write_text(json.dumps({"repoPath": ""}))
    with pytest.raises(ts.RepoNotConfigured):
        ts.load_repo_path(data)
    plain = tmp_path / "plain"
    plain.mkdir()
    (data / "config.json").write_text(json.dumps({"repoPath": str(plain)}))
    with pytest.raises(ts.RepoNotConfigured):
        ts.load_repo_path(data)
    (data / "config.json").write_text(json.dumps({"repoPath": str(repo.path)}))
    assert ts.load_repo_path(data) == repo.path


# ---- static rules (R1.6, R1.7, R4.9) -------------------------------------------

def _imports(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                yield a.name.split(".")[0], 0
        elif isinstance(node, ast.ImportFrom):
            yield (node.module or "").split(".")[0], node.level


def test_only_stdlib_and_relative_imports():
    tree = ast.parse(SRC.read_text())
    for name, level in _imports(tree):
        assert level > 0 or name in sys.stdlib_module_names, name
    assert "uuid" not in {n for n, _ in _imports(tree)}
    forbidden = {"validity", "recall"}
    assert not forbidden & {(n or "") for n, _ in _imports(tree)}


def test_loads_as_a_path_loaded_synthetic_package(tmp_path):
    spec = importlib.util.spec_from_file_location("synthetic_pkg.trace_store", SRC)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["synthetic_pkg.trace_store"] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        del sys.modules["synthetic_pkg.trace_store"]
    assert mod.new_ulid() and mod.DOCKET_STATES == ts.DOCKET_STATES
