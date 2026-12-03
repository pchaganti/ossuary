# Validity engine: requirements

Status: implemented November 22. The code, the tests and the migrations exist; this file is the record, not the plan.

The validity engine takes a recorded claim and a repository state and decides one of five check outcomes: `VALID`, `STALE`, `REFUTED`, `GONE`, `UNVERIFIABLE`. It lives in `backend/validity.py`. It reads the trace store and git, optionally runs one pytest invocation per test anchor, and appends one `checks` row (plus evidence) through the store.

This spec assumes `backend/trace_store.py` as specified in `.kiro/specs/trace-store/` and nothing beyond what that spec promises. Section "Interface consumed from the trace store" lists exactly what is used. No blocking defect in that spec was found; five non-blocking gaps are listed under Questions 9 to 13.

## Scope

In scope: the five check outcomes, the per-anchor dispatch, the severity ranking, the precedence rule for a `path_blob` and a `symbol_span` on one path, the first-drift query, the symbol locator, handling of shallow and pruned repositories, the `checks` row (and `test_run` evidence row) a run writes, interruption behaviour, and batch validation for a list view.

Out of scope. Each item belongs to another spec or phase, and no requirement below depends on it:

- The schema, its migrations, the append-only triggers, ULIDs, and the check-identity rule. Spec 1, `trace-store`.
- The docket projection, including `CONTRADICTED`, and the eight docket states. `CONTRADICTED` is not produced here. Specified in `trace-store` (`project_dockets`) and consumed by spec 3, `recall-policy`.
- The recall envelope, ranking for retrieval, tickets, and what a docket state means to an agent. Spec 3.
- The MCP transport. The `validate_claim` tool wrapper and `get_obligations` both call this engine and do not replace it. MCP server spec.
- The UI, hooks, the `PreToolUse` gate, cron, the nightly sweep, the Re-check job's scheduling and its decision to pass `rerun_tests=True`.
- Any model call, any heuristic scoring, any probabilistic step.

## Deferred

Requirements that were tempting to write here and belong elsewhere.

- The generated-repository builder that produces the histories in the table below. Deferred to the MCP server spec, which owns the end-to-end fixtures. This spec lists the histories it needs and nothing else about the builder.
- Retrying a check whose answer was frozen by the check-identity rule (Disagreement 4).
- Writing the commit graph with changed-path Bloom filters after clone (`git commit-graph write --reachable --changed-paths`). Named as the one mitigation in R17.4; scheduling it belongs to the sweep.
- A persistent cache of any git answer. None is designed.
- Dotted symbols in brace languages, Go types, decorators as part of a span, and non-pytest test frameworks (Questions 5 and 10).
- Sandboxing of test runs and denial of network access to them. A test run executes repository code; see Failure modes in `design.md`.

## Glossary

- **Session**: one call of `validate`, `validate_many`, `check_claim` or `check_many`. It resolves `HEAD` once and every git fact it reads is keyed to that commit.
- **Finding**: the engine's record for one anchor: a verdict, a reason, and the evidence for it.
- **Verdict**: per-anchor result. `MATCH`, `RESOLVED`, `PASSED` and `CONTEXT` are neutral. `DRIFT`, `GONE`, `REFUTED` and `UNRESOLVED` are not.
- **Recorded commit**: `claims.commit_sha`.
- **Head**: the commit hash `HEAD` resolved to at the start of the session. The engine passes this hash to git and never the literal `HEAD`.
- **Deep check**: a check with `rerun_tests=True`.

---

## Requirements

### R1. Outcomes and the result type

User story: As the UI and the docket projection, I want every check to return one of five outcomes with the per-anchor evidence attached, so that I can show why and never re-derive the answer.

Acceptance criteria:

1. WHEN `Outcome` is enumerated THEN the system SHALL contain exactly `VALID`, `STALE`, `REFUTED`, `GONE`, `UNVERIFIABLE`. The string `CONTRADICTED` SHALL NOT appear in `backend/validity.py`. A static test greps for it.
2. WHEN `validate(conn, repo, claim_id, rerun_tests=False)` returns THEN the value SHALL unpack as `(outcome, detail)`, where `detail` is a frozen `CheckDetail` holding one `AnchorFinding` per anchor, sorted by `anchor_id`.
3. WHEN a `CheckDetail` is serialised for storage THEN the system SHALL produce a JSON-compatible dict with sorted keys, containing the head, the recorded commit, the shallow flag, the mode, every finding, the ids of the decisive findings and every test run. It SHALL contain no file content and no source text.
4. WHEN `CheckDetail.from_json(d, outcome)` reads a stored detail THEN it SHALL raise `DetailMismatch` if `rank_outcome(findings)` differs from `outcome`. *(store property V5, detail round trip)*
5. WHEN a result is produced THEN `outcome` SHALL equal `rank_outcome(detail.findings)`. No public function accepts an outcome from a caller. *(store property V5)*
6. WHEN a stored detail would exceed 64 KiB THEN the system SHALL drop test-output excerpts first, then commit subjects, set `truncated: true`, and keep every finding's verdict and reason.
7. WHEN `AnchorFinding` is built for an anchor THEN it SHALL carry the anchor id, kind, path, symbol or test node, verdict, reason code (where the verdict is not neutral), the recorded and current hashes where the kind has them, and a `first_change` for a `DRIFT`.

### R2. Per-anchor dispatch

User story: As the engine, I want each anchor kind to have one fixed rule, so that the result cannot depend on which branch ran first.

Acceptance criteria:

1. WHEN a `path_blob` anchor is evaluated in a non-shallow repository and the path is absent from the head tree THEN the finding SHALL be `GONE`. WHEN the path is present but is a tree, a submodule or any non-blob THEN the finding SHALL be `GONE` with reason `TYPE_CHANGED`.
2. WHEN the recorded `blob_sha` is not present in the object store THEN the finding SHALL be `UNRESOLVED` with reason `RECORDED_OBJECT_MISSING`, even if the current blob hash equals the recorded one. The existence test is made before the hashes are compared.
3. WHEN the current blob hash differs from the recorded one THEN the finding SHALL be `DRIFT` carrying both hashes and the first-drift commit (R9).
4. WHEN the current blob hash equals the recorded one and the recorded object exists THEN the finding SHALL be `MATCH`.
5. WHEN a `symbol_span` anchor is evaluated and the locator returns no span THEN the finding SHALL be `UNRESOLVED` with the locator's reason. WHEN the span hash differs from `span_sha` THEN `DRIFT` with both hashes. Otherwise `MATCH`.
6. WHEN a `test_node` anchor's selector does not resolve THEN the finding SHALL be `UNRESOLVED` with reason `TEST_NOT_FOUND`, never `REFUTED` and never `GONE`.
7. WHEN a `test_node` anchor resolves and `rerun_tests` is false THEN the finding SHALL be `RESOLVED` with reason `NOT_RERUN`. WHEN it resolves and `rerun_tests` is true THEN the finding SHALL follow R12.
8. WHEN an anchor is of kind `config_key` or `external` THEN the finding SHALL be `UNRESOLVED` with reason `NO_REPO_EVIDENCE`.
9. WHEN an anchor kind is not one of the five known kinds THEN the finding SHALL be `UNRESOLVED` with reason `UNSUPPORTED_KIND`.
10. WHEN the claim has no anchors THEN the system SHALL return `UNVERIFIABLE` with reason `NO_ANCHORS` and SHALL NOT return `VALID`. The decided pseudocode returns `VALID` for an empty loop; this closes that gap (Disagreement 5).
11. WHEN any anchor is evaluated THEN no result SHALL be returned from inside the anchor loop. All findings are collected and then ranked.

### R3. Ranking is total and order-independent

User story: As the replay test, I want the outcome to be a function of the set of findings, so that row order in `anchors` can never change it.

Acceptance criteria:

1. WHEN findings are ranked THEN the system SHALL apply `GONE` > `REFUTED` > `STALE` (any `DRIFT`) > `UNVERIFIABLE` (any `UNRESOLVED`) > `VALID`, and exactly one outcome SHALL result for every finding set. *(property 3, replay determinism, applied to the engine; Hypothesis over random verdict multisets, including the empty set)*
2. WHEN the anchors of a claim are presented to the evaluator in any permutation THEN the outcome, the findings (after sorting) and the decisive set SHALL be identical.
3. WHEN a claim has a `GONE` finding and a `DRIFT` finding THEN the outcome SHALL be `GONE`. WHEN it has a `DRIFT` and an `UNRESOLVED` THEN `STALE`. WHEN it has a `REFUTED` and a `DRIFT` THEN `REFUTED`.
4. WHEN a result is built THEN `detail.decisive` SHALL list the findings whose verdict produced the outcome, and SHALL be empty for `VALID`.

### R4. Fail closed

User story: As the person reading a docket, I want one unresolvable anchor to be enough to withhold `VALID`, so that uncertainty is never turned into fact.

Acceptance criteria:

1. WHEN every anchor is `MATCH`, `RESOLVED`, `PASSED` or `CONTEXT` and there is at least one anchor THEN the system SHALL return `VALID`.
2. WHEN at least one anchor is `UNRESOLVED` and none is `GONE`, `REFUTED` or `DRIFT` THEN the system SHALL return `UNVERIFIABLE`. *(property 7, fail closed; generator: repositories with randomly deleted objects, truncated history, removed test nodes, and `external` anchors)*
3. WHEN any git call that supplies a per-anchor fact fails or times out THEN the finding SHALL be `UNRESOLVED`, never `MATCH`. WHEN a session-level git call fails (R7.6) THEN the system SHALL raise and write no row.
4. WHEN an unexpected exception occurs while evaluating one anchor THEN the system SHALL NOT convert it to a verdict. It propagates and no row is written.
5. WHEN the code is searched THEN there SHALL be no path from an exception handler to a `MATCH`, `RESOLVED` or `PASSED` verdict. A test enumerates the `except` blocks in `validity.py` and asserts each re-raises or produces `UNRESOLVED`.

### R5. Scope discipline

User story: As an agent that edited an unrelated file, I want my other claims left alone, so that checks stay specific.

Acceptance criteria:

1. WHEN `rerun_tests` is false and a file that is not the path of any of the claim's anchors changes THEN the outcome SHALL NOT change. *(property 1, scope isolation; random repositories, random anchor sets, random edits)*
2. WHEN `scope_paths` of a claim is altered in a test copy THEN the outcome SHALL NOT change. The engine never reads `scope_paths`.
3. WHEN the head tree is read for a claim THEN the only paths requested SHALL be the claim's anchor paths and the file parts of its test nodes. A test records the `ls-tree` pathspecs and asserts equality with that set.
4. WHEN `rerun_tests` is true THEN a failing test caused by an unanchored file SHALL be reported as `REFUTED`. A deep check is direct evidence about the test, whatever the cause, and property 1 does not apply to it.

### R6. The span-over-blob precedence rule

User story: As an agent that cited a function and its file, I want an edit to a neighbouring function to leave the claim valid, so that the demo shows precision.

Acceptance criteria:

1. WHEN a claim has a `path_blob` and a `symbol_span` on the same normalised path and the blob hash differs but the span hash matches THEN the outcome SHALL be `VALID`. The blob finding SHALL be `CONTEXT` with reason `SPAN_DECIDES`, and both blob hashes SHALL appear in `detail`.
2. WHEN the same claim's cited function changes THEN the outcome SHALL be `STALE` and the decisive finding SHALL be the span.
3. WHEN the same neighbouring edit is applied to a claim with only the `path_blob` THEN the outcome SHALL be `STALE`.
4. WHEN the span cannot be located THEN the outcome SHALL be `UNVERIFIABLE` even if the blob matches.
5. WHEN the blob finding is `GONE`, `UNRESOLVED`, or `MATCH` THEN the precedence step SHALL NOT change it. Only a `DRIFT` on a `path_blob` is demoted.
6. WHEN the demotion runs THEN it SHALL be one step after all findings exist and before ranking. It SHALL match on path equality within the same claim and nothing else.

### R7. Git access

User story: As the operator, I want every git call to be explicit, bounded and decided by exit code, so that nothing depends on message text or on a shell.

Acceptance criteria:

1. WHEN git is invoked THEN the system SHALL pass an argument list with no shell, run it with `-C <repo>`, with environment `LC_ALL=C`, `GIT_OPTIONAL_LOCKS=0`, `GIT_TERMINAL_PROMPT=0`, `GIT_LITERAL_PATHSPECS=1` and `GIT_NO_LAZY_FETCH=1`, and with a timeout.
2. WHEN a path from an anchor is passed to git THEN it SHALL follow `--`, and every revision argument SHALL be a full hexadecimal hash produced by an earlier call.
3. WHEN a decision is made from a git result THEN it SHALL use the exit code and standard output only. Standard error SHALL be captured, truncated to 500 characters, and used only in error messages and the `git_error` field of a finding.
4. WHEN a missing path and a missing commit must be told apart THEN the system SHALL establish the commit first (`rev-parse --verify --quiet HEAD^{commit}` for the head; `cat-file --batch-check` for recorded objects and commits) and SHALL read path presence from `ls-tree`, where exit 0 with no entry means absent and a non-zero exit means the tree is unreadable. It SHALL NOT infer either from an error string.
5. WHEN the head hash is resolved THEN every later command in the session SHALL use that hash, and `head_at_check` SHALL equal it, even if `HEAD` moves while the session runs.
6. WHEN `HEAD` cannot be resolved (no commits), `--is-shallow-repository` fails, a batch process exits non-zero, or git is missing or older than the minimum version THEN the system SHALL raise `GitUnavailable` or `GitError` and write no row.
7. WHEN `ls-tree` exits non-zero for a chunk of paths THEN the system SHALL retry each path of that chunk alone, and an individual path that still fails SHALL give `UNRESOLVED` with reason `TREE_UNREADABLE`.
8. WHEN the exact argument vectors are asserted in a test with a recording stand-in for the subprocess runner THEN they SHALL equal the set in `design.md` section 6.2, and none SHALL contain the literal string `HEAD` except the one head-resolution call.
9. WHEN a repository has a partial-clone promisor remote THEN no git call made by the engine SHALL contact a remote; where the installed git does not honour `GIT_NO_LAZY_FETCH`, this is a stated failure mode and not a tested guarantee.

### R8. Shallow and pruned repositories

User story: As an operator running in a CI clone, I want claims whose evidence cannot be resolved to say so, and claims that never needed history to be checked normally.

Acceptance criteria:

1. WHEN the repository is shallow and a claim has a `path_blob` or `symbol_span` anchor THEN each such anchor SHALL be `UNRESOLVED` with reason `SHALLOW`, and the outcome SHALL NOT be `VALID`. *(property 7, fail closed)*
2. WHEN the repository is shallow and every anchor of a claim is a `test_node` THEN the system SHALL evaluate the claim normally and SHALL NOT report `SHALLOW` for any anchor.
3. WHEN the repository is shallow and a claim mixes a `test_node` with a `path_blob` THEN the `test_node` finding SHALL be evaluated normally and the `path_blob` finding SHALL be `UNRESOLVED`.
4. WHEN a recorded blob object has been removed from the object store while the tree still names it THEN the outcome SHALL NOT be `VALID`, including when the current hash equals the recorded hash. *(acceptance 8)*
5. WHEN the recorded blob is pruned and the file has also changed THEN the finding SHALL be `UNRESOLVED` (`RECORDED_OBJECT_MISSING`) and not `DRIFT`.
6. WHEN the shallow state is asked THEN the system SHALL read it with `git rev-parse --is-shallow-repository` and SHALL NOT run `git fsck`, `git gc`, `git count-objects` or any repository-wide scan.

### R9. First-drift query

User story: As the Evidence Inspector, I want the commit where the evidence first changed after the claim was recorded (the file for a `path_blob`, the cited symbol for a `symbol_span`), so that the drift line is true.

Acceptance criteria:

1. WHEN a `DRIFT` finding needs its first change THEN the system SHALL take its candidate commits from `git rev-list --reverse <recorded_commit>..<head> -- <path>` read oldest first. For a `path_blob` the first candidate is the first change. It SHALL NOT add `-n`, `--max-count`, `--first-parent`, `--full-history`, `--follow` or `--topo-order`.
2. WHEN the output is read THEN the system SHALL read the whole output before taking the first line, because `--reverse` is applied after traversal.
3. WHEN the generated history H1 is checked THEN the returned commit SHALL equal the earliest commit after the recorded commit that touched the path, and its recorded commit date SHALL equal the known date. A second path touched later, and a commit touching other files between them, SHALL NOT change the result.
4. WHEN the recorded commit is not present in the object store THEN `first_change` SHALL be unavailable with reason `RECORDED_COMMIT_MISSING` and the finding SHALL still be `DRIFT`.
5. WHEN the range yields no commit THEN `first_change` SHALL be unavailable with reason `NO_COMMIT_IN_RANGE` and the finding SHALL still be `DRIFT`.
6. WHEN the recorded commit is not an ancestor of the head (`git merge-base --is-ancestor`, exit 1) THEN `detail` SHALL carry `recorded_is_ancestor: false`. The outcome is unaffected.
7. WHEN several drifted anchors share a recorded commit and a path THEN the system SHALL run one `rev-list` for the pair per session.
8. WHEN the commit date and subject are read THEN the system SHALL use one `git log --no-walk=unsorted` call for all first-change commits of the session, and SHALL store the date as `YYYY-MM-DDTHH:MM:SS.mmmZ` in UTC, the subject truncated to 200 characters.
9. WHEN a `symbol_span` finding is `DRIFT` THEN its first change SHALL be the oldest candidate commit at which the located span's hash differs from the recorded `span_sha`, and SHALL NOT be a candidate that touched the file while the span held. A span that cannot be located at a candidate counts as differing. This follows from the precedence rule (R6): a neighbour edit is not drift, so it cannot be the first drift either. *(regression: `tests/test_vd_span_drift.py`, a terminal session against a live repository: a neighbour edit stays `VALID`, the later span edit goes `STALE` and names the span commit)*
10. WHEN a `symbol_span` has exactly one candidate THEN the system SHALL name it without reading a blob: the path did not change again, so that commit holds the HEAD content, whose span already differs. WHEN it has more than one THEN the system SHALL read every candidate's blob in one `cat-file --batch` (A12) and walk them oldest first.
11. WHEN no candidate's span differs from the recorded one THEN `first_change` SHALL be unavailable with reason `NO_COMMIT_IN_RANGE`, and the finding SHALL still be `DRIFT`.
12. WHEN a span changes, reverts, and changes again THEN the first change SHALL be the first of those changes.

### R10. Symbol locator

User story: As the validity engine, I want a small deterministic locator that hashes a named function, so that a claim about one function survives edits to another.

Acceptance criteria:

1. WHEN `locate(source, language, symbol)` is called THEN it SHALL return a `Located(start, end, sha)` or a reason code, use only the standard library, and contain no call to a model, a random source or a clock.
2. WHEN the language is Python THEN the landmark SHALL be a line matching optional `async`, then `def` or `class`, then the name as a whole identifier. WHEN the language is TypeScript, JavaScript or Go THEN the landmark SHALL use the keyword set in `design.md` section 7.2. WHEN the extension is not recognised THEN the reason SHALL be `UNSUPPORTED_LANGUAGE`.
3. WHEN a Python symbol is dotted (`Outer.name`) THEN the locator SHALL find `class Outer` first, then the first `def` or `class` named `name` whose indentation equals the class body's own indentation, inside that class's block only. It SHALL NOT match a same-named definition outside the block or in a nested function. *(store property V3, class containment)*
4. WHEN the generated history H10 (Click-shaped `testing.py`, with `__init__` defined in four classes before `CliRunner`, signatures formatted over several lines with the closing parenthesis at the `def` indentation) is located for `CliRunner.__init__` THEN the span SHALL be `CliRunner`'s own method, and an edit to `EchoingStdin.__init__` SHALL leave a claim anchored to `CliRunner.__init__` `VALID`, while an edit to `CliRunner.__init__` SHALL make it `STALE`. *(acceptance 10)*
5. WHEN the end of an indentation-delimited block is sought THEN the system SHALL first extend the header until its bracket depth returns to zero, and then end the block at the next non-blank line whose indentation is at or below the landmark's. Trailing blank lines SHALL be excluded from the slice. This corrects a defect in the decided end rule (Disagreement 2).
6. WHEN the symbol is in a brace language THEN the end SHALL be the balanced-brace match starting at the first `{` at or after the landmark line, capped at 400 lines. WHEN there is no balance within the cap THEN the reason SHALL be `CAP_EXCEEDED`.
7. WHEN the slice is normalised THEN the system SHALL strip a leading byte order mark, convert `\r\n` to `\n`, strip trailing space, tab, form feed, vertical tab and carriage return from each line, keep leading indentation, join with `\n` without a trailing newline, encode UTF-8 with `surrogateescape` and hash with SHA-256. *(store property V2, normalisation invariance: CRLF and trailing-whitespace rewrites leave the hash unchanged, an indentation change alters it)*
8. WHEN source bytes are not valid UTF-8 THEN they SHALL be decoded with `surrogateescape` so that the same bytes always give the same hash.
9. WHEN the source is larger than 2 MiB THEN the reason SHALL be `TOO_LARGE`.
10. WHEN the normalisation rules are tested THEN a golden-file test of fixed source and fixed expected hashes SHALL pin them, because a change silently turns every recorded `span_sha` into false drift.
11. WHEN a caller needs the hash at write time THEN `compute_span_sha(repo, commit_sha, path, symbol)` SHALL read the blob at that commit and return the same value the engine would compute for a head equal to that commit, or `None`.
12. WHEN the locator cannot place a symbol THEN the finding SHALL be `UNRESOLVED` (`SYMBOL_NOT_FOUND`), and a `path_blob` on the same path SHALL NOT rescue it (R6.4).

### R11. Test nodes without running anything

User story: As the batch refresh, I want "does this test still exist" answered statically, so that a screen of claims does not trigger a collection per anchor.

Acceptance criteria:

1. WHEN a `test_node` is resolved THEN the system SHALL split it at `::`, read the file part at the head from the tree, and apply the locator's landmark rules to the remaining parts (class names, then the function name with any `[...]` parameter suffix removed). It SHALL NOT start pytest.
2. WHEN the file is absent at the head, or the function is not found THEN the finding SHALL be `UNRESOLVED` with reason `TEST_NOT_FOUND`. *(acceptance 5, deleted test node)*
3. WHEN the file does not end in `.py` THEN the reason SHALL be `UNSUPPORTED_TEST_FRAMEWORK`.
4. WHEN a test node resolves in a shallow clone THEN it SHALL be evaluated normally (R8.2).
5. WHEN a deleted test node is checked with `rerun_tests` true THEN no pytest process SHALL be started and the outcome SHALL be `UNVERIFIABLE`, not `REFUTED`.

### R12. `rerun_tests=True`

User story: As the Re-check job, I want a deep check to run each cited test once and tell a real failure from a broken environment, so that `REFUTED` means what it says.

Acceptance criteria:

1. WHEN a `test_node` resolves and `rerun_tests` is true THEN the system SHALL run exactly one pytest invocation for that node: `<python> -m pytest -p no:cacheprovider -q --junitxml=<temporary file> --rootdir <repo> -- <node>`, working directory the repository root, as a new process group, with a default timeout of 60 seconds.
2. WHEN the invocation exits and the junit report shows at least one `<failure>` THEN the finding SHALL be `REFUTED`.
3. WHEN the report shows no `<failure>`, no `<error>` and at least one passing case THEN the finding SHALL be `PASSED`. Skipped cases alongside a pass do not change that.
4. WHEN pytest exits with 5 (nothing collected), 4 or 2 (collection error, an unimportable module, a usage error; both codes take one label because pytest is unpinned and 9.2.0 uses 4 for a node id in an unimportable module), 3 (internal error), or exits with 1 and the report shows only `<error>` elements (fixture or setup failure), or the report is missing or unparseable, THEN the finding SHALL be `UNRESOLVED` with the reason named in the table in `design.md` section 8.3, and SHALL NOT be `REFUTED`.
5. WHEN the report has no passing case, no `<failure>`, no `<error>` and at least one skipped or expected-to-fail case THEN the finding SHALL be `UNRESOLVED` with reason `TEST_SKIPPED`.
6. WHEN the invocation exceeds the timeout THEN the engine SHALL kill the whole process group, and the finding SHALL be `UNRESOLVED` with reason `TEST_TIMEOUT`.
7. WHEN the interpreter lacks pytest, a plugin required by the repository's configuration is missing, or the test module cannot be imported THEN the finding SHALL be `UNRESOLVED`, never `REFUTED`. The generated test histories H12 include each of these.
8. WHEN the repository has uncommitted changes to tracked files (`git status --porcelain=v1 -z --untracked-files=no --ignore-submodules=all` is non-empty) THEN `rerun_tests=True` SHALL raise `WorktreeDirty` before any pytest process starts, and no row SHALL be written. Pytest runs against the work tree, and a result obtained on uncommitted edits would be recorded against a commit it did not test.
9. WHEN `HEAD` resolves to a different commit after the runs finish THEN the system SHALL raise `HeadMoved` and write no row.
10. WHEN several claims of one session cite the same node THEN the node SHALL be run once and its result shared.
11. WHEN a run has completed or timed out THEN the system SHALL record a `TestRun` with the argument vector, exit code (NULL on timeout), passed and failed counts (NULL if no report), duration, the SHA-256 of the whole captured output (standard output and error merged, streamed from a temporary file), the byte count and a tail excerpt of at most 2,000 characters.
12. WHEN a failing test is checked THEN the outcome SHALL be `REFUTED` and SHALL NOT be `CONTRADICTED`. *(acceptance 5)*
13. WHEN `rerun_tests` is false THEN no process other than git SHALL be started. A test asserts this by recording every subprocess.
14. The reason `rerun_tests` defaults to false SHALL be written in the module docstring: a test run costs seconds where a static check costs milliseconds, executes repository code, depends on the interpreter and plugins, can be flaky, and its result is frozen at the head by the check-identity rule.

### R13. Recovery and idempotence

User story: As an agent that reverted an edit, I want the claim to come back to `VALID`, and a repeated check to change nothing.

Acceptance criteria:

1. WHEN an anchored file is deleted and then restored to its recorded content THEN the check SHALL return `GONE` after the deletion and `VALID` after the restoration. *(property 5, recovery idempotence; history H9)*
2. WHEN the check is run twice more at the restored head THEN the outcome SHALL be `VALID` both times and no further `checks` row SHALL be appended.
3. WHEN a file is changed and then reverted to its recorded content THEN the finding SHALL be `MATCH`, computed from the hash and not from commit history.
4. WHEN a symbol is edited and the edit is reverted THEN the span hash SHALL equal the recorded one and the finding SHALL be `MATCH`.

### R14. Persistence: one check row, owned by the store

User story: As the docket projection, I want the engine to compute and the store to insert, so that the check and the docket refresh commit together.

Acceptance criteria:

