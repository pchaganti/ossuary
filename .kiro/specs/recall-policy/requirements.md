# Recall policy: requirements

Status: implemented November 22. The code, the tests and the migrations exist; this file is the record, not the plan.

`recall_claims` answers "what do we know about this?" with claims and their states, never with bare facts. This spec covers the tool's matching, freshness, ranking, response envelope and limits, the docket states it may serve as current, how contradictions are shown, and the recall ticket the `PreToolUse` gate reads. It lives in `backend/recall.py`.

The response envelope is the boundary. The gate is a nudge with teeth: it makes an agent call `recall_claims` before editing, and what the agent then reads is shaped so that a rotted belief cannot be mistaken for a current one.

This spec assumes `backend/trace_store.py` (`.kiro/specs/trace-store/`) and `backend/validity.py` (`.kiro/specs/validity-engine/`) and uses only what they promise. The consumed interface is listed at the end. No question here is blocking under the stated rule: the envelope can be enforced without changing the `trace_store` schema. Two defects in the earlier specs affect freshness, not the envelope, and are written up under "Defects found in earlier specs".

## Scope

In scope: query matching over claims, ranking within a response, the response envelope and its buckets, state gating, contradiction surfacing, the `as_of` and freshness rules, `limit` semantics, the recall ticket writes, and the pure gate decision with its deny message.

Out of scope. Each item belongs to another spec or phase, and no requirement below depends on it:

- The schema and its migrations, the docket projection and `CONTRADICTED` computation (`project_dockets`), and the check-identity rule. Spec 1, `trace-store`. Recall reads dockets and never computes or writes a docket state.
- `validate()`, the five check outcomes, and every git command used to decide them. Spec 2, `validity-engine`. Recall calls `check_many` and never passes `rerun_tests=True`.
- The hook's implementation, which tool calls and paths it gates, and its exit codes beyond the contract in R14 to R16.
- The MCP transport and tool registration. `get_obligations` (its blocking semantics depend on `validate_claim`) and `supersede_claim` (it writes a claim) are in the MCP server spec. Recall writes no claim and never sets `SUPERSEDED`.
- The React UI.
- Any model call at query time.

## Deferred

- A trigram `fts5` index for substring matching at large scale (R2.9, design section 5.4).
- A search function in `trace_store` so recall does not issue its own `SELECT`s (Question 13).
- Garbage collection of tickets. A ticket is one row per path hash and is overwritten, so the table is bounded by the number of distinct paths.
- Which paths the gate applies to (Disagreement 2, Question 8).
- A limit on the size of a pathological contradiction group (design section 11).

## Glossary

- **Head**: the commit hash `HEAD` resolved to once at the start of a recall.
- **Candidate**: a claim that matches the query and the scope filter, is not `QUARANTINED`, and is among the first B in text order (B is the candidate bound, 50).
- **Pulled-in claim**: a claim added to the response because a candidate needs it: a member of a candidate's contradiction group, or a direct successor of a `SUPERSEDED` candidate.
- **Served**: included in a bucket of the response.
- **Current field**: a response field documented as the claim's present belief. Only `claim_text` inside `current` is one.
- **Unit**: one entry of `current`, one entry of `history`, or one contradiction group. `limit` counts units.

---

## Requirements

### R1. Tool contract

User story: As an agent, I want one call that takes a query and returns what the ledger knows with states, so that I never need a second call to learn whether a belief is safe.

Acceptance criteria:

1. WHEN `recall_claims(query, scope_paths=None, limit=None)` is called THEN the system SHALL return one JSON-serialisable object (the envelope, R5) and SHALL write no claim, no anchor, no evidence, and no docket state of its own.
2. WHEN `query` yields no search term (R2.1) THEN the system SHALL raise `InvalidQuery`. It SHALL NOT treat an empty query as "match everything".
3. WHEN `limit` is absent THEN it SHALL be 10. WHEN `limit` is not an integer from 1 to 50 THEN the system SHALL raise `InvalidQuery`.
4. WHEN `scope_paths` is given THEN each entry SHALL pass `trace_store.normalize_repo_path`, and a rejected entry SHALL raise `InvalidQuery` naming it. At most 20 entries are accepted.
5. WHEN the Python API is called THEN it SHALL take `repo_id`, `repo`, and `conn` from its caller. They are not tool parameters (Question 1).
6. WHEN recall runs THEN no `SUPERSEDED` state SHALL be created by it. A `SUPERSEDED` docket exists only because a claim with `supersedes` was written elsewhere.
7. WHEN `backend/recall.py` is parsed THEN it SHALL import only the standard library and relative imports (`from . import trace_store, validity`), SHALL NOT import `random`, `secrets`, `uuid`, `urllib`, `http`, `socket` or any model SDK, and SHALL make no network call. A static test asserts this.

### R2. Matching

User story: As an agent, I want a loose natural query such as `payments service` to find a claim whose anchor is `src/payments/service.py`, so that I do not have to guess the exact identifier.

Acceptance criteria:

1. WHEN a query is tokenised THEN the system SHALL split it at every non-`[A-Za-z0-9]` character and at lowercase-to-uppercase and letter-digit boundaries, lowercase it with ASCII folding only, drop terms shorter than 2 characters and terms in the fixed stop list (design section 5.1), remove duplicates keeping first occurrence, and keep the first 8. Non-ASCII characters are separators.
2. WHEN a term is tested against a claim THEN it SHALL match if it is a substring of the ASCII-lowercased value of any of: `subject`, `object`, `predicate`, `scope_paths` (the JSON text), or of any of the claim's anchors' `path`, `symbol` or `test_node`.
3. WHEN a claim matches at least one term and, if a scope filter was given, passes it THEN it SHALL be a match. A query is therefore an OR over terms, and ranking (R10) decides what rises to the top.
4. WHEN the query is `payments service` and a claim has an anchor with path `src/payments/service.py` THEN the system SHALL match it, and SHALL also match a claim with subject `PaymentService.provider` for the query `PaymentService`.
5. WHEN `scope_paths` is given THEN a claim SHALL pass if any of its stored `scope_paths` entries equals a requested path, or one is a directory prefix of the other (`a == b`, `a.startswith(b + "/")` or `b.startswith(a + "/")`). A claim with an empty `scope_paths` SHALL NOT pass a scope filter. Scope never affects validity and is never read as an anchor.
6. WHEN matching is run THEN `QUARANTINED` claims SHALL be excluded from candidates and counted (R8).
7. WHEN the SQL prefilter and the in-memory reference matcher are run on the same random corpus and query THEN they SHALL return the same set of claim ids. *(recall property RP1, matching equivalence)*
8. WHEN the same store and query are matched twice THEN the candidate list SHALL be identical in content and order. *(acceptance 8; RP2)*
9. WHEN `fts5` is absent, present, or never checked THEN the behaviour SHALL be the same, because recall does not use `fts5`. The availability check is reported by a test and gates nothing (design section 5.4).

### R3. Freshness

User story: As an agent, I want every state I am shown to have been decided at the commit I am working on, so that I never read last week's verdict as today's.

Acceptance criteria:

1. WHEN a recall starts THEN the system SHALL resolve the head once with `trace_store.resolve_head(repo)`. WHEN it cannot (no commit, git missing) THEN the system SHALL raise `ValidationUnavailable` and return nothing.
2. WHEN candidates are chosen THEN the system SHALL take at most 50 (`CANDIDATE_BOUND`), in text order (R10.1), after removing `QUARANTINED` claims.
3. WHEN a candidate's stored docket state is not `QUARANTINED` or `SUPERSEDED` THEN the system SHALL require a check made at the head. The lifecycle states do not depend on the head and need no check.
4. WHEN a candidate has a claim group (same `repo_id`, `subject` and `predicate` as another claim) THEN the system SHALL add the whole group as pulled-in claims, and treat each non-lifecycle member by R3.3. Contradiction is decided by the group, so a stale partner would make the pair state wrong.
5. WHEN a candidate is `SUPERSEDED` THEN the system SHALL pull in its direct successors (claims whose `supersedes` is the candidate) and treat them by R3.3. A successor inherits the candidate's text score for ranking if that score is higher than its own.
6. WHEN a claim has one or more checks with `head_at_check` equal to the head THEN the system SHALL reuse the deepest of them (a check with `reran_tests` 1 if any exists, else the latest plain one) and SHALL NOT call the validity engine for that claim.
7. WHEN a claim has no check at the head THEN the system SHALL call `validity.check_many(conn, repo, ids, rerun_tests=False)` once for all such claims before any ranking. The engine writes each check and its docket refresh in one transaction.
8. WHEN `check_many` raises THEN the system SHALL retry each claim on its own, and a claim that still raises SHALL appear in `completeness.unvalidated` with the exception class and SHALL NOT appear in a bucket. WHEN the failure is `GitUnavailable` for the head itself THEN R3.1 applies.
9. WHEN, after validation, a non-lifecycle claim's docket does not reference a check at the head THEN the system SHALL treat it as unvalidated with error `DOCKET_NOT_AT_HEAD` (Defects found in earlier specs, item 1) and SHALL NOT serve it. If any member of a contradiction group is in that position THEN every member of the group SHALL be treated so.
10. WHEN a claim's check fails to be `VALID` (the outcome is `STALE`, `REFUTED`, `GONE` or `UNVERIFIABLE`) THEN the system SHALL still serve it with its state (R9).
11. WHEN states are read for the response THEN all reads SHALL happen inside one read transaction, so every docket and check in the response comes from one snapshot. No write transaction is open during any git call or test run, and recall holds none across `check_many`.
12. WHEN every non-lifecycle claim in the response already has a check at the head and none carries a `test_node` anchor THEN the recall SHALL start exactly one process, the head resolution. A test records the subprocesses. Only a claim with a `test_node` anchor whose deepest check at the head is plain and `VALID` adds one `rev-list -1` per test file (R3.15); a claim with no test anchor adds none. The one process is the head resolution of R3.1.
13. WHEN the generated history H9 (a file deleted, then restored) is recalled at each commit THEN the state SHALL follow the head: `VALID`, `GONE`, `VALID`.
14. WHEN a claim's docket references a plain check at the head while a deep check exists at the same head THEN the system SHALL treat it as unvalidated with error `DOCKET_NOT_DEEPEST` and SHALL NOT serve it. Since trace-store R10.13 the projection never writes such a row; this guards rows written before `rebuild_dockets` ran. *(`tests/test_rc_reuse.py`; defect 2)*
15. WHEN the deepest check at the head is plain, says `VALID`, and a `test_node` anchor's file changed between the recorded commit and the head (`validity.needs_rerun`) THEN that check SHALL NOT satisfy recall: the claim SHALL be unvalidated with error `TEST_CHANGED_NOT_RERUN`, SHALL NOT be served in any bucket, and SHALL get no ticket. WHEN the deepest plain check says `STALE`, `GONE` or `UNVERIFIABLE` THEN the claim SHALL be served from it as history with its reason and drift commit (R9): those outcomes come from anchor resolution, which a deep check repeats unchanged, and only a test run can turn `VALID` into `REFUTED`. The gate still denies the write, because the docket is not `VALID`. Recall still never passes `rerun_tests=True`; only a deep check made elsewhere (the Re-check job, `validate_claim` with `rerun_tests`) can vouch for a changed test. WHEN git cannot answer THEN the claim SHALL be treated as changed.

