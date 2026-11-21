"""Dossier section 9, property 2, no superseded leakage.

Property: a SUPERSEDED claim never appears with state VALID in a current-facts field, under any query.
Generator: 1 to 4 subjects, each with a supersession chain of 1 to 3 claims (each successor recorded with
`supersedes`), all anchored to unchanged files, and a random query drawn from the claims' own words plus noise.
Asserted on `recall.recall_claims`: every `current` entry whose claim is SUPERSEDED in the docket must not say VALID.
"""
from hypothesis import given, strategies as st

from backend import recall, trace_store as ts
from tests.properties import _common as c

WORDS = ["alpha", "beta", "gamma", "delta"]
OBJECTS = ["one", "two", "three"]


@st.composite
def scenario(draw):
    subjects = draw(st.lists(st.sampled_from(WORDS), min_size=1, max_size=4, unique=True))
    chains = {s: draw(st.integers(min_value=1, max_value=3)) for s in subjects}
    terms = draw(st.lists(st.sampled_from(WORDS + OBJECTS + ["uses", "zeta", "src"]), min_size=1, max_size=3))
    return chains, " ".join(terms)


@c.prop_settings()
@given(scenario())
def test_property_2_a_superseded_claim_is_never_current_and_valid(tmp_path, s):
    chains, query = s
    repo = c.new_repo(tmp_path)
    repo.commit({f"src/{w}.py": f"{w} = 1\n" for w in WORDS}, "start")
    conn = c.new_store(tmp_path)
    try:
        superseded = set()
        for subject, length in chains.items():
            prev = None
            for k in range(length):
                cid = c.insert(conn, c.prepared(repo, [("path_blob", f"src/{subject}.py")], subject=subject,
                                                obj=OBJECTS[k], supersedes=prev))
                if prev:
                    superseded.add(prev)
                prev = cid
        env = recall.recall_claims(conn, str(repo.path), c.REPO_ID, query)
        states = {cid: ts.get_docket(conn, cid).state for cid in superseded}
    finally:
        conn.close()
    assert all(v == "SUPERSEDED" for v in states.values())
    leaked = [e for e in env["current"] if e["claim_id"] in superseded and e.get("state") == "VALID"]
    assert leaked == [], f"query {query!r} served superseded claims as VALID: {leaked}"
