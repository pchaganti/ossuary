"""Recall task 3: recall_claims end to end (R1, R3, R6 to R9, R12, R14, R17; properties 2, 3, 8, 9; RP3; HR1 to HR8)."""
import json

import pytest
from hypothesis import given, settings, strategies as st

from backend import recall as rc
from backend import trace_store as ts
from backend import validity as v
from backend.trace_store import AnchorInput as A, ClaimInput
from backend.validity import Verdict
from tests.gitrepo import GitRepo

SVC = "def resolve():\n    return 'v1'\n\n\ndef other():\n    return 0\n"


@pytest.fixture
def world(tmp_path):
    repo = GitRepo(tmp_path / "repo")
    conn = ts.open_store(tmp_path / "data")
    yield conn, repo
    conn.close()


def rec(conn, repo, subject, obj, anchors, supersedes=None, scope=()):
    return ts.record_claim(conn, repo.path, ClaimInput("r", subject, "uses", obj, "archivist", anchors=tuple(anchors),
                                                       supersedes=supersedes, scope_paths=tuple(scope)),
                           checker=v.checker_for(repo.path)).claim_id


def recall(conn, repo, query, **kw):
    return rc.recall_claims(conn, repo.path, "r", query, **kw)


def ids(entries):
    return [e["claim_id"] for e in entries]


def blob(path):
    return A("path_blob", path=path)


# ---- the state zoo (HR1) -------------------------------------------------------

@pytest.fixture
def zoo(world):
    conn, repo = world
    repo.commit({"src/payments/service.py": SVC, "src/payments/gone.py": "x\n", "src/payments/stale.py": "a\n",
                 "tests/test_pay.py": "def test_pay():\n    assert True\n", "src/payments/c.py": "c\n"})
    c = {}
    c["valid"] = rec(conn, repo, "Payments.provider", "V1", [blob("src/payments/service.py")])
    c["stale"] = rec(conn, repo, "Payments.retries", "3", [blob("src/payments/stale.py")])
    c["gone"] = rec(conn, repo, "Payments.legacy", "on", [blob("src/payments/gone.py")])
    c["unverifiable"] = rec(conn, repo, "Payments.flag", "x", [A("external", value="https://x"), A("test_node", test_node="tests/test_pay.py::test_nope")])
    c["refuted"] = rec(conn, repo, "Payments.test", "green", [A("test_node", test_node="tests/test_pay.py::test_pay")])
    c["old"] = rec(conn, repo, "Payments.router", "Legacy", [blob("src/payments/service.py")])
    c["new"] = rec(conn, repo, "Payments.router", "Modern", [blob("src/payments/service.py")], supersedes=c["old"])
    c["conA"] = rec(conn, repo, "Payments.currency", "USD", [blob("src/payments/c.py")])
    c["conB"] = rec(conn, repo, "Payments.currency", "EUR", [blob("src/payments/c.py")])
    c["quarantined"] = rec(conn, repo, "Payments.secret", "k", [A("config_key", value="retries=3")])
    repo.commit({"src/payments/stale.py": "b\n"}, message="Change retries")
    repo.commit(deletes=["src/payments/gone.py"], message="Drop legacy")
    def failing(repo_, node, **kw):
        r = v.TestRun(node, ("python",), 1, 0, 1, 0, 0, 2, False, "f" * 64, 4, "assert False")
        return Verdict.REFUTED, None, r
    v.check_claim(conn, repo.path, c["refuted"], rerun_tests=True, pytest_runner=failing)
    return conn, repo, c


def test_every_state_lands_in_its_bucket(zoo):
    conn, repo, c = zoo
    j = recall(conn, repo, "payments", limit=50)
    assert ids(j["current"]) == [c["new"], c["valid"]]          # equal score: the newer claim first
    hist = {h["claim_id"]: h["state"] for h in j["history"]}
    assert hist == {c["stale"]: "STALE", c["gone"]: "GONE", c["unverifiable"]: "UNVERIFIABLE", c["refuted"]: "REFUTED",
                    c["old"]: "SUPERSEDED"}
    (g,) = j["contradictions"]
    assert sorted(ids(g["claims"])) == sorted([c["conA"], c["conB"]])
    text = json.dumps(j)
    assert c["quarantined"] not in text and j["completeness"]["withheld"]["quarantined"] == 1
    assert j["completeness"]["complete"] is True and j["completeness"]["empty"] is None


