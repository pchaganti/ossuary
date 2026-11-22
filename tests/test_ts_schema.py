"""Trace store task 2: connection, schema, migrations, append-only triggers (R1.3, R1.4, R2, R3, R10.1)."""
import ast
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from backend import trace_store as ts

ROOT = Path(__file__).resolve().parent.parent
T0 = "2026-01-01T00:00:00.000Z"


@pytest.fixture
def conn(tmp_path):
    c = ts.open_store(tmp_path / "data")
    yield c
    c.close()


def seed(c, cid="c1"):
    c.execute("INSERT INTO claims VALUES(?, 'r', 'S', 'uses', 'O', 'S uses O', '[]', NULL, 'a', 'sha', ?, NULL)", (cid, T0))
    c.execute("INSERT INTO anchors(anchor_id, claim_id, kind, captured_at) VALUES(?, ?, 'path_blob', ?)", ("a-" + cid, cid, T0))
    c.execute("INSERT INTO evidence(evidence_id, claim_id, kind, captured_at) VALUES(?, ?, 'test_run', ?)", ("e-" + cid, cid, T0))
    c.execute("INSERT INTO checks(check_id, claim_id, checked_at, head_at_check, outcome) VALUES(?, ?, ?, 'h', 'VALID')",
              ("k-" + cid, cid, T0))
    c.execute("INSERT INTO ledger_seals(tbl, row_id, digest) VALUES('claims', ?, 'd')", (cid,))


# ---- opening (R1.3, R1.4) ------------------------------------------------------

def test_open_creates_directory_database_and_schema(tmp_path):
    data = tmp_path / "data"
    c = ts.open_store(data)
    assert ts.store_path(data).is_file()
    assert c.execute("PRAGMA user_version").fetchone()[0] == 1
    names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"claims", "anchors", "evidence", "checks", "dockets", "tickets", "ledger_seals"} <= names


def test_pragmas_read_back(conn):
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_reopen_takes_no_write_lock(tmp_path):
    data = tmp_path / "data"
    ts.open_store(data).close()
    holder = ts.open_store(data)
    holder.execute("BEGIN IMMEDIATE")
    try:
        ts.open_store(data, busy_timeout_ms=200).close()  # would raise StoreBusy if it tried to write
    finally:
        holder.execute("ROLLBACK")
        holder.close()


def test_two_processes_opening_a_new_store_both_succeed(tmp_path):
    code = ("import sys; sys.path.insert(0, %r); from backend import trace_store as ts; "
            "c = ts.open_store(sys.argv[1]); print(c.execute('PRAGMA user_version').fetchone()[0])" % str(ROOT))
    procs = [subprocess.Popen([sys.executable, "-c", code, str(tmp_path / "data")], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) for _ in range(2)]
    results = [p.communicate(timeout=60) + (p.returncode,) for p in procs]
    assert [r[2] for r in results] == [0, 0], results
    assert [r[0].strip() for r in results] == ["1", "1"]


# ---- migrations (R2) -----------------------------------------------------------

def test_too_new_store_is_refused_and_untouched(tmp_path):
    data = tmp_path / "data"
    ts.open_store(data).close()
    raw = sqlite3.connect(ts.store_path(data))
    raw.execute("PRAGMA user_version = 99")
    raw.close()
    with pytest.raises(ts.SchemaTooNew):
        ts.open_store(data)
    raw = sqlite3.connect(ts.store_path(data))
    assert raw.execute("PRAGMA user_version").fetchone()[0] == 99


def test_foreign_database_is_refused(tmp_path):
    path = ts.store_path(tmp_path / "data")
    path.parent.mkdir(parents=True)
    raw = sqlite3.connect(path)
    raw.execute("CREATE TABLE somebody_elses (x)")
    raw.commit()
    raw.close()
    with pytest.raises(ts.UnrecognisedDatabase):
        ts.open_store(tmp_path / "data")
    raw = sqlite3.connect(path)
    assert [r[0] for r in raw.execute("SELECT name FROM sqlite_master")] == ["somebody_elses"]


M2 = ts.Migration(2, ("ALTER TABLE claims ADD COLUMN note TEXT", "CREATE INDEX idx_claims_note ON claims (note)"))


def _rows(c):
    return {t: [tuple(r) for r in c.execute(f"SELECT * FROM {t} ORDER BY 1")] for t in ("claims", "anchors", "evidence", "checks")}


