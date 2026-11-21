# Implementation plan: trace store

One task per commit. Each task names the test file that must pass before the next task starts. Requirement numbers refer to `requirements.md`, section numbers to `design.md`. Run the tests with `.venv/bin/python -m pytest <file> -q`.

The tests use a local helper, `tests/gitrepo.py`, that builds throwaway repositories with fixed dates. It is not the generated-repository builder that the MCP server spec owns, and it is deliberately small.

- [ ] 1. Primitives: ULIDs, timestamps, errors, repository paths
  - `UlidFactory`, `new_ulid`, `ulid_time_ms`, the monotonic and carry rules of design 10.1, `utc_timestamp`, timestamp validation, the typed errors of design 11, `normalize_repo_path`, `store_path`, `data_dir_for`, `load_repo_path`.
  - Tests: `tests/test_ts_foundations.py` (the ULID test list, store property S1, S5 path normalisation, the static import test for R1.6 and R1.7).
  - Requirements: R1.1, R1.2, R1.5 to R1.7, R4, R6.1.

- [ ] 2. Connection, schema, migrations, append-only triggers
  - `open_store` with the four pragmas read back, migration 1 (tables, indexes, `ledger_seals`, the update, delete and replace triggers, `anchors_sealed`), the migration runner with `user_version`, backup before a later migration, and the migration lint.
  - Tests: `tests/test_ts_schema.py` (R2, R3, R10.1: eight docket states accepted and a ninth rejected, dynamic trigger discovery, `INSERT OR REPLACE` closed).
  - Requirements: R1.3, R1.4, R2, R3.

- [ ] 3. The docket projection
  - `ProjectionClaim`, `ProjectionCheck`, `DocketRow`, `project_dockets`, `serialize_dockets` (design 6.1 to 6.3, 6.6). Pure, no database.
  - Tests: `tests/test_ts_projection.py` (properties 8 and 9, store property S4, permutation invariance, no `claim_text` field, the eight-state table).
  - Requirements: R10.1 to R10.9, R10.12.

- [ ] 4. The write path for claims
  - `write_txn`, `WriteTx`, `PreparedClaim`, `prepare_claim`, blob capture with git, `insert_claim` writing claim, anchors, seals and the live docket refresh (design 6.4), quarantine at write, supersession.
  - Tests: `tests/test_ts_write.py` (R5, R6, R7.1 to R7.3, R7.7 to R7.8, R8.1; property 4 hash round-trip; store property S2 fault injection; a child process killed mid-transaction).
  - Requirements: R5, R6, R7.1 to R7.3, R7.7, R7.8, R8.1, R10.10.

- [ ] 5. Checks, evidence and tickets
  - `insert_check` with identity and `check_id` allocation (design 10.2), `insert_evidence`, `upsert_ticket`, `path_hash`.
  - Tests: `tests/test_ts_checks.py` (R9, R7.4 to R7.6, R8.2 to R8.3, R15, store properties S3 and S6).
  - Requirements: R7.4 to R7.6, R8.2, R8.3, R9, R15.

- [ ] 6. `record_claim`, `rebuild_dockets` and the read path
  - `record_claim` with the injected checker, `rebuild_dockets`, the reads of R17, the named query registry.
  - Tests: `tests/test_ts_record_rebuild.py` (R11, R12, R17; property 3 live against rebuilt over generated histories).
  - Requirements: R10.11, R11, R12, R17.

- [ ] 7. Integrity self-check, concurrency, query plans
  - Seals on every sealed insert, `verify_integrity` (design 8), the schema fingerprint.
  - Tests: `tests/test_ts_integrity.py` (R16, store property S7), `tests/test_ts_concurrency.py` (R13, two spawned processes, `StoreBusy`), `tests/test_ts_plans.py` (R14, Q1 to Q17).
  - Requirements: R13, R14, R16.

## Not in this pass

- The 100,000-call ULID run is cut to 20,000 so the suite stays fast.
- No benchmark of `verify_integrity` cost (design 8.2 says it was not measured).
