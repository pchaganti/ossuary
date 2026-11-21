Every fact in this store is inserted once and never edited, and the only tables that change (`dockets`, `tickets`) can be recomputed from, or discarded without loss of, the rows that cannot.

# Trace store: design

Status: draft for review. Requirements are in `requirements.md`; R-numbers below refer to it. Nothing here has been implemented. The SQL appears because the brief asks for "the schema as implemented"; it is the content migration 1 will carry, not a migration file.

## 1. Resolution of the seven undecided items

| # | Item | Resolution | Section |
| --- | --- | --- | --- |
| 1 | Migrations | `PRAGMA user_version`, ordered list of transactional migrations, additive-only against the four evidence tables, backup before any non-first migration | 7 |
| 2 | Write-path transaction | Claim, anchors, docket rows and seals in one `BEGIN IMMEDIATE`. The check runs after commit. Evidence is inserted inside the check's transaction through a function that refuses to run without a check created in that transaction | 5 |
| 3 | `rebuild_dockets` | `project_dockets(claims, checks)` is pure. `claims` carry their anchor kinds. The speaking check per claim (deepest at the latest HEAD), not a replay. Byte-identity is defined as a canonical UTF-8 serialisation | 6 |
| 4 | Indexes | Seventeen named queries, nine indexes | 9 |
| 5 | Integrity self-check | New insert-only table `ledger_seals`, a digest chain over the four evidence tables, plus a schema fingerprint | 8 |
| 6 | Where `CONTRADICTED` is computed | In this module, inside `project_dockets`, because rebuild must reproduce it. The validity engine never produces it | 6 |
| 7 | Where `QUARANTINED` comes from | Derived from the claim's own anchor kinds. No lifecycle column. Anchors are made immutable after the claim's docket exists, so the derivation is stable | 6 |

## 2. Layering and files

One new file, `backend/trace_store.py`. It imports the standard library and nothing else in the app. The validity engine, the MCP server, the gateway routes, the hook handler and the sweep import the store, never the other way round. `record_claim` therefore receives the validity engine as a parameter.

```
backend/trace_store.py
  ids and time      new_ulid, ulid_time_ms, utc_timestamp
  paths and git     normalize_repo_path, git_blob_sha, resolve_head
  connection        store_path, data_dir_for, load_repo_path, open_store, write_txn
  write             prepare_claim, record_claim, WriteTx.{insert_claim, insert_check,
                    insert_evidence, upsert_ticket}
  projection        project_dockets, serialize_dockets, rebuild_dockets
  integrity         verify_integrity
  reads             get_*, list_*, claims_*, claim_group
```

## 3. Connection and location

`data_dir_for(file, levels=1)` returns `Path(file).resolve().parents[levels - 1].parent / "data"`, that is the real path of `<app root>/data` for a file that sits `levels` directories below the app root. The gateway passes `ctx.data_dir` instead. `store_path(data_dir)` is `data_dir / "ledger" / "ossuary.db"`. `ledger/` is a plain directory. The store is not placed under `agentReadOnlyDirs`, because that fence would seal it for the MCP server as well (dossier 10.2). The append-only triggers are the whole of the enforcement, and `verify_integrity` is the only thing that notices a write that bypasses them.

`open_store(data_dir, *, busy_timeout_ms=5000)` does this, in order:

1. Create `ledger/` if missing.
2. `sqlite3.connect(path, timeout=busy_timeout_ms / 1000, isolation_level=None, check_same_thread=True)`. `isolation_level=None` makes the module the only thing that issues `BEGIN` and `COMMIT`.
3. `PRAGMA journal_mode=WAL` (persistent in the file), `PRAGMA synchronous=NORMAL`, `PRAGMA foreign_keys=ON`, `PRAGMA busy_timeout=<ms>`. Each is read back. `foreign_keys` is a silent no-op inside a transaction, so it is set before anything else. A mismatch raises `StoreConfigError`.
4. `row_factory = sqlite3.Row`.
5. Run migrations (section 7).

One connection per call or per thread. Gateway routes, MCP tool handlers and hook processes each open their own. Readers never hold a cursor open across an await or a subprocess, so they never pin a WAL snapshot.

`load_repo_path(data_dir)` reads `<data_dir>/config.json`, key `repoPath`, and confirms `git -C <path> rev-parse --is-inside-work-tree` prints `true`. The repository root used for path containment is `git rev-parse --show-toplevel`, then `os.path.realpath`.

## 4. Schema as implemented

Decided tables and columns are unchanged. Everything marked **added** is additive and is listed in requirements Question 7.

### 4.1 Tables

`anchors`, `evidence`, `dockets` and `tickets` are exactly as in the brief. The other tables differ as follows.

`claims`: the decided definition plus a table constraint (added):

```sql
CHECK (length(trim(subject))   > 0
   AND length(trim(predicate)) > 0
   AND length(trim(object))    > 0
   AND length(trim(repo_id))   > 0
   AND length(trim(author_agent)) > 0)
```

`checks`: the decided definition plus one column (added), where the brief allowed `detail` or a column:

```sql
reran_tests   INTEGER NOT NULL DEFAULT 0 CHECK (reran_tests IN (0,1))
```

`ledger_seals` (added), the integrity chain:

```sql
CREATE TABLE ledger_seals (
  seq     INTEGER PRIMARY KEY AUTOINCREMENT,
  tbl     TEXT NOT NULL CHECK (tbl IN ('claims','anchors','evidence','checks')),
  row_id  TEXT NOT NULL,
  digest  TEXT NOT NULL,
  UNIQUE (tbl, row_id)
);
```

`AUTOINCREMENT` means a rolled-back insert does not consume a sequence number and a deleted last row does not let its number be reused. That makes "contiguous 1..n" a checkable invariant.

### 4.2 Triggers

Decided and kept verbatim: `claims_no_update`, `claims_no_delete`.

Added: `<t>_no_update` and `<t>_no_delete` for `anchors`, `evidence`, `checks` and `ledger_seals` (same shape as the decided `claims` pair), and `<t>_no_replace` for all five tables, shown here for `claims`:

```sql
CREATE TRIGGER claims_no_replace BEFORE INSERT ON claims
WHEN EXISTS (SELECT 1 FROM claims WHERE claim_id = NEW.claim_id)
BEGIN SELECT RAISE(ABORT, 'claims are append-only'); END;
```

Why this one exists: `INSERT OR REPLACE` resolves a primary-key conflict by deleting the old row, and SQLite does not fire `DELETE` triggers for that deletion unless `recursive_triggers` is on, which is a per-connection pragma a foreign writer will not set. I confirmed the old row is silently replaced with only the two decided triggers present, and that `BEFORE INSERT ... WHEN EXISTS` stops it, as does `ON CONFLICT DO UPDATE` through the update trigger. The `WHEN EXISTS` lookup is a primary-key search, so it costs one index probe per insert.

Messages: `claims are append-only`, `anchors are append-only`, `evidence is append-only`, `checks are append-only`, `ledger_seals are append-only`. Python sees `sqlite3.IntegrityError`.

Anchor sealing (added), making the derivation of `QUARANTINED` stable:

```sql
CREATE TRIGGER anchors_sealed BEFORE INSERT ON anchors
WHEN EXISTS (SELECT 1 FROM dockets WHERE claim_id = NEW.claim_id)
BEGIN SELECT RAISE(ABORT, 'anchors are append-only: claim is sealed'); END;
```

`insert_claim` writes the claim, then its anchors, then the docket row, so honest inserts always precede the seal. A docket row deleted out of band would reopen the claim to new anchors. `verify_integrity` reports the missing docket row as `INVARIANT_VIOLATION`, and an anchor added that way has a seal whose sequence number is later than every other anchor of its claim, which a stricter check could also flag; v1 reports only the missing docket row.

### 4.3 Indexes

```sql
CREATE INDEX        idx_claims_repo_claim ON claims  (repo_id, claim_id);
CREATE INDEX        idx_claims_triple     ON claims  (repo_id, subject, predicate, object);
CREATE INDEX        idx_claims_supersedes ON claims  (supersedes);
CREATE INDEX        idx_anchors_claim     ON anchors (claim_id, anchor_id);
CREATE INDEX        idx_anchors_path      ON anchors (path, claim_id);
CREATE UNIQUE INDEX uq_checks_identity    ON checks  (claim_id, head_at_check, reran_tests);
CREATE INDEX        idx_checks_claim      ON checks  (claim_id, check_id);
CREATE INDEX        idx_evidence_claim    ON evidence(claim_id, evidence_id);
CREATE INDEX        idx_dockets_state     ON dockets (state);
```

The queries they serve are in section 9. I tried partial indexes (`WHERE path IS NOT NULL`, `WHERE supersedes IS NOT NULL`) and dropped them. They save little at this size and make the plan depend on SQLite's implication rules.

### 4.4 Sealed columns

A seal digest covers a fixed column list per table, taken from migration 1: all twelve `claims` columns, all eleven `anchors` columns, all nine `evidence` columns, all seven `checks` columns (including `reran_tests`). A later migration that adds a column does not change the digest of old rows. A later column is outside the chain until a migration declares a new seal version (not designed here).

## 5. Write path and transaction boundaries

### 5.1 The primitive

`write_txn(conn, *, clock=None)` is a context manager. It raises `NestedTransaction` if `conn.in_transaction`, executes `BEGIN IMMEDIATE` (translating a busy error into `StoreBusy`), yields a `WriteTx`, commits on normal exit, and rolls back and re-raises on any exception. A failure of `COMMIT` is rolled back and re-raised. `clock` returns a UTC `datetime`; the default is the system clock and tests inject their own. The `WriteTx` reads the clock once at entry for `written_at`, `captured_at` and default `checked_at`, so every row of one transaction shares one timestamp.

Busy detection uses `sqlite3.OperationalError.sqlite_errorcode & 0xFF` in `{SQLITE_BUSY, SQLITE_LOCKED}`, not message text. `BEGIN IMMEDIATE` takes the write lock first, so a later statement never fails with `SQLITE_BUSY_SNAPSHOT` from a stale read snapshot. This is why reads that feed a write happen inside the transaction (R13.5).

