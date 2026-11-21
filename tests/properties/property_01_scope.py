"""Dossier section 9, property 1, scope isolation.

Property: changing a file that is not in the claim's anchors never downgrades its state.
Generator: a repository of 2 to 5 Python files with random bodies, a random non-empty anchor set over some of them
(a whole-file `path_blob` or a `symbol_span` on the file's function), then random edits and deletions confined to
the files no anchor names. Asserted on `validity.validate`.
"""
from hypothesis import given, strategies as st

from backend import validity
from tests.properties import _common as c

BODY = st.integers(min_value=0, max_value=999)


def source(n: int, k: int) -> str:
    return f"def f{n}():\n    return {k}\n\n\ndef g{n}():\n    return {k + 1}\n"


@st.composite
def scenario(draw):
    n = draw(st.integers(min_value=2, max_value=5))
    bodies = [draw(BODY) for _ in range(n)]
    anchored = draw(st.sets(st.integers(0, n - 1), min_size=1, max_size=n - 1))
    kinds = {i: draw(st.sampled_from(["path_blob", "symbol_span"])) for i in anchored}
    free = [i for i in range(n) if i not in anchored]
    edits = {i: draw(st.sampled_from(["edit", "delete", "keep"])) for i in free}
    new_bodies = {i: draw(BODY.filter(lambda k, b=bodies[i]: k != b)) for i in free}
    return n, bodies, kinds, edits, new_bodies


@c.prop_settings()
@given(scenario())
def test_property_1_an_edit_outside_the_anchors_never_downgrades(tmp_path, s):
    n, bodies, kinds, edits, new_bodies = s
    repo = c.new_repo(tmp_path)
    repo.commit({f"src/m{i}.py": source(i, bodies[i]) for i in range(n)}, "start")
    anchors = [("path_blob", f"src/m{i}.py") if k == "path_blob" else ("symbol_span", f"src/m{i}.py", f"f{i}")
               for i, k in sorted(kinds.items())]
    conn = c.new_store(tmp_path)
    try:
        cid = c.insert(conn, c.prepared(repo, anchors))
        before = validity.validate(conn, repo.path, cid).outcome
        changed = {f"src/m{i}.py": source(i, new_bodies[i]) for i, e in edits.items() if e == "edit"}
        gone = [f"src/m{i}.py" for i, e in edits.items() if e == "delete"]
        repo.commit(changed, "edit unanchored files", deletes=gone)
        after = validity.validate(conn, repo.path, cid).outcome
    finally:
        conn.close()
    assert before is validity.Outcome.VALID
    assert after is before, f"{after} after editing {sorted(changed)} and deleting {gone}; anchors {anchors}"
