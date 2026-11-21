"""Trace store task 4: the write path for claims (R5, R6, R7.1 to R7.3, R7.7, R7.8, R8.1; property 4; S2)."""
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

from backend import trace_store as ts
from backend.trace_store import AnchorInput as A, ClaimInput, PreparedAnchor, PreparedClaim
from tests.gitrepo import GitRepo, blob_oracle

ROOT = Path(__file__).resolve().parent.parent
SHA = "a" * 40
SPAN = "b" * 64


@pytest.fixture
def conn(tmp_path):
    c = ts.open_store(tmp_path / "data")
    yield c
    c.close()


def prepared(**kw):
    base = dict(repo_id="r", subject="PaymentService.provider", predicate="Uses", object="PaymentProviderV1",
                author_agent="archivist", commit_sha=SHA,
                anchors=(PreparedAnchor("path_blob", path="src/a.py", blob_sha=SHA),))
    base.update(kw)
    return PreparedClaim(**base)


def counts(conn):
    return {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("claims", "anchors", "dockets", "ledger_seals")}


# ---- R5: the triple and its rendering ------------------------------------------

@pytest.mark.parametrize("field", ["subject", "predicate", "object", "repo_id", "author_agent"])
@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
def test_empty_component_raises_naming_it_and_writes_nothing(conn, field, blank):
    with pytest.raises(ts.InvalidClaim, match=field):
        prepared(**{field: blank})
    assert counts(conn)["claims"] == 0


def test_predicate_is_lowercased_and_components_stripped_interior_untouched():
    p = prepared(subject="  Svc.A b  ", predicate="  DEPENDS On ", object=" X Y ")
    assert (p.subject, p.predicate, p.object) == ("Svc.A b", "depends on", "X Y")


def test_claim_text_is_rendered_from_the_triple_and_cannot_be_supplied(conn):
    with ts.write_txn(conn) as tx:
        rec = tx.insert_claim(prepared())
    assert rec.claim_text == ts.render_claim_text("PaymentService.provider", "uses", "PaymentProviderV1") == \
        "PaymentService.provider uses PaymentProviderV1"
    with pytest.raises(TypeError):
        ClaimInput(repo_id="r", subject="s", predicate="p", object="o", author_agent="a", claim_text="x")
    with pytest.raises(TypeError):
        PreparedClaim(repo_id="r", subject="s", predicate="p", object="o", author_agent="a", commit_sha=SHA, claim_text="x")


def test_scope_paths_are_stored_sorted_deduplicated_compact(conn):
    with ts.write_txn(conn) as tx:
        rec = tx.insert_claim(prepared(scope_paths=("src/b", "src/a", "src/a")))
    assert rec.scope_paths == ("src/a", "src/b")
    assert conn.execute("SELECT scope_paths FROM claims").fetchone()[0] == '["src/a","src/b"]'
    with pytest.raises(ts.InvalidClaim):
        prepared(scope_paths=(5,))
    with pytest.raises(ts.InvalidAnchorPath):
        prepared(scope_paths=("../x",))


@pytest.mark.parametrize("anchor", [
    dict(kind="path_blob", path="a.py"),                                   # blob missing
    dict(kind="path_blob", path="a.py", blob_sha=SHA, symbol="x"),         # field of another kind
    dict(kind="symbol_span", path="a.py", symbol="f", span_sha="short"),
    dict(kind="symbol_span", path="a.py", symbol="f"),
    dict(kind="test_node", test_node="tests/x.py"),                        # no ::
    dict(kind="test_node", test_node="../x.py::t"),
    dict(kind="config_key"),
    dict(kind="sketch", value="v"),
    dict(kind="path_blob", path="/etc/passwd", blob_sha=SHA),
])
def test_anchor_shape_is_enforced_per_kind(anchor):
    with pytest.raises(ts.InvalidAnchor):
        PreparedAnchor(**anchor)


# ---- R7.1, R8.1: the atomic claim write ----------------------------------------

