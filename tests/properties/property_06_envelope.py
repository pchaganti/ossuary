"""Dossier section 9, property 6, envelope contract.

Property: no `recall_claims` response carries claim text with a non-VALID state in a current field.
Generator: 1 to 6 claims, each anchored to its own file and given a random fate before the recall: kept (VALID),
edited (STALE), deleted (GONE), only a `config_key` (QUARANTINED), superseded, or paired with a contradicting claim.
Each claim's object carries a unique marker word. The query is drawn from the subjects, the markers and noise.
Asserted on the serialised `recall.recall_claims` response: every `current` entry is VALID in the docket and says so,
`claim_text` occurs only inside `current`, and no marker of a non-VALID claim appears in `current`.
"""
import json
import re

from hypothesis import given, strategies as st

from backend import recall, trace_store as ts
from tests.properties import _common as c

FATES = ["keep", "edit", "delete", "quarantine", "supersede", "contradict"]
# Letter-only words, so every query word survives recall's tokeniser (two or more letters, not a stop word, no digit
# split). A query with no search term is refused with InvalidQuery and has no response to check.
NAMES = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot"]


@st.composite
def scenario(draw):
    fates = draw(st.lists(st.sampled_from(FATES), min_size=1, max_size=6))
    words = NAMES[:len(fates)] + [f"mark{NAMES[i]}" for i in range(len(fates))] + ["noise"]
    query = " ".join(draw(st.lists(st.sampled_from(words), min_size=1, max_size=4)))
    return fates, query


@c.prop_settings()
@given(scenario())
def test_property_6_no_current_field_carries_text_of_a_claim_that_is_not_valid(tmp_path, s):
    fates, query = s
    repo = c.new_repo(tmp_path)
    repo.commit({f"src/f{i}.py": f"v{i} = 1\n" for i in range(len(fates))}, "start")
    conn = c.new_store(tmp_path)
    try:
        markers = {}
        for i, fate in enumerate(fates):
            anchors = [("config_key", f"k{i}")] if fate == "quarantine" else [("path_blob", f"src/f{i}.py")]
            cid = c.insert(conn, c.prepared(repo, anchors, subject=NAMES[i], predicate="is", obj=f"mark{NAMES[i]}"))
            markers[cid] = f"mark{NAMES[i]}"
            if fate == "supersede":
                new = c.insert(conn, c.prepared(repo, anchors, subject=NAMES[i], predicate="is", obj=f"mark{NAMES[i]}x",
                                                supersedes=cid))
                markers[new] = f"mark{NAMES[i]}x"
            if fate == "contradict":
                other = c.insert(conn, c.prepared(repo, anchors, subject=NAMES[i], predicate="is", obj=f"mark{NAMES[i]}y"))
                markers[other] = f"mark{NAMES[i]}y"
        edits = {f"src/f{i}.py": f"v{i} = 2\n" for i, f in enumerate(fates) if f == "edit"}
        gone = [f"src/f{i}.py" for i, f in enumerate(fates) if f == "delete"]
        if edits or gone:
            repo.commit(edits, "move files", deletes=gone)
        env = recall.recall_claims(conn, str(repo.path), c.REPO_ID, query)
        state = {cid: ts.get_docket(conn, cid).state for cid in markers}
    finally:
        conn.close()
    current_ids = [e["claim_id"] for e in env["current"]]
    not_valid_current = [(cid, state[cid]) for cid in current_ids if state[cid] != "VALID"]
    assert not_valid_current == [], f"query {query!r}: current holds claims whose docket is not VALID"
    assert all(e["state"] == "VALID" for e in env["current"])
    carriers = []
    c.walk(env, lambda path, d: carriers.append(path) if "claim_text" in d else None)
    assert all(p[:1] == ("current",) and len(p) == 2 for p in carriers), f"claim_text outside current: {carriers}"
    words = set(re.findall(r"[a-z0-9]+", json.dumps(env["current"])))
    leaked = [m for cid, m in markers.items() if state[cid] != "VALID" and m in words]
    assert leaked == [], f"text of non-VALID claims in current: {leaked}"
