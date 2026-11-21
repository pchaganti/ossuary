"""Dossier section 9, property 5, recovery idempotence.

Property: reverting an anchored file to its recorded content restores VALID, and two further checks change nothing.
Generator: random original and changed contents (`binary()`), and a random way of leaving the recorded content:
an edit, or a deletion. Each step is checked and persisted through `validity.check_claim`; after the revert, two more
checks at the same HEAD must report VALID and append no check row.
"""
from hypothesis import given, strategies as st

from backend import trace_store as ts, validity
from tests.properties import _common as c


@st.composite
def scenario(draw):
    original = draw(st.binary(max_size=512))
    changed = draw(st.binary(max_size=512).filter(lambda b: b != original))
    how = draw(st.sampled_from(["edit", "delete"]))
    return original, changed, how


@c.prop_settings()
@given(scenario())
def test_property_5_a_revert_restores_valid_and_rechecks_change_nothing(tmp_path, s):
    original, changed, how = s
    repo = c.new_repo(tmp_path)
    repo.commit({"src/anchored.bin": original, "src/other.txt": "o\n"}, "start")
    conn = c.new_store(tmp_path)
    try:
        cid = c.insert(conn, c.prepared(repo, [("path_blob", "src/anchored.bin")]))
        state = lambda: validity.check_claim(conn, repo.path, cid).outcome
        assert state() is validity.Outcome.VALID
        if how == "edit":
            repo.commit({"src/anchored.bin": changed}, "move away")
            assert state() is validity.Outcome.STALE
        else:
            repo.commit(None, "delete", deletes=["src/anchored.bin"])
            assert state() is validity.Outcome.GONE
        repo.commit({"src/anchored.bin": original}, "revert")
        restored = state()
        rows = len(ts.list_checks(conn, cid))
        again = [state(), state()]
        after = len(ts.list_checks(conn, cid))
        docket = ts.get_docket(conn, cid).state
    finally:
        conn.close()
    assert restored is validity.Outcome.VALID and docket == "VALID"
    assert again == [validity.Outcome.VALID, validity.Outcome.VALID]
    assert after == rows, "a repeat check at the same HEAD appended a row"