def test_insert_claim_writes_claim_anchors_seals_and_docket_together(conn):
    anchors = (PreparedAnchor("path_blob", path="src/a.py", blob_sha=SHA),
               PreparedAnchor("symbol_span", path="src/a.py", symbol="f", span_sha=SPAN),
               PreparedAnchor("test_node", test_node="tests/t.py::test_a"))
    clock = lambda: datetime(2026, 11, 20, 9, 14, 2, 113000, tzinfo=timezone.utc)
    with ts.write_txn(conn, clock=clock) as tx:
        rec = tx.insert_claim(prepared(anchors=anchors, task_ref="T-1"))
    assert counts(conn) == {"claims": 1, "anchors": 3, "dockets": 1, "ledger_seals": 4}
    assert rec.written_at == "2026-11-20T09:14:02.113Z" and rec.task_ref == "T-1"
    assert re.match(r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$", rec.claim_id)
    docket = conn.execute("SELECT * FROM dockets").fetchone()
    assert (docket["state"], docket["check_id"], docket["since"]) == ("UNVERIFIABLE", None, rec.written_at)
    assert [r["captured_at"] for r in conn.execute("SELECT captured_at FROM anchors")] == [rec.written_at] * 3
    ids = [r["anchor_id"] for r in conn.execute("SELECT anchor_id FROM anchors ORDER BY rowid")]
    assert ids == sorted(ids)


def test_a_claim_resting_only_on_unresolvable_anchors_is_quarantined_at_write(conn):
    anchors = (PreparedAnchor("config_key", value="retries=3"), PreparedAnchor("external", value="https://x"))
    with ts.write_txn(conn) as tx:
        rec = tx.insert_claim(prepared(anchors=anchors))
    d = conn.execute("SELECT * FROM dockets").fetchone()
    assert (d["state"], d["check_id"], d["since"]) == ("QUARANTINED", None, rec.written_at)
    with ts.write_txn(conn) as tx:
        none = tx.insert_claim(prepared(subject="Z", anchors=()))     # zero anchors: vacuously quarantined
    assert conn.execute("SELECT state FROM dockets WHERE claim_id=?", (none.claim_id,)).fetchone()[0] == "QUARANTINED"


@pytest.mark.parametrize("fail_at", [0, 1, 2, "docket", "seal"])
def test_s2_a_failure_at_any_statement_leaves_no_row(conn, fail_at):
    anchors = tuple(PreparedAnchor("path_blob", path=f"src/f{i}.py", blob_sha=SHA) for i in range(3))
    if isinstance(fail_at, int):
        conn.execute(f"CREATE TEMP TRIGGER boom BEFORE INSERT ON main.anchors WHEN NEW.path = 'src/f{fail_at}.py' "
                     "BEGIN SELECT RAISE(ABORT, 'boom'); END")
    elif fail_at == "docket":
        conn.execute("CREATE TEMP TRIGGER boom BEFORE INSERT ON main.dockets BEGIN SELECT RAISE(ABORT, 'boom'); END")
    else:
        conn.execute("CREATE TEMP TRIGGER boom BEFORE INSERT ON main.ledger_seals WHEN NEW.tbl = 'anchors' "
                     "BEGIN SELECT RAISE(ABORT, 'boom'); END")
    before = counts(conn)
    with pytest.raises(Exception, match="boom"):
        with ts.write_txn(conn) as tx:
            tx.insert_claim(prepared(anchors=anchors))
    assert counts(conn) == before == {"claims": 0, "anchors": 0, "dockets": 0, "ledger_seals": 0}
    assert not conn.in_transaction


def test_a_process_killed_mid_transaction_leaves_nothing(tmp_path):
    data = tmp_path / "data"
    ts.open_store(data).close()
    code = (f"import sys, os; sys.path.insert(0, {str(ROOT)!r}); from backend import trace_store as ts\n"
            "c = ts.open_store(sys.argv[1])\n"
            "p = ts.PreparedClaim(repo_id='r', subject='S', predicate='uses', object='O', author_agent='a', commit_sha='a'*40,\n"
            "    anchors=(ts.PreparedAnchor('path_blob', path='x.py', blob_sha='a'*40),))\n"
            "cm = ts.write_txn(c); tx = cm.__enter__(); tx.insert_claim(p); os._exit(3)\n")
    assert subprocess.run([sys.executable, "-c", code, str(data)]).returncode == 3
    c = ts.open_store(data)
    assert counts(c) == {"claims": 0, "anchors": 0, "dockets": 0, "ledger_seals": 0}


def test_write_txn_refuses_to_nest(conn):
    with ts.write_txn(conn):
        with pytest.raises(ts.NestedTransaction):
            with ts.write_txn(conn):
                pass
    conn.execute("BEGIN")
    with pytest.raises(ts.NestedTransaction):
        with ts.write_txn(conn):
            pass
    conn.execute("ROLLBACK")


def test_keyboard_interrupt_inside_the_transaction_rolls_back(conn):
    with pytest.raises(KeyboardInterrupt):
        with ts.write_txn(conn) as tx:
            tx.insert_claim(prepared())
            raise KeyboardInterrupt
    assert counts(conn)["claims"] == 0 and not conn.in_transaction


# ---- supersession (R5.7, R5.8) -------------------------------------------------

def test_supersession_refreshes_the_predecessor_in_the_same_transaction(conn):
    with ts.write_txn(conn) as tx:
        old = tx.insert_claim(prepared())
    assert conn.execute("SELECT state FROM dockets WHERE claim_id=?", (old.claim_id,)).fetchone()[0] == "UNVERIFIABLE"
    with ts.write_txn(conn) as tx:
        new = tx.insert_claim(prepared(object="PaymentProviderV2", supersedes=old.claim_id))
    states = {r["claim_id"]: r["state"] for r in conn.execute("SELECT * FROM dockets")}
    assert states == {old.claim_id: "SUPERSEDED", new.claim_id: "UNVERIFIABLE"}


def test_supersedes_must_exist_and_share_the_repository(conn):
    with pytest.raises(ts.UnknownClaim):
        with ts.write_txn(conn) as tx:
            tx.insert_claim(prepared(supersedes="01NOSUCHCLAIM00000000000000"))
    with ts.write_txn(conn) as tx:
        other = tx.insert_claim(prepared(repo_id="elsewhere"))
    with pytest.raises(ts.InvalidClaim):
        with ts.write_txn(conn) as tx:
            tx.insert_claim(prepared(supersedes=other.claim_id))
    assert counts(conn)["claims"] == 1


# ---- R6: preparing a claim against a real repository ---------------------------

def test_prepare_captures_head_and_blob_hashes_and_normalises_paths(repo):
    repo.commit({"src/a.py": "def f():\n    return 1\n", "tests/test_a.py": "def test_a(): pass\n"})
    head = repo.commit({"src/b.py": "x = 1\n"})
    ci = ClaimInput("r", "Svc.f", "returns", "1", "archivist",
                    anchors=(A("path_blob", path="./src//a.py"), A("symbol_span", path="src/a.py", symbol="f", span_sha=SPAN),
                             A("test_node", test_node="./tests/test_a.py::test_a"), A("config_key", value="k=v")),
                    scope_paths=("src/",))
    p = ts.prepare_claim(repo.path, ci)
    assert p.commit_sha == head
    blob = p.anchors[0]
    assert (blob.path, blob.blob_sha) == ("src/a.py", repo.git("rev-parse", f"{head}:src/a.py"))
    assert p.anchors[1].span_sha == SPAN and p.anchors[2].test_node == "tests/test_a.py::test_a"
    assert p.scope_paths == ("src",)


def test_prepare_rejects_bad_paths_missing_files_and_directories(repo):
    repo.commit({"src/a.py": "x"})
    for bad in ("../x.py", "/etc/passwd", "a/../../x"):
        with pytest.raises(ts.InvalidAnchorPath):
            ts.prepare_claim(repo.path, ClaimInput("r", "s", "p", "o", "a", anchors=(A("path_blob", path=bad),)))
    with pytest.raises(ts.AnchorNotFound):
        ts.prepare_claim(repo.path, ClaimInput("r", "s", "p", "o", "a", anchors=(A("path_blob", path="src/missing.py"),)))
    with pytest.raises(ts.AnchorNotFound):
        ts.prepare_claim(repo.path, ClaimInput("r", "s", "p", "o", "a", anchors=(A("path_blob", path="src"),)))
    with pytest.raises(ts.InvalidAnchorPath):
        ts.prepare_claim(repo.path, ClaimInput("r", "s", "p", "o", "a", anchors=(A("config_key", value="v"),), scope_paths=("../z",)))


def test_a_rejected_path_is_an_error_not_a_quarantine(conn, repo):
    repo.commit({"src/a.py": "x"})
    ci = ClaimInput("r", "s", "p", "o", "a", anchors=(A("path_blob", path="../outside"),))
    with pytest.raises(ts.InvalidAnchorPath):
        ts.prepare_claim(repo.path, ci)
    assert counts(conn)["claims"] == 0


def test_prepare_on_a_repository_without_commits_is_a_git_error(repo):
    with pytest.raises(ts.GitError):
        ts.prepare_claim(repo.path, ClaimInput("r", "s", "p", "o", "a", anchors=(A("config_key", value="v"),)))


def test_git_is_called_without_a_shell_and_with_a_full_hash_only(repo):
    head = repo.commit({"a.py": "x"})
    with pytest.raises(ts.GitError):
        ts.git_blob_sha(repo.path, "HEAD", "a.py")
    assert ts.git_blob_sha(repo.path, head, "a.py") == blob_oracle(b"x")


_P4 = {}


def _p4_repo():
    if "repo" not in _P4:
        import tempfile
        _P4["repo"] = GitRepo(Path(tempfile.mkdtemp(prefix="ossuary-p4-")) / "r")
        _P4["repo"].commit({"seed": "x"})
        _P4["n"] = 0
    return _P4["repo"]


@settings(max_examples=25)
@given(st.binary(max_size=2048))
def test_property_4_blob_hash_round_trip_for_arbitrary_bytes(data):
    repo = _p4_repo()
    _P4["n"] += 1
    name = f"f{_P4['n']}.bin"
    head = repo.commit({name: data})
    p = ts.prepare_claim(repo.path, ClaimInput("r", "s", "p", "o", "a", anchors=(A("path_blob", path=name),)))
    assert p.commit_sha == head
    assert p.anchors[0].blob_sha == blob_oracle(data)


@pytest.mark.parametrize("data", [b"", b"\x00\x01\xff\xfe", "héllo".encode("latin-1"), b"\xc3\x28", b"a\r\nb\n"])
def test_property_4_named_cases_empty_binary_non_utf8_crlf(repo, data):
    repo.commit({"f": data})
    p = ts.prepare_claim(repo.path, ClaimInput("r", "s", "p", "o", "a", anchors=(A("path_blob", path="f"),)))
    assert p.anchors[0].blob_sha == blob_oracle(data)


def test_property_4_in_a_sha256_repository(tmp_path):
    try:
        repo = GitRepo(tmp_path / "r256", object_format="sha256")
    except RuntimeError:
        pytest.skip("this git cannot make sha256 repositories")
    repo.commit({"f": b"\x00binary\xff"})
    p = ts.prepare_claim(repo.path, ClaimInput("r", "s", "p", "o", "a", anchors=(A("path_blob", path="f"),)))
    assert len(p.commit_sha) == 64 and p.anchors[0].blob_sha == blob_oracle(b"\x00binary\xff", sha256=True)