def test_payments_valid_claim_and_same_path_superseded_pair(zoo):
    conn, repo, c = zoo
    j = recall(conn, repo, "provider")
    assert ids(j["current"]) == [c["valid"]] and j["current"][0]["claim_text"] == "Payments.provider uses V1"


def test_the_silence_rule_stale_comes_back_with_its_drift(zoo):
    conn, repo, c = zoo
    j = recall(conn, repo, "retries")
    (h,) = j["history"]
    assert h["state"] == "STALE" and h["reason"]["code"] == "ANCHOR_DRIFT"
    assert "src/payments/stale.py changed after" in h["reason"]["summary"] and ": Change retries" in h["reason"]["summary"]
    assert h["evidence_summary"]["first_change"]["subject"] == "Change retries"
    assert "claim_text" not in h and h["recorded_text"] == "Payments.retries uses 3"


def test_property_2_superseded_is_history_with_a_forward_link(zoo):
    conn, repo, c = zoo
    j = recall(conn, repo, "router")
    assert ids(j["current"]) == [c["new"]]
    (h,) = j["history"]
    assert (h["claim_id"], h["state"], h["superseded_by"]) == (c["old"], "SUPERSEDED", [c["new"]])
    assert h["as_of"] == ts.get_claim(conn, c["new"]).written_at


def test_a_successor_is_pulled_in_when_only_the_old_claim_matches(world):
    conn, repo = world
    repo.commit({"a.py": "x\n"})
    old = rec(conn, repo, "Cache.backend", "Memcache", [blob("a.py")])
    new = rec(conn, repo, "Cache.backend", "Redis", [blob("a.py")], supersedes=old)
    j = recall(conn, repo, "memcache")
    assert ids(j["current"]) == [new] and ids(j["history"]) == [old]
    assert j["completeness"]["pulled_in"] == 1


@pytest.mark.parametrize("query", ["currency USD", "EUR", "currency"])
def test_property_8_both_contradicting_claims_whichever_is_queried(zoo, query):
    conn, repo, c = zoo
    j = recall(conn, repo, query)
    (g,) = j["contradictions"]
    assert sorted(ids(g["claims"])) == sorted([c["conA"], c["conB"]])
    assert {cl["state"] for cl in g["claims"]} == {"CONTRADICTED"} and ids(j["current"]) == []
    assert any(cl["matched"] is False for cl in g["claims"]) == (query == "EUR")


def test_property_8_insertion_order_and_check_order_do_not_matter(tmp_path):
    outs = []
    for order in ((("A", "USD"), ("B", "EUR")), (("B", "EUR"), ("A", "USD"))):
        repo = GitRepo(tmp_path / f"r{order[0][0]}")
        conn = ts.open_store(tmp_path / f"d{order[0][0]}")
        repo.commit({"c.py": "c\n"})
        for _, obj in order:
            rec(conn, repo, "Money.currency", obj, [blob("c.py")])
        repo.commit({"other.txt": "moves head"})
        j = recall(conn, repo, "currency")
        outs.append(sorted(cl["recorded_text"] for g in j["contradictions"] for cl in g["claims"]))
    assert outs[0] == outs[1] == ["Money.currency uses EUR", "Money.currency uses USD"]


def test_a_contradiction_dissolves_when_one_side_goes_stale(world):
    conn, repo = world
    repo.commit({"a.py": "a\n", "b.py": "b\n"})
    usd = rec(conn, repo, "Money.currency", "USD", [blob("a.py")])
    eur = rec(conn, repo, "Money.currency", "EUR", [blob("b.py")])
    assert recall(conn, repo, "currency")["contradictions"]
    repo.commit({"b.py": "changed\n"})
    j = recall(conn, repo, "currency")
    assert ids(j["current"]) == [usd] and ids(j["history"]) == [eur] and j["contradictions"] == []


def test_quarantined_claims_appear_nowhere(world):
    conn, repo = world
    repo.commit({"a.py": "x"})
    q = rec(conn, repo, "Only.config", "v", [A("config_key", value="k=v")])
    j = recall(conn, repo, "config")
    assert q not in json.dumps(j) and j["completeness"]["empty"] == "ALL_WITHHELD"
    assert j["completeness"]["withheld"]["quarantined"] == 1


def test_no_match_is_not_all_withheld(world):
    conn, repo = world
    repo.commit({"a.py": "x"})
    j = recall(conn, repo, "nothing here")
    assert j["completeness"]["empty"] == "NO_MATCH" and j["completeness"]["matched"] == 0


# ---- freshness (R3, R12) -------------------------------------------------------