### R4. State gating and buckets

User story: As a reviewer, I want the rule "which states may be served as current" to be a single total table, so that adding a state cannot silently make it current.

Acceptance criteria:

1. WHEN `bucket_of(state)` is evaluated for each of the eight docket states THEN the system SHALL return: `VALID` to `current`; `STALE`, `REFUTED`, `UNVERIFIABLE`, `GONE`, `SUPERSEDED` to `history`; `CONTRADICTED` to `contradictions`; `QUARANTINED` to no bucket.
2. WHEN the set of keys of that table is compared with the eight states accepted by the `dockets` CHECK constraint THEN they SHALL be equal. A test inserts each of the eight and fails on a ninth in the store; a state added later without a table entry fails the test.
3. WHEN a state is not in the table THEN the system SHALL raise `UnmappedState` and serve nothing.
4. WHEN a claim is placed in a bucket THEN its state SHALL be the `dockets.state` read in the response's snapshot. Recall SHALL NOT compute, adjust or default a state.
5. WHEN a claim is `VALID` in the docket THEN it SHALL be placed in `current` only if its latest check was made at the head (R3.9). Otherwise R3.9 applies.
6. WHEN `rebuild_dockets` is run after a recall THEN the dockets SHALL be byte-identical to what they were, and every state served SHALL equal the rebuilt state. *(property 3, replay determinism; property 9, lifecycle precedence; both owned by trace-store, checked here at integration level)*
7. WHEN the projection order `QUARANTINED` > `SUPERSEDED` > `CONTRADICTED` > `GONE` > `REFUTED` > `STALE` > `UNVERIFIABLE` > `VALID` is exercised through recall THEN a claim that is both superseded and stale SHALL be served as `SUPERSEDED`, and one that is contradicted and stale SHALL be served as `STALE`.

### R5. The envelope

User story: As an agent that reads only the keys it likes, I want the response to have no way to hand me a stale belief as a current one, so that ignoring `state` cannot hurt me.

Acceptance criteria:

1. WHEN recall returns THEN the object SHALL have exactly these top-level keys: `head`, `query`, `current`, `history`, `contradictions`, `completeness`. `head` is the 40-hex (or 64-hex) commit hash.
2. WHEN a claim is served in `current` THEN its object SHALL have exactly `claim_id`, `claim_text`, `state` (always `"VALID"`), `reason`, `evidence_summary`, `as_of`.
3. WHEN a claim is served in `history` or as a member of a contradiction group THEN its object SHALL have `claim_id`, `recorded_text`, `state`, `matched`, `reason`, `evidence_summary`, `as_of`, and for `SUPERSEDED` also `superseded_by`. It SHALL NOT have a key named `claim_text`. A contradiction group object SHALL have `group` (`subject`, `predicate`), `state`, `reason` and `claims`.
4. WHEN the response is serialised THEN the key `claim_text` SHALL occur only inside objects that are elements of `current`. A test walks the JSON of every response in the fuzz run and asserts this. *(property 6, envelope contract)*
5. WHEN the text of any claim whose state is not `VALID` (generated with a unique marker string) is searched for in the serialised `current` array THEN it SHALL be absent. *(property 6, envelope contract; fuzzed over random claim sets, states and queries; acceptance 1)*
6. WHEN a `CurrentEntry` is constructed THEN its constructor SHALL be reachable only through `CurrentEntry.admit(served, head)`, which SHALL raise `NotCurrent` unless the state is `VALID` and the check is at `head`. A `HistoryEntry` constructor SHALL raise for a `QUARANTINED` state, and a `ContradictionGroup` constructor SHALL raise for fewer than two members or members with a state other than `CONTRADICTED`.
7. WHEN the response is built THEN a single function (`to_json`) SHALL produce the dictionary, and a static test asserts that the string `"claim_text"` appears once in `backend/recall.py` outside comments and docstrings.
8. WHEN two identical recalls are made against an unchanged store THEN the serialised responses SHALL be byte-identical. The response SHALL contain no wall-clock value other than `as_of` values copied from stored rows, and no value derived from the time of the query. *(acceptance 8; RP2)*
9. WHEN the response carries `reason` THEN it SHALL be an object `{code, summary}`, and `evidence_summary` an object (design section 3.3). Neither SHALL contain claim text, source code, or file contents.

### R6. Superseded claims

User story: As an agent, I want a replaced belief to be shown as replaced and pointed at its replacement.

Acceptance criteria:

1. WHEN a claim has a successor THEN it SHALL be served in `history` with state `SUPERSEDED` and `superseded_by` listing the ids of its direct successors sorted ascending, under any query that matches it. It SHALL NOT be served in `current`. *(property 2, no superseded leakage; acceptance 2)*
2. WHEN a superseded claim and its successor are both `VALID` by their anchors THEN only the successor SHALL be in `current`.
3. WHEN a successor is quarantined THEN the predecessor SHALL still be `SUPERSEDED` and the successor SHALL appear in no bucket (Question 3 in trace-store).
4. WHEN a superseded claim is served THEN its `as_of` SHALL be the earliest `written_at` of its successors and its reason code SHALL be `SUPERSEDED`.
5. WHEN a superseded claim is stale as well THEN the state served SHALL be `SUPERSEDED` (R4.7).

### R7. Contradictions

User story: As an agent, I want two beliefs that cannot both be true shown together, with neither presented as current, so that I adjudicate instead of picking one.

Acceptance criteria:

1. WHEN two or more admissible claims share `repo_id`, `subject` and `predicate` and have at least two distinct `object` values THEN every one of them SHALL be served with state `CONTRADICTED` and none in `current`. The comparison is over the stored columns, as `trace_store.project_dockets` does it, and never over `claim_text` or `recorded_text`. *(property 8, contradiction symmetry; acceptance 3)*
2. WHEN the pair was inserted in either order, or either member is the one matched by the query, or either was checked first THEN the response SHALL contain the same group. The test covers both insertion orders, a query that matches only one member, a query that matches both, and a prior check of one member at an older head.
3. WHEN any member of a contradiction group is served THEN every member whose docket state is `CONTRADICTED` in that group SHALL be served in the same `contradictions` element. A group object SHALL have at least two claims. No response SHALL contain a `CONTRADICTED` claim outside a group object. *(property 6, envelope contract)*
4. WHEN a group is built THEN it SHALL be built from the group's dockets and not from the query's matches, so a member that does not match the query is still included, and it SHALL be marked `matched: false`.
5. WHEN a group would be cut by `limit` THEN it SHALL be omitted as a whole unit and counted in `omitted_by_limit.contradictions`. It SHALL NOT be shortened.
6. WHEN a group's members include one that cannot be validated (R3.8, R3.9) THEN the whole group SHALL be treated as unvalidated.
7. WHEN a claim in the group is `STALE` or otherwise not admissible THEN it SHALL NOT be a member of the group; it is served by its own state in `history`.
8. WHEN a contradicting claim is later superseded or goes stale THEN the remaining claim SHALL be served as `VALID` in `current` on the next recall, without any action by recall.
9. WHEN a claim has an empty `subject`, `predicate` or `object` (which the store's CHECK constraint prevents) THEN recall SHALL list it in `completeness.unvalidated` with error `MALFORMED_TRIPLE`, and SHALL NOT serve it or let it form a group. This is not a blocking question: the store's schema makes the case unrepresentable, so the rule is a guard for out-of-band rows.

### R8. Quarantine

User story: As the operator, I want claims that never had admissible evidence kept out of every response, while the agent can still tell that something was held back.

Acceptance criteria:

1. WHEN a claim's docket state is `QUARANTINED` THEN it SHALL appear in no bucket of any response: not in `current`, `history` or `contradictions`, not as a pulled-in claim, not as a successor. *(acceptance 4)*
2. WHEN the response is serialised THEN no `QUARANTINED` claim's id, text, subject, object or path SHALL appear anywhere in it, including `completeness`.
3. WHEN matching claims were quarantined THEN `completeness.withheld.quarantined` SHALL carry their count and nothing else about them.
4. WHEN a successor of a `SUPERSEDED` claim is `QUARANTINED` THEN `superseded_by` SHALL omit its id.

### R9. The silence rule

User story: As an agent, I want a stale belief delivered as stale, with the reason and the commit where it drifted, so that I do not redo work I could have read.

Acceptance criteria:

1. WHEN a matching claim is `STALE` THEN the system SHALL serve it in `history` with state `STALE`, a `reason.summary` that names the drifted path, the recorded commit and the first-drift commit with its date and subject, and an `evidence_summary.first_change` object. *(acceptance 5; generated history H1)*
2. WHEN the first-drift commit is unavailable THEN the reason SHALL say so with the engine's reason code, and the claim SHALL still be served as `STALE`.
3. WHEN a matching claim is `GONE`, `REFUTED` or `UNVERIFIABLE` THEN the system SHALL serve it with a reason naming the path, the failing test, or the unresolved anchor and its reason code.
4. WHEN a claim has been matched and validated THEN it SHALL be in exactly one of: a bucket, `omitted_by_limit`, `withheld.quarantined`, `unvalidated`, or `not_validated`. No matched claim SHALL be dropped without being counted. *(recall property RP5, completeness accounting)*
5. WHEN `limit` or the candidate bound removed any matched claim THEN `completeness.complete` SHALL be `false`.
6. WHEN the highest scoring matches are all in `history` THEN the response SHALL serve them, `current` SHALL be empty, and no lower-scoring `VALID` claim SHALL displace them (R11.2).
7. WHEN recall serves a `STALE` claim THEN the response SHALL NOT carry any key from which a caller could read its recorded text as current (R5.3).

### R10. Ranking and determinism

User story: As a caller paginating by raising `limit`, I want the same query on the same store to give the same order every time.

Acceptance criteria:

1. WHEN matches are ordered before the candidate bound THEN the order SHALL be descending text score, then descending `claim_id`. The text score is the sum, over distinct query terms, of the highest field weight at which the term matched (design section 5.2).
2. WHEN units are ordered in the response THEN the key SHALL be: descending unit score, then state rank (`VALID`, `CONTRADICTED`, `REFUTED`, `GONE`, `STALE`, `UNVERIFIABLE`, `SUPERSEDED`), then descending greatest `claim_id` in the unit. A unit's score is the greatest score of its claims.
3. WHEN two claims share a subject and a score THEN the one with the greater `claim_id` (the newer) SHALL come first. The key is a total order over distinct claim ids.
4. WHEN the same query is run twice, or `limit` is raised from n to n+k THEN the first n units SHALL be identical and in the same order. *(recall property RP2, deterministic order; acceptance 8)*
5. WHEN ranking is computed THEN it SHALL use no randomness, no clock, no floating-point value, and no stored statistic that changes when unrelated claims are added. A test appends an unrelated claim and asserts the relative order of the existing results is unchanged.
6. WHEN buckets are listed THEN each SHALL be in the unit order of R10.2.

### R11. `limit` and completeness

User story: As a caller, I want to know what a limit cut off.

Acceptance criteria:

1. WHEN `limit` is n THEN the response SHALL contain at most n units in total across `current`, `history` and `contradictions`, taken from the units in R10.2 order.
2. WHEN units are cut THEN the choice SHALL be made over all validated units together, not per bucket, so a high-scoring `STALE` claim is not displaced by a lower-scoring `VALID` one.
3. WHEN units are cut THEN `completeness.omitted_by_limit` SHALL carry the count of omitted units by bucket, and `completeness.complete` SHALL be `false`.
4. WHEN more than 50 claims match THEN the claims beyond the candidate bound SHALL be reported as `completeness.not_validated` (a count), SHALL NOT be served, and SHALL make `complete` false. They are not served because recall never serves a state it has not checked at the head.
5. WHEN `completeness` is built THEN it SHALL have `complete`, `empty`, `matched`, `pulled_in`, `returned` (units by bucket), `omitted_by_limit` (units by bucket), `not_validated`, `withheld.quarantined`, `unvalidated` (a list of `{claim_id, error}`), and `accounting` (the claim counts of R9.4's categories).
6. WHEN a matched claim is counted THEN it SHALL be in exactly one of the categories of R9.4, so that `matched` equals the sum of the claim counts of those categories. *(RP5)*

### R12. `as_of`

User story: As a reader, I want to tell a verdict reached a moment ago from one reached three weeks ago.

Acceptance criteria:

1. WHEN a claim is served with a check-derived state (`VALID`, `STALE`, `REFUTED`, `UNVERIFIABLE`, `GONE`) THEN `as_of` SHALL be the `checked_at` of the check the docket references.
2. WHEN a claim is served as `SUPERSEDED` THEN `as_of` SHALL be the earliest successor's `written_at`.
3. WHEN a contradiction group is served THEN each member's `as_of` SHALL be the greatest `checked_at` among the group's members' referenced checks, because the relation was decided when the last member's evidence was gathered.
4. WHEN a check at the head was made three weeks ago and the head has not moved THEN the recall SHALL reuse it and `as_of` SHALL show the old time. A test with injected check times asserts it.
5. WHEN `as_of` is produced THEN it SHALL never be the time of the query.
6. WHEN `as_of` is shown THEN it SHALL be in the store's `YYYY-MM-DDTHH:MM:SS.mmmZ` format.

### R13. Empty results

User story: As an agent, I want to know the difference between "the ledger knows nothing about this" and "the ledger holds something back".

Acceptance criteria:

1. WHEN no claim matches THEN the response SHALL have empty `current`, `history` and `contradictions`, `completeness.matched` 0, `completeness.complete` true, and `completeness.empty` equal to `"NO_MATCH"`.
2. WHEN matches exist but every one is `QUARANTINED` THEN the response SHALL have empty buckets, `completeness.withheld.quarantined` greater than 0, `completeness.empty` equal to `"ALL_WITHHELD"`, and `complete` true.
3. WHEN matches exist and every one failed validation THEN `completeness.empty` SHALL be `"NONE_VALIDATED"` and the failures SHALL be listed in `unvalidated`.
4. WHEN anything was served THEN `completeness.empty` SHALL be `null`.
5. WHEN `completeness.empty` is `"NO_MATCH"` and `"ALL_WITHHELD"` THEN the two responses SHALL differ in the response, not only in a log.
6. WHEN the response is empty THEN it SHALL be a normal return, not an exception (R3.1 aside).

### R14. Tickets

User story: As the gate, I want a record that a recall covered a path at a commit, so that I can ask for one before an edit.

Acceptance criteria:

1. WHEN a recall serves at least one claim in `current` THEN the system SHALL write, for each distinct normalised path of the `path_blob` and `symbol_span` anchors of the served `current` claims, one ticket through `WriteTx.upsert_ticket(path_hash(path), claim_id, head, checked_at)`, all in one `write_txn` after the response is built. *(acceptance 6)*
2. WHEN several served `VALID` claims cover one path THEN the ticket SHALL name the first of them in R10.2 order, and `checked_at` SHALL be that claim's `as_of`.
3. WHEN a claim's anchors are only `test_node`, `config_key` or `external` THEN it SHALL produce no ticket.
4. WHEN a recall serves no `VALID` claim covering a path THEN it SHALL write no ticket for that path, and SHALL NOT delete or alter an existing one.
5. WHEN a `VALID` claim is matched but omitted by `limit`, or is not validated THEN it SHALL produce no ticket.
6. WHEN no recall has served a `VALID` claim covering a path at a commit THEN no ticket SHALL exist for that path at that commit. *(recall property RP3, ticket provenance; Hypothesis over random recall sequences and head movements)*
7. WHEN a second recall serves a `VALID` claim covering the same path at the same head THEN the ticket row SHALL be overwritten in place (same path hash, one row), taking the new `claim_id` and `checked_at`. The decision the gate makes SHALL be the same as before, because it depends on the head and the docket and not on which valid claim is named.
8. WHEN a recall at a new head serves a valid claim for the path THEN the same row SHALL be overwritten with the new commit.
9. WHEN a ticket is read THEN there SHALL be no wall-clock expiry. Freshness is the equality of the ticket's commit with the head. A test advances an injected clock by a year and asserts the gate's decision is unchanged.
10. WHEN the ticket write fails (`StoreBusy`) THEN the system SHALL raise and return no response, so a response that says `VALID` is never returned without its ticket.

### R15. The gate decision

User story: As the hook handler, I want one pure function that says whether a path may be edited and gives the sentence to print.

Acceptance criteria:

1. WHEN `gate_decision(conn, repo, path, head)` is called THEN it SHALL normalise `path` with `trace_store.normalize_repo_path`, compute `path_hash`, read the ticket, and return `GateDecision(allow, message)`.
2. WHEN all of the following hold THEN it SHALL allow: a ticket exists; its `commit_sha` equals `head`; the docket of the ticket's claim has state `VALID`; and that docket's referenced check has `head_at_check` equal to the ticket's commit. *(acceptance 6)*
3. WHEN the ticket is missing THEN it SHALL deny.
4. WHEN the ticket's commit is not `head` THEN it SHALL deny, however recent the ticket.
5. WHEN the claim named by the ticket is no longer `VALID` at that commit THEN it SHALL deny. The docket SHALL be re-read from the store on every call, and the decision SHALL NOT rest on the ticket row alone.
6. WHEN `head` is None or empty, `path` is rejected by normalisation, the store raises any exception, or any other exception occurs THEN it SHALL deny. No exception SHALL escape as an allow, and none SHALL escape at all.
7. WHEN it denies THEN the message SHALL be the one in R16, for every cause. The gate does not distinguish causes in its message.
8. WHEN it runs THEN it SHALL write nothing and start no subprocess.
9. WHEN a recall has served a `VALID` claim for a path and then a claim is written at the same head that makes it `CONTRADICTED` THEN the gate SHALL deny, because the docket is re-read.
10. The system SHALL provide `path_is_covered(conn, repo_id, path)`, true when a non-`QUARANTINED` claim has a `path_blob` or `symbol_span` anchor at the path, for the hook to decide whether to call the gate (Disagreement 2). The gate itself does not call it.
11. WHEN the hook times out or crashes THEN the hook SHALL block. This contract belongs to the hook spec and is stated here because the decision function cannot enforce it. The gate is a nudge with teeth: a call the harness has already approved is not stopped by it, and the envelope is what carries the rule.

### R16. The deny message

User story: As an agent that has just been blocked, I want the reason to say what to call and for which file, within the space the Gateway keeps.

Acceptance criteria:

1. WHEN a path of at most 137 UTF-8 bytes is denied THEN the message SHALL be exactly `BLOCKED: no recall for <path> at <commit7> — call recall_claims first`, where the dash is U+2014 and `<commit7>` is the first 7 characters of the head, or the text `unknown` if the head is unavailable. The fixed text SHALL match the quoted string character for character. *(acceptance 7)*
2. WHEN the message is built THEN its length SHALL be at most 200 characters and at most 200 UTF-8 bytes.
3. WHEN the path exceeds 137 UTF-8 bytes THEN the path SHALL be shortened to `...` followed by its longest suffix that fits (134 bytes), cut at a `/` boundary when the file name fits whole and mid-name otherwise, and never inside a multi-byte character. The fixed clauses, the commit and the tool name `recall_claims` SHALL be unchanged.
4. WHEN the message is tested at the boundary THEN the cases SHALL be paths of 137, 138 and 139 UTF-8 bytes, a path of 137 bytes containing multi-byte characters, a path whose file name alone is 140 bytes, and the longest path in the fixture repository (which the builder must make at least 160 characters). Each SHALL give a message within 200 characters and bytes that ends with ` — call recall_claims first` and contains the 7-character commit. *(RP4, message budget)*
5. WHEN the path is shorter than the limit THEN the full path SHALL appear in the message.
6. WHEN a path longer than 137 bytes is denied THEN the path in the message is an elision and the full path cannot be recovered from the message (Disagreement 4).

### R17. Queries, indexes and cost

User story: As the author of the recall path, I want every query to have an index and a stated cost.

Acceptance criteria:

1. WHEN each query RQ1 to RQ8 in `design.md` is run under `EXPLAIN QUERY PLAN` on a migrated store THEN the plan SHALL name the index listed for it and SHALL NOT contain `SCAN` of an indexed table. RQ1 is the one query with a linear filter, and its plan SHALL show a `SEARCH claims USING INDEX idx_claims_repo_claim (repo_id=?)`. Recall adds no index and no table.
2. WHEN recall is run on the fixture screen (50 candidates, 40 distinct paths, 10 drifted, 5 distinct recorded commits) with no check at the head THEN it SHALL start at most 26 git processes: its own head resolution plus the validity engine's batch bound of 25 (which includes the engine's head resolution). A recording runner asserts the count. The scratch simulation of that process set started 22. A non-gating benchmark reports wall time against a target of 500 ms (cold) and 100 ms (warm).
3. WHEN the matching query is run on a store of 5,000 claims and 15,000 anchors THEN a non-gating benchmark SHALL report its time.
4. WHEN recall's SQL is parsed THEN it SHALL contain only `SELECT` statements against `claims`, `anchors` and `dockets`, and writes only through `trace_store` and `validity`. A test asserts it.
5. WHEN recall opens a write transaction THEN it SHALL be only the ticket write, and no git call or test run SHALL occur inside it.

### R18. Failures and typed errors

User story: As the MCP layer, I want a small set of typed errors so that I can render them.

Acceptance criteria:

1. WHEN recall fails it SHALL raise one of `InvalidQuery`, `ValidationUnavailable`, `UnmappedState`, `NotCurrent`, or a `trace_store` error (`StoreBusy`). No other exception class SHALL be defined by recall.
2. WHEN a per-claim failure occurs THEN it SHALL be reported in `completeness.unvalidated` and SHALL NOT fail the call (R3.8).
3. WHEN `StoreBusy` occurs on any read or on the ticket write THEN it SHALL propagate.

---

## Generated histories required

The builder is deferred to the MCP server spec. Histories H1 to H19 are defined in `.kiro/specs/validity-engine/requirements.md`. Recall adds these. Every history uses local git only, with fixed dates.

| Id | History | Used by |
| --- | --- | --- |
| HR1 | State zoo. At one head, one claim in each reachable state: `VALID`, `STALE` (file edited), `GONE` (file deleted), `UNVERIFIABLE` (`external` anchor mixed with an unresolvable `test_node`), `REFUTED` (a deep check row inserted by the test through the store), `SUPERSEDED` (a successor written), `CONTRADICTED` (two admissible claims, same subject and predicate, different objects), `QUARANTINED` (only a `config_key`) | R4, R5, R8 |
| HR2 | Contradicting pair in both insertion orders, with the pair's anchors on unchanged files; and a variant where one member's file was edited after its first check | R7 |
| HR3 | A claim superseded twice (a chain of three), and a claim with two successors | R6 |
| HR4 | 5,000 claims over 16 words of vocabulary, three anchors each, no repository needed | R2.7, R17.3 |
| HR5 | A path of at least 160 characters, a path with multi-byte characters near 137 bytes, and a file name of 140 bytes | R16 |
| HR6 | Branch return: head a, head b, head a again, with a claim checked at a and b | Defects found in earlier specs, item 1; R3.9 |
| HR7 | A claim recorded but never checked (the checker failed) | R3.7 |
| HR8 | A deep check row (`REFUTED`) at the head, then a recall at the same head | Defects found in earlier specs, item 2; R3.6 |

## Properties

Properties 2, 3, 6, 8 and 9 are numbered as in the property suite (`tests/properties/`). RP1 to RP5 are local to this spec.

| Property | Statement | Requirements |
| --- | --- | --- |
| 2, no superseded leakage | A `SUPERSEDED` claim is never `VALID` in a current field, under any query | R6.1 |
| 3, replay determinism | Rebuilding dockets after recall changes nothing | R4.6 |
| 6, envelope contract | No response carries claim text with a non-`VALID` state in a current field; `claim_text` appears only in `current` | R5.4, R5.5, R7.3 |
| 8, contradiction symmetry | Admissible same-group claims with different objects are all `CONTRADICTED` and in one group, in any order | R7.1 to R7.2 |
| 9, lifecycle precedence | `QUARANTINED` and `SUPERSEDED` dominate the check outcome through recall | R4.7 |
| RP1, matching equivalence | The SQL prefilter and the reference matcher agree | R2.7 |
| RP2, deterministic order | Same store and query give identical bytes, and a larger `limit` extends the same prefix | R5.8, R10.4 |
| RP3, ticket provenance | A ticket exists only after a `VALID` recall covering that path at that commit | R14.6 |
| RP4, message budget | The deny message fits 200 characters and bytes and keeps its action clause | R16.4 |
| RP5, completeness accounting | Every matched claim is in exactly one category | R9.4, R11.6 |

## Interface consumed

From `trace_store` (all promised by `.kiro/specs/trace-store/`):

| Name | Used for |
| --- | --- |
| `resolve_head(repo)` | the head (listed in that spec's module layout; see Question 14) |
| `get_docket(conn, claim_id)` | the state of every served claim, and the gate |
| `get_latest_check(conn, claim_id)`, `list_checks(conn, claim_id)` | freshness reuse (R3.6), `reason`, `as_of`, the gate |
| `get_anchors(conn, claim_id)` | evidence summary, ticket paths |
| `get_claim(conn, claim_id)` | claim fields |
| `claim_group(conn, repo_id, subject, predicate)` | group members |
| `get_ticket(conn, path_hash)`, `path_hash(path)` | the gate |
| `normalize_repo_path(repo_root, raw)` | scope paths and the gate path |
| `write_txn(conn)` and `WriteTx.upsert_ticket(path_hash, claim_id, commit_sha, checked_at)` | the ticket write |
| `StoreBusy`, `InvalidAnchorPath` | errors |
| Direct `SELECT` on `claims`, `anchors`, `dockets` (columns named in design section 5) | matching, successors |

From `validity`:

| Name | Used for |
| --- | --- |
| `check_many(conn, repo, claim_ids, rerun_tests=False)` returning `CheckOutcome` items with `record`, `created`, `persisted` | the one validation call |
| `needs_rerun(conn, repo, claim_id, *, runner=None, head=None)` | whether a plain check may vouch for a claim with a test anchor (R3.15) |
| `CheckDetail.from_json(detail, outcome)`, `Outcome`, `Reason`, `AnchorFinding` fields | `reason` and `evidence_summary` |
| `GitUnavailable`, `GitError` | error handling |

Not used: `validate_claim`, `record_claim`, `rebuild_dockets` (tests only), `project_dockets` (tests only), `rerun_tests=True`.

## Defects found in earlier specs

Neither blocks the envelope, which needs no schema change. Both affect whether a state is true at the head, and recall defends against both. I did not patch the other specs.

1. **Returning to an earlier head leaves the docket pointing at a check from another head.** Spec 1 returns the existing row for a repeated identity (claim, head, mode) and picks the latest check by `check_id`. Take heads a, then b, then a again. At the second a the identity row from the first a exists, so no row is appended, and the greatest `check_id` is still the check at b. The docket reflects b while the repository is at a. Recall's defence is R3.9: a claim whose docket check is not at the head is listed as unvalidated (`DOCKET_NOT_AT_HEAD`) and never served. After a branch switch back, most of the ledger would be listed that way until a new commit moves the head. **Accepted as v1 behaviour (decided November 21, 2026).** It fails closed: no stale verdict is served and no ticket is issued, so the gate denies until a new commit moves the head. Pinned by `tests/test_rc_pipeline.py::test_hr6_returning_to_an_earlier_head_is_reported_not_served`. The fix considered and deferred: in `insert_check`, return the existing row only when it is the claim's latest check; otherwise append a new row (trace-store R9.2, validity R14.3).
2. **A shallow check at a head can hide a deep result at the same head.** Identity includes the mode, so after a deep check marks a claim `REFUTED` at head h, a plain check at h appends a new row (mode 0), which has the greatest `check_id`, and the docket reads `VALID` (a test node that resolves but was not rerun). **Fixed in recall's reuse rule (decided November 21, 2026).** Recall reuses the deepest check at the head (R3.6), refuses a docket that points at a plain check above a deep one (R3.14), and refuses a plain check when a cited test file changed since the recorded commit (R3.15). The projection was changed too (trace-store R10.13, R10.14): among checks at one HEAD the deep one speaks, so the docket every reader sees stays `REFUTED`. `rebuild_dockets` heals rows written under the old rule, and R3.14 remains as a guard for such rows; on fresh data it does not fire.

## Questions

Each has a stated assumption the design proceeds on.

1. Where do `repo_id` and `repo` come from for recall? Assumption: the MCP layer passes them (from the app's config), and they are not tool parameters.
2. The decided signature shows a flat list of entries each with `claim_text`. I return an object with buckets and name the text key `recorded_text` outside `current`. Assumption: acceptable (Disagreement 1).
3. An empty or all-stop-word query: error or "match everything in scope"? Assumption: `InvalidQuery`.
4. Does `scope_paths` restrict by the claims' stored `scope_paths` only, or also by anchor paths? Assumption: stored `scope_paths` only, with directory-prefix matching, as the smallest reading. The risk: a claim recorded with a sloppy `scope_paths` is never found by a scoped recall.
5. Defaults: `limit` 10 (maximum 50), candidate bound 50, direct successors pulled in, 8 terms. Assumption: these.
6. Is the count of withheld `QUARANTINED` matches acceptable, given "held out of retrieval entirely"? Assumption: yes, count only, because without it "nothing known" and "something held back" are indistinguishable.
7. Is the Gateway's 200-character limit counted in characters or bytes? Assumption: bytes, because 200 bytes also satisfies 200 characters.
8. Which paths does the gate apply to? Assumption: the hook decides, optionally with `path_is_covered`; the decision function applies the decided rule to any path it is given.
9. Which claim does a ticket name when several valid claims cover a path? Assumption: the first in response order, with that claim's `as_of` as `checked_at`.
10. A claim that cannot be validated: omitted and listed, or served with a made-up state? Assumption: omitted and listed in `completeness.unvalidated`; recall never invents a state.
11. Matching is ASCII-only (non-ASCII letters act as separators). Assumption: acceptable for v1.
12. The exact wording of `reason.summary` and the field set of `evidence_summary` (design section 3.3). Assumption: as written there.
13. May recall issue its own `SELECT`s against the trace-store tables, or should `trace_store` expose a search function? Assumption: its own read-only `SELECT`s, because the store spec has no search and its schema is decided.
14. Does `resolve_head` belong to the `trace_store` public API? It appears in that spec's module layout and not in its function tables. Also `claim_group`'s return type and the record dataclasses' field names are unspecified. Assumption: all exist, with fields named as the columns.
15. Will specs 1 and 2 adopt the fixes in "Defects found in earlier specs"? Assumption: undecided; recall's defences stand either way and become inactive when the fixes land.
16. Is `as_of` for `SUPERSEDED` (earliest successor's `written_at`) and for `CONTRADICTED` (greatest member `checked_at`) the intended meaning of "the time the state was decided"? Assumption: yes.
17. One deny sentence for every cause, as quoted, even when the cause is a stale claim rather than a missing recall. Assumption: yes.

No question is blocking. The claim triple the brief asks about is `NOT NULL` with a `CHECK` that rejects an empty component (trace-store R5.1), so a claim missing a part cannot be written, and R7.9 is only a guard for rows written out of band.

## Disagreements

1. **A flat list cannot make the envelope structural.** With `[{claim_id, claim_text, state, ...}]` every entry has `claim_text` next to `state`, and a caller who reads `claim_text` and skips `state` has opted out. I kept the six fields and moved them into buckets, and named the text `recorded_text` outside `current` (R5). Property 6 is only testable this way.
2. **A ticket only for `VALID` claims means some paths can never be edited.** A path with no claim anchored to it has no ticket to give, so the literal rule blocks every new or unclaimed file. A path whose only claims are `STALE` or `GONE` also cannot get a ticket, because recall serves them but issues none; the agent must write a fresh claim before it may edit the file the stale claim describes. I implemented the decided rule, provided `path_is_covered`, and made the gate decision a pure function of the ticket. A ticket meaning "recall was run for this path at this head" would not deadlock; it would also not need `VALID`. November 22 amendment, after run C task 1 showed the agent stuck twice on a new file: the hook now allows a path with no claim anchored to it (`path_is_covered` is false), because there is nothing to recall. `gate_decision` is unchanged and still strict for covered paths. A path whose only claims are stale still blocks until a fresh claim is recorded and recalled.
3. **`as_of` and `since`.** Trace-store's `dockets.since` is the last check's time for lifecycle and contradiction states, which is not when they were decided. Recall computes its own `as_of` (R12) and does not read `since`. This restates trace-store Disagreement 3.
4. **The path cannot always survive in the deny message.** The message is 63 bytes without the path, so a path over 137 bytes cannot fit within 200. The brief asks that the path, commit and tool name all survive; I keep the commit and the tool name whole and elide the path to its suffix (R16.3). The gate cannot print the full path of the longest fixture path.