### 5.2 Public write API

| Function | Opens its own transaction | Commits together |
| --- | --- | --- |
| `prepare_claim(repo_path, claim_input) -> PreparedClaim` | No. Runs git. No database access | nothing |
| `WriteTx.insert_claim(prepared) -> ClaimRecord` | No, needs a `WriteTx` | claim, anchors, seals, docket rows of the claim's group and of its `supersedes` target's group |
| `WriteTx.insert_check(claim_id, *, head_at_check, outcome, detail, reran_tests, checked_at=None) -> (CheckRecord, bool)` | No | check, seal, docket rows of the claim's group |
| `WriteTx.insert_evidence(claim_id, *, kind, cmd, exit_code, passed, failed, output_digest) -> EvidenceRecord` | No | evidence row and seal, in the check's transaction |
| `WriteTx.upsert_ticket(path_hash, claim_id, commit_sha, checked_at)` | No | the ticket only |
| `upsert_ticket(conn, ...)` | Yes, wraps the above | the ticket only |
| `record_claim(conn, repo_path, claim_input, *, checker) -> RecordResult` | Yes, once, around `insert_claim` | see 5.3 |
| `rebuild_dockets(conn) -> RebuildResult` | Yes | the whole `dockets` table |

`PreparedClaim` is a frozen dataclass whose `__post_init__` performs every check that does not need the database (triple non-empty and normalised, path rules, anchor shape, timestamp shape). No unvalidated claim can reach `insert_claim`, and Hypothesis tests can build a `PreparedClaim` with invented blob hashes and no git.

### 5.3 `record_claim`

```mermaid
sequenceDiagram
    participant C as caller (MCP tool)
    participant S as trace_store
    participant G as git
    participant D as SQLite
    participant V as checker (validity engine)
    C->>S: record_claim(conn, repo, input, checker=V)
    S->>G: rev-parse --verify HEAD^{commit}
    S->>G: rev-parse commit:path (per path_blob anchor)
    Note over S: PreparedClaim built, no transaction open
    S->>D: BEGIN IMMEDIATE
    S->>D: claim, anchors, seals, docket rows
    S->>D: COMMIT
    alt claim is QUARANTINED
        S-->>C: RecordResult(QUARANTINED), checker not called
    else
        S->>V: checker(conn, claim_id)
        V->>G: drift queries, optional test run
        V->>D: BEGIN IMMEDIATE, insert_check [+ insert_evidence], COMMIT
        S->>D: read docket
        S-->>C: RecordResult(state)
    end
```

Why two transactions and not one: the check runs git and may run tests, and the constraints forbid holding a transaction across either. The cost is a window in which the claim is committed and unchecked. The projection makes that window safe: an unchecked claim is `UNVERIFIABLE`, and no read reports it as `VALID`. If the checker raises, the claim stays in that state and `record_claim` raises `CheckerFailed(claim_id)`; there is no retry here and no rollback of the claim, because deleting it would break append-only. The checker has the signature `checker(conn, claim_id) -> None`. It is the validity engine's job to call `write_txn` and `insert_check`. After it returns, `record_claim` confirms that a `checks` row exists for the claim (Q3) and reads the docket (Q6). If no row exists it raises `CheckNotRecorded`.

### 5.4 A deep check

The validity engine collects evidence outside any transaction (runs the tests, hashes the output), then opens one `write_txn`, calls `insert_check`, and only if `created` is true calls `insert_evidence` for each record. `WriteTx` keeps a set of claim ids for which `insert_check` created a row in this transaction. `insert_evidence` raises `EvidenceWithoutCheck` if the claim is not in the set. When `insert_check` returns an existing row the set is not updated, so a repeated deep check cannot append duplicate evidence. Evidence is not linked to a specific check row by a column (Question 5).

### 5.5 What each failure leaves behind

| Failure | Result |
| --- | --- |
| Invalid input, bad path, missing blob, git error | Exception before any transaction. No rows |
| Any statement fails inside `insert_claim` | Rollback. No claim, anchors, docket changes or seals |
| Process killed between first insert and commit | WAL recovery discards the transaction on next open |
| Checker raises or the engine fails before `insert_check` | Claim committed, docket `UNVERIFIABLE`, `check_id` NULL, `CheckerFailed` |
| Lock not acquired in 5 s | `StoreBusy`. No rows |
| `insert_check` for the same identity | Existing row returned. No writes |

## 6. Projection and rebuild

### 6.1 Types

`ProjectionClaim` has `claim_id, repo_id, subject, predicate, object, written_at, supersedes, anchor_kinds` (a sorted tuple of kinds). It has no `claim_text`. `ProjectionCheck` has `check_id, claim_id, checked_at, outcome`. Both are frozen dataclasses. `DocketRow` has `claim_id, state, since, check_id`.

### 6.2 `project_dockets(claims, checks) -> list[DocketRow]`

Pure. No clock, no file, no random source, no database.

