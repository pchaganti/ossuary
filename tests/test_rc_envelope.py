"""Recall task 2: the envelope, buckets, ranking, limit, completeness (R4, R5, R7.3 to R7.5, R9.4 to R9.7, R10 to R13;
property 6; RP2, RP5)."""
import ast
import json
import re
from pathlib import Path

import pytest
from hypothesis import given, strategies as st

from backend import recall as rc
from backend import trace_store as ts
from backend.recall import CurrentEntry, HistoryEntry, ServedClaim

SRC = Path(rc.__file__)
HEAD = "h" * 40
OTHER = "o" * 40


def served(i, state="VALID", *, score=4, subject=None, obj=None, matched=True, at=HEAD, sup=(), as_of=None):
    cid = f"{i:026d}"
    return ServedClaim(cid, "r", subject or f"S{i}", "uses", obj or f"O{i}", f"MARK{i}X {state}", state,
                       at if state != "SUPERSEDED" else None, score, matched, as_of or f"2026-01-01T00:00:{i % 60:02d}.000Z",
                       {"code": state, "summary": state}, {"head": HEAD}, tuple(sup))


def env(claims, limit=10, **kw):
    kw.setdefault("matched", sum(1 for c in claims if c.matched))
    return rc.assemble(claims, head=HEAD, limit=limit, query={"terms": ["x"], "scope_paths": [], "limit": limit}, **kw)


# ---- R4: the bucket table ------------------------------------------------------

def test_bucket_table_covers_exactly_the_eight_store_states():
    assert set(rc.BUCKETS) == set(ts.DOCKET_STATES)
    assert [rc.bucket_of(s) for s in ("VALID", "STALE", "REFUTED", "UNVERIFIABLE", "GONE", "SUPERSEDED", "CONTRADICTED",
                                      "QUARANTINED")] == ["current"] + ["history"] * 5 + ["contradictions", None]
    with pytest.raises(rc.UnmappedState):
        rc.bucket_of("MOSTLY_VALID")


# ---- R5.6: safe by construction ------------------------------------------------

def test_current_entry_only_through_admit_and_only_valid_at_head():
    with pytest.raises(rc.NotCurrent):
        CurrentEntry(object(), "id", "text", {}, {}, "t")
    for s in (served(1, "STALE"), served(2, "VALID", at=OTHER), served(3, "SUPERSEDED"), served(4, "CONTRADICTED")):
        with pytest.raises(rc.NotCurrent):
            CurrentEntry.admit(s, HEAD)
    assert CurrentEntry.admit(served(5), HEAD).claim_text == "MARK5X VALID"


def test_history_and_group_constructors_refuse_what_they_cannot_hold():
    with pytest.raises(rc.NotCurrent):
        HistoryEntry.of(served(1, "QUARANTINED"))
    with pytest.raises(rc.NotCurrent):
        HistoryEntry.of(served(1, "VALID"))
    with pytest.raises(rc.NotCurrent):
        rc.ContradictionGroup("S", "uses", {}, (HistoryEntry.of(served(1, "CONTRADICTED")),))
    with pytest.raises(rc.NotCurrent):
        rc.ContradictionGroup("S", "uses", {}, (HistoryEntry.of(served(1, "CONTRADICTED")), HistoryEntry.of(served(2, "STALE"))))


def test_quarantined_cannot_be_assembled():
    with pytest.raises(rc.UnmappedState):
        env([served(1, "QUARANTINED")])


def test_the_key_claim_text_is_written_once_in_the_module():
    code = re.sub(r'"""[\s\S]*?"""', "", SRC.read_text())
    code = "\n".join(line.split("#")[0] for line in code.splitlines())
    assert code.count('"claim_text"') == 1


# ---- R5: the shape -------------------------------------------------------------

def test_envelope_keys_and_entry_keys():
    j = rc.to_json(env([served(1), served(2, "STALE"), served(3, "SUPERSEDED", sup=("9" * 26,)),
                        served(4, "CONTRADICTED", subject="G", obj="A"), served(5, "CONTRADICTED", subject="G", obj="B")]))
    assert list(j) == ["head", "query", "current", "history", "contradictions", "completeness"]
    assert set(j["current"][0]) == {"claim_id", "claim_text", "state", "reason", "evidence_summary", "as_of"}
    hist = {h["state"]: h for h in j["history"]}
    assert set(hist["STALE"]) == {"claim_id", "recorded_text", "state", "matched", "reason", "evidence_summary", "as_of"}
    assert hist["SUPERSEDED"]["superseded_by"] == ["9" * 26]
    (g,) = j["contradictions"]
    assert set(g) == {"group", "state", "reason", "claims"} and g["group"] == {"subject": "G", "predicate": "uses"}
    assert [c["state"] for c in g["claims"]] == ["CONTRADICTED"] * 2 and all("claim_text" not in c for c in g["claims"])