def test_recall_validates_at_head_and_follows_delete_and_restore(world):
    conn, repo = world
    repo.commit({"a.py": "keep\n"})
    cid = rec(conn, repo, "Thing.value", "1", [blob("a.py")])
    assert ids(recall(conn, repo, "thing")["current"]) == [cid]
    repo.commit(deletes=["a.py"])
    assert recall(conn, repo, "thing")["history"][0]["state"] == "GONE"
    repo.commit({"a.py": "keep\n"})
    j = recall(conn, repo, "thing")
    assert ids(j["current"]) == [cid] and j["current"][0]["as_of"] == ts.get_latest_check(conn, cid).checked_at


def test_a_warm_recall_starts_only_the_head_resolution(world):
    conn, repo = world
    repo.commit({"a.py": "x\n"})
    rec(conn, repo, "Thing.value", "1", [blob("a.py")])
    recall(conn, repo, "thing")
    calls = []

    def runner(argv, **kw):
        calls.append(argv[3])
        return v.subprocess_runner(argv, **kw)

    first = recall(conn, repo, "thing", runner=runner)
    assert calls == ["rev-parse"]
    assert recall(conn, repo, "thing") == first


def test_as_of_is_the_check_time_not_the_query_time(world):
    conn, repo = world
    repo.commit({"a.py": "x\n"})
    cid = rec(conn, repo, "Thing.value", "1", [blob("a.py")])
    checked = ts.get_latest_check(conn, cid).checked_at
    import time
    time.sleep(0.02)
    assert recall(conn, repo, "thing")["current"][0]["as_of"] == checked


def test_a_claim_whose_checker_failed_is_validated_by_recall(world):
    conn, repo = world
    repo.commit({"a.py": "x\n"})
    with pytest.raises(ts.CheckerFailed) as info:
        ts.record_claim(conn, repo.path, ClaimInput("r", "Thing.value", "uses", "1", "a", anchors=(blob("a.py"),)),
                        checker=lambda c, cid: (_ for _ in ()).throw(RuntimeError("down")))
    j = recall(conn, repo, "thing")
    assert ids(j["current"]) == [info.value.claim_id]


def test_hr8_a_deep_refuted_check_at_head_is_reused_not_hidden(zoo):
    conn, repo, c = zoo
    before = len(ts.list_checks(conn, c["refuted"]))
    j = recall(conn, repo, "green")
    (h,) = j["history"]
    assert (h["claim_id"], h["state"], h["reason"]["code"]) == (c["refuted"], "REFUTED", "TEST_FAILED")
    assert len(ts.list_checks(conn, c["refuted"])) == before            # no shallow row appended beside the deep one


def test_hr6_returning_to_an_earlier_head_is_reported_not_served(world):
    """Defect 1, accepted as v1 behaviour: the docket keeps pointing at the other branch's check, and recall
    fails closed. This test pins it; change it only together with the requirements entry."""
    conn, repo = world
    a = repo.commit({"a.py": "x\n"})
    cid = rec(conn, repo, "Thing.value", "1", [blob("a.py")])
    repo.git("checkout", "-q", "-b", "side")
    repo.commit({"b.txt": "b"})
    assert ids(recall(conn, repo, "thing")["current"]) == [cid]
    checks_before = len(ts.list_checks(conn, cid))
    repo.git("checkout", "-q", "main")
    j = recall(conn, repo, "thing")
    assert j["current"] == [] and j["completeness"]["unvalidated"] == [{"claim_id": cid, "error": "DOCKET_NOT_AT_HEAD"}]
    assert j["completeness"]["empty"] == "NONE_VALIDATED"
    assert len(ts.list_checks(conn, cid)) == checks_before                       # the repeat at a appended nothing
    assert ts.get_latest_check(conn, cid).head_at_check != repo.head() == a      # the docket stays on b's check
    assert conn.execute("SELECT count(*) FROM tickets WHERE commit_sha = ?", (a,)).fetchone()[0] == 0
    assert not rc.gate_decision(conn, repo.path, "a.py", a).allow               # the gate denies: fails closed


