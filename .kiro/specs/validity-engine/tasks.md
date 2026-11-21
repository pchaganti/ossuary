# Implementation plan: validity engine

One task per commit, after every trace-store task is done. Each task names the test file that must pass before the next starts. Run with `.venv/bin/python -m pytest <file> -q`.

Test repositories come from `tests/gitrepo.py` (local, fixed dates, `core.autocrlf=false`). The histories H1 to H19 of `requirements.md` are built in the tests that need them. The shared builder is the MCP server spec's, so the helper here is small and private to the tests.

- [x] 1. Types, ranking, per-anchor dispatch, precedence
  - `Outcome`, `Verdict`, `Reason`, `AnchorFinding`, `CheckDetail` with `to_json` and `from_json`, `rank_outcome`, `apply_precedence`, `evaluate_claim` over an abstract `Facts` (design 3 to 5).
  - Tests: `tests/test_vd_core.py` (properties 3 and 7 on a dictionary-backed fake, store property V5, R1, R2, R3, R4, R6, R18.1; no `CONTRADICTED` in the module).
  - Requirements: R1 to R4, R6, R18.

- [x] 2. The symbol locator and static test resolution
  - `locate` for Python (header rule, dotted symbols, block end), JavaScript family and Go; normalisation and hash; `test_selector_resolves`; `compute_span_sha` helper over bytes.
  - Tests: `tests/test_vd_locator.py` (R10, R11.1 to R11.3, store properties V2 and V3, the H10 Click shape, the golden hashes, the H14 formatting cases, the H15 brace cases).
  - Requirements: R10, R11.

- [x] 3. `GitSession`: the argument vectors and per-session facts
  - The runner, environment, A1 to A11, `ls-tree` parsing and per-path retry, batch-check, batch blob reads, first change with deferred commit info, shallow state, ancestor test.
  - Tests: `tests/test_vd_git.py` (R7, R8, R9, R2.1 to R2.5 against real repositories: H1, H2, H4, H5, H6, H7, H9, H16, H17, H18, H19; the recorded vector set).
  - Requirements: R7, R8, R9, R13.

- [x] 4. The pytest runner and its classification
  - `classify_pytest`, `run_pytest` (process group, timeout, junit, digest), the work-tree and head guards.
  - Tests: `tests/test_vd_pytest.py` (R12 against the H12 histories: passing, failing, deleted, collection error, setup error, skipped, timeout, no tests, missing interpreter; R12.8 dirty tree; R12.13 no non-git process when `rerun_tests` is false).
  - Requirements: R11.5, R12.

- [x] 5. `validate`, `validate_many`, `needs_rerun`
  - Session assembly, prefetch, the batch bound, canonical output order.
  - Tests: `tests/test_vd_validate.py` (acceptance 1 to 10 end to end, property 1, property 5, store property V1, R16.1 to R16.5, R17).
  - Requirements: R5, R13, R16, R17.

- [x] 6. Persistence and interruption
  - `check_claim`, `check_many`, `checker_for`, the identity short-circuit, quarantined results, evidence only for created checks, `KeyboardInterrupt` and kill behaviour.
  - Tests: `tests/test_vd_persist.py` (R14, R15, store property V4, `record_claim` with `checker_for`).
  - Requirements: R14, R15, R16.6 to R16.8.

## Not in this pass

- The 50,000-commit benchmark (H8) and the wall-time benchmark of R16.5 are not run. Design section 11 holds measurements taken on a scratch repository.
- Dotted symbols outside Python and Go methods are unsupported, as the spec says.
