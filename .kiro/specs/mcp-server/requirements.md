# MCP server: requirements
Status: implemented in `mcp/`, with tests. The manifest (prompt 5) exists at `app.json`; registration is covered by `scripts/verify_mcp_registration.py`, and the chat acceptance items are not run from this repo.

The server is the only place an agent meets the product. It carries no logic worth hiding: it parses JSON-RPC, validates arguments, calls one engine function and serialises the result. A tool that derived a state, computed a hash of its own, or asked a model anything would fail this spec even with green tests.

This spec assumes the three committed specs and uses only what they promise: [trace-store](../trace-store/requirements.md), [validity-engine](../validity-engine/requirements.md) and [recall-policy](../recall-policy/requirements.md). It owns the two contracts recall-policy deferred, `supersede_claim` and `get_obligations`. The reasoning is in [design.md](design.md). Evidence for each criterion is a test id in `tests/test_mcp_tools.py` unless another path is named.

## Scope
In scope: the stdio transport, the five tools and their argument validation, the two deferred contracts, the registration proof script, and the generated-history builder that spec 2 and spec 3 deferred here.

Out of scope: the manifest and its `mcpServers` entry (prompt 5), the hooks, the routes, the UI, the skill and the agents (prompt 7), and any change to the schema.

## Requirements

### R1. Transport
User story: As the host, I want a server I can spawn from any directory and talk to over a pipe, so that registration needs no wrapper.

1. WHEN the server reads stdin THEN each line SHALL be one JSON-RPC 2.0 message, and each reply SHALL be one line on stdout. There SHALL be no `Content-Length` framing. *(`test_process_started_from_tmp_serves_tools_and_prints_only_json`)*
2. WHEN anything other than a reply is written THEN it SHALL go to stderr, and `sys.stdout` SHALL be rebound to stderr after the real stdout is taken, so a stray `print` cannot reach the stream. *(same test: every stdout line parses as JSON; `mcp/server.py` `main`)*
3. WHEN the server is imported THEN it SHALL import only the standard library and `backend/`. *(`python3 -m py_compile` and the import list of `mcp/*.py`)*
4. WHEN the process is started with any working directory THEN the store SHALL be `<app root>/data/ledger/ossuary.db` and the repository SHALL be `repoPath` in `<app root>/data/config.json`, resolved from `__file__` by `trace_store.data_dir_for`. The `--data-dir` option exists for tests, and the manifest passes no arguments. *(same test, `cwd="/tmp"`)*

### R2. Handshake
1. WHEN `initialize` arrives with a version in `2024-11-05`, `2025-03-26`, `2025-06-18` THEN the reply SHALL carry that version and the `tools` capability. WHEN the version is anything else THEN the reply SHALL carry `2025-06-18`. *(`test_protocol_version_is_echoed_only_when_supported`)*
2. WHEN a message has no `id` THEN it is a notification and SHALL get no reply. WHEN the method is `ping` THEN the reply SHALL be an empty result. WHEN the method is unknown THEN the reply SHALL be a JSON-RPC error with code -32601. *(`test_server_keeps_serving_after_a_bad_request`)*
3. WHEN a line is not JSON THEN the reply SHALL be a -32700 error with a null id, and the next line SHALL be served. *(same test)*

### R3. Surface
1. WHEN `tools/list` is called THEN it SHALL return exactly `record_claim`, `recall_claims`, `validate_claim`, `supersede_claim` and `get_obligations`, each with an input schema that has `additionalProperties: false`, and the required and allowed argument names that `mcp/schemas.py` declares. *(`test_tools_list_is_exactly_five_and_schemas_match_the_table`, `test_schema_module_names_five_tools_in_one_place`)*
2. WHEN `tools/call` names any other tool THEN the reply SHALL be a -32602 error. *(`test_server_keeps_serving_after_a_bad_request`)*

### R4. Validation and errors
User story: As an agent that sent a wrong argument, I want one sentence that says what to send, so that I can fix the call.

1. WHEN an argument is missing, of the wrong type, empty, unknown, or an anchor has an unknown kind or the wrong fields THEN the result SHALL be `{"isError": true}` with one sentence and the store SHALL be unchanged. *(`test_malformed_arguments_are_one_actionable_sentence`, 15 cases)*
2. WHEN any tool fails for any reason THEN the failure SHALL be a result, never an exception through the protocol, and the same sentence SHALL go to stderr with the exception type. The server SHALL serve the next request. *(`test_server_keeps_serving_after_a_bad_request`; stderr line asserted in the `/tmp` test)*
3. WHEN a store lock is not obtained within the store's busy timeout THEN the sentence SHALL say so and ask for a repeat call. The server SHALL NOT retry. *(`mcp/tools.py` `_sentence`; no test, because the timeout is 5 seconds. Not proved.)*

