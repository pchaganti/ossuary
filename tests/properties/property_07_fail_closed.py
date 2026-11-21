"""Dossier section 9, property 7, fail-closed.

Property: for any claim and any repository state, if even one anchor is unresolvable the outcome is never VALID.
Generator: one unresolvable anchor of a random kind, combined with 0 to 2 resolvable `path_blob` anchors:
  pruned          the recorded blob of an anchored file is removed from the object store, the file unchanged or edited
  shallow         the claim is checked in a `git clone --depth 1` of the repository (file:// URL, no network)
  deleted-test    a `test_node` whose test function was removed after the claim was recorded
  external        an `external` anchor, which never resolves in v1
Asserted on `validity.validate`.
"""
from hypothesis import given, strategies as st

from backend import validity
from tests import repo_builder as rb
from tests.properties import _common as c

KINDS = ["pruned", "pruned-and-edited", "shallow", "deleted-test", "external"]
TESTS = "def test_kept():\n    assert True\n\n\ndef test_gone():\n    assert True\n"


@st.composite
def scenario(draw):
    return draw(st.sampled_from(KINDS)), draw(st.integers(min_value=0, max_value=2)), draw(st.integers(0, 999))


@c.prop_settings()
@given(scenario())
def test_property_7_one_unresolvable_anchor_means_never_valid(tmp_path, s):
    kind, extra, salt = s
    repo = c.new_repo(tmp_path)
    files = {f"src/ok{i}.py": f"ok{i} = {salt}\n" for i in range(extra)}
    files.update({"src/target.py": f"target = {salt}\n", "tests/test_t.py": TESTS})
    repo.commit(files, "start")
    repo.commit({"src/later.py": "later = 1\n"}, "second commit, so depth 1 truncates")
    anchors = [("path_blob", f"src/ok{i}.py") for i in range(extra)]
    checked_repo = repo.path
    if kind.startswith("pruned"):
        anchors.append(("path_blob", "src/target.py"))
    elif kind == "deleted-test":
        anchors.append(("test_node", "tests/test_t.py::test_gone"))
    elif kind == "external":
        anchors.append(("external", "https://example.invalid/spec"))
    else:
        anchors.append(("path_blob", "src/target.py"))
    claim = c.prepared(repo, anchors)
    if kind == "pruned":
        repo.commit({"src/unrelated.py": "u\n"}, "move HEAD, target unchanged")
        rb.prune(repo, claim.anchors[-1].blob_sha)
    elif kind == "pruned-and-edited":
        repo.commit({"src/target.py": f"target = {salt + 1}\n"}, "edit target")
        rb.prune(repo, claim.anchors[-1].blob_sha)
    elif kind == "deleted-test":
        repo.commit({"tests/test_t.py": "def test_kept():\n    assert True\n"}, "remove test_gone")
    elif kind == "shallow":
        checked_repo = rb.shallow_clone(repo, 1, c.fresh(tmp_path, "shallow") / "clone")
    conn = c.new_store(tmp_path)
    try:
        cid = c.insert(conn, claim)
        outcome = validity.validate(conn, checked_repo, cid).outcome
    finally:
        conn.close()
    assert outcome is not validity.Outcome.VALID, f"{kind} with {extra} resolvable anchors read VALID"