1. `latest` (`speaking_checks`): for each claim, the check with the greatest `check_id` fixes the HEAD; among that claim's checks at that HEAD the one with the greatest `(reran_tests, check_id)` speaks. A deep check is preferred, and recency breaks ties within the same depth only. Checks naming an unknown claim are ignored. This decides which check speaks when two share a HEAD; the base-state order, the span-decides rule and the check ranking are untouched.
2. `successors`: the set of all non-null `supersedes` values across `claims`.
3. Base state for each claim, first rule that holds:
   - no anchor kind in `{path_blob, symbol_span, test_node}`: `QUARANTINED`
   - `claim_id` in `successors`: `SUPERSEDED`
   - no check: `UNVERIFIABLE`
   - otherwise the speaking check's `outcome`
4. Contradiction: among claims whose base state is `VALID`, group by `(repo_id, subject, predicate)`. In each group with at least two distinct `object` values, every member's state becomes `CONTRADICTED`. All other claims keep the base state.
5. Row: `state` as above. For `QUARANTINED`, `check_id` is NULL and `since` is `written_at`. Otherwise `check_id` is the speaking check's id (NULL if none) and `since` is that check's `checked_at`, or `written_at` if there is none.
6. Sort by `claim_id` and return.

The resulting precedence is `QUARANTINED` > `SUPERSEDED` > `CONTRADICTED` > `GONE` > `REFUTED` > `STALE` > `UNVERIFIABLE` > `VALID`, which is the dossier's order. A claim has exactly one speaking check, so ranking between check outcomes never arises; the order matters only between lifecycle, contradiction and outcome, and steps 3 and 4 encode it.

Why latest per claim and not a replay of every check: the docket is current state. A replay would fold a sequence of outcomes into the same final outcome, because nothing in the projection depends on earlier checks. The history stays in `checks` for the Inspector. Requirement R10.12 asserts the equivalence as a property so the choice cannot rot silently.

### 6.3 Where the two relations live

`CONTRADICTED` is in step 4, here. It cannot sit in the validity engine, since it needs two claims, and it cannot be left to read time, since `rebuild_dockets` has to reproduce the live docket (property 3). It compares `subject`, `predicate` and `object` as stored and never `claim_text`; `ProjectionClaim` has no field to compare.

`QUARANTINED` is step 3, first rule, from `anchor_kinds`. The schema has no lifecycle column and needs none: anchors are immutable (triggers) and sealed after the docket row exists (`anchors_sealed`), so the kinds a claim had when written are the kinds it has forever. The alternative, an insert-only `claims.lifecycle` column, would duplicate a fact the anchors already hold and could disagree with them.

### 6.4 Live refresh

After `insert_claim` or a new `insert_check`, `WriteTx` refreshes only the affected dockets:

1. Affected claims: the new or checked claim, and for a new claim with `supersedes = P`, `P`.
2. Keys: the `(repo_id, subject, predicate)` of each affected claim (Q9 gives the members of each).
3. Input set: all members of those groups, plus any claim whose `supersedes` points at a member (Q10), so that `successors` is complete for the members.
4. Anchor kinds for the input set come from Q2. Checks come from Q3 (the latest) and Q5 with `reran_tests` 1 at the latest check's HEAD (the deep candidate), which is all the speaking-check rule needs.
5. Run `project_dockets` on the input set and upsert the rows for the group members only. Rows for claims fetched only to complete `successors` are discarded.

This is correct because a write can change only the base state of the claims it touches, and contradiction is confined to a group. It is also the reason property 3 is a real test: the incremental path and the whole-table path share `project_dockets` but not the choice of input.

Upsert is `INSERT ... ON CONFLICT(claim_id) DO UPDATE SET state=excluded.state, since=excluded.since, check_id=excluded.check_id` on `dockets`, the only table where that is allowed.

### 6.5 `rebuild_dockets(conn)`

One `write_txn`. Load all claims (one query) with their anchor kinds (one query, grouped in Python), and all checks (one query). Call `project_dockets`. `DELETE FROM dockets`, insert every row, commit. `tickets` is not touched. If anything fails the transaction rolls back and the old rows remain. It returns the row count and the SHA-256 of the canonical serialisation.

### 6.6 Byte-identical

`serialize_dockets(rows)`: rows sorted by `claim_id`; each row is `{"check_id": ..., "claim_id": ..., "since": ..., "state": ...}` with keys in that order, `null` for NULL, separators `,` and `:`, `ensure_ascii=False`; rows joined with `\n` and one trailing `\n`; UTF-8. The test serialises `SELECT * FROM dockets` after live writes, runs `rebuild_dockets`, serialises again, runs it a second time, serialises a third time, and asserts three equal byte strings. The database file itself is not compared, because page layout and rowids carry no meaning.

The Hypothesis generator produces a sequence of operations: record a claim with a random anchor-kind set, optionally with a `supersedes` pointing at an earlier claim of the same repo; append a check with a random outcome and random head; and group-forming draws from a small pool of subjects, predicates and objects so contradictions occur often. An empty sequence and a sequence with no checks are in the example set. Each operation uses `WriteTx` directly with invented blob hashes, so no git is needed.

