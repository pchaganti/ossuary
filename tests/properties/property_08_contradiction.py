"""Dossier section 9, property 8, contradiction symmetry.

Property: two admissible claims that share subject and predicate and differ in object are both CONTRADICTED, and
neither is served as current, independent of insertion order, query, and which was checked first.
Generator: a random insertion order, a random check order (either claim first, or one checked twice), and a random
query from the claims' words plus noise. Both claims anchor unchanged files, so each alone would be VALID. Asserted on
the dockets after `validity.check_claim` and on `recall.recall_claims`: no `current` entry for either claim says VALID.
"""
from hypothesis import given, strategies as st

from backend import recall, trace_store as ts, validity
from tests.properties import _common as c


@st.composite
def scenario(draw):
    insert_order = draw(st.permutations([0, 1]))
    check_order = draw(st.lists(st.sampled_from([0, 1]), min_size=2, max_size=4).filter(lambda l: set(l) == {0, 1}))
    query = " ".join(draw(st.lists(st.sampled_from(["pay", "uses", "vone", "vtwo", "src", "noise"]), min_size=1, max_size=3)))
    same_file = draw(st.booleans())
    return insert_order, check_order, query, same_file


@c.prop_settings()
@given(scenario())
def test_property_8_both_members_are_contradicted_whatever_the_order(tmp_path, s):
    insert_order, check_order, query, same_file = s
    repo = c.new_repo(tmp_path)
    repo.commit({"src/a.py": "a = 1\n", "src/b.py": "b = 1\n"}, "start")
    objects = ["vone", "vtwo"]  # letter-only, so a query for either survives the tokeniser
    files = ["src/a.py", "src/a.py" if same_file else "src/b.py"]
    conn = c.new_store(tmp_path)
    try:
        ids = {}
        for k in insert_order:
            ids[k] = c.insert(conn, c.prepared(repo, [("path_blob", files[k])], subject="Pay", obj=objects[k]))
        for k in check_order:
            validity.check_claim(conn, repo.path, ids[k])
        states = {k: ts.get_docket(conn, ids[k]).state for k in ids}
        env = recall.recall_claims(conn, str(repo.path), c.REPO_ID, query)
    finally:
        conn.close()
    assert states == {0: "CONTRADICTED", 1: "CONTRADICTED"}, states
    served_valid = [e["claim_id"] for e in env["current"] if e["claim_id"] in ids.values() and e.get("state") == "VALID"]
    assert served_valid == []
