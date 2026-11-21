"""The generated histories (tests/repo_builder.py) and the validity-engine acceptance tests that name them.

H1 R9.3 and R2.3; H2 R2.1; H3 R9 (documented behaviour); H4 R13.3; H5 R8 and R10.7 to R10.8;
H6 R2.2, R8.4 and R8.5; H8 R17.3 (measured, never gating).
"""
import time

import pytest

from backend import trace_store as ts
from backend import validity as v
from backend.validity import Outcome, Reason
from tests import repo_builder as rb
from tests.test_vd_validate import record


@pytest.fixture
def conn(tmp_path):
    c = ts.open_store(tmp_path / "data")
    yield c
    c.close()


def result(conn, h, cid):
    return v.validate(conn, h.repo.path, cid)


def first_change(res):
    (f,) = [f for f in res.detail.findings if f.first_change is not None]
    return f.first_change


def reasons(res):
    return {f.reason for f in res.detail.findings}


def test_same_seed_same_history(tmp_path):
    a, b = rb.linear(tmp_path / "a", seed=7), rb.linear(tmp_path / "b", seed=7)
    assert a.commits == b.commits
    assert rb.linear(tmp_path / "c", seed=8).commits != a.commits


# ---- H1 -------------------------------------------------------------------------
def test_h1_first_drift_is_the_earliest_touching_commit_with_its_date(conn, tmp_path):
    h = rb.linear(tmp_path / "r")
    cid = record(conn, h.repo, [("path_blob", h.paths["P"])], commit=h.commits["R"])
    res = result(conn, h, cid)
    fc = first_change(res)
    assert res.outcome is Outcome.STALE
    assert fc.commit == h.commits["C1"] and fc.commit != h.commits["C2"]
    assert fc.committed_at == v._iso_utc(h.dates["C1"])


# ---- H2 -------------------------------------------------------------------------
def test_h2_a_rename_is_gone_not_followed(conn, tmp_path):
    h = rb.rename(tmp_path / "r")
    cid = record(conn, h.repo, [("path_blob", h.paths["P"])], commit=h.commits["R"])
    assert result(conn, h, cid).outcome is Outcome.GONE
    new = record(conn, h.repo, [("path_blob", h.paths["Q"])], commit=h.commits["RENAME"])
    assert result(conn, h, new).outcome is Outcome.VALID


# ---- H3 -------------------------------------------------------------------------
def test_h3_clean_merge_reports_a_branch_commit_as_first_drift(conn, tmp_path):
    h = rb.merge(tmp_path / "r")
    cid = record(conn, h.repo, [("path_blob", h.paths["P"])], commit=h.commits["R"])
    res = result(conn, h, cid)
    assert res.outcome is Outcome.STALE
    assert first_change(res).commit in {h.commits["SIDE"], h.commits["MAIN"]}


def test_h3_a_merge_that_discards_one_sides_file_keeps_the_other_sides_claim_valid(conn, tmp_path):
    h = rb.merge(tmp_path / "r", keep_one_side=True)
    kept = record(conn, h.repo, [("path_blob", h.paths["P"])], commit=h.commits["MAIN"])
    discarded = record(conn, h.repo, [("path_blob", h.paths["P"])], commit=h.commits["SIDE"])
    assert result(conn, h, kept).outcome is Outcome.VALID
    assert result(conn, h, discarded).outcome is Outcome.STALE


# ---- H4 -------------------------------------------------------------------------
def test_h4_empty_file_is_matched_by_content_not_history(conn, tmp_path):
    h = rb.empty_file(tmp_path / "r")
    cid = record(conn, h.repo, [("path_blob", h.paths["P"])], commit=h.commits["R"])
    states = {}
    for name in ("R", "ADDED", "EMPTIED"):
        h.repo.git("checkout", "-q", h.commits[name])
        states[name] = result(conn, h, cid).outcome
    assert states == {"R": Outcome.VALID, "ADDED": Outcome.STALE, "EMPTIED": Outcome.VALID}


# ---- H5 -------------------------------------------------------------------------
def test_h5_binary_and_non_utf8_are_checked_by_bytes(conn, tmp_path):
    h = rb.binary(tmp_path / "r")
    blob = record(conn, h.repo, [("path_blob", h.paths["P"])])
    assert result(conn, h, blob).outcome is Outcome.VALID
    span = record(conn, h.repo, [("path_blob", h.paths["PY"]), ("symbol_span", h.paths["PY"], "cited")])
    first = result(conn, h, span)
    assert first.outcome is Outcome.VALID
    assert result(conn, h, span).detail.to_json(first.outcome) == first.detail.to_json(first.outcome)
    h.repo.commit({h.paths["PY"]: rb.LATIN1_PY.replace(b"latin-1", b"LATIN-1")}, "edit the comment only")
    assert result(conn, h, span).outcome is Outcome.VALID, "the span does not include the comment above it"


# ---- H6 -------------------------------------------------------------------------
@pytest.mark.parametrize("changed", [False, True])
def test_h6_a_pruned_recorded_blob_is_unverifiable_never_valid_or_drift(conn, tmp_path, changed):
    h = rb.pruned(tmp_path / "r", changed=changed)
    cid = record(conn, h.repo, [("path_blob", h.paths["P"])], commit=h.commits["R"])
    res = result(conn, h, cid)
    assert res.outcome is Outcome.UNVERIFIABLE
    assert reasons(res) == {Reason.RECORDED_OBJECT_MISSING}


# ---- H8 -------------------------------------------------------------------------
@pytest.fixture(scope="module")
def big(tmp_path_factory):
    t = time.perf_counter()
    h = rb.fifty_thousand(tmp_path_factory.mktemp("h8") / "r")
    print(f"\nH8 build: {time.perf_counter() - t:.1f} s")
    return h


def test_h8_shape(big):
    assert big.repo.git("rev-list", "--count", "HEAD") == "50000"
    for role in ("COLD", "HOT"):
        n = big.repo.git("rev-list", "--count", f"{big.commits['R']}..HEAD", "--", big.paths[role])
        assert int(n) == big.recorded[role]["touches"]


@pytest.mark.parametrize("role", ["COLD", "HOT"])
def test_h8_first_drift_at_fifty_thousand_commits(role, big, tmp_path):
    conn = ts.open_store(tmp_path / "data")
    try:
        cid = record(conn, big.repo, [("path_blob", big.paths[role])], commit=big.commits["R"])
        t = time.perf_counter()
        res = result(conn, big, cid)
        took = time.perf_counter() - t
    finally:
        conn.close()
    earliest = big.repo.git("rev-list", "--reverse", f"{big.commits['R']}..HEAD", "--", big.paths[role]).splitlines()[0]
    assert res.outcome is Outcome.STALE and first_change(res).commit == earliest
    print(f"\nH8 {role} ({big.recorded[role]['touches']} changes): validate took {took:.3f} s on one run, this machine")