def test_failing_migration_rolls_back_whole(conn):
    bad = ts.Migration(2, ("ALTER TABLE claims ADD COLUMN note TEXT", "THIS IS NOT SQL"))
    before = ts.schema_fingerprint(conn)
    with pytest.raises(sqlite3.Error):
        ts.migrate(conn, migrations=ts.MIGRATIONS + (bad,))
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    assert ts.schema_fingerprint(conn) == before


def test_upgrade_leaves_rows_untouched_and_takes_a_backup(tmp_path):
    data = tmp_path / "data"
    c = ts.open_store(data)
    seed(c)
    before = _rows(c)
    ts.migrate(c, migrations=ts.MIGRATIONS + (M2,))
    after = {t: [r[:len(before[t][0])] for r in rows] for t, rows in _rows(c).items()}
    assert after == before
    assert c.execute("PRAGMA user_version").fetchone()[0] == 2
    backups = sorted(ts.store_path(data).parent.glob("ossuary.db.pre-v1-to-v2.bak*"))
    assert len(backups) == 1
    b = sqlite3.connect(backups[0])
    assert b.execute("SELECT count(*) FROM claims").fetchone()[0] == 1


def test_existing_backup_is_never_overwritten(tmp_path):
    data = tmp_path / "data"
    c = ts.open_store(data)
    sentinel = ts.store_path(data).parent / "ossuary.db.pre-v1-to-v2.bak"
    sentinel.write_text("keep me")
    ts.migrate(c, migrations=ts.MIGRATIONS + (M2,))
    assert sentinel.read_text() == "keep me"
    assert len(list(sentinel.parent.glob("ossuary.db.pre-v1-to-v2.bak*"))) == 2


def test_lint_accepts_the_real_migrations_and_flags_bad_ones():
    assert ts.lint_migrations(ts.MIGRATIONS) == []
    assert ts.lint_migrations((M2,)) == []
    ok = ts.Migration(3, ("DROP TRIGGER claims_no_update", "CREATE TRIGGER claims_no_update BEFORE UPDATE ON claims "
                          "BEGIN SELECT RAISE(ABORT, 'x'); END", "DROP TABLE dockets",
                          "ALTER TABLE checks ADD COLUMN flag INTEGER NOT NULL DEFAULT 0"))
    assert ts.lint_migrations((ok,)) == []
    for bad in ("UPDATE claims SET subject = 'x'", "DELETE FROM checks", "INSERT OR REPLACE INTO claims VALUES (1)",
                "DROP TABLE evidence", "ALTER TABLE claims DROP COLUMN note", "ALTER TABLE claims RENAME TO c2",
                "ALTER TABLE claims ADD COLUMN y TEXT NOT NULL", "DROP TRIGGER claims_no_update",
                "UPDATE OR IGNORE claims SET subject = 'x'", "WITH x AS (SELECT 1) DELETE FROM checks"):
        assert ts.lint_migrations((ts.Migration(9, (bad,)),)), bad


def test_lint_reads_the_leading_verb_not_a_later_one():
    body = ("CREATE TRIGGER keep_claims BEFORE UPDATE ON claims "
            "BEGIN UPDATE claims SET subject = 'x'; END")
    assert ts.lint_migrations((ts.Migration(9, (body,)),)) == []
    assert ts._main_verb("DROP TRIGGER IF EXISTS keep_claims") == ("DROP TRIGGER", "IF EXISTS keep_claims")


def test_no_protected_write_statement_in_the_module_source():
    tree = ast.parse(Path(ts.__file__).read_text())
    verbs = re.compile(r"^\s*(UPDATE|DELETE FROM|INSERT OR REPLACE INTO|REPLACE INTO)\s+(claims|anchors|evidence|checks|ledger_seals)\b", re.I)
    upsert = re.compile(r"^\s*INSERT INTO\s+(claims|anchors|evidence|checks|ledger_seals)\b.*ON CONFLICT", re.I | re.S)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert not verbs.match(node.value) and not upsert.match(node.value), node.value[:80]


# ---- append-only (R3) ----------------------------------------------------------

@pytest.mark.parametrize("table,column", [("claims", "subject"), ("anchors", "path"), ("evidence", "cmd"),
                                          ("checks", "detail"), ("ledger_seals", "digest")])