1. WHEN `check_claim` finishes computing THEN the system SHALL open one `trace_store.write_txn`, call `insert_check(claim_id, head_at_check=<head>, outcome=<outcome>, detail=<detail json>, reran_tests=<mode>)`, and commit. It SHALL NOT insert into `checks` or `dockets` by any other route.
2. WHEN no write transaction is needed to compute THEN none SHALL be open during any git call, any test run, or any other subprocess. A test asserts `conn.in_transaction` is false at every subprocess call.
3. WHEN a row with the same claim, head and mode already exists at the start of the session THEN the system SHALL return it with `created=False` and SHALL NOT run the evaluation or any test.
4. WHEN two sessions check the same claim at the same head and mode at the same time THEN both SHALL return the same row, exactly one `checks` row SHALL exist, and the loser SHALL write no evidence.
5. WHEN the same claim is checked twice within one second at the same head and mode THEN the second call SHALL return the first row. WHEN the head or the mode differs THEN a second row SHALL be appended.
6. WHEN the returned record's outcome differs from the outcome the session computed THEN the system SHALL return the stored record as the answer and SHALL NOT overwrite it.
7. WHEN `insert_check` creates a row THEN, for each `TestRun` in the detail, the system SHALL call `insert_evidence(claim_id, kind='test_run', cmd=<joined argv>, exit_code, passed, failed, output_digest)` in the same transaction. WHEN `created` is false THEN it SHALL NOT call `insert_evidence`.
8. WHEN `rerun_tests` is false THEN the system SHALL write no evidence row. A deep check that runs no test (no `test_node` anchor resolved) SHALL write none.
9. WHEN the claim's docket state is `QUARANTINED` THEN `check_claim` SHALL return the computed result with `persisted=False` and SHALL NOT call `insert_check` (the store would raise `QuarantinedClaim`). The quarantine decision belongs to `trace_store` (`project_dockets`, applied in `insert_claim`); the engine reads it from `get_docket`.
10. WHEN `validate` (not `check_claim`) is called THEN the system SHALL write nothing.
11. WHEN the store raises `StoreBusy` THEN it SHALL propagate and no row SHALL exist.
12. WHEN `record_claim` calls `checker_for(repo)(conn, claim_id)` THEN exactly one `checks` row (or an existing one) SHALL exist for the claim on return.

### R15. Interruption

User story: As an operator, I want a check killed halfway to leave no trace that looks like a result.

Acceptance criteria:

1. WHEN a check is interrupted (timeout of the caller, `KeyboardInterrupt`, `SystemExit`, a signal) before the write transaction starts THEN the system SHALL have written no `checks`, `evidence`, `dockets` or `ledger_seals` row. *(store property V4, interruption leaves nothing; the test raises `KeyboardInterrupt` from a stand-in subprocess runner at each call index)*
2. WHEN `KeyboardInterrupt` is raised inside the write transaction THEN the transaction SHALL roll back and no row SHALL exist. This requires `write_txn` to roll back on `BaseException` (Question 11).
3. WHEN a child process was started THEN the system SHALL kill its process group in a `finally` block on every exit path, and no child SHALL outlive the call.
4. WHEN a temporary junit file or output file was created THEN it SHALL be removed on every exit path.
5. WHEN the process is killed with `SIGKILL` before commit THEN the next open of the store SHALL show no row from that session.
6. WHEN a check is built THEN there SHALL be no partial form: no row is written until every anchor of that claim has a finding. A reader cannot see a "running" row because none exists.

### R16. Batch validation

User story: As the docket list view, I want one refresh of a whole screen to cost a bounded number of git processes, and the answer for each claim to be the same as if it were checked alone.

Acceptance criteria:

1. WHEN `validate_many(conn, repo, claim_ids, rerun_tests=False)` is called THEN the system SHALL de-duplicate the ids, resolve the head once, ask the shallow state once, and return results sorted by `claim_id`.
2. WHEN the claim ids are passed in any order THEN the outcome and the detail of each claim SHALL be identical. *(store property V1, batch invariance; permutation test)*
3. WHEN `validate_many` result for a claim is compared with `validate` for the same claim, head and mode THEN they SHALL be equal. *(store property V1)*
4. WHEN one screen is refreshed THEN the system SHALL run the git processes in this set only: one head resolution, one shallow query, `ceil(P/200)` `ls-tree` calls over the P distinct paths, one `cat-file --batch-check`, at most one `cat-file --batch`, one `rev-list` per distinct drifted `(recorded_commit, path)`, one `merge-base --is-ancestor` per distinct recorded commit of a drifted anchor, and at most one `git log --no-walk`.
5. WHEN the fixture screen (50 claims, 40 distinct anchored paths, 10 drifted paths, 5 distinct recorded commits) is refreshed THEN the number of git processes SHALL be at most 25, asserted by a recording runner. A separate non-gating benchmark SHALL report wall time, and the stated target is 500 ms on the 2,000-commit fixture.
6. WHEN `check_many` persists a batch THEN it SHALL use one write transaction for the batch, and a failure of any insert SHALL roll back all of them.
7. WHEN a claim in the batch is unknown THEN the system SHALL raise `UnknownClaim` before running git and write nothing.
8. WHEN a claim in a batch is `QUARANTINED` THEN its result SHALL be returned with `persisted=False` and the rest SHALL be unaffected.

### R17. Cost and caching

User story: As the operator on a large repository, I want checks to stay cheap without a cache I have to reason about.

Acceptance criteria:

1. WHEN git answers are reused THEN reuse SHALL be limited to the session. No module-level or on-disk cache of any git result SHALL exist, because the repository can change between two checks. The one process-level memo is the git version string.
2. WHEN a session reads an object's existence THEN it SHALL use `cat-file --batch-check` on the recorded hashes only, never `fsck`, and never an existence check on a hash the session did not need.
3. WHEN the first-drift query runs on a repository of 50,000 commits THEN the benchmark SHALL record wall time per call for a path with 2 changes and a path with 249 changes, with and without a commit-graph, and report it. It does not gate the build.
4. WHEN the Evidence Inspector is slow on a large repository THEN the mitigation SHALL be one git command run once, `git commit-graph write --reachable --changed-paths`, and no cache layer in the engine.
5. WHEN the range `<recorded>..<head>` is short THEN cost SHALL scale with the commits in that range, not with the size of the repository.

### R18. Determinism and dependencies

User story: As a reviewer of the product claim, I want to be able to check mechanically that no model, heuristic or new dependency is in the path.

