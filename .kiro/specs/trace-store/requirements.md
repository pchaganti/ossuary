# Trace store: requirements

Status: implemented November 22. The code, the tests and the migrations exist; this file is the record, not the plan.

The trace store is the append-only SQLite record that holds claims, their anchors, their evidence and their checks, plus two derived tables (`dockets`, `tickets`). It lives in `backend/trace_store.py`. Its job is to make the evidence chain impossible to rewrite through any honest code path and detectable when rewritten through a dishonest one.

## Scope

In scope: the schema, append-only enforcement, the write path, the minimal read path, and docket rebuild (including the projection function that rebuild and live refresh share).

Out of scope. Each item below belongs to another spec or to a later phase, and no requirement in this file depends on it:

- Validity evaluation: deciding `VALID`, `STALE`, `REFUTED`, `GONE` or `UNVERIFIABLE` for a claim, the shape of `checks.detail`, evidence capture, test re-runs, shallow-clone handling. Spec 2, `validity-engine`.
- The symbol locator, including the computation of `span_sha`. This store records a `span_sha` it is given.
- The recall envelope, ranking, ticket freshness policy and what a ticket means to the `PreToolUse` gate. Spec 3, `recall-policy`.
- The MCP server and every tool in it, including `supersede_claim` and `get_obligations`, and the mapping of this module's typed errors to tool responses.
- The UI, hooks, cron and the nightly sweep, the lesson route, the docket export, and any model call.

## Deferred

Requirements that were tempting to write here and belong elsewhere. They are listed so nobody re-adds them to this spec.

- A scheduled call to `verify_integrity` and what to do on a failed report: sweep script and doctor.
- A decision on whether a `QUARANTINED` claim can be released. v1 has no release path; the claim is re-recorded.
- Adjudication of a `CONTRADICTED` pair: MCP server spec and recall policy.
- An indexed side table for `scope_paths` (`claim_scopes`), if the scoped recall query in R14 becomes slow.
- Any signing or external anchoring of the seal chain (see R16 for what the chain does not defend against).
- Choice of the `repo_id` derivation (Question 1).

## Glossary

- **Docket**: the derived row in `dockets` giving the current state of one claim.
- **Base state**: a claim's state before the contradiction relation is applied. It is one of the eight states except `CONTRADICTED`.
- **Admissible**: base state is `VALID`.
- **Group**: all claims sharing `(repo_id, subject, predicate)`.
- **Latest check**: for a claim, the `checks` row with the greatest `check_id`.
- **Speaking check**: the check the docket reflects. The latest check fixes the HEAD; among the claim's checks at that HEAD a deep one (`reran_tests` 1) is preferred, and recency (`check_id`) breaks ties within the same depth only.
- **Sealed claim**: a claim that has a `dockets` row. Its anchors can no longer be added to.
- **Honest path**: any call through `trace_store.py`. **Out-of-band**: any other writer of the file.

---

## Requirements

### R1. One store, resolved the same way by every process

User story: As the gateway, the MCP server, the hook handler and the nightly script, I want to resolve the same file from my own location, so that there is exactly one ledger.

Acceptance criteria:

1. WHEN `store_path(data_dir)` is called THEN the system SHALL return `<data_dir>/ledger/ossuary.db`.
2. WHEN `data_dir_for(file)` is called with the `__file__` of a module in a directory directly under the app root THEN the system SHALL return the real path of `<app root>/data`. A test SHALL build a temporary app root, reach it through a symlink, and assert the result equals the path the gateway would pass as `ctx.data_dir`.
3. WHEN `open_store(data_dir)` is called and `ledger/` or the file does not exist THEN the system SHALL create the directory, create the database, and apply all migrations.
4. WHEN a connection is opened THEN the system SHALL set `journal_mode=WAL`, `synchronous=NORMAL`, `foreign_keys=ON` and `busy_timeout=5000`, read each value back, and raise `StoreConfigError` if any differs.
5. WHEN `load_repo_path(data_dir)` is called THEN the system SHALL read `repoPath` from `<data_dir>/config.json`. IF the file is missing, is not valid JSON, lacks a non-empty `repoPath`, or names a directory that is not a git work tree THEN the system SHALL raise `RepoNotConfigured`.
6. WHEN `backend/trace_store.py` is parsed THEN the system SHALL import only the standard library and relative imports (`from . import ...`). It SHALL NOT import `validity`, `recall` or any module that imports it back. A static test over the module's AST asserts this, and a second test imports `backend` as a package and as a path-loaded synthetic package.
7. WHEN the module is read THEN the system SHALL NOT use `uuid`, an ORM, or any non-stdlib package.

### R2. Schema creation and migrations

User story: As an operator upgrading the app, I want the schema versioned and upgrades to leave existing evidence untouched, so that an upgrade cannot rewrite history.

Acceptance criteria:

1. WHEN a database has `PRAGMA user_version = 0` and no schema objects THEN the system SHALL apply migration 1 inside one `BEGIN IMMEDIATE` transaction and set `user_version = 1` in that transaction.
2. WHEN `user_version` equals the latest known version THEN the system SHALL NOT start a write transaction on open. A test holds the write lock from a second connection and asserts `open_store` still returns.
3. WHEN two processes open a new store at the same time THEN the system SHALL migrate exactly once and both opens SHALL succeed. The second process re-reads `user_version` after taking the lock.
4. WHEN `user_version` is greater than the latest known version THEN the system SHALL raise `SchemaTooNew` and change nothing.
5. WHEN `user_version = 0` and the database already holds any schema object THEN the system SHALL raise `UnrecognisedDatabase` and change nothing.
6. WHEN any statement of a migration fails THEN the system SHALL roll the whole migration back, leaving `user_version` and the schema as they were.
7. WHEN a migration runs against a database whose `claims`, `anchors`, `evidence` or `checks` tables hold rows THEN the row count and the per-row seal digest of each of those tables SHALL be identical before and after. The test uses a throwaway migration 2 that adds a nullable column and an index.
8. WHEN a migration runs against a non-empty database THEN the system SHALL first write a backup with the SQLite online backup API to `ossuary.db.pre-v<from>-to-v<to>.bak` beside the store and SHALL NOT overwrite an existing backup.
9. WHEN a migration's statements are linted THEN the system SHALL contain no `UPDATE`, `DELETE`, `INSERT OR REPLACE` or `DROP TABLE` that targets `claims`, `anchors`, `evidence`, `checks` or `ledger_seals`, and no `DROP TRIGGER` that is not followed in the same migration by a `CREATE TRIGGER` of the same name. `dockets` and `tickets` MAY be dropped and recreated.
10. WHEN a migration declares `rebuild_dockets_after` THEN the system SHALL run the rebuild in the same transaction as the migration.

### R3. Append-only enforcement

User story: As a reviewer of an evidence chain, I want every path that could edit a recorded observation to fail, so that the chain is evidence and not a log someone can tidy.

Acceptance criteria:

1. WHEN `UPDATE` or `DELETE` is executed against `claims`, `anchors`, `evidence`, `checks` or `ledger_seals` THEN the system SHALL abort with `sqlite3.IntegrityError` whose message names the table (`claims are append-only`, `anchors are append-only`, `evidence is append-only`, `checks are append-only`, `ledger_seals are append-only`) and the row SHALL be unchanged.
2. WHEN `INSERT OR REPLACE`, `REPLACE INTO` or `INSERT ... ON CONFLICT DO UPDATE` is executed against any of those five tables with an existing primary key THEN the system SHALL abort with the same message and the original row SHALL be unchanged. This closes a hole in the two decided `claims` triggers: `INSERT OR REPLACE` deletes the old row without firing a `DELETE` trigger unless `recursive_triggers` is on, and the pragma is per connection, so it cannot be relied on.
3. WHEN an `INSERT` into `anchors` names a claim that already has a `dockets` row THEN the system SHALL abort with `anchors are append-only: claim is sealed`.
4. WHEN `UPDATE` or `DELETE` is executed against `dockets` or `tickets` THEN the system SHALL permit it. These are the only two tables that may change.
5. WHEN the set of tables in a migrated database is enumerated from `sqlite_master` THEN every table other than `dockets` and `tickets` SHALL have an update trigger, a delete trigger and an insert-replace trigger. The test discovers tables dynamically so a future table added without triggers fails it.
6. WHEN `trace_store.py` is scanned for SQL string literals THEN none SHALL contain `UPDATE`, `DELETE` or `REPLACE` naming `claims`, `anchors`, `evidence`, `checks` or `ledger_seals`.
7. The system SHALL document, in the module docstring and in `design.md`, that these triggers stop only the honest path and that R16 detects, and does not prevent, out-of-band writes.

### R4. Identifiers and timestamps

User story: As a reader of the Evidence Inspector, I want identifiers that sort by time and timestamps that compare as strings, so that ordering never needs parsing.

Acceptance criteria:

1. WHEN `new_ulid()` is called THEN the system SHALL return 26 characters from the Crockford base32 alphabet `0123456789ABCDEFGHJKMNPQRSTVWXYZ`, encoding 48 bits of millisecond time followed by 80 bits of randomness, and the first character SHALL be in `0`-`7`.
2. WHEN two identifiers are generated at increasing millisecond values THEN the system SHALL return them in strictly increasing lexicographic order. *(store property S1, ULID order)*
3. WHEN many identifiers are generated in one process within one millisecond THEN each SHALL be strictly greater than the previous one.
4. WHEN the supplied clock moves backwards THEN the system SHALL NOT produce an identifier smaller than the previous one.
5. WHEN the randomness field overflows within one millisecond THEN the system SHALL carry into the time field and still return an increasing identifier.
6. WHEN `ulid_time_ms(id)` is applied to an identifier made at millisecond `t` THEN the system SHALL return `t`.
7. WHEN a `check_id` is allocated for a claim THEN the system SHALL return an identifier strictly greater than every existing `check_id` of that claim, even if the clock is behind or a second process allocated one in the same millisecond. Allocation happens inside the write transaction.
8. WHEN the system writes any timestamp column THEN the value SHALL match `YYYY-MM-DDTHH:MM:SS.mmmZ` (UTC, exactly three fractional digits). A caller-supplied timestamp that does not match SHALL raise `ValueError` and write nothing.
9. WHEN `claim_id`, `anchor_id`, `evidence_id` and `check_id` are produced THEN they SHALL come from `new_ulid` and never from UUID.