def test_every_edit_path_is_aborted_with_the_table_named(conn, table, column):
    seed(conn)
    pk = {"claims": "claim_id", "anchors": "anchor_id", "evidence": "evidence_id", "checks": "check_id", "ledger_seals": "seq"}[table]
    before = _rows(conn)
    msg = re.escape(ts._MESSAGES[table])
    statements = [
        f"UPDATE {table} SET {column} = 'x'",
        f"DELETE FROM {table}",
        f"INSERT OR REPLACE INTO {table} SELECT * FROM {table}",
        f"REPLACE INTO {table} SELECT * FROM {table}",
        f"INSERT INTO {table} SELECT * FROM {table} WHERE true ON CONFLICT({pk}) DO UPDATE SET {column} = 'x'",
    ]
    for sql in statements:
        with pytest.raises(sqlite3.IntegrityError, match=msg):
            conn.execute(sql)
    assert _rows(conn) == before


def test_replace_by_check_identity_is_also_closed(conn):
    seed(conn)
    with pytest.raises(sqlite3.IntegrityError, match="checks are append-only"):
        conn.execute("INSERT OR REPLACE INTO checks(check_id, claim_id, checked_at, head_at_check, outcome) "
                     "VALUES('other', 'c1', ?, 'h', 'STALE')", (T0,))
    assert conn.execute("SELECT outcome FROM checks").fetchall()[0][0] == "VALID"


def test_anchors_cannot_be_added_once_the_claim_has_a_docket(conn):
    seed(conn)
    conn.execute("INSERT INTO dockets VALUES('c1', 'UNVERIFIABLE', ?, NULL)", (T0,))
    with pytest.raises(sqlite3.IntegrityError, match="claim is sealed"):
        conn.execute("INSERT INTO anchors(anchor_id, claim_id, kind, captured_at) VALUES('late', 'c1', 'path_blob', ?)", (T0,))


def test_dockets_and_tickets_are_the_only_mutable_tables(conn):
    seed(conn)
    conn.execute("INSERT INTO dockets VALUES('c1', 'UNVERIFIABLE', ?, NULL)", (T0,))
    conn.execute("INSERT INTO tickets VALUES('h1', 'c1', 'sha', ?)", (T0,))
    conn.execute("UPDATE dockets SET state = 'VALID'")
    conn.execute("UPDATE tickets SET commit_sha = 'other'")
    conn.execute("DELETE FROM tickets")
    conn.execute("DELETE FROM dockets")


def test_every_table_but_the_two_derived_ones_has_all_three_triggers(conn):
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    triggers = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
    for t in tables - {"dockets", "tickets"}:
        assert {f"{t}_no_update", f"{t}_no_delete", f"{t}_no_replace"} <= triggers, t
    assert tables - {"dockets", "tickets"} == set(ts.APPEND_ONLY_TABLES)


# ---- constraints (R5.1, R10.1) -------------------------------------------------

def test_dockets_accept_the_eight_states_and_reject_a_ninth(conn):
    for i, state in enumerate(ts.DOCKET_STATES):
        seed(conn, f"c{i}")
        conn.execute("INSERT INTO dockets VALUES(?, ?, ?, NULL)", (f"c{i}", state, T0))
    assert len(ts.DOCKET_STATES) == 8
    seed(conn, "c9")
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        conn.execute("INSERT INTO dockets VALUES('c9', 'MOSTLY_VALID', ?, NULL)", (T0,))


@pytest.mark.parametrize("col", ["subject", "predicate", "object", "repo_id", "author_agent"])
def test_empty_triple_component_is_rejected_by_sql(conn, col):
    values = {"claim_id": "x", "repo_id": "r", "subject": "S", "predicate": "uses", "object": "O", "claim_text": "t",
              "scope_paths": "[]", "author_agent": "a", "commit_sha": "s", "written_at": T0}
    values[col] = "   "
    cols = ",".join(values)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        conn.execute(f"INSERT INTO claims({cols}) VALUES({','.join('?' * len(values))})", tuple(values.values()))


def test_foreign_keys_and_enumerations_are_enforced(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO anchors(anchor_id, claim_id, kind, captured_at) VALUES('a', 'nope', 'path_blob', ?)", (T0,))
    seed(conn)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        conn.execute("INSERT INTO anchors(anchor_id, claim_id, kind, captured_at) VALUES('b', 'c1', 'sketch', ?)", (T0,))
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        conn.execute("INSERT INTO checks(check_id, claim_id, checked_at, head_at_check, outcome) "
                     "VALUES('z', 'c1', ?, 'h2', 'CONTRADICTED')", (T0,))