Acceptance criteria:

1. WHEN `backend/validity.py` is parsed THEN it SHALL import only the standard library and relative imports (`from . import trace_store`). Imports of `random`, `secrets`, `uuid`, `urllib`, `http`, `socket`, `requests` or any model SDK SHALL fail the test.
2. WHEN the same repository state and the same anchors are checked twice THEN the findings and the outcome SHALL be byte-identical once serialised, excluding test-run durations and output excerpts.
3. WHEN the module is imported THEN it SHALL do no I/O.
4. WHEN a clock is read THEN it SHALL be only for timeouts and durations, never for an outcome.
5. WHEN the module is loaded as a path-loaded synthetic package and as an installed package THEN the relative import of `trace_store` SHALL work in both.

---

## Generated histories required

The builder that creates these is deferred to the MCP server spec. Each history is a function of a seed and returns the commit hashes, the dates, and the recorded anchors. Every history is built with local `git` only (no network), `core.autocrlf=false`, no `.gitattributes`, and fixed author and committer dates.

| Id | History | Used by |
| --- | --- | --- |
| H1 | Linear. Commit R records a claim on path P. Then commits touching other files, then commit C1 touching P at a known date, then more other files, then C2 touching P | R9.3, R2.3 |
| H2 | Rename. P is renamed to Q with identical content, then the old path is absent | R2.1 (GONE), failure mode: no rename tracking |
| H3 | Merge. Two branches each touch P and other files, merged without conflict; and a variant where the merge takes one side's P and discards the other's | R9 (documented behaviour), failure mode |
| H4 | Empty file. P holds zero bytes at R. Variants: content added, then emptied again | R13.3, property 4 interaction |
| H5 | Binary and non-UTF8. P holds bytes with NUL and invalid UTF-8; and a Python file with a non-UTF8 comment above the cited function | R8, R10.7 to R10.8 |
| H6 | Pruned object. Loose blob for P removed from `.git/objects` while the tree names it (current equals recorded); and a variant where P changed and the recorded blob, now unreferenced, was removed | R2.2, R8.4, R8.5 |
| H7 | Shallow clone. `git clone --depth 1 file://<H1>`, and a deeper clone for comparison | R8.1 to R8.3 |
| H8 | Fifty thousand commits, built by `git fast-import`. A path touched twice and a path touched 249 times; recorded commit is the root | R17.3 |
| H9 | Delete and restore. P deleted in one commit, restored with the recorded content in the next | R13.1 to R13.2 |
| H10 | Click-shaped `src/click/testing.py`. Four classes defining `__init__` before `CliRunner`, black-style signatures (the closing parenthesis at the `def` indentation), then edits to `EchoingStdin.__init__` and, separately, to `CliRunner.__init__` | R10.4 |
| H11 | Two functions in one file; claim cites one and also holds the file's blob; an edit to the neighbour; an edit to the cited function | R6 |
| H12 | Test file at the recorded commit with: a passing test, a failing assertion, a deleted test, a syntax error in the module, an import of a missing module, a failing fixture (setup error), a skipped test, a test that sleeps beyond the timeout, a test deselected by repository configuration, and an interpreter without pytest | R11, R12 |
| H13 | Dirty work tree. A tracked file modified and uncommitted; an untracked file only | R12.8 |
| H14 | Formatting. A cited function rewritten with CRLF line endings; with trailing whitespace added; with one indentation level changed | R10.7 |
| H15 | TypeScript file with nested braces, a template literal containing a brace, and a 450-line function | R10.6 |
| H16 | Unborn repository (no commits) | R7.6 |
| H17 | Recorded commit made unreachable and removed from the object store | R9.4 |
| H18 | Path replaced by a directory of the same name; path replaced by a symlink | R2.1 |
| H19 | Rebased history: the recorded commit exists but is not an ancestor of the head | R9.6 |

## Properties

Properties 1, 3, 5 and 7 are numbered as in the property suite (`tests/properties/`). V1 to V5 are local to this spec.

| Property | Statement | Requirements |
| --- | --- | --- |
| 1, scope isolation | Editing a file that is not anchored never changes the outcome (shallow mode) | R5.1 |
| 3, replay determinism | The outcome is a function of the set of findings, and anchor order cannot change it | R3.1, R3.2 |
| 5, recovery idempotence | Restoring recorded content returns `VALID`, and re-checking changes nothing | R13 |
| 7, fail closed | With any unresolvable anchor, the outcome is never `VALID` | R4.2, R8 |
| V1, batch invariance | `validate_many` equals `validate` per claim, in any order | R16.2, R16.3 |
| V2, normalisation invariance | CRLF and trailing-whitespace edits leave a span hash unchanged | R10.7 |
| V3, class containment | A dotted symbol never resolves outside its class block | R10.3 |
| V4, interruption leaves nothing | An interrupt at any point leaves no row | R15.1 |
| V5, detail round trip | Stored detail parses back to findings whose rank equals the stored outcome | R1.4, R1.5 |

## Interface consumed from the trace store

Only these are used. All are promised by `.kiro/specs/trace-store/`.

| Name | Used for |
| --- | --- |
| `get_claim(conn, claim_id)` | `claim_id`, `repo_id`, `commit_sha`; `None` means unknown claim |
| `get_anchors(conn, claim_id)` | anchors ordered by `anchor_id`; fields named as the columns |
| `get_docket(conn, claim_id)` | the `QUARANTINED` test (R14.9) |
| `list_checks(conn, claim_id)` | the identity short-circuit (R14.3); no read by identity exists |
| `write_txn(conn)` and `WriteTx.insert_check(...) -> (CheckRecord, bool)` | the one write |
| `WriteTx.insert_evidence(...)` | `test_run` evidence, only after a created check |
| `UnknownClaim`, `QuarantinedClaim`, `StoreBusy`, `InvalidCheck`, `EvidenceWithoutCheck` | error handling |
| `utc_timestamp` | timestamp format for first-change dates |