def walk(obj, path=()):
    if isinstance(obj, dict):
        for k, val in obj.items():
            yield path + (k,), val
            yield from walk(val, path + (k,))
    elif isinstance(obj, list):
        for i, val in enumerate(obj):
            yield from walk(val, path + (i,))


states = st.sampled_from(["VALID", "STALE", "REFUTED", "UNVERIFIABLE", "GONE", "SUPERSEDED", "CONTRADICTED"])


@st.composite
def served_sets(draw):
    n = draw(st.integers(0, 12))
    out, groups = [], {}
    for i in range(n):
        state = draw(states)
        at = HEAD
        if state == "CONTRADICTED":
            subject = draw(st.sampled_from(["G1", "G2"]))
            groups.setdefault(subject, []).append(i)
            out.append(served(i, state, score=draw(st.integers(0, 12)), subject=subject, matched=draw(st.booleans())))
        else:
            out.append(served(i, state, score=draw(st.integers(0, 12)), matched=draw(st.booleans())))
    # a group of one is never handed to assemble: the pipeline moves it to unvalidated
    lonely = {g for g, ids in groups.items() if len(ids) < 2}
    return [s for s in out if not (s.state == "CONTRADICTED" and s.subject in lonely)]


@given(served_sets(), st.integers(1, 50))
def test_property_6_envelope_contract(claims, limit):
    j = rc.to_json(env(claims, limit))
    text = json.dumps(j)
    current_text = json.dumps(j["current"])
    for s in claims:
        if s.state != "VALID":
            assert f"MARK{int(s.claim_id)}X" not in current_text                         # no non-VALID text in current
    for path, _ in walk(j):
        if path[-1] == "claim_text":
            assert path[0] == "current" and len(path) == 3                               # claim_text only in current entries
    for g in j["contradictions"]:
        assert len(g["claims"]) >= 2
    assert all(h["state"] != "CONTRADICTED" for h in j["history"])
    assert "QUARANTINED" not in text


@given(served_sets())
def test_property_2_superseded_is_never_current(claims):
    j = rc.to_json(env(claims, 50))
    sup = {s.claim_id for s in claims if s.state == "SUPERSEDED"}
    assert not sup & {c["claim_id"] for c in j["current"]}


# ---- R10: ranking --------------------------------------------------------------

def test_units_rank_by_score_then_state_then_newest():
    a = served(1, "STALE", score=5)
    b = served(2, "VALID", score=5)
    c = served(3, "VALID", score=9)
    d = served(4, "VALID", score=5)
    e = env([a, b, c, d])
    order = [x.claim_id for x in e.current] + [x.claim_id for x in e.history]
    assert [x.claim_id for x in e.current] == [c.claim_id, d.claim_id, b.claim_id]
    units = rc.order_units(rc._units([a, b, c, d], HEAD))
    assert [u.greatest_claim_id for u in units] == [c.claim_id, d.claim_id, b.claim_id, a.claim_id]


def test_a_high_scoring_stale_claim_is_not_displaced_by_a_low_scoring_valid_one():
    e = env([served(1, "STALE", score=9), served(2, "VALID", score=1)], limit=1)
    assert [h.claim_id for h in e.history] == [f"{1:026d}"] and e.current == ()
    assert e.completeness["omitted_by_limit"] == {"current": 1, "history": 0, "contradictions": 0}
    assert e.completeness["complete"] is False


@given(served_sets(), st.integers(1, 20), st.integers(0, 10))
def test_rp2_a_larger_limit_extends_the_same_prefix_and_bytes_are_stable(claims, n, k):
    small = rc.order_units(rc._units(claims, HEAD))[:n]
    big = rc.order_units(rc._units(claims, HEAD))[:n + k]
    assert [u.greatest_claim_id for u in big[:len(small)]] == [u.greatest_claim_id for u in small]
    assert json.dumps(rc.to_json(env(claims, n))) == json.dumps(rc.to_json(env(claims, n)))


# ---- R7.3 to R7.5: groups as units ---------------------------------------------

