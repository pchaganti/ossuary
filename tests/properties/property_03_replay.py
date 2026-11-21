"""Dossier section 9, property 3, replay determinism.

Property: `rebuild_dockets` reproduces the live docket byte for byte, for any history.
Generator: 0 to 6 claims over 1 to 3 (subject, predicate) groups with random objects and random `supersedes` links to
earlier claims, anchors that are resolvable or only `config_key`, then a random sequence of 0 to 12 checks with random
outcomes, heads and modes appended through `WriteTx.insert_check`. No repository is needed: the docket is a function
of the two tables. Compared as `serialize_dockets` bytes, never as dictionaries.
"""
from hypothesis import given, strategies as st

from backend import trace_store as ts
from tests.properties import _common as c

HEADS = ["a" * 40, "b" * 40, "c" * 40]
COMMIT = "d" * 40


@st.composite
def history(draw):
    n = draw(st.integers(min_value=0, max_value=6))
    claims = []
    for i in range(n):
        claims.append({
            "group": draw(st.integers(0, 2)),
            "object": draw(st.sampled_from(["x", "y"])),
            "kinds": draw(st.sampled_from([("path_blob",), ("config_key",), ("path_blob", "external"), ("test_node",)])),
            "supersedes": draw(st.one_of(st.none(), st.integers(0, i - 1))) if i else None,
        })
    checks = draw(st.lists(st.tuples(st.integers(0, max(n - 1, 0)), st.sampled_from(ts.CHECK_OUTCOMES),
                                     st.sampled_from(HEADS), st.booleans()), max_size=12)) if n else []
    return claims, checks


def anchor(kind, i):
    if kind == "path_blob":
        return ts.PreparedAnchor("path_blob", path=f"src/f{i}.py", blob_sha="e" * 40)
    if kind == "test_node":
        return ts.PreparedAnchor("test_node", test_node=f"tests/test_{i}.py::test_{i}")
    return ts.PreparedAnchor(kind, value=f"k{i}")


@c.prop_settings()
@given(history())
def test_property_3_rebuild_reproduces_the_live_docket_byte_for_byte(tmp_path, h):
    claims, checks = h
    conn = c.new_store(tmp_path)
    try:
        ids = []
        for i, cl in enumerate(claims):
            sup = ids[cl["supersedes"]] if cl["supersedes"] is not None else None
            ids.append(c.insert(conn, ts.PreparedClaim(
                repo_id=c.REPO_ID, subject=f"S{cl['group']}", predicate="is", object=cl["object"], author_agent="p",
                commit_sha=COMMIT, anchors=tuple(anchor(k, i) for k in cl["kinds"]), supersedes=sup)))
        for idx, outcome, head, deep in checks:
            try:
                with ts.write_txn(conn) as tx:
                    tx.insert_check(ids[idx], head_at_check=head, outcome=outcome, reran_tests=deep)
            except ts.QuarantinedClaim:
                pass  # a quarantined claim refuses checks; the refusal is part of the history
        live = ts.serialize_dockets(ts.current_dockets(conn))
        ts.rebuild_dockets(conn)
        rebuilt = ts.serialize_dockets(ts.current_dockets(conn))
    finally:
        conn.close()
    assert rebuilt == live