Not used: `resolve_head`, `git_blob_sha`, `_run_git`, `record_claim`'s internals, tickets, `rebuild_dockets`.

## Questions

Each has a stated assumption the design proceeds on.

1. Which Python interpreter runs the repository's tests? Assumption: a `python` argument on `validate`, `check_claim` and `checker_for`, defaulting to `sys.executable`. If that interpreter lacks pytest or the repository's dependencies the result is `UNVERIFIABLE`, never `REFUTED`. The caller decides where the argument comes from.
2. Is raising `WorktreeDirty` for a deep check on a dirty work tree right? Assumption: yes, with no row, because pytest reads the work tree and the row would be frozen at a head it did not test. The alternative is to run and label the row.
3. How many `evidence` rows does a deep check write? Assumption: one per pytest invocation, so a claim with two resolving test nodes writes two. The brief says "exactly one" for a claim that runs one test.
4. Does an undotted symbol match a nested definition? Assumption: the first matching line in file order at any indentation, as decided, with the number of landmark matches in the finding so ambiguity is visible. A later same-named definition that moves ahead of it changes the hash and gives `STALE`, which errs conservative.
5. Dotted symbols in TypeScript, JavaScript and Go? Assumption: unsupported in v1; the finding is `UNRESOLVED` (`UNSUPPORTED_SYMBOL`).
6. A `symbol_span` whose file is absent at the head: `UNVERIFIABLE` (decided pseudocode) or `GONE`? Assumption: `UNVERIFIABLE`, reason `FILE_ABSENT`. The file's absence is certain from the tree, so `GONE` would be sound; the decided text says a locator miss degrades.
7. Limits: git calls 10 s, `rev-list` 30 s, test 60 s, source 2 MiB, locator cap 400 lines, detail 64 KiB. Assumption: these defaults, all arguments.
8. Who owns the predicate "the test file changed since the recorded commit"? Assumption: the engine exports `needs_rerun(conn, repo, claim_id)` (one `rev-list -1` per test file) and the Re-check job calls it.
9. Do the trace-store record types expose fields named as the columns (`claim.commit_sha`, `anchor.blob_sha`, `check.reran_tests`)? That spec says "frozen dataclasses" without listing fields. Assumption: yes.
10. Non-pytest test nodes? Assumption: `UNVERIFIABLE`, reason `UNSUPPORTED_TEST_FRAMEWORK`.
11. Must `write_txn` roll back on `BaseException`? The trace-store spec says "on any exception". Assumption: that includes `KeyboardInterrupt`. If it catches `Exception` only, closing the connection still discards an uncommitted transaction, and R15.2 is satisfied at process exit and not before.
12. What type does a read of `checks.detail` return, a JSON string or a dict? Assumption: the engine accepts both.
13. What is the minimum git version? Assumption: 2.30, checked once per process with `git --version`; below it `GitUnavailable`. `GIT_NO_LAZY_FETCH` is honoured from 2.44 and ignored before.
14. Does the engine ever look at refs other than the checked-out `HEAD`? Assumption: no.
15. May `compute_span_sha` be the answer to trace-store Question 13 (who supplies `span_sha` at write)? Assumption: yes, the MCP layer calls it before `record_claim`.

## Disagreements

1. **Blanket shallow degradation of `path_blob` and `symbol_span`.** Comparing the head blob hash with the recorded hash, and hashing a function at the head, read the head tree only. They need no history, so they are sound in a shallow clone: equal is equal, different is different, deleted is deleted. Only the first-drift commit needs history. The decided rule makes every claim in a depth-1 CI clone `UNVERIFIABLE`. I implemented it as decided (R8.1), because acceptance 6 requires it. The cheaper change is to degrade only `first_change` to unavailable.
2. **The decided end rule for indentation languages breaks on formatted code.** "Next line at or below the hit's indentation" ends a block at the `)` of a multi-line signature, because black-style formatting puts the closing parenthesis at the `def`'s indentation. The slice would then be the signature's first lines and a body edit would not change the hash. I added a header step (R10.5) that extends the header to bracket depth zero first. This is a correction inside the locator and keeps the roughly 60-line, no-parser shape.
3. **A claim anchored only to a test node is `VALID` with `rerun_tests` false even when that test's file has changed.** The selector still resolves, so the finding is `RESOLVED`. An edited test body can assert the opposite and the claim stays `VALID` until a deep check runs. That is uncertainty reported as fact, which the brief rules out. I implemented it as decided. A fail-closed alternative: `UNRESOLVED` with reason `TEST_CHANGED_NOT_RERUN` when the test file differs from the recorded commit (`needs_rerun` already computes it, one `rev-list -1`).
4. **The check-identity rule freezes answers that are not facts about the repository.** Identity is claim, head and mode. At one head the engine can produce `UNVERIFIABLE` because the clone was shallow, an object was pruned, pytest timed out, or an interpreter lacked pytest. Fetching the missing history or fixing the interpreter does not move `HEAD`, so a repeat returns the old row. This is trace-store Disagreement 2, restated here with the engine's cases. I implemented it as decided and did not patch that spec. Excluding `UNVERIFIABLE` from identity would remove it.
5. **The decided pseudocode returns `VALID` for a claim with no anchors.** An empty loop falls through. R2.10 returns `UNVERIFIABLE` with reason `NO_ANCHORS`. Such a claim is normally `QUARANTINED` and never checked, so this guards only the unchecked path.
