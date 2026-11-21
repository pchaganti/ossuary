"""Trace store task 3: the pure docket projection (R10.1 to R10.9, R10.12; properties 8 and 9, S4)."""
import dataclasses
import random

from hypothesis import given, strategies as st

from backend import trace_store as ts
from backend.trace_store import DocketRow, ProjectionCheck as K, ProjectionClaim as C, project_dockets, serialize_dockets

T = "2026-01-01T00:00:00.000Z"
RES = ("path_blob",)


def claim(i, obj="A", subject="S", kinds=RES, supersedes=None, repo="r"):
    return C(f"c{i:02d}", repo, subject, "uses", obj, f"2026-01-01T00:00:{i:02d}.000Z", supersedes, tuple(kinds))


def check(n, i, outcome, head="h1", deep=0):
    return K(f"k{n:03d}", f"c{i:02d}", f"2026-02-01T00:00:{n % 60:02d}.000Z", outcome, head, deep)


def states(claims, checks):
    return {r.claim_id: r.state for r in project_dockets(claims, checks)}


# ---- examples ------------------------------------------------------------------

def test_projection_has_no_claim_text_field():
    assert "claim_text" not in {f.name for f in dataclasses.fields(C)}


def test_no_check_is_unverifiable_never_valid_with_written_at():
    (row,) = project_dockets([claim(1)], [])
    assert (row.state, row.check_id, row.since) == ("UNVERIFIABLE", None, claim(1).written_at)


def test_latest_unverifiable_check_is_not_folded_into_stale():
    assert states([claim(1)], [check(1, 1, "STALE"), check(2, 1, "UNVERIFIABLE")]) == {"c01": "UNVERIFIABLE"}


def test_since_and_check_id_come_from_the_latest_check():
    (row,) = project_dockets([claim(1)], [check(1, 1, "STALE"), check(2, 1, "VALID")])
    assert (row.state, row.check_id, row.since) == ("VALID", "k002", "2026-02-01T00:00:02.000Z")


def test_every_check_outcome_maps_to_the_state_of_the_same_name():
    for outcome in ts.CHECK_OUTCOMES:
        assert states([claim(1)], [check(1, 1, outcome)]) == {"c01": outcome}


def test_quarantine_comes_from_anchor_kinds_and_has_no_check():
    cs = [claim(1, kinds=("config_key", "external")), claim(2, kinds=())]
    (a, b) = project_dockets(cs, [check(1, 1, "VALID"), check(2, 2, "STALE")])
    assert (a.state, a.check_id, a.since) == ("QUARANTINED", None, cs[0].written_at)
    assert b.state == "QUARANTINED"


def test_one_resolvable_anchor_is_enough_to_leave_quarantine():
    assert states([claim(1, kinds=("external", "test_node"))], [])["c01"] == "UNVERIFIABLE"


def test_supersession_dominates_the_check_outcome():
    cs = [claim(1), claim(2, supersedes="c01")]
    assert states(cs, [check(1, 1, "STALE"), check(2, 2, "VALID")]) == {"c01": "SUPERSEDED", "c02": "VALID"}


def test_quarantine_dominates_supersession():
    cs = [claim(1, kinds=("external",)), claim(2, supersedes="c01")]
    assert states(cs, [])["c01"] == "QUARANTINED"


def test_contradiction_only_between_valid_claims_with_different_objects():
    cs = [claim(1, "A"), claim(2, "B")]
    both_valid = [check(1, 1, "VALID"), check(2, 2, "VALID")]
    assert states(cs, both_valid) == {"c01": "CONTRADICTED", "c02": "CONTRADICTED"}
    one_stale = [check(1, 1, "VALID"), check(2, 2, "STALE")]
    assert states(cs, one_stale) == {"c01": "VALID", "c02": "STALE"}
    same_object = [claim(1, "A"), claim(2, "A")]
    assert states(same_object, both_valid) == {"c01": "VALID", "c02": "VALID"}


def test_contradiction_is_scoped_to_repo_subject_and_predicate():
    cs = [claim(1, "A"), claim(2, "B", subject="Other"), claim(3, "B", repo="r2")]
    ch = [check(1, 1, "VALID"), check(2, 2, "VALID"), check(3, 3, "VALID")]
    assert set(states(cs, ch).values()) == {"VALID"}


def test_contradiction_clears_when_a_member_goes_stale_or_is_superseded():
    cs = [claim(1, "A"), claim(2, "B")]
    ch = [check(1, 1, "VALID"), check(2, 2, "VALID")]
    assert states(cs, ch + [check(3, 2, "STALE")]) == {"c01": "VALID", "c02": "STALE"}
    cs3 = cs + [claim(3, "B", supersedes="c02")]
    assert states(cs3, ch + [check(3, 3, "VALID")]) == {"c01": "CONTRADICTED", "c02": "SUPERSEDED", "c03": "CONTRADICTED"}


def test_checks_for_unknown_claims_are_ignored():
    assert states([claim(1)], [check(1, 9, "VALID")]) == {"c01": "UNVERIFIABLE"}


def test_the_state_set_is_the_eight_the_store_accepts():
    assert set(ts.DOCKET_STATES) == {"VALID", "UNVERIFIABLE", "STALE", "REFUTED", "CONTRADICTED", "SUPERSEDED", "GONE", "QUARANTINED"}