## 7. Migrations

`MIGRATIONS` is an ordered tuple of `(version, statements, rebuild_dockets_after)`. Statements are single SQL strings executed one at a time with `conn.execute`, never `executescript`, because `executescript` commits any open transaction first.

`migrate(conn)`:

1. Read `PRAGMA user_version`. Equal to latest: return, taking no lock (R2.2).
2. Greater: raise `SchemaTooNew`.
3. If the database has any `sqlite_master` entry and `user_version` is 0: raise `UnrecognisedDatabase`.
4. If the file already holds data (`user_version >= 1`): write the backup with `sqlite3.Connection.backup` to `ossuary.db.pre-v<a>-to-v<b>.bak`, with a ULID suffix if the name exists. The backup is taken before the lock, so a write that lands between backup and migration is not in it; the migration does not depend on the backup being current.
5. `BEGIN IMMEDIATE`. Read `user_version` again; if another process migrated, commit and return.
6. Execute each pending migration's statements, then `PRAGMA user_version = <v>`, all in the same transaction. SQLite DDL and the `user_version` write are transactional, which I checked: a rolled-back `user_version` change leaves the old value.
7. If `rebuild_dockets_after`, run the rebuild in this transaction.
8. Commit. Compare the schema fingerprint (8.3) to a fresh in-memory database built from the same migrations, and raise `SchemaDrift` if they differ.

Rules a migration must obey, enforced by a lint test over `MIGRATIONS` (R2.9):

- Against `claims`, `anchors`, `evidence`, `checks` and `ledger_seals`: `CREATE INDEX`, `CREATE TRIGGER`, `ALTER TABLE ... ADD COLUMN` with a nullable column or a constant default. `ADD COLUMN` does not fire the update trigger; I confirmed it leaves existing rows unchanged.
- No backfill by `UPDATE`. A value that must exist for old rows goes in a new table or is computed at read.
- A trigger may be replaced only by `DROP TRIGGER x` followed in the same migration by `CREATE TRIGGER x`.
- `dockets` and `tickets` may be dropped, recreated and rebuilt.

Migration 1 creates everything in section 4. A fresh store at version 1 and a store upgraded to a later version must have the same fingerprint, which the migration test checks by comparing a fresh in-memory build with an upgraded copy.

## 8. Integrity self-check

### 8.1 Seals

Every `insert_*` on `claims`, `anchors`, `evidence`, `checks` writes one `ledger_seals` row in the same transaction:

```
digest_0 = 64 zero characters
digest_n = sha256( digest_{n-1} + "\n" + tbl + "\n" + canonical_row ).hexdigest()
canonical_row = JSON of {sealed column: value} with sorted keys,
                separators "," and ":", ensure_ascii=False
```

The previous digest comes from `SELECT digest FROM ledger_seals WHERE seq = (SELECT max(seq) FROM ledger_seals)` (Q16), read inside the write transaction, so the chain is linear because writes are serial.

### 8.2 `verify_integrity(conn, *, deep=False) -> IntegrityReport`

Read-only, no write lock. It returns `ok` and a list of findings, each `(kind, table, row_id, detail)`.

1. Schema fingerprint (8.3). `SCHEMA_DRIFT` on mismatch.
2. For each of the four tables, `count(*)` against the count of seals for that table. A surplus of rows is `UNSEALED_ROW`, a surplus of seals `ROW_MISSING`.
3. Walk `ledger_seals` in `seq` order. Check `seq` is 1..n. For each seal fetch the row by primary key (a fixed dispatch table of four statements, so no table name is interpolated), recompute `canonical_row`, recompute the chained digest. A missing row is `ROW_MISSING`, a different digest `ROW_DIGEST_MISMATCH` for that row, and a later seal whose stored digest no longer matches the recomputed chain `CHAIN_BREAK`.
4. Invariants: every claim has a docket row; no `QUARANTINED` docket has a `check_id`; no claim with only `config_key`/`external` anchors has a check row; `anchors.claim_id` exists. `INVARIANT_VIOLATION`.
5. `deep=True` adds `PRAGMA integrity_check`, `PRAGMA foreign_key_check` and a comparison of `dockets` with a fresh `project_dockets`, reported as `DOCKET_DRIFT`. `dockets` is mutable, so drift is a defect report and not a tamper finding.

Cost is one primary-key lookup per sealed row. At a few thousand rows that is tens of milliseconds, which I have not measured.

### 8.3 Schema fingerprint

Built by hashing, from `sqlite_master` and `PRAGMA table_info`: each trigger's name and whitespace-normalised SQL; each index's name and SQL; each table's column names, declared types, not-null flags and primary-key positions. It is compared to the same fingerprint of a fresh in-memory database migrated to the same version, not to a constant, so ordinary migrations need no update. Table SQL text is not compared, because `ADD COLUMN` rewrites it.

### 8.4 What it detects and does not