def test_a_validation_failure_is_isolated_per_claim(world, monkeypatch):
    conn, repo = world
    repo.commit({"a.py": "x\n", "b.py": "y\n"})
    good = rec(conn, repo, "Thing.good", "1", [blob("a.py")])
    bad = rec(conn, repo, "Thing.bad", "2", [blob("b.py")])
    repo.commit({"c.txt": "moves head"})
    real = v.check_many

    def flaky(conn_, repo_, ids_, *a, **k):
        if bad in ids_:
            raise v.GitError("cannot read b.py")
        return real(conn_, repo_, ids_, *a, **k)

    monkeypatch.setattr(v, "check_many", flaky)
    j = recall(conn, repo, "thing")
    assert ids(j["current"]) == [good]
    assert j["completeness"]["unvalidated"] == [{"claim_id": bad, "error": "GitError"}] and j["completeness"]["complete"] is False


def test_no_head_is_validation_unavailable(world):
    conn, repo = world
    with pytest.raises(rc.ValidationUnavailable):
        recall(conn, repo, "anything")


@pytest.mark.parametrize("bad", [dict(query=""), dict(query="a b"), dict(query=5), dict(query="x y z", limit=0),
                                 dict(query="pay", limit=51), dict(query="pay", limit=True), dict(query="pay", scope_paths=["../x"])])
def test_invalid_queries(world, bad):
    conn, repo = world
    repo.commit({"a.py": "x"})
    with pytest.raises(rc.InvalidQuery):
        rc.recall_claims(conn, repo.path, "r", **bad)


# ---- limit and the candidate bound (R11) ---------------------------------------

def test_beyond_the_candidate_bound_is_counted_and_never_served(world):
    conn, repo = world
    repo.commit({"a.py": "x\n"})
    for i in range(55):
        rec(conn, repo, f"Widget.p{i}", str(i), [blob("a.py")])
    j = recall(conn, repo, "widget", limit=50)
    c = j["completeness"]
    assert (c["matched"], c["not_validated"], c["returned"]["current"], c["complete"]) == (55, 5, 50, False)
    assert sum(c["accounting"].values()) == 55


# ---- tickets (R14, RP3) --------------------------------------------------------

def tickets(conn):
    return {r["path_hash"]: dict(r) for r in conn.execute("SELECT * FROM tickets")}


def test_a_valid_recall_writes_one_ticket_per_anchored_path(world):
    conn, repo = world
    repo.commit({"src/a.py": SVC, "tests/t.py": "def test_t():\n    pass\n"})
    cid = rec(conn, repo, "Svc.resolve", "v1", [blob("src/a.py"), A("symbol_span", path="src/a.py", symbol="resolve",
                                                                    span_sha=v.span_sha_of("src/a.py", SVC, "resolve")),
                                             A("test_node", test_node="tests/t.py::test_t")])
    recall(conn, repo, "resolve")
    t = tickets(conn)
    assert list(t) == [ts.path_hash("src/a.py")]
    assert (t[ts.path_hash("src/a.py")]["claim_id"], t[ts.path_hash("src/a.py")]["commit_sha"]) == (cid, repo.head())


def test_no_ticket_from_a_stale_omitted_or_test_only_claim(world):
    conn, repo = world
    repo.commit({"a.py": "1\n", "b.py": "2\n", "tests/t.py": "def test_t():\n    pass\n"})
    rec(conn, repo, "Alpha.x", "1", [blob("a.py")])
    rec(conn, repo, "Alpha.y", "2", [blob("b.py")])
    rec(conn, repo, "Alpha.z", "3", [A("test_node", test_node="tests/t.py::test_t")])
    repo.commit({"a.py": "changed\n"})
    j = recall(conn, repo, "alpha", limit=1)
    assert [e["claim_text"] for e in j["current"]] == ["Alpha.z uses 3"]
    assert tickets(conn) == {}                              # z covers no path, y was cut by the limit
    recall(conn, repo, "alpha", limit=3)
    assert set(tickets(conn)) == {ts.path_hash("b.py")}     # x is STALE: served, but issues no ticket


def test_a_second_recall_at_the_same_head_overwrites_in_place_and_a_new_head_moves_it(world):
    conn, repo = world
    repo.commit({"a.py": "1\n"})
    rec(conn, repo, "Beta.x", "1", [blob("a.py")])
    recall(conn, repo, "beta")
    first = tickets(conn)
    recall(conn, repo, "beta")
    assert tickets(conn) == first and len(first) == 1
    repo.commit({"other.txt": "o"})
    recall(conn, repo, "beta")
    (row,) = tickets(conn).values()
    assert row["commit_sha"] == repo.head()


