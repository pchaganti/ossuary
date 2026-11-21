# Implementation plan: recall policy

One task per commit, after every trace-store and validity-engine task is done. Run with `.venv/bin/python -m pytest <file> -q`. Task 5 is the last task of the whole plan and is not a requirement of any of the three specs.

- [x] 1. Matching: tokenizer, scoring, the candidate query
  - `terms`, `score`, the reference matcher, RQ1 and RQ2, the scope clause, the `fts5` availability report.
  - Tests: `tests/test_rc_matching.py` (R2; recall property RP1, SQL prefilter against the reference matcher on random corpora; the `payments service` example; ASCII folding; scope prefix rule).
  - Requirements: R2.

- [x] 2. The envelope: types, buckets, ranking, limit, completeness
  - `bucket_of`, `CurrentEntry`, `HistoryEntry`, `ContradictionGroup`, `order_matches`, `order_units`, `assemble`, `to_json` (design 3, 6, 7, 8).
  - Tests: `tests/test_rc_envelope.py` (R4.1 to R4.3, R5, R7.3, R9.4, R10, R11, R13; property 6 fuzzed; RP2 and RP5 on generated served sets; the static test for the single `claim_text` write).
  - Requirements: R4, R5, R7.3 to R7.5, R9.4 to R9.7, R10, R11, R12, R13.

- [x] 3. `recall_claims`: freshness, expansion, tickets
  - The pipeline of design 4.1 over the store and the validity engine: head, snapshot reads, candidate bound, group and successor expansion, reuse of a check at the head, one `check_many`, per-claim isolation, `DOCKET_NOT_AT_HEAD`, the ticket write.
  - Tests: `tests/test_rc_pipeline.py` (R3, R6, R7, R8, R9.1 to R9.3, R14; properties 2, 3, 8, 9 through recall; RP3; the HR1 to HR8 histories; the process-count bound of R17.2).
  - Requirements: R1, R3, R6, R7, R8, R9, R12, R14, R17, R18.

- [x] 4. The gate and the deny message
  - `gate_decision`, `deny_message`, `fit_path`, `path_is_covered`.
  - Tests: `tests/test_rc_gate.py` (R15, R16, RP4 at the 137, 138 and 139 byte boundaries, the exact string with U+2014).
  - Requirements: R15, R16.

- [x] 5. `scripts/ossuary_cli.py`
  - Stdlib `argparse` with subcommands `record`, `validate` and `recall`. Each calls the functions the MCP tools will call (`trace_store.record_claim` with `validity.checker_for`, `validity.check_claim`, `recall.recall_claims`) and prints the JSON the tool will return, so the kill gate can be driven from a terminal. The MCP server spec does not exist yet, so the `record` and `validate` output shapes follow dossier section 8 (`{claim_id, state}` and `{state, drift[], checked_at}`) and are an assumption.
  - Tests: `tests/test_cli.py` (each subcommand against a generated repository, exit codes, the JSON on standard output).
  - Requirements: none. Depends on tasks 1 to 4 here and on every task in the other two plans.

- [x] 6. Reuse the deepest check at HEAD (defect 2, decided November 21, 2026)
  - `_deepest_at_head`, `DOCKET_NOT_DEEPEST` (a guard for pre-rebuild rows since trace-store R10.13), `TEST_CHANGED_NOT_RERUN` for a plain `VALID` only, through `validity.needs_rerun(head=...)`.
  - Tests: `tests/test_rc_reuse.py` (R3.6, R3.14, R3.15; the plain-over-deep `REFUTED` case and the changed-test case fail on the previous recall).
  - Requirements: R3.6, R3.12, R3.14, R3.15.

## Not in this pass

- The wall-time benchmarks of R17.2 and R17.3 are not run.
- Branch return (defect 1) is accepted v1 behaviour: it fails closed and is pinned by a test. Defect 2 is fixed in recall's reuse rule (task 6).