def test_canonical_serialisation():
    rows = [DocketRow("b", "VALID", T, "k2"), DocketRow("a", "UNVERIFIABLE", T, None)]
    assert serialize_dockets(rows) == (
        b'{"check_id":null,"claim_id":"a","since":"2026-01-01T00:00:00.000Z","state":"UNVERIFIABLE"}\n'
        b'{"check_id":"k2","claim_id":"b","since":"2026-01-01T00:00:00.000Z","state":"VALID"}\n')
    assert serialize_dockets([]) == b""


# ---- generated histories -------------------------------------------------------

@st.composite
def histories(draw, with_checks=True):
    n = draw(st.integers(0, 7))
    claims = []
    for i in range(n):
        kinds = tuple(draw(st.lists(st.sampled_from(ts.ANCHOR_KINDS), max_size=3, unique=True)))
        sup = draw(st.sampled_from([None] + [f"c{j:02d}" for j in range(i)])) if i else None
        claims.append(claim(i, draw(st.sampled_from("AB")), draw(st.sampled_from(["S", "T"])), kinds, sup))
    checks = []
    if n and with_checks:
        picks = draw(st.lists(st.tuples(st.integers(0, n - 1), st.sampled_from(ts.CHECK_OUTCOMES),
                                        st.sampled_from(["h1", "h2"]), st.integers(0, 1)), max_size=14))
        checks = [check(k, i, o, h, d) for k, (i, o, h, d) in enumerate(picks)]
    return claims, checks


@given(histories())
def test_property_9_lifecycle_precedence_and_totality(h):
    claims, checks = h
    rows = project_dockets(claims, checks)
    assert [r.claim_id for r in rows] == sorted(c.claim_id for c in claims)          # one state per claim
    assert all(r.state in ts.DOCKET_STATES for r in rows)
    successors = {c.supersedes for c in claims if c.supersedes}
    by_id = {r.claim_id: r for r in rows}
    for c in claims:
        quarantined = not any(k in ts.RESOLVABLE_KINDS for k in c.anchor_kinds)
        if quarantined:
            assert by_id[c.claim_id].state == "QUARANTINED" and by_id[c.claim_id].check_id is None
        elif c.claim_id in successors:
            assert by_id[c.claim_id].state == "SUPERSEDED"


@given(histories(), st.randoms(use_true_random=False))
def test_projection_ignores_input_order(h, rnd):
    claims, checks = h
    a, b = list(claims), list(checks)
    rnd.shuffle(a)
    rnd.shuffle(b)
    assert project_dockets(a, b) == project_dockets(claims, checks)
    assert serialize_dockets(project_dockets(a, b)) == serialize_dockets(project_dockets(claims, checks))


@given(histories())
def test_s4_checks_at_each_claims_latest_head_give_the_same_projection(h):
    claims, checks = h
    latest = {}
    for c in checks:
        if c.claim_id not in latest or c.check_id > latest[c.claim_id].check_id:
            latest[c.claim_id] = c
    at_latest_head = [c for c in checks if c.head_at_check == latest[c.claim_id].head_at_check]
    assert project_dockets(claims, at_latest_head) == project_dockets(claims, checks)


@given(histories())
def test_the_speaking_check_is_the_deepest_at_the_latest_head(h):
    claims, checks = h
    speak = ts.speaking_checks(checks)
    for cid, chosen in speak.items():
        mine = [c for c in checks if c.claim_id == cid]
        newest = max(mine, key=lambda c: c.check_id)
        same_head = [c for c in mine if c.head_at_check == newest.head_at_check]
        assert chosen.head_at_check == newest.head_at_check
        assert chosen == max(same_head, key=lambda c: (c.reran_tests, c.check_id))


def test_a_plain_check_after_a_deep_one_at_the_same_head_does_not_speak():
    deep, plain = check(1, 1, "REFUTED", "h1", 1), check(2, 1, "VALID", "h1", 0)
    (row,) = project_dockets([claim(1)], [deep, plain])
    assert (row.state, row.check_id, row.since) == ("REFUTED", deep.check_id, deep.checked_at)


def test_recency_breaks_ties_within_one_depth_and_a_new_head_resets_the_choice():
    assert states([claim(1)], [check(1, 1, "STALE", "h1", 0), check(2, 1, "VALID", "h1", 0)]) == {"c01": "VALID"}
    assert states([claim(1)], [check(1, 1, "REFUTED", "h1", 1), check(2, 1, "VALID", "h1", 1)]) == {"c01": "VALID"}
    assert states([claim(1)], [check(1, 1, "REFUTED", "h1", 1), check(2, 1, "VALID", "h2", 0)]) == {"c01": "VALID"}


@given(st.sampled_from(["A", "B"]), st.sampled_from(["VALID", "STALE", "REFUTED"]), st.booleans(), st.booleans())
def test_property_8_contradiction_symmetry(obj_of_first, other_outcome, swap_ids, first_checked_first):
    o1, o2 = obj_of_first, "B" if obj_of_first == "A" else "A"
    cs = [claim(1, o1), claim(2, o2)]
    ch = [check(1, 1, "VALID"), check(2, 2, other_outcome)]
    if swap_ids:
        cs = cs[::-1]
    if not first_checked_first:
        ch = [K("k003", "c02", ch[1].checked_at, other_outcome), K("k004", "c01", ch[0].checked_at, "VALID")]
    st_ = states(cs, ch)
    if other_outcome == "VALID":
        assert st_ == {"c01": "CONTRADICTED", "c02": "CONTRADICTED"}
    else:
        assert st_["c01"] == "VALID" and st_["c02"] == other_outcome
