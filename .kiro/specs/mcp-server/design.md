# MCP server: design
Companion to [requirements.md](requirements.md). Section numbers are cited by the tests and the journal.

## 1. Layout
| File | Owns |
| --- | --- |
| `mcp/server.py` | transport, handshake, one function `handle` per message, `serve` over two streams |
| `mcp/tools.py` | `Context`, the five bodies, `call_tool` |
| `mcp/schemas.py` | the five tool descriptors, `validate`, `ArgError` |
| `mcp/__init__.py` | empty. It makes `mcp` a regular package, so a PyPI `mcp` distribution on the path cannot shadow it. |

`handle` takes a decoded message and returns a reply or `None`, and `serve` takes two streams, so tests drive both without a process. One process test covers the real framing.

## 2. The function behind each tool
Every tool reaches engine code through the calls below and nothing else.

| Tool | Function | Spec |
| --- | --- | --- |
| `record_claim` | `trace_store.record_claim(conn, repo, ClaimInput, checker=validity.checker_for(repo))`. Before it, `validity.compute_span_sha` for each `symbol_span`. | trace-store R5, validity R14 |
| `recall_claims` | `recall.recall_claims(conn, repo, repo_id, query, scope_paths, limit)` | recall-policy R1, R5 |
| `validate_claim` | `validity.check_claim(conn, repo, claim_id, rerun_tests)`, then `trace_store.get_docket` | validity R5, R14 |
| `supersede_claim` | `trace_store.get_claim`, `get_docket`, and `rebuild_dockets` only when the docket disagrees | section 4 |
| `get_obligations` | `trace_store.list_dockets`, `get_anchors`, `list_checks`, `claim_group`, `recall.check_scope`, `recall.scope_passes` | section 5 |

Two tools had no single engine function behind them, `supersede_claim` and `get_obligations`. Both are defined by this spec and are compositions of read functions plus, for one branch, `rebuild_dockets`. Neither needed a change to trace-store.

`repo_id` is `os.path.realpath(repo)`, the value `scripts/ossuary_cli.py` and the engine acceptance script already use, so a claim recorded in a terminal and one recorded through the server share a repository. `author_agent` is the constant `mcp`.

## 3. Transport
Newline-delimited JSON-RPC over stdio, standard library only. `main` takes the real stdout, rebinds `sys.stdout` to stderr, and passes the real stream to `serve`. The reply line is `json.dumps(..., separators=(",", ":"))`, which never contains a raw newline.

Tool results are one `text` content item holding `json.dumps(value, sort_keys=True, separators=(",", ":"))`. Sorted keys make the text a function of the store and the call, and the compact form keeps the agent's context small. No timestamp is added to the prose; the only clock values are `as_of` and `checked_at` copied from stored rows.

**Protocol version (question 3).** The server echoes a client's version when it is one of `2024-11-05`, `2025-03-26`, `2025-06-18`, and answers `2025-06-18` otherwise. Echoing is safe here because the surface used is the same in all three: `initialize`, `ping`, `tools/list`, `tools/call`, text content and `isError`. A version added later with a different surface is not echoed, because it is not in the list. What the chat client sends is not observed: KiroCrew 0.13.0's own discovery probe offers `2025-06-18` (`kiro_crew/mcp_discovery_probe_state.py:32`), and that is the only version string read so far. The chat client is the first live check.

## 4. `supersede_claim`
The append-only triggers abort `UPDATE` and `DELETE` on `claims` (schema-discipline rule 1), so a supersession cannot be written after the claim exists. `supersedes` is set at insert by `record_claim` (schema-discipline rule 5), and the projection then reads the old claim as `SUPERSEDED`. A rewritable supersession would be a rewritable evidence chain, and the chain is the product, so this tool writes no relation.

It asserts the relation and makes the cache agree:
1. Both ids must exist. Either unknown is an error naming the id.
2. `new.supersedes` must equal `old_claim_id`. If `old.supersedes` equals `new_claim_id`, the error says the link points the other way. Otherwise it says to record the newer claim with `supersedes` set. No row changes on any error.
3. If the old claim's docket reads `SUPERSEDED`, return `{ok: true}` and write nothing. `record_claim` refreshes the predecessor's docket at insert (`_refresh` in `trace_store.py`), so this is the normal path.
4. If it reads anything else, call `rebuild_dockets`, which rewrites the `dockets` cache from `claims` and `checks` (schema-discipline rule 2: `dockets` is rebuilt, never edited by hand). If the old docket still does not read `SUPERSEDED`, the error says which state outranks it. That happens when the old claim is `QUARANTINED`.

`test_supersede_repairs_a_docket_that_disagrees_with_the_link` forces step 4 by editing `dockets` directly, which is allowed because `dockets` is the one mutable table. The edit exists only in that test.

## 5. `get_obligations`
An obligation is what a caller must settle before it calls a task done. The tool is a projection over the docket and runs no check.