@settings(max_examples=12)
@given(st.lists(st.sampled_from(["recall", "edit", "noise"]), min_size=1, max_size=6))
def test_rp3_a_ticket_exists_only_after_a_valid_recall_at_that_commit(tmp_path_factory, ops):
    base = tmp_path_factory.mktemp("rp3")
    repo = GitRepo(base / "repo")
    conn = ts.open_store(base / "data")
    repo.commit({"a.py": "0\n"})
    rec(conn, repo, "Gamma.x", "1", [blob("a.py")])
    issued = set()
    for i, op in enumerate(ops):
        if op == "recall":
            j = recall(conn, repo, "gamma")
            if j["current"]:
                issued.add(repo.head())
        elif op == "edit":
            repo.commit({"a.py": f"{i}\n"})
        else:
            repo.commit({"n.txt": str(i)})
        for row in tickets(conn).values():
            assert row["commit_sha"] in issued
    conn.close()


# ---- R4.6: recall leaves the docket a pure function of claims and checks --------

def test_property_3_rebuild_after_recall_changes_nothing(zoo):
    conn, repo, c = zoo
    j = recall(conn, repo, "payments", limit=50)
    live = ts.serialize_dockets(ts.current_dockets(conn))
    ts.rebuild_dockets(conn)
    assert ts.serialize_dockets(ts.current_dockets(conn)) == live
    states = {e["claim_id"]: e["state"] for e in j["history"]}
    states.update({e["claim_id"]: "VALID" for e in j["current"]})
    for cid, st_ in states.items():
        assert ts.get_docket(conn, cid).state == st_


# ---- R17.2: cold cost on the validity fixture screen ---------------------------

def test_r17_2_a_cold_recall_of_the_fixture_screen_stays_within_26_git_processes(tmp_path):
    from tests.test_vd_validate import record
    repo = GitRepo(tmp_path / "screen")
    conn = ts.open_store(tmp_path / "sdata")
    repo.commit({f"src/m{i:02d}.py": f"def f{i}():\n    return {i}\n" for i in range(40)})
    for c in range(5):
        commit = repo.commit({f"notes/{c}.txt": str(c)})
        for k in range(10):
            i = c * 8 + (k % 8)
            record(conn, repo, [("path_blob", f"src/m{i:02d}.py")], commit=commit, subject=f"Screen.p{c}{k}")
    repo.commit({f"src/m{i:02d}.py": f"def f{i}():\n    return {i + 100}\n" for i in range(0, 40, 4)})
    calls = []

    def runner(argv, **kw):
        calls.append(argv[3])
        return v.subprocess_runner(argv, **kw)

    import time
    t0 = time.perf_counter()
    j = recall(conn, repo, "screen", limit=50, runner=runner)
    cold_ms = (time.perf_counter() - t0) * 1000
    work = [c for c in calls if c != "--version"]
    t1 = time.perf_counter()
    recall(conn, repo, "screen", limit=50)
    warm_ms = (time.perf_counter() - t1) * 1000
    print(f"cold recall: {len(work)} git processes, {cold_ms:.0f} ms; warm recall: {warm_ms:.0f} ms (50 claims, one run)")
    assert len(work) <= 26
    assert j["completeness"]["returned"]["current"] + j["completeness"]["returned"]["history"] == 50


def test_a_quarantined_successor_leaves_no_trace_in_the_superseded_entry(world):
    conn, repo = world
    repo.commit({"src/payments/service.py": SVC})
    old = rec(conn, repo, "Payments.router", "Legacy", [blob("src/payments/service.py")])
    ghost = rec(conn, repo, "Payments.router", "Ghost", [A("config_key", value="retries=3")], supersedes=old)
    new = rec(conn, repo, "Payments.router", "Modern", [blob("src/payments/service.py")], supersedes=old)
    j = recall(conn, repo, "router", limit=50)
    (h,) = [e for e in j["history"] if e["claim_id"] == old]
    assert h["state"] == "SUPERSEDED" and h["superseded_by"] == [new]
    assert ghost not in json.dumps(j) and new in h["reason"]["summary"]


def test_storebusy_propagates_rather_than_becoming_a_per_claim_failure(world, monkeypatch):
    conn, repo = world
    repo.commit({"src/payments/service.py": SVC})
    rec(conn, repo, "Payments.provider", "V1", [blob("src/payments/service.py")])
    repo.commit({"src/payments/other.py": "o\n"}, message="move HEAD so the claim needs a fresh check")

    def busy(*args, **kwargs):
        raise ts.StoreBusy("database is locked")

    monkeypatch.setattr(v, "check_many", busy)
    with pytest.raises(ts.StoreBusy):
        recall(conn, repo, "provider")