### R5. State
1. WHEN a tool reports a state THEN it SHALL be the `dockets.state` the store or the engine produced. No tool SHALL compute, adjust or default a state. *(`test_record_returns_the_projection_state_and_writes_no_ticket`: the returned state equals `get_docket`)*
2. WHEN `mcp/tools.py` is read THEN the set of state literals it names SHALL be the ones that select or exclude obligations, and none SHALL be returned from a literal. *(inspection; `OBLIGATION_ORDER`, `NO_OBLIGATION`. No mechanical test. Not proved.)*

### R6. `record_claim`
1. WHEN called THEN it SHALL call `trace_store.record_claim` with `validity.checker_for(repo)`, so the claim is written and then checked once at HEAD before the reply. The reply SHALL be exactly `{claim_id, state}`. *(`test_record_returns_the_projection_state_and_writes_no_ticket`)*
2. WHEN an anchor is a `symbol_span` THEN the span hash SHALL come from `validity.compute_span_sha`, and a symbol that cannot be located SHALL be an error naming the symbol and the `path_blob` alternative. The blob hash is captured by `trace_store.prepare_claim`. The server SHALL compute neither hash itself. *(`test_record_an_unlocatable_symbol_is_an_error_that_names_the_fix`)*
3. WHEN a claim is recorded THEN `scope_paths` SHALL be the sorted anchor files (the file part of a `test_node`), so a scoped recall finds it. *(`test_record_sets_retrieval_scope_from_the_anchored_files`)*
4. WHEN `record_claim` succeeds THEN no ticket row SHALL exist for the path, because only `recall_claims` writes one (recall-policy R14). *(`test_record_returns_the_projection_state_and_writes_no_ticket`)*
5. WHEN every anchor is `config_key` or `external` THEN the claim SHALL be written and the state SHALL be `QUARANTINED`, as the store decides. *(`test_record_a_claim_with_only_unresolvable_anchors_is_quarantined`)*
6. WHEN no repository is configured, or `repoPath` is not a git work tree, THEN the tool SHALL return an error whose sentence contains `repoPath` and write nothing. This is a documented deviation from prompt 06, which asked for a written `UNVERIFIABLE` claim with a reason naming the missing setting: `PreparedClaim` requires a full commit hash and this session may not change the store. See Questions 1. *(`test_record_with_no_repository_writes_nothing_and_names_the_setting`, both cases)*

### R7. `recall_claims`
1. WHEN called THEN it SHALL return the envelope `recall.recall_claims` builds, unchanged: `head`, `query`, `current`, `history`, `contradictions`, `completeness`. recall-policy R5 governs. The prompt's table row (a flat list with `claim_text`) is superseded by it. *(`test_recall_serves_a_non_valid_claim_with_state_and_reason_and_never_as_current`)*
2. WHEN a claim is not `VALID` THEN its text SHALL be under `recorded_text` and the key `claim_text` SHALL NOT appear outside `current`. *(same test walks the response)*
3. WHEN a recall serves a `VALID` claim THEN a ticket SHALL exist for its path, written by recall. *(same test, `get_ticket`)*

### R8. `validate_claim`
1. WHEN called THEN it SHALL call `validity.check_claim`, and the reply SHALL be `{state, drift[], checked_at}` with `state` read from the docket after the check. *(`test_validate_reports_drift_and_the_docket_state`)*
2. WHEN `rerun_tests` is false or absent THEN no test SHALL run. WHEN it is true THEN each cited test node SHALL run in exactly one invocation. *(`test_rerun_tests_false_never_runs_a_test_and_true_runs_one_invocation`, a marker file the test appends to)*
3. WHEN the claim id is unknown THEN the result SHALL be an error naming the id. *(`test_validate_unknown_claim_is_an_error`)*

### R9. `supersede_claim`
User story: As an agent that has recorded a correction, I want one call that confirms the old belief is closed, without any way to rewrite a belief.

1. WHEN `new_claim_id` was recorded with `supersedes` equal to `old_claim_id` THEN the call SHALL return `{ok: true}`, and the old claim's docket SHALL read `SUPERSEDED`. *(`test_supersede_needs_the_link_is_idempotent_and_writes_nothing_on_error`)*
2. WHEN the docket already reads `SUPERSEDED` THEN the call SHALL write nothing. A second call SHALL return the same reply and change no row count. *(same test, row counts of six tables)*
3. WHEN the docket disagrees with the stored link THEN the call SHALL call `trace_store.rebuild_dockets`, the only write it ever makes. *(`test_supersede_repairs_a_docket_that_disagrees_with_the_link`)*
4. WHEN the link is absent, points the other way, or either id is unknown THEN the result SHALL be an error naming the fix, and no row SHALL change. *(first test, three error cases and the reverse call)*
5. The tool SHALL NOT write, update or delete any row of `claims`. The link is set at insert by `record_claim`. *(schema-discipline rule 5; the tool contains no write statement)*