def test_a_group_is_one_unit_and_is_cut_whole():
    g1, g2 = served(1, "CONTRADICTED", subject="G", obj="A", score=3), served(2, "CONTRADICTED", subject="G", obj="B", score=1, matched=False)
    top = served(3, "VALID", score=9)
    e = env([g1, g2, top], limit=1)
    assert e.contradictions == () and e.completeness["omitted_by_limit"]["contradictions"] == 1
    e2 = env([g1, g2, top], limit=2)
    (g,) = e2.contradictions
    assert [c.claim_id for c in g.claims] == [g1.claim_id, g2.claim_id] and g.claims[1].matched is False
    assert {c.as_of for c in g.claims} == {max(g1.as_of, g2.as_of)}
    assert e2.completeness["pulled_in"] == 1


# ---- RP5, R11, R13: completeness -----------------------------------------------

@given(served_sets(), st.integers(1, 20), st.integers(0, 5), st.integers(0, 5), st.integers(0, 3))
def test_rp5_every_matched_claim_is_counted_once(claims, limit, not_validated, withheld, unvalidated_matched):
    matched = sum(1 for c in claims if c.matched) + not_validated + withheld + unvalidated_matched
    bad = [{"claim_id": f"u{i}", "error": "GitError"} for i in range(unvalidated_matched)]
    e = env(claims, limit, matched=matched, not_validated=not_validated, withheld_quarantined=withheld, unvalidated=bad,
            unvalidated_matched=unvalidated_matched)
    acc = e.completeness["accounting"]
    assert sum(acc.values()) == matched
    assert e.completeness["complete"] == (sum(e.completeness["omitted_by_limit"].values()) == 0 and not_validated == 0
                                          and not bad)


def test_empty_results_are_told_apart():
    assert env([], matched=0).completeness["empty"] == "NO_MATCH"
    assert env([], matched=0).completeness["complete"] is True
    withheld = env([], matched=2, withheld_quarantined=2).completeness
    assert (withheld["empty"], withheld["complete"], withheld["withheld"]["quarantined"]) == ("ALL_WITHHELD", True, 2)
    failed = env([], matched=1, unvalidated=[{"claim_id": "x", "error": "GitError"}], unvalidated_matched=1).completeness
    assert (failed["empty"], failed["complete"]) == ("NONE_VALIDATED", False)
    assert env([served(1)]).completeness["empty"] is None


def test_the_response_has_no_wall_clock_value_of_its_own():
    j = rc.to_json(env([served(1), served(2, "STALE")]))
    stamps = re.findall(r"\d{4}-\d\d-\d\dT[\d:.]+Z", json.dumps(j))
    assert sorted(stamps) == sorted([served(1).as_of, served(2, "STALE").as_of])


# ---- design 3.3: reason templates ----------------------------------------------

def test_reason_templates_from_a_check_detail():
    from backend import validity as v
    from backend.validity import AnchorFinding, CheckDetail, FirstChange, Reason, Verdict
    drift = AnchorFinding("A1", "path_blob", Verdict.DRIFT, path="src/payments/service.py", recorded="1" * 40, current="2" * 40,
                          first_change=FirstChange("9fe21aa" + "0" * 33, "2026-11-17T14:22:00.000Z", "Replace router"))
    d = CheckDetail(head=HEAD, recorded_commit="4f1e2a0" + "0" * 33, shallow=False, rerun_tests=False, findings=(drift,),
                    decisive=("A1",))
    reason, ev = rc.describe("STALE", d, HEAD)
    assert reason == {"code": "ANCHOR_DRIFT", "summary": "src/payments/service.py changed after 4f1e2a0; first change 9fe21aa "
                                                         "on 2026-11-17: Replace router"}
    assert ev["first_change"]["commit"].startswith("9fe21aa") and ev["anchors"][0]["verdict"] == "DRIFT"
    gone = CheckDetail(HEAD, "c" * 40, False, False, (AnchorFinding("A1", "path_blob", Verdict.GONE, Reason.FILE_ABSENT,
                                                                    path="a.py"),), ("A1",))
    assert rc.describe("GONE", gone, HEAD)[0] == {"code": "FILE_ABSENT", "summary": "a.py no longer exists at hhhhhhh"}
    unv = CheckDetail(HEAD, "c" * 40, True, False, (AnchorFinding("A1", "path_blob", Verdict.UNRESOLVED, Reason.SHALLOW,
                                                                  path="a.py"),), ("A1",))
    assert rc.describe("UNVERIFIABLE", unv, HEAD)[0] == {"code": "SHALLOW", "summary": "1 anchor(s) could not be resolved: SHALLOW"}
    assert rc.describe("SUPERSEDED", None, HEAD, successor=("01NEW", "2026-11-20T00:00:00.000Z"))[0] == \
        {"code": "SUPERSEDED", "summary": "superseded by 01NEW on 2026-11-20"}