- **Selection.** `list_dockets(conn, repo_id, states)` with the five states that can carry an obligation. `QUARANTINED` is held out of retrieval and `SUPERSEDED` is closed by a newer claim, so both are absent, and `VALID` imposes nothing.
- **Order.** `CONTRADICTED`, `GONE`, `REFUTED`, `STALE`, `UNVERIFIABLE`, then `claim_id`. These are the five obligation states in the projection order of dossier section 3.2 and recall-policy R4.7 (`QUARANTINED` > `SUPERSEDED` > `CONTRADICTED` > `GONE` > `REFUTED` > `STALE` > `UNVERIFIABLE` > `VALID`).
- **`blocks`.** Built from the anchors: file for `path_blob` and `symbol_span`, node string for `test_node`, key for `config_key`, nothing for `external`. Duplicates are dropped and anchor order is kept.
- **`obligation`.** One sentence per state. It names the culprit from the speaking check's detail when the detail parses (the drifted path, the failing node, the unresolved anchor, the missing path) and falls back to the anchors' `blocks` otherwise. For `CONTRADICTED` it names the other claims of the group whose docket is `CONTRADICTED`.
- **Scope.** With `scope_paths`, an entry appears when one of its anchor files equals a requested path or sits under or over it, using `recall.scope_passes`. `scope_paths` on the claim is not used, because an anchor is what the claim is about.

## 6. Anchors on the way in
The tool takes `{kind, ...}` objects whose field names are those of `trace_store.AnchorInput`: `path`, `symbol`, `test_node`, `value`. A `symbol_span` needs a span hash that an agent cannot supply, so `tools._anchor_input` obtains it from `validity.compute_span_sha`, the same call `scripts/ossuary_cli.py` makes. The blob hash of a `path_blob` is captured inside `trace_store.prepare_claim`. The server computes neither.

The tool refuses an empty `anchors` list, although the store would accept it and quarantine the claim. The skill says to give at least one anchor, and a claim with none is a recording mistake that the agent can still fix.

## 7. Registration proof
`scripts/verify_mcp_registration.py` reads the `ossuary:ossuary` entry from the host's agent config, spawns the recorded command from `/tmp` with its recorded `env`, sends `initialize`, `notifications/initialized`, `tools/list` and optionally one `get_obligations`, and reads every stdout line as JSON. It cannot import the gateway, so the comparison with `registered_app_mcp_servers()` stays a manual step in a live check.

**Question 1, the read-back.** In KiroCrew 0.13.0 the host writes the entry as `{app_name}:{server_name}` (`kiro_crew/apps/bridges_mcp.py:1023`) and `registered_app_mcp_servers()` is defined at line 1104 of the same file. Neither has run against this app, because no manifest exists. The script run against the real `~/.kiro/agents/kirocrew.json` is expected to report that no registration exists, and the journal records its output.

**Question 4, names and collisions.** The only observed form is from the 2026-11-19 probe, recorded in the build notes: `@kc5-probe:kc5/probe_alpha`, which is `@<app>:<server>/<tool>`. An agent therefore sees `@ossuary:ossuary/recall_claims`, and a second server exposing the same tool name would carry its own prefix. The agent files in `agents/` use this form, and the first chat after enable settles it.

## 8. Limits and measured numbers
- **Uncommitted edits.** `get_obligations` reports the docket of the last check, and checks read `HEAD`. An agent that has edited a file and not committed sees no new obligation for it. This follows validity R12.8 and is the main limit on "settle each entry before done".
- **A stale docket.** A claim that is `VALID` at an old head and has drifted since is not listed until something checks it. `recall_claims` checks the claims it matches. `get_obligations` does not, by contract.
- **Cost.** One run each on the H1 repository (five commits), this machine: `record_claim` 84 and 74 ms, `recall_claims` 12 ms, `validate_claim` 12 ms, `supersede_claim` under 1 ms, `get_obligations` 6 ms. No tool approaches the 2 second budget on that fixture. The 50,000-commit case was timed for `validate_claim`'s first-drift query only: 0.42 s per call, with no commit-graph, one run (`tests/test_repo_builder.py`). `record_claim` and `recall_claims` were not timed on it.
- **Concurrency.** Two processes recorded five claims each at the same moment, one run, and all ten claims and twenty anchors were present. This does not show behaviour under a held lock longer than 5 seconds.
- **Not measured.** Anything on Windows or Linux, any Python other than 3.13 (the test interpreter; the host runs 3.12), any `git` other than the one on this machine.

## 9. Generated histories
`tests/repo_builder.py` builds the six histories the prompt names, plus H1 as the base, using `tests/gitrepo.GitRepo` for commits with fixed dates. H8 uses `git fast-import`: a root commit with 200 files under `pkg/` and two sources, then 49,999 commits of which 249 touch `src/hot.py` and 2 touch `src/target.py`. It built in 5.2 s, one run. `materialise(dest, snapshots)` builds a repository from committed file snapshots. The docstring of `tests/gitrepo.py` now points at `repo_builder.py`.