### R10. `get_obligations`
1. WHEN called THEN it SHALL return one entry per claim whose docket state is `CONTRADICTED`, `GONE`, `REFUTED`, `STALE` or `UNVERIFIABLE`, and none for `VALID`, `QUARANTINED` or `SUPERSEDED`. *(`test_obligations_exclude_valid_quarantined_superseded_and_order_by_projection_then_id`)*
2. WHEN entries are returned THEN each SHALL have exactly `claim_id`, `obligation`, `state` and `blocks`, ordered by the state order `CONTRADICTED`, `GONE`, `REFUTED`, `STALE`, `UNVERIFIABLE` and then by `claim_id`. Two calls SHALL return identical text. *(same test)*
3. WHEN `scope_paths` is given THEN an entry SHALL appear only if one of its anchor files equals, or is under or over, a requested path. *(same test)*
4. WHEN `blocks` is built THEN it SHALL hold the file of a `path_blob` or `symbol_span`, the node string of a `test_node` and the key of a `config_key`, and nothing for an `external`. *(same test)*
5. The tool SHALL NOT run a check, a test, or any write. *(same test: row counts of claims, anchors, checks, evidence, dockets and tickets are equal before and after)*

### R11. Concurrent writers
1. WHEN two processes each record five claims with two anchors at the same moment THEN all ten claims and twenty anchors SHALL be present, and `verify_integrity` SHALL report `ok`. No lock file SHALL be used. *(`test_two_processes_record_at_once_and_neither_loses_an_anchor`, one run, this machine)*

### R12. Registration proof
1. WHEN `scripts/verify_mcp_registration.py` runs THEN it SHALL print the `ossuary:ossuary` entry, check its command and absolute `.../mcp/server.py` operand, spawn the recorded command from `/tmp`, and require exactly the five tool names. It SHALL exit 1, listing what is missing or extra. *(`tests/test_verify_registration.py`)*
2. WHEN there is no `ossuary:ossuary` entry THEN it SHALL exit 1 and say the registration is gone or the app was never enabled. *(`test_no_entry_says_the_registration_is_gone`)*
3. WHEN the operand is inside the checkout that holds the script THEN it SHALL exit 1 unless `--allow-checkout` is given. *(`test_a_server_inside_this_checkout_is_refused_without_the_flag`)*
4. Acceptance after enable and disable, and the chat checks, are not run here. They need prompt 5.

### R13. Generated histories
1. WHEN `tests/repo_builder.py` is called with a seed THEN it SHALL build H1, H2, H3 (clean and one-sided), H4, H5, H6 (unchanged and changed) and H8 with local git only and fixed dates, and the same seed SHALL give the same commit hashes. *(`tests/test_repo_builder.py::test_same_seed_same_history`)*
2. WHEN the validity engine is run on each history THEN the outcomes validity R2.1, R2.2, R8.4, R8.5, R9.3, R13.3 and R17.3 name SHALL hold. *(`tests/test_repo_builder.py`, 12 tests)*
3. `materialise` SHALL build a repository from committed snapshots, so a fixture is generated from files and no nested `.git` is committed. *(`tests/repo_builder.py`; no test in this task, prompt 13 is its first caller. Not proved.)*

## Questions
1. **A claim with no repository.** The prompt asked for a written `UNVERIFIABLE` claim when no repository is configured. `trace_store.PreparedClaim` needs a full `commit_sha`, so no claim can be written without one. R6.6 returns an error instead. If a claim must be storable without a repository, that is a change to trace-store, which this task may not make.
2. **The state of a claim after an uncommitted edit.** Checks read `HEAD`, so an agent that edits and calls `get_obligations` before committing sees the docket from the last check. Validity R12.8 already says dirty trees are not checked. This is a limit of the contract, stated in design section 8, and the skill's "settle each entry" step covers only what a check has found.
3. **`record_claim` reply.** Resolved. The reply stays `{claim_id, state}`, and the skill sentence that promised a reason was corrected to send the agent to `recall_claims` for it (journal, T06).

## Disagreements
1. The prompt's table gives `recall_claims` a flat list with `claim_text`. recall-policy R5 forbids `claim_text` outside `current`. This server follows R5, as the owner ruled on 2026-11-21.