It detects, after the fact: an `UPDATE` or `DELETE` made with the triggers dropped, a row inserted outside the module, and a dropped or altered trigger, index or table. It does not prevent any of them. It does not detect: deletion of the tail of the chain together with the rows it sealed; a writer who recomputes every later digest, since there is no secret in the chain; edits to `dockets` or `tickets`; a write that was made and then restored exactly. Exporting the last digest elsewhere (the docket export, or the audit trail) would close the first of these, and is deferred.

## 9. Indexes and the queries they serve

Plans were checked on a scratch schema with the same indexes. The actual assertion in the test is "the plan names this index and has no `SCAN` of the table", not the exact text, because the wording changes between SQLite versions.

| Q | Query | Used by | Index and expected plan |
| --- | --- | --- | --- |
| Q1 | `SELECT * FROM claims WHERE claim_id = ?` | every path | `sqlite_autoindex_claims_1`, `SEARCH ... (claim_id=?)` |
| Q2 | `SELECT * FROM anchors WHERE claim_id = ? ORDER BY anchor_id` | validity `validate`, projection input, Inspector | `idx_anchors_claim`, `SEARCH (claim_id=?)`, no temp b-tree for the order |
| Q3 | `SELECT * FROM checks WHERE claim_id = ? ORDER BY check_id DESC LIMIT 1` | latest check, `record_claim`, refresh | `idx_checks_claim`, `SEARCH (claim_id=?)` |
| Q4 | `SELECT * FROM checks WHERE claim_id = ? ORDER BY check_id` | Inspector replay | `idx_checks_claim` |
| Q5 | `SELECT * FROM checks WHERE claim_id = ? AND head_at_check = ? AND reran_tests = ?` | check idempotence | `uq_checks_identity`, `SEARCH (claim_id=? AND head_at_check=? AND reran_tests=?)` |
| Q6 | `SELECT * FROM dockets WHERE claim_id = ?` | recall, `record_claim` | `sqlite_autoindex_dockets_1` |
| Q7 | `SELECT d.* FROM claims c JOIN dockets d ON d.claim_id = c.claim_id WHERE c.repo_id = ? AND d.state IN (...)` | recall candidate set | `SEARCH c USING COVERING INDEX idx_claims_repo_claim (repo_id=?)`, then `SEARCH d` by primary key |
| Q8 | `SELECT claim_id FROM dockets WHERE state = ?` | sweep (which claims to re-check) | `idx_dockets_state`, `SEARCH (state=?)` |
| Q9 | `SELECT * FROM claims WHERE repo_id = ? AND subject = ? AND predicate = ?` | group members, contradiction | `idx_claims_triple`, `SEARCH (repo_id=? AND subject=? AND predicate=?)` |
| Q10 | `SELECT claim_id FROM claims WHERE supersedes = ?` | successor lookup | `idx_claims_supersedes`, `SEARCH (supersedes=?)` |
| Q11 | `SELECT DISTINCT a.claim_id FROM anchors a JOIN claims c ON c.claim_id = a.claim_id WHERE a.path = ? AND c.repo_id = ?` | which claims a changed path can drift (`Stop` hook, sweep) | `SEARCH a USING COVERING INDEX idx_anchors_path (path=?)`, then `SEARCH c USING COVERING INDEX idx_claims_repo_claim (repo_id=? AND claim_id=?)` |
| Q12 | `SELECT c.claim_id FROM claims c, json_each(c.scope_paths) j WHERE c.repo_id = ? AND j.value = ?` | scoped recall by path | `SEARCH c USING INDEX idx_claims_repo_claim (repo_id=?)`, then `SCAN j VIRTUAL TABLE`. Linear in one repository's claims |
| Q13 | `SELECT * FROM claims WHERE repo_id = ? AND claim_id < ? ORDER BY claim_id DESC LIMIT ?` | Inspector list, newest first | `idx_claims_repo_claim (repo_id=? AND claim_id<?)`, no sort |
| Q14 | `SELECT * FROM evidence WHERE claim_id = ? ORDER BY evidence_id` | Inspector | `idx_evidence_claim` |
| Q15 | `SELECT * FROM tickets WHERE path_hash = ?` | recall, `PreToolUse` | `sqlite_autoindex_tickets_1` |
| Q16 | `SELECT digest FROM ledger_seals WHERE seq = (SELECT max(seq) FROM ledger_seals)` | every sealed insert | `SEARCH ledger_seals USING INTEGER PRIMARY KEY (rowid=?)`; the `max(seq)` subquery is answered from the end of the rowid b-tree. Rewritten from `ORDER BY seq DESC LIMIT 1`, whose plan reads as `SCAN ledger_seals` and broke R14.1 |
| Q17 | `SELECT max(check_id) FROM checks WHERE claim_id = ?` | `check_id` allocation | `SEARCH ... USING COVERING INDEX idx_checks_claim (claim_id=?)` |

Q12 is the one query with no real index. `scope_paths` is a JSON array, and a b-tree cannot index inside it. The plan narrows by repository first, then scans each remaining claim's array. That is acceptable up to a few thousand claims per repository. The escape hatch is an insert-only `claim_scopes(claim_id, path)` table with an index on `(path, claim_id)`, written in the claim's transaction. It is deferred, and it is a purely additive migration if needed.

