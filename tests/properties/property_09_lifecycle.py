"""Dossier section 9, property 9, lifecycle precedence.

Property: for any claim and any checks history, QUARANTINED and SUPERSEDED dominate the check outcome, and the
projection is total, so one record cannot get two states.
Generator: 0 to 8 claims with random anchor kinds (some only `config_key` or `external`), random `supersedes` links,
random objects over shared groups, and 0 to 16 checks with random outcomes, heads, modes and times, including empty
histories. Asserted on `trace_store.project_dockets`, the projection `rebuild_dockets` runs: every claim gets exactly
one row; a claim with no resolvable anchor is QUARANTINED; any other claim with a successor is SUPERSEDED; and
permuting either input list leaves the rows unchanged.
"""
from hypothesis import given, strategies as st

from backend import trace_store as ts
from tests.properties import _common as c

KIND_SETS = [("path_blob",), ("symbol_span",), ("test_node",), ("config_key",), ("external",), ("config_key", "external"),
             ("path_blob", "external")]


@st.composite
def inputs(draw):
    n = draw(st.integers(min_value=0, max_value=8))
    claims = []
    for i in range(n):
        sup = draw(st.one_of(st.none(), st.integers(0, i - 1))) if i else None
        claims.append(ts.ProjectionClaim(
            claim_id=f"C{i:02d}", repo_id="r", subject=f"S{draw(st.integers(0, 2))}", predicate="is",
            object=draw(st.sampled_from(["x", "y"])), written_at=f"2026-01-01T00:00:{i:02d}.000Z",
            supersedes=f"C{sup:02d}" if sup is not None else None, anchor_kinds=tuple(sorted(draw(st.sampled_from(KIND_SETS))))))
    checks = []
    if n:
        for j in range(draw(st.integers(0, 16))):
            checks.append(ts.ProjectionCheck(
                check_id=f"K{j:03d}", claim_id=f"C{draw(st.integers(0, n - 1)):02d}",
                checked_at=f"2026-01-02T00:00:{j:02d}.000Z", outcome=draw(st.sampled_from(ts.CHECK_OUTCOMES)),
                head_at_check=draw(st.sampled_from(["a" * 40, "b" * 40])), reran_tests=int(draw(st.booleans()))))
    perm_c = draw(st.permutations(range(len(claims))))
    perm_k = draw(st.permutations(range(len(checks))))
    return claims, checks, perm_c, perm_k


@c.prop_settings()
@given(inputs())
def test_property_9_lifecycle_dominates_and_the_projection_is_total(s):
    claims, checks, perm_c, perm_k = s
    rows = ts.project_dockets(claims, checks)
    by_id = {}
    for r in rows:
        assert r.claim_id not in by_id, f"two rows for {r.claim_id}"
        by_id[r.claim_id] = r
    assert set(by_id) == {cl.claim_id for cl in claims}
    successors = {cl.supersedes for cl in claims if cl.supersedes}
    for cl in claims:
        state = by_id[cl.claim_id].state
        assert state in ts.DOCKET_STATES
        if not any(k in ts.RESOLVABLE_KINDS for k in cl.anchor_kinds):
            assert state == "QUARANTINED", (cl, state)
        elif cl.claim_id in successors:
            assert state == "SUPERSEDED", (cl, state)
    again = ts.project_dockets([claims[i] for i in perm_c], [checks[i] for i in perm_k])
    assert ts.serialize_dockets(again) == ts.serialize_dockets(rows)