### R5. The claim triple and its rendering

User story: As the engine that decides contradiction, I want the subject, predicate and object stored as separate non-empty columns and the display text derived from them, so that no decision ever depends on parsing prose.

Acceptance criteria:

1. WHEN a claim is inserted with an empty or whitespace-only `subject`, `predicate` or `object` THEN the system SHALL raise `InvalidClaim` naming the component and insert nothing. The same rows inserted directly with SQL SHALL fail a `CHECK` constraint.
2. WHEN a claim is inserted THEN the system SHALL strip surrounding whitespace from `subject`, `predicate` and `object`, lowercase `predicate`, and leave interior characters and the case of `subject` and `object` unchanged.
3. WHEN `claim_text` is stored THEN the system SHALL compute it with `render_claim_text(subject, predicate, object)`, which returns `"<subject> <predicate> <object>"`. The write API SHALL have no `claim_text` parameter, and passing one SHALL raise `TypeError`.
4. WHEN `project_dockets` runs THEN its input record type SHALL have no `claim_text` field. A structural test asserts this.
5. WHEN a claim is inserted THEN `author_agent` and `repo_id` SHALL be non-empty strings, `written_at` SHALL be set by the store, and `task_ref` MAY be NULL.
6. WHEN `scope_paths` is stored THEN the system SHALL store a JSON array of normalised repository-relative paths (R6.1), de-duplicated and sorted, with no spaces. An empty array is allowed. A non-string element SHALL raise `InvalidClaim`.
7. WHEN `supersedes` names a claim that does not exist THEN the system SHALL raise `UnknownClaim` and insert nothing. WHEN it names a claim with a different `repo_id` THEN the system SHALL raise `InvalidClaim` and insert nothing.
8. WHEN a claim with `supersedes = P` is committed THEN the docket of `P` SHALL be refreshed in the same transaction and SHALL read `SUPERSEDED` (unless `P` is `QUARANTINED`, R10.3). This requirement covers the column and the state transition only. The tool that sets `supersedes` is specified in the MCP server spec.

### R6. Anchors, paths and blob capture

User story: As the validity engine, I want anchors that name real repository files, with the blob hash captured at write time, so that I compare drift against what the agent saw rather than against what the file is now.

Acceptance criteria:

1. WHEN `normalize_repo_path(repo_root, raw)` is applied THEN the system SHALL convert `./src/a.py`, `src//a.py` and `src/a.py/` to `src/a.py`, `src`, as appropriate, and SHALL reject with `InvalidAnchorPath`: the empty string and `.`; any absolute path (POSIX `/x`, drive `C:\x`, UNC `\\h\s`); any path containing a `..` segment when split on `/` or `\`; any path containing NUL; and any path whose `realpath` under the repository root lies outside the real repository root, including through a symlink. *(store property S5, path normalisation: idempotent, and every accepted output is relative, has no `..`, and resolves inside the root)*
2. WHEN any anchor path or scope path is rejected THEN the system SHALL return the error to the caller, SHALL insert no rows, and SHALL NOT record a `QUARANTINED` claim in its place.
3. WHEN an anchor is validated THEN the system SHALL require the fields of its kind and null the rest: `path_blob` needs `path` and `blob_sha`; `symbol_span` needs `path`, `symbol` and `span_sha`; `test_node` needs `test_node` containing `::` whose path part passes R6.1 (the `path` column stays NULL); `config_key` and `external` need `value`. A violation SHALL raise `InvalidAnchor`.
4. WHEN a `path_blob` anchor is prepared THEN the system SHALL set `blob_sha` to the output of `git rev-parse <commit_sha>:<path>`, run once against the resolved commit hash and never against the literal `HEAD`.
5. WHEN a read function returns an anchor THEN the system SHALL return the stored `blob_sha` and SHALL NOT start a subprocess. A test empties `PATH` and calls every read function.
6. WHEN the file content committed is empty, binary, or not valid UTF-8 THEN the recorded `blob_sha` SHALL equal the hash computed independently as the digest of `b"blob <length>\0" + content` under the repository's object format. *(property 4, hash round-trip; Hypothesis over arbitrary bytes, with `core.autocrlf=false` and no `.gitattributes` in the fixture repository so no filter rewrites the content)*
7. WHEN the path does not exist at the commit, or names a tree or a submodule THEN the system SHALL raise `AnchorNotFound` and insert nothing.
8. WHEN `prepare_claim` resolves the commit THEN the system SHALL accept only a result matching `^[0-9a-f]{40}$` or `^[0-9a-f]{64}$`, and SHALL pass git an argument list with no shell.
9. WHEN git exits non-zero or exceeds its timeout THEN the system SHALL raise `GitError` carrying the stderr text, and SHALL have no write transaction open at that moment. A test asserts `conn.in_transaction` is false at every subprocess call.
10. WHEN a `symbol_span` anchor is written THEN the system SHALL require `span_sha` to be 64 lowercase hex digits and SHALL store it unchanged. It does not compute or verify it.

### R7. Atomic claim write and evidence with its check

User story: As a person auditing the ledger, I want a claim never to exist without its anchors and a check never to exist without its docket update, so that no row is ever half a fact.

Acceptance criteria:

1. WHEN `insert_claim` runs THEN the system SHALL write the `claims` row, every `anchors` row, the `dockets` rows it affects (R10.10) and the `ledger_seals` rows in one `BEGIN IMMEDIATE` transaction.
2. WHEN any statement of that transaction fails THEN the system SHALL roll back and the row counts of `claims`, `anchors`, `dockets` and `ledger_seals` SHALL equal their values before the call. *(store property S2, atomic write; the test makes anchor k of n fail for every k from 0 to n-1 by supplying a kind that violates a `CHECK`, and separately a trigger created in the test database that fails the docket step)*
3. WHEN a process exits between the first insert and `COMMIT` THEN the system SHALL show none of that transaction's rows on the next open. A test uses a child process that calls `os._exit` mid-transaction.
4. WHEN `insert_check` creates a new `checks` row THEN the system SHALL refresh the affected `dockets` rows and write the seal in the same transaction.
5. WHEN `insert_evidence(claim_id, ...)` is called THEN the system SHALL require that this write transaction has just created a check for that `claim_id`, and SHALL otherwise raise `EvidenceWithoutCheck`. This includes the case where `insert_check` returned an existing row.
6. WHEN a transaction that inserted evidence is rolled back THEN the evidence row and its check row SHALL both be absent.
7. WHEN `write_txn` is entered while the connection already has a transaction open THEN the system SHALL raise `NestedTransaction`.
8. WHEN `record_claim` runs a git command or calls the checker THEN no write transaction SHALL be open. No store function holds a transaction across a subprocess, an HTTP call or a test run.

### R8. Quarantine at write

User story: As the recall layer, I want a claim that rests only on anchors that can never resolve to be held out of retrieval from the moment it is written, so that it is never served as current.

Acceptance criteria:

1. WHEN a claim has no anchor of kind `path_blob`, `symbol_span` or `test_node` (all anchors are `config_key` or `external`, or there are none) THEN the system SHALL write its docket as `state='QUARANTINED'`, `check_id` NULL, `since` equal to `written_at`.
2. WHEN `record_claim` writes a quarantined claim THEN the system SHALL NOT call the checker.
3. WHEN `insert_check` targets a quarantined claim THEN the system SHALL raise `QuarantinedClaim` and insert nothing.
4. WHEN `rebuild_dockets` runs THEN it SHALL reproduce `QUARANTINED` from the claim's own anchor kinds, with no lifecycle column. *(property 9, lifecycle precedence)*

### R9. Checks

User story: As the validity engine, I want to append one observation per distinct question and get the existing answer back if I ask again, so that repeats do not pad the history.

Acceptance criteria:

1. WHEN `insert_check(claim_id, head_at_check, outcome, detail, reran_tests)` is called with a new identity THEN the system SHALL append one `checks` row carrying `reran_tests` (0 or 1) in a column of its own, and SHALL refresh the dockets of the affected groups in the same transaction.
2. WHEN a row with the same `(claim_id, head_at_check, reran_tests)` exists THEN the system SHALL return that row with `created=False`, SHALL insert no `checks`, `ledger_seals` or `dockets` change, and SHALL ignore the new `outcome` and `detail`. *(store property S3, check idempotence)*
3. WHEN a check at `HEAD h` with `reran_tests=0` exists and a check at `h` with `reran_tests=1` is inserted THEN the system SHALL append the second as a new row.
4. WHEN two processes insert the same identity concurrently THEN exactly one row SHALL exist afterwards and both callers SHALL receive it. A unique index is the backstop and the system SHALL handle its violation by returning the existing row.
5. WHEN `outcome` is not one of `VALID`, `STALE`, `REFUTED`, `GONE`, `UNVERIFIABLE` THEN the system SHALL reject it, including `CONTRADICTED` and the other docket-only states.
6. WHEN `claim_id` does not exist THEN the system SHALL raise `UnknownClaim`.
7. WHEN `detail` is not None THEN the system SHALL require a JSON-serialisable dict and SHALL store it with sorted keys and no spaces. Otherwise `InvalidCheck`.
8. WHEN the latest check of a claim is needed THEN the system SHALL take the row with the greatest `check_id`, never the greatest `checked_at`.

### R10. Docket projection

User story: As the recall layer, I want one total, deterministic rule that turns claims and checks into a state, so that two people looking at the same ledger see the same states.

Acceptance criteria:

1. WHEN a `dockets` row is inserted with one of the eight states `VALID`, `UNVERIFIABLE`, `STALE`, `REFUTED`, `CONTRADICTED`, `SUPERSEDED`, `GONE`, `QUARANTINED` THEN the system SHALL accept it. WHEN it is inserted with any other value THEN the system SHALL reject it with a `CHECK` failure.
2. WHEN `project_dockets(claims, checks)` is called THEN the system SHALL read no clock, file, database or random source. Calling it on any permutation of the same inputs SHALL return the same list.
3. WHEN the base state of a claim is computed THEN the system SHALL apply this order and stop at the first rule that holds: no anchor of kind `path_blob`, `symbol_span` or `test_node` gives `QUARANTINED`; a claim with `supersedes` equal to this claim's id exists gives `SUPERSEDED`; no check gives `UNVERIFIABLE`; otherwise the speaking check's outcome. *(property 9, lifecycle precedence; Hypothesis over random lifecycle by random check sequences, including empty histories)*
4. WHEN a claim has no check THEN its docket SHALL have state `UNVERIFIABLE` (never `VALID`), `check_id` NULL, and `since` equal to `written_at`.
5. WHEN the speaking check of a claim has outcome `UNVERIFIABLE` THEN its docket state SHALL be `UNVERIFIABLE` and SHALL NOT be `STALE`.
6. WHEN a docket has a `check_id` THEN `since` SHALL equal that check's `checked_at`. The docket `check_id` is the speaking check, whatever the state. A `QUARANTINED` docket always has `check_id` NULL and `since = written_at`.
7. WHEN two or more admissible claims in one group have at least two distinct stored `object` values THEN every admissible claim in that group SHALL have state `CONTRADICTED`. The comparison uses the stored columns with exact string equality and never `claim_text`. *(property 8, contradiction symmetry)*
8. WHEN the same inputs are presented in any insertion order, or the checks were made in any order that yields the same speaking checks THEN the contradiction result SHALL be the same.
9. WHEN a claim in a contradicting group stops being admissible (a newer check makes it `STALE`, it is superseded) THEN the remaining claims SHALL be re-projected and SHALL return to `VALID` if no second distinct object remains admissible.
10. WHEN any write changes a claim's check, successor or existence THEN the system SHALL refresh, in the same transaction, the dockets of every claim in the group of that claim and in the group of its `supersedes` target, and no others.
11. WHEN a refresh has run THEN the resulting `dockets` rows SHALL equal what `rebuild_dockets` would produce. *(property 3, replay determinism, live against rebuilt)*
12. WHEN the projection is given only each claim's checks at its latest HEAD instead of the full history THEN it SHALL return the same result. *(store property S4, history irrelevance)*
13. WHEN a plain check is appended at a HEAD that already has a deep check for the claim THEN the deep check SHALL remain the speaking check, so the docket keeps its state, `check_id` and `since`. Every reader of `dockets` (recall, the UI badge, the sweep) then sees the deepest knowledge at that HEAD. *(`tests/test_ts_checks.py`, `tests/test_ts_projection.py`)*
14. WHEN `rebuild_dockets` runs over a store whose docket rows were written under the latest-check rule THEN it SHALL rewrite them by the speaking-check rule, and `verify_integrity(deep=True)` SHALL report the old rows as `DOCKET_DRIFT` before the rebuild and nothing after.

### R11. `rebuild_dockets`

User story: As the Evidence Inspector, I want to throw the docket cache away and get it back exactly, so that the cache is never a source of truth.

Acceptance criteria:

1. WHEN `rebuild_dockets(conn)` is called THEN the system SHALL read all `claims` with their anchor kinds and all `checks`, call `project_dockets`, and replace the contents of `dockets` in one write transaction. It SHALL NOT touch `tickets`.
2. WHEN `rebuild_dockets` is called twice in a row THEN the canonical serialisation (R11.4) of `dockets` after each call SHALL be byte-identical. *(property 3, replay determinism)*
3. WHEN the live docket after any generated history is serialised and `rebuild_dockets` is then run THEN the two serialisations SHALL be byte-identical, for histories that include no checks at all, no claims at all, supersession chains, quarantined claims, and contradicting groups. *(property 3)*
4. The canonical serialisation SHALL be: rows ordered by `claim_id`; each row a JSON object with keys `claim_id`, `state`, `since`, `check_id` in that sorted order, with `null` for a NULL, separators `,` and `:`, `ensure_ascii=False`; rows joined by `\n` with one trailing `\n`; encoded as UTF-8. The test compares these bytes. It does not compare database file bytes.
5. WHEN `dockets` has been emptied or edited by hand THEN `rebuild_dockets` SHALL restore the projected rows.
6. WHEN the rebuild transaction fails THEN the previous `dockets` rows SHALL remain.
7. The system SHALL use each claim's speaking check and SHALL NOT replay the full check history (see R10.12).

### R12. `record_claim` performs one check before answering

User story: As an agent recording a belief, I want the state I am given to come from a check made now, so that a freshly written claim is never presented as verified without having been checked.

Acceptance criteria:

1. WHEN `record_claim` succeeds for a non-quarantined claim THEN the system SHALL have called the injected `checker` exactly once, after the claim transaction committed, with no write transaction open, and SHALL return the state read from `dockets` after that call.
2. WHEN `record_claim` is called without a `checker` THEN the system SHALL raise `TypeError`. The store does not import the validity engine.
3. WHEN the checker raises THEN the system SHALL raise `CheckerFailed` carrying `claim_id` and the cause. The claim SHALL remain recorded with docket `UNVERIFIABLE`, `check_id` NULL.
4. WHEN the checker returns but no `checks` row exists for the claim THEN the system SHALL raise `CheckNotRecorded`.
5. WHEN the claim is quarantined THEN the system SHALL return `QUARANTINED` and SHALL NOT call the checker.
6. WHEN a claim is committed and no check has yet been appended THEN no read function SHALL report it as `VALID`. *(Covered by R10.4 over generated histories.)*
7. WHEN `record_claim` returns THEN the result SHALL contain `claim_id`, `state`, `since`, `check_id` (or None) and the stored anchors.

### R13. Concurrency

User story: As an operator, I want several processes to use the store at once without lost writes or corrupted rows.

Acceptance criteria:

1. WHEN two processes each write N different claims at the same time THEN the system SHALL commit all 2N claims with their anchors, and the `ledger_seals` sequence SHALL be contiguous with no gap and no duplicate.
2. WHEN a write transaction starts THEN its first statement SHALL be `BEGIN IMMEDIATE`. A test uses `set_trace_callback` to capture the statement sequence of every write.
3. WHEN a writer cannot take the lock within the busy timeout THEN the system SHALL raise `StoreBusy`, SHALL leave no partial rows, and SHALL NOT surface a bare `sqlite3.OperationalError`. The default timeout asserted through `PRAGMA busy_timeout` is 5000 ms. The test overrides it to 200 ms to keep the suite fast.
4. WHEN one connection holds a write transaction THEN a reader on another connection SHALL return the last committed snapshot without waiting.
5. WHEN a decision depends on current table contents (the latest `check_id`, the previous seal digest, an existing check identity, the sealed state of a claim) THEN it SHALL be read inside the write transaction.
6. The validity engine, the MCP server and the gateway routes SHALL each be able to open the store with `open_store`. A connection SHALL NOT be shared between threads.

### R14. Indexes and named queries

User story: As the author of the recall and validity paths, I want each query they run to have an index, so that no hot path scans a table.

Acceptance criteria:

1. WHEN each query Q1 to Q17 in `design.md` is run under `EXPLAIN QUERY PLAN` on a migrated database THEN the plan SHALL name the index listed for it and SHALL NOT contain `SCAN <table>` for the indexed table.
2. The scoped-recall query Q12 SHALL show a `SEARCH` on `claims` by `repo_id` followed by a `json_each` virtual-table scan, and `design.md` SHALL state that this part is linear in the claims of one repository.
3. The two full-scan operations, `rebuild_dockets` and `verify_integrity`, SHALL be the only code paths that read a whole table. A test asserts no other function's statements produce a `SCAN` of `claims`, `anchors` or `checks`.
4. WHEN a new named query is added to `trace_store.py` THEN a test SHALL fail until its plan is registered (the test enumerates the module's query constants).

Exception, November 22: the read-model listings `GET /claims` and `GET /graveyard` read whole tables
through `routes._CLAIMS_SCAN` and `routes._DOCKETS_SCAN`. A listing is a full read by nature, neither runs
on a recall or validation hot path, and `/claims` is page-capped at `MAX_CLAIMS`. The enumeration test
fails on any whole-table reader that is not registered here. Paginating `/graveyard` is the cut if the
ledger outgrows the page.

Exception, December 2: `GET /repos` reads `claims` through `routes._REPOS_SCAN`, grouped to one row per
repository, so the Docket and Graveyard can offer a repository picker. It is the same kind of listing as
the two above: it runs when a screen opens, it reads no anchors and no checks, and its result is as long as
the number of repositories the ledger holds.

### R15. Tickets

User story: As the recall layer, I want one row per path recording the commit a recall was issued at, so that a second recall at that path replaces the first.

Acceptance criteria:

1. WHEN `path_hash(path)` is called THEN the system SHALL return the lowercase hex SHA-256 of the UTF-8 bytes of the path after R6.1 normalisation, so `./a.py` and `a.py` hash equal.
2. WHEN `upsert_ticket(path_hash, claim_id, commit_sha, checked_at)` is called for a hash with no row THEN the system SHALL insert one row.
3. WHEN it is called again for the same hash THEN the system SHALL overwrite `claim_id`, `commit_sha` and `checked_at` and the table SHALL still hold exactly one row for that hash. *(store property S6, ticket singularity)*
4. WHEN `upsert_ticket` names a `claim_id` that does not exist THEN the system SHALL fail on the foreign key and write nothing.
5. WHEN tickets are written THEN they SHALL NOT be sealed and SHALL NOT appear in `verify_integrity`'s chain.
6. WHEN the commit recorded on a ticket is compared with another commit THEN the comparison policy SHALL be none of this module's business. It stores and returns the values.

### R16. Integrity self-check

User story: As the operator, I want a cheap check that tells me whether anything wrote to the ledger without going through the store, so that I know when the evidence chain stopped being trustworthy.

Acceptance criteria:

1. WHEN every honest write adds a row to `claims`, `anchors`, `evidence` or `checks` THEN the system SHALL add a `ledger_seals` row in the same transaction. The seal carries the table name, the row's primary key, and a digest that chains the previous seal's digest to a canonical serialisation of the row's sealed columns.
2. WHEN `verify_integrity(conn)` is called on a store written only through the honest path THEN the system SHALL return `ok=True` with no findings. *(store property S7, seal chain verifies after any honest history)*
3. WHEN, in a test copy where the triggers have been dropped, a sealed column of a row is updated THEN `verify_integrity` SHALL report `ROW_DIGEST_MISMATCH` naming the table and key.
4. WHEN such a row is deleted THEN it SHALL report `ROW_MISSING`. WHEN a row is inserted without a seal THEN it SHALL report `UNSEALED_ROW`. WHEN a seal row is edited or removed from the middle of the chain THEN it SHALL report `CHAIN_BREAK`.
5. WHEN a trigger, index or table has been dropped or altered, or a column has been added or removed other than by a migration THEN it SHALL report `SCHEMA_DRIFT`.
6. WHEN a `QUARANTINED` claim has a check row, or a claim has no docket row THEN it SHALL report `INVARIANT_VIOLATION`.
7. WHEN `verify_integrity(conn, deep=True)` is called THEN it SHALL also run `PRAGMA integrity_check`, `PRAGMA foreign_key_check`, and compare `dockets` to a fresh projection, reporting `DOCKET_DRIFT` separately from tamper findings, because `dockets` is mutable.
8. WHEN `verify_integrity` runs THEN it SHALL take no write lock and SHALL NOT modify the database.
9. The system SHALL state, in `design.md` and the module docstring, what the chain does not detect: truncation of the tail of the chain together with its rows, a writer who recomputes every later digest (there is no secret), and changes to columns added by a later migration unless that migration extends the sealed columns.

### R17. Minimal read path

User story: As the recall layer, the validity engine and the Inspector, I want a small set of reads that never write and never call git.

Acceptance criteria:

1. WHEN a read function is called THEN it SHALL be read-only, SHALL start no subprocess, and SHALL return frozen dataclasses (`ClaimRecord`, `AnchorRecord`, `CheckRecord`, `EvidenceRecord`, `DocketRow`, `TicketRow`).
2. The system SHALL provide `get_claim`, `get_anchors`, `get_docket`, `get_latest_check`, `list_checks`, `list_evidence`, `list_claims`, `list_dockets`, `claims_anchored_at`, `claims_scoped_to`, `get_ticket` and `claim_group`.
3. WHEN an id is unknown THEN a single-row read SHALL return `None` and a list read SHALL return an empty list.
4. WHEN `list_checks` is called THEN the rows SHALL be ordered by `check_id` ascending, and WHEN `get_anchors` is called THEN by `anchor_id` ascending.
5. WHEN `claims_scoped_to(repo_id, path)` is called THEN it SHALL match `scope_paths` only, and WHEN `claims_anchored_at(repo_id, path)` is called THEN it SHALL match `anchors.path` only. Validity code uses the second.
6. No read function ranks, filters by state for presentation, or decides what is current. That is the recall policy.

---

## Property tests named in this spec

Properties 3, 4, 8 and 9 are numbered as in the property suite (`tests/properties/`). Properties S1 to S7 are local to this spec.

| Property | Statement | Requirement |
| --- | --- | --- |
| 3, replay determinism | Live dockets equal rebuilt dockets, byte for byte, twice in a row, for any history | R10.11, R11.2, R11.3 |
| 4, hash round-trip | Recorded blob hash equals the independently computed hash for arbitrary bytes | R6.6 |
| 8, contradiction symmetry | Admissible same-group claims with different objects are all `CONTRADICTED`, in any order | R10.7, R10.8 |
| 9, lifecycle precedence | `QUARANTINED` and `SUPERSEDED` dominate the check outcome; projection is total | R8.4, R10.3 |
| S1, ULID order | Identifiers sort by time, strictly within one process | R4.2 to R4.5 |
| S2, atomic write | A fault at any statement leaves no row | R7.2 |
| S3, check idempotence | Repeating an identity returns the first row and changes nothing | R9.2 |
| S4, history irrelevance | Projection from each claim's checks at its latest HEAD equals projection from full history | R10.12 |
| S5, path normalisation | Idempotent, and accepted paths never escape the root | R6.1 |
| S6, ticket singularity | One row per path hash after any number of upserts | R15.3 |
| S7, seal chain | An honest history always verifies | R16.2 |

## ULID test list

The tests that will cover R4, specified here and not written:

- Alphabet and length: 10,000 identifiers match `^[0-7][0-9A-HJKMNP-TV-Z]{25}$`.
- Time round-trip: for random `t` in `[0, 2^48 - 1]`, `ulid_time_ms(new_ulid(t)) == t`.
- Order across milliseconds: for random increasing `t1 < t2`, `new_ulid(t1) < new_ulid(t2)` for any randomness (inject a random source returning the maximum for the first and the minimum for the second).
- Monotonic within a millisecond: 100,000 calls with a fixed `t` are strictly increasing.
- Backwards clock: a call at `t` after a call at `t + 5` is greater than the first.
- Overflow: with the random source pinned at `2^80 - 1`, the next identifier at the same millisecond is greater and has time `t + 1`.
- Check ordering: the allocator for `check_id` returns a value above a pre-existing larger `check_id` (R4.7).
- Thread safety: 8 threads each generating 10,000 identifiers produce no duplicate.
- Boundary: `t = 2^48` raises `ValueError`.

## Questions

Each question has a stated assumption the design proceeds on. Answers change the design only where noted.

1. How is `repo_id` derived? Assumption: the caller supplies it as an opaque non-empty string and the store only requires it be non-empty.
2. May a claim be recorded with zero anchors? Assumption: yes, and it is `QUARANTINED`, because "all anchors are `config_key` or `external`" holds vacuously. The alternative is `InvalidClaim`.
3. Does a `QUARANTINED` successor supersede its predecessor? Assumption: yes. Any row with `supersedes = P` makes `P` `SUPERSEDED`, because the decided text puts the transition at the write of the newer claim. This lets an unverified claim retire a verified one; the MCP spec may want to forbid it.
4. May two claims supersede the same claim? Assumption: yes, the store adds no rule.
5. Should `evidence` carry a `check_id`? Assumption: no, because the schema is decided. The link is only that both rows commit in one transaction, so "which check ran these tests" is not answerable by a query. The Inspector will want the column.
6. Is a new table `ledger_seals` acceptable? Assumption: yes. Item 5 of the undecided list needs a stored reference to compare against, and none of the decided tables holds one. See R16.
7. Are the following additions to the decided DDL acceptable? `checks.reran_tests` and a unique identity index, `CHECK` constraints for a non-empty triple on `claims`, insert-replace triggers and triggers on `anchors`, `evidence` and `checks`, and the anchor-sealing trigger. Assumption: yes, all are additive.
8. Is the contradiction group keyed by `repo_id` as well as subject and predicate, with exact-string comparison after stripping? Assumption: yes. Nothing in the store validates the predicate vocabulary; it only lowercases and strips.
9. A ticket stores one `claim_id` per path hash and has no `repo_id`, but a recall can serve several claims at a path and two repositories can share a path. What should the row mean? Assumption: the store keeps the table as decided and `recall-policy` chooses which claim to record. A recall that serves no claim cannot write a ticket because of the foreign key.
10. Where does the nightly script live relative to the app root? Assumption: `data_dir_for(file, levels=1)` takes a depth, default one directory below the root, and each caller states its own.
11. Fixed three fractional digits on timestamps. Assumption: yes, so string order equals time order.
12. Who supplies `commit_sha`? Assumption: `record_claim` reads `HEAD` itself and no caller can pass one.
13. Where do `span_sha` values come from at write time? Assumption: the caller already ran the symbol locator and passes the value.
14. Are empty `scope_paths` allowed? Assumption: yes.
15. Where are migration backups kept and for how long? Assumption: beside the store, never deleted by this module.
16. Is `render_claim_text` format `"<subject> <predicate> <object>"` acceptable? Assumption: yes, and it may change later because nothing reads it.

## Disagreements

1. **The two decided triggers leave a hole.** `INSERT OR REPLACE INTO claims` replaces an existing row without firing the `DELETE` trigger, so the decided DDL can be edited by a plain SQL statement that is not an `UPDATE`. I tested this on SQLite. The design adds a `BEFORE INSERT` trigger per evidence table that aborts when the primary key already exists. This is additive and changes nothing decided; I am flagging it because the decided text implies the two triggers are sufficient.
2. **Check identity can freeze a wrong answer.** Identity is claim, HEAD and re-run flag. A `path_blob` check at HEAD `h` in a shallow clone is `UNVERIFIABLE`. If the clone is later deepened with no new commit, `h` is unchanged and a repeat check returns the old `UNVERIFIABLE` row, so the claim cannot be re-evaluated until HEAD moves. I have implemented it as decided. A fix would be to exclude `UNVERIFIABLE` rows from identity (they would append), or to add a repository-state token to identity; either is a one-line change to the unique index.
3. **`dockets.since` is the check time, which is wrong for lifecycle states.** For `SUPERSEDED`, `CONTRADICTED` and a claim with an old check, `since` reports when the last check ran, not when the state began. Implemented as decided, with `check_id` always the latest check. The Inspector will need `claims.written_at` of the successor to date a supersession.
4. **`synchronous=NORMAL` can lose the last commits on power failure** (WAL stays consistent but may roll back recent transactions). An agent can be told a claim is recorded and then find it gone. `FULL` costs one extra fsync per commit and this store writes a handful of rows per minute. Implemented as decided.