Full scans, on purpose: `rebuild_dockets` reads all of `claims`, `anchors` and `checks`; `verify_integrity` reads all of the sealed tables. No other function may. R14.4 makes a new query fail a test until its plan is registered.

## 10. Identifiers, paths, git

### 10.1 ULID (no dependency)

`new_ulid(ms=None, rand=None)` returns a 26-character string. The implementation is about 20 lines and holds one module-level state `(last_ms, last_rand)` behind a `threading.Lock`:

1. `ms` defaults to `time.time_ns() // 1_000_000`. Reject `ms >= 2**48` with `ValueError`.
2. If `ms <= last_ms`: set `ms = last_ms` and `rand = last_rand + 1`. If `rand == 2**80`, set `ms = last_ms + 1` and draw `rand` afresh.
3. Otherwise draw `rand` from `rand()` (default `secrets.randbits(80)`).
4. Store `(ms, rand)` as the new state.
5. `value = (ms << 80) | rand`, a 128-bit integer. Encode it as 26 base-32 digits, most significant first, using `0123456789ABCDEFGHJKMNPQRSTVWXYZ`. 26 x 5 = 130 bits, so the first digit carries 3 bits and is in `0`-`7`.
6. `ulid_time_ms(s)` decodes the first 10 digits and returns the integer.

`rand` is injectable so the tests can pin it to the maximum for the overflow case. State is per process. Two processes can draw in the same millisecond with no ordering between them, which is why `check_id` allocation takes the extra step in 10.2.

### 10.2 `check_id` allocation

Inside the write transaction: draw `candidate = new_ulid()`; read `prev = Q17`; if `candidate <= prev`, set `candidate = increment(prev)`, where `increment` adds 1 to the 80-bit field and carries into the time field. This gives a strictly increasing `check_id` per claim whatever the clocks do, so "latest check" (greatest `check_id`) is the last one committed. The write lock makes the read-then-insert race-free.

### 10.3 Timestamps

`utc_timestamp(dt)` formats `dt` in UTC as `%Y-%m-%dT%H:%M:%S.` plus three digits of milliseconds plus `Z`. Fixed width, so string order is time order. A supplied value is accepted only if it matches `^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$`.

### 10.4 `normalize_repo_path(repo_root, raw)`

1. Reject non-str, empty, or containing NUL.
2. Reject if `posixpath.isabs`, `ntpath.isabs`, or it starts with `\\`.
3. Split on both `/` and `\`. Reject if any segment is `..`. Drop empty and `.` segments. Reject if nothing remains.
4. Join with `/`. This is the normalised form.
5. `real = os.path.realpath(os.path.join(repo_root_real, normalised))`. Require `real == repo_root_real` or `real` starts with `repo_root_real + os.sep`. A path that does not exist in the worktree still passes if its resolvable prefix is inside; a file deleted since the commit can still be anchored at that commit.
6. Return the normalised form.

Backslash is treated as a separator so `src\a.py` is stored as `src/a.py`. A POSIX file whose name contains a backslash cannot be anchored; that is a deliberate loss (Failure modes).

### 10.5 Blob capture

`resolve_head(repo)`: `git -C <repo> rev-parse --verify HEAD^{commit}`, output matched against `^[0-9a-f]{40}$|^[0-9a-f]{64}$`. `git_blob_sha(repo, commit, path)`: `git -C <repo> rev-parse --verify <commit>:<path>`, then `git -C <repo> cat-file -t <sha>` must print `blob`. Both use argument lists, no shell, a timeout of 10 seconds, and the caller's environment plus `GIT_OPTIONAL_LOCKS=0`. `<commit>` begins every composite argument, so a path starting with `-` cannot become an option. All git calls go through one function `_run_git` so tests can assert `conn.in_transaction` is false at the call. The hash is stored and never recomputed; no read function imports `subprocess`.

The property-4 test builds a throwaway repository with `core.autocrlf=false` and no attributes, commits arbitrary bytes, and compares `blob_sha` with `sha1(b"blob %d\0" % len(data) + data)`, or `sha256` when the fixture is created with `--object-format=sha256`. The oracle does not call git.

## 11. Typed errors

All derive from `TraceStoreError`.

| Error | Raised when |
| --- | --- |
| `StoreConfigError` | pragma did not read back, WAL unavailable |
| `SchemaTooNew`, `UnrecognisedDatabase`, `SchemaDrift` | migration or fingerprint problems |
| `StoreBusy` | write lock not acquired within the busy timeout |
| `NestedTransaction` | `write_txn` entered with a transaction open |
| `RepoNotConfigured` | config missing, malformed or not a git work tree |
| `InvalidClaim`, `InvalidAnchor`, `InvalidAnchorPath` | input validation, before any write |
| `AnchorNotFound`, `GitError` | path absent at commit, or git failed |
| `UnknownClaim` | `supersedes` or `claim_id` does not exist |
| `QuarantinedClaim` | check against a quarantined claim |
| `InvalidCheck`, `EvidenceWithoutCheck` | bad outcome or detail, evidence outside its check's transaction |
| `CheckerFailed`, `CheckNotRecorded` | `record_claim` after commit |

Raw `sqlite3.IntegrityError` from a trigger or `CHECK` is not wrapped: it is the append-only signal and the message names the table. The MCP server spec maps these to tool errors.

## 12. Test plan, by requirement

No test uses the network or a model. Tests that need git create a throwaway repository in a temporary directory.

- Schema and migrations (R2): fresh create, concurrent first open, too-new version, foreign database, failing migration rolls back, throwaway migration 2 against a populated store with seal digests compared, lint of `MIGRATIONS`.
- Append-only (R3): `UPDATE`, `DELETE`, `INSERT OR REPLACE`, `ON CONFLICT DO UPDATE` against each of the five tables; sealed anchors; dynamic discovery of tables without triggers; scan of SQL literals in the module.
- Write path (R5 to R9, R12): fault injection at every anchor index; child process killed mid-transaction; evidence requires a created check; checker called once, outside a transaction; checker failure leaves `UNVERIFIABLE`.
- Projection (R10, R11): properties 3, 8, 9, S4; example tests for every state, including the ninth-state rejection.
- Concurrency (R13): two processes, statement trace begins with `BEGIN IMMEDIATE`, 200 ms busy override raising `StoreBusy`, reader during writer.
- Integrity (R16): honest histories verify; each tamper in a trigger-less copy yields its finding.
- Indexes (R14): plan assertions for Q1 to Q17 and the registry test.

## 13. Failure modes deliberately not handled

- **Beliefs formed on a dirty worktree.** `path_blob` captures the committed blob at `HEAD`. If the agent read an uncommitted edit, the recorded hash describes a file the agent never saw. The store cannot know. The record-claim caller should refuse or flag a dirty anchored path; that decision belongs to the MCP spec.
- **Tamper by a writer who recomputes the chain**, and tail truncation (8.4).
- **Power loss** with `synchronous=NORMAL` can drop recent commits (Disagreement 4).
- **A claim recorded and never checked** if the checker fails. It reads `UNVERIFIABLE`. Nothing retries; the nightly sweep will, but that is spec 2.
- **Same-HEAD re-check after a repository change that does not move HEAD** (Disagreement 2).
- **Returning to an earlier HEAD (accepted for v1).** After checks at heads a and b, a repeat at a returns a's existing row and appends nothing, so the latest check, and the docket, stay on b. Recall treats that as `DOCKET_NOT_AT_HEAD` and serves nothing for the claim, which fails closed. See recall-policy requirements, "Defects found in earlier specs", item 1.
- **Case-insensitive and Unicode-normalising filesystems.** `Src/a.py` and `src/a.py` are different paths and different ticket hashes. NFC and NFD forms of one name likewise.
- **Backslash in a POSIX filename** is read as a separator.
- **Synonym predicates.** `uses` and `depends_on` do not contradict each other. Only exact stored equality does. There is no predicate vocabulary check (Question 8).
- **Contradiction across repositories** is not computed, by design.
- **Disk full, read-only file system, a network file system without WAL support.** `StoreConfigError` covers the last when WAL will not turn on. Disk-full surfaces as the underlying `sqlite3.OperationalError`, the transaction rolls back, and no data is lost.
- **Schema downgrade.** Not supported.
- **Evidence content is not verified.** `output_digest` is stored as given.
- **Two claims superseding one claim, or a quarantined successor retiring a verified claim** (Questions 3 and 4).
- **Long-lived readers.** A reader that keeps a cursor open pins the WAL and delays checkpointing. The module's reads fetch all rows and close the cursor, but the callers' behaviour is theirs.
- **A migration that changes the sealed columns.** Not designed.

## 14. What I would cut if this had to ship in one day

Keep: the schema with the added `BEFORE INSERT` triggers, WAL and `BEGIN IMMEDIATE`, the atomic claim write, idempotent checks, `project_dockets`, path validation and blob capture. Those are what make the ledger trustworthy and what the demo shows.

Cut, in this order:

1. `ledger_seals` and `verify_integrity` with its chain walk. Replace with the schema fingerprint and row counts per table alone. That still reports dropped triggers and rows inserted out of band, and loses detection of edited values. About a third of the module's surface.
2. Incremental refresh. Call `rebuild_dockets` inside every write transaction. At demo scale it costs a few milliseconds and makes property 3 true by construction, so the test degenerates; keep one example test in its place.
3. Migration backups, the lint test and the `rebuild_dockets_after` flag. Ship migration 1 only and have `open_store` refuse any non-zero `user_version` other than the current one.
4. The `check_id` strictly-greater step in 10.2. Plain ULIDs from one process are monotonic already, and the demo has one writer at a time.
5. `claims_scoped_to` as a query. Use `LIKE` on `scope_paths`, accept the scan, and say so.

Do not cut: the `INSERT OR REPLACE` trigger, the anchor path rejection, the "no check projects as `UNVERIFIABLE`" rule, or the rule that no transaction spans a subprocess. Each of those, if skipped, produces a ledger that looks correct and is not.
