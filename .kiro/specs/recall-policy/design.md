A claim reaches the agent labelled with the state the ledger decided at this commit, and the only field that carries a belief as current text is one that cannot be built from anything but a `VALID` claim checked at `HEAD`.

# Recall policy: design

Status: draft for review. Requirements are in `requirements.md`; R-numbers refer to it. Listings below are specification, not implementation.

## 1. Resolution of the nine undecided items

| # | Item | Resolution | Section |
| --- | --- | --- | --- |
| 1 | Matching | Case-insensitive substring match of at most 8 query terms against claim triple, scope and anchor fields, as one indexed-by-repository `SELECT` plus a Python scorer. No `fts5`. Path and camelCase queries work because the terms are substrings of the lowercased fields | 5 |
| 2 | Envelope | An object with `current`, `history`, `contradictions` and `completeness`. `claim_text` is a key that exists only in `current` entries, and `CurrentEntry` has no public constructor | 3 |
| 3 | Contradictions | One `ContradictionGroup` object holding at least two claims, built from the group's dockets. The comparison is the store's own, over stored columns | 7 |
| 4 | Ranking | Integer text score from fixed field weights, then state rank, then newest `claim_id`. Three stable sorts, no floats | 6 |
| 5 | Freshness | Reuse any check at `HEAD`; otherwise one `validity.check_many` for all the rest. Measured cost on a scratch fixture in section 4.3 | 4 |
| 6 | `limit` | Counts units across all buckets, chosen by score before bucket, and the response reports what was cut | 8 |
| 7 | Tickets | The `tickets` table through `upsert_ticket`. A second recall overwrites the row. No expiry because the commit must equal `HEAD` | 9 |
| 8 | 200 characters | The path is the elastic clause. The message is built to 200 bytes and the action clause is never shortened | 10 |
| 9 | Empty results | `completeness.empty` is `NO_MATCH`, `ALL_WITHHELD`, `NONE_VALIDATED` or null | 8.3 |

## 2. Layering and public names

One file, `backend/recall.py`. It imports the standard library and `from . import trace_store, validity`. Neither imports it.

| Name | Reads | Writes | Purpose |
| --- | --- | --- | --- |
| `recall_claims(conn, repo, repo_id, query, scope_paths=None, limit=None)` | yes | tickets, and checks through `validity.check_many` | The tool body |
| `gate_decision(conn, repo, path, head)` | yes | no | Pure decision for the hook |
| `deny_message(path, head)` | no | no | The sentence of R16 |
| `path_is_covered(conn, repo_id, path)` | yes | no | For the hook to decide whether to ask the gate |
| `bucket_of(state)` | no | no | The total table of R4 |
| `assemble(served, terms, limit)` | no | no | Pure: units, ranking, truncation, completeness |
| `to_json(envelope)` | no | no | The only serialiser |

The pure core, `assemble`, takes already-read `ServedClaim` records, so properties 2, 6, 8 and RP2, RP5 run on generated inputs with no git and no database. Integration tests run the whole pipeline on real stores.

## 3. The response

### 3.1 Shape

```json
{
  "head": "b02c9158f3c1e8e4f0d1a6a8d5c1c4e2f1a0b9c8",
  "query": {"terms": ["payment", "service"], "scope_paths": ["src/payments"], "limit": 10},
  "current": [
    {
      "claim_id": "01JD8K3M9T0QH4W7Y2N6B5XVZC",
      "claim_text": "PaymentService.provider uses PaymentProviderV1",
      "state": "VALID",
      "reason": {"code": "ALL_ANCHORS_MATCH", "summary": "2 anchors match at b02c915"},
      "evidence_summary": { "...": "see 3.3" },
      "as_of": "2026-11-20T09:14:02.113Z"
    }
  ],
  "history": [
    {
      "claim_id": "01JD7Z1A...",
      "recorded_text": "PaymentService.resolve calls LegacyRouter",
      "state": "STALE",
      "matched": true,
      "reason": {"code": "ANCHOR_DRIFT",
                 "summary": "src/payments/service.py changed after 4f1e2a0; first change 9fe21aa on 2026-11-17: Replace router"},
      "evidence_summary": { "...": "see 3.3" },
      "as_of": "2026-11-20T09:14:02.140Z"
    }
  ],
  "contradictions": [
    {
      "group": {"subject": "PaymentService.provider", "predicate": "uses"},
      "state": "CONTRADICTED",
      "reason": {"code": "DIFFERENT_OBJECT", "summary": "2 valid claims give different objects for PaymentService.provider uses"},
      "claims": [
        {"claim_id": "01JD8K...", "recorded_text": "PaymentService.provider uses PaymentProviderV1", "state": "CONTRADICTED", "matched": true,  "reason": {...}, "evidence_summary": {...}, "as_of": "..."},
        {"claim_id": "01JD8M...", "recorded_text": "PaymentService.provider uses PaymentProviderV2", "state": "CONTRADICTED", "matched": false, "reason": {...}, "evidence_summary": {...}, "as_of": "..."}
      ]
    }
  ],
  "completeness": {
    "complete": false,
    "empty": null,
    "matched": 14,
    "pulled_in": 1,
    "returned": {"current": 1, "history": 1, "contradictions": 1},
    "omitted_by_limit": {"current": 0, "history": 2, "contradictions": 0},
    "not_validated": 0,
    "withheld": {"quarantined": 1},
    "unvalidated": [{"claim_id": "01JD6Q...", "error": "GitError"}],
    "accounting": {"returned": 3, "omitted_by_limit": 2, "not_validated": 0, "withheld": 1, "unvalidated": 1}
  }
}
```

There is no timestamp of the query and no duration. Two calls on an unchanged store produce the same bytes.

### 3.2 Keys, by bucket

| Bucket | Element keys | Which states land here |
| --- | --- | --- |
| `current` | `claim_id`, `claim_text`, `state`, `reason`, `evidence_summary`, `as_of` | `VALID`, and only with a check at `head` |
| `history` | `claim_id`, `recorded_text`, `state`, `matched`, `reason`, `evidence_summary`, `as_of`, and `superseded_by` when `SUPERSEDED` | `STALE`, `REFUTED`, `UNVERIFIABLE`, `GONE`, `SUPERSEDED` |
| `contradictions` | `group`, `state`, `reason`, `claims` (at least two, each with the history keys) | `CONTRADICTED`, as a unit |
| none | nothing, and not counted by id | `QUARANTINED` |

`history` entries have no `claim_text` and `current` entries have no `recorded_text`. A caller who reads one key name and skips `state` gets nothing from a history entry unless it asks for the other name, which is a different thing to ask for.

### 3.3 `reason` and `evidence_summary`

Both come from the stored check detail (`validity.CheckDetail.from_json(detail, outcome)`), by fixed templates. No model and no free text from the claim.

`reason.code` and `summary` by state:

| State | Code | Summary template |
| --- | --- | --- |
| `VALID` | `ALL_ANCHORS_MATCH` | `<n> anchors match at <head7>` |
| `STALE` | `ANCHOR_DRIFT` | `<path> changed after <recorded7>; first change <c7> on <date>: <subject>` for the first decisive finding by `anchor_id`, then `(+k more)`. If `first_change` is unavailable: `<path> changed after <recorded7>; first change unavailable (<reason code>)` |
| `REFUTED` | `TEST_FAILED` | `<test node> failed (exit <code>, <failed> failed)` |
| `UNVERIFIABLE` | the first decisive finding's engine reason code (for example `SHALLOW`, `RECORDED_OBJECT_MISSING`, `SYMBOL_NOT_FOUND`) | `<n> anchor(s) could not be resolved: <codes>` |
| `GONE` | `FILE_ABSENT` or `TYPE_CHANGED` | `<path> no longer exists at <head7>` |
| `SUPERSEDED` | `SUPERSEDED` | `superseded by <successor id> on <date>` |
| `CONTRADICTED` (group) | `DIFFERENT_OBJECT` | `<n> valid claims give different objects for <subject> <predicate>` |

`evidence_summary`:

```json
{
  "head": "<40-hex>",
  "anchors": [{"anchor_id": "...", "kind": "path_blob", "path": "src/payments/service.py",
               "symbol": null, "test_node": null, "verdict": "DRIFT", "reason": null,
               "recorded": "<sha>", "current": "<sha>"}],
  "anchors_omitted": 0,
  "decisive": ["<anchor_id>"],
  "first_change": {"commit": "...", "committed_at": "...", "subject": "...", "unavailable": null},
  "run": {"exit_code": 1, "passed": 3, "failed": 1, "output_digest": "...", "excerpt": "..."}
}
```

Up to 10 anchors are listed, then `anchors_omitted`. `excerpt` is at most 500 characters. The summary holds hashes, paths, verdicts, reasons and dates. It holds no claim text and no source. For `SUPERSEDED` and `CONTRADICTED` entries it carries the member check detail where one exists, and `anchors` otherwise empty.

### 3.4 Safe by construction

Three types, built in one place.

```
CurrentEntry         fields: claim_id, claim_text, reason, evidence_summary, as_of
                     only constructor: CurrentEntry.admit(served, head)
                       raises NotCurrent unless served.state == "VALID"
                              and served.check.head_at_check == head
HistoryEntry         fields: claim_id, recorded_text, state, matched, reason,
                              evidence_summary, as_of, superseded_by
                     constructor raises for state == "QUARANTINED"
ContradictionGroup   fields: subject, predicate, reason, claims: tuple[HistoryEntry, ...]
                     constructor raises unless len(claims) >= 2
                              and every claim.state == "CONTRADICTED"
```

`served` is a `ServedClaim` built from the docket row read in the response's snapshot, so the state in a `CurrentEntry` is the docket's and nothing else. `assemble` sorts claims into types by `bucket_of(state)`, and `to_json` is the only function that writes the key `claim_text`. Two static tests back this up: the literal `"claim_text"` appears once in `recall.py`, and the AST of `to_json` writes it only for `CurrentEntry`. The runtime test is property 6: fuzz claim sets whose text carries a unique marker, and assert that the marker of any non-`VALID` claim never occurs in the serialised `current` array.

An out-of-band process can still write a wrong docket row. Recall serves what the docket says, and that is one reason `rebuild_dockets` exists (R4.6).

## 4. The recall pipeline

### 4.1 Steps

1. Validate `query`, `scope_paths`, `limit`.
2. `head = trace_store.resolve_head(repo)`. Failure raises `ValidationUnavailable`.
3. Open a deferred read transaction (snapshot 1). Run RQ1, RQ2. Tokenise, score, partition into quarantined (counted) and the rest, sort by text order, take the first 50 as candidates, count the rest as `not_validated`.
4. Expand: `S1` is the candidates plus direct successors (RQ3) of `SUPERSEDED` candidates; `S2` is `S1` plus every group (`claim_group`) of every non-lifecycle claim in `S1`. Pulled claims whose docket is `QUARANTINED` are dropped without trace. Groups are expanded once: group-mates of group-mates are the same group.
5. For each non-lifecycle claim in `S2` take the deepest check at `head` (deep if any, else the latest plain one). If there is one, reuse it. Otherwise add the claim to `need_check`. Close snapshot 1.
6. If `need_check` is non-empty, call `validity.check_many(conn, repo, need_check, rerun_tests=False)` once. On an exception, call it again for each claim alone and record the claims that still raise. Then, outside any transaction, for each claim with a `test_node` anchor whose deepest check at `head` is plain and `VALID`, call `validity.needs_rerun(..., head=head)`; a true answer marks it `TEST_CHANGED_NOT_RERUN`. No other claim costs a process here.
7. Open snapshot 2. For every claim in `S2`: `get_docket`, the referenced check (`list_checks` filtered by `docket.check_id`), `get_anchors`, `get_claim`. For a non-lifecycle claim require `check.head_at_check == head`, else record `DOCKET_NOT_AT_HEAD`; require the docket's check to be the deepest at `head`, else record `DOCKET_NOT_DEEPEST`; and drop a claim marked `TEST_CHANGED_NOT_RERUN`. For each claim in a `CONTRADICTED` group, re-read `claim_group` and require every `CONTRADICTED` member to be in `S2`; else record `GROUP_CHANGED` for the group. If any member of a group is unvalidated, all are. Close snapshot 2.
8. `assemble(served, terms, limit)`: type, group, rank, truncate, complete.
9. If `current` is non-empty, open one `write_txn` and `upsert_ticket` for each path (section 9.1). Commit.
10. Return `to_json(envelope)`.

Snapshot 1 and 2 are `BEGIN` ... `COMMIT` on the same connection (deferred, so the first read fixes a WAL snapshot). They are closed before `check_many` and before the ticket write, because `write_txn` refuses a connection with a transaction open and because no write transaction may span a subprocess.

```mermaid
sequenceDiagram
    participant A as agent
    participant R as recall
    participant S as trace_store
    participant V as validity
    participant G as git
    A->>R: recall_claims(query, scope, limit)
    R->>G: rev-parse HEAD (1 process)
    R->>S: snapshot 1: RQ1 RQ2 RQ3, claim_group, get_latest_check
    Note over R: reuse any check already at head
    alt claims without a check at head
        R->>V: check_many(need_check, rerun_tests=False)
        V->>G: batched read-only git
        V->>S: one write_txn: insert_check (docket refresh in same tx)
    end
    R->>S: snapshot 2: dockets, checks, anchors
    Note over R: assemble: types, groups, rank, limit, completeness
    R->>S: write_txn: upsert_ticket per VALID path
    R-->>A: envelope
```

### 4.2 The freshness rule, stated

Recall never serves a docket state without confirming that the check the docket points at was made at `head` and is the deepest check at `head`. It reuses that deepest check, a deep one over a plain one, and does not append a plain check next to a deep one. A plain `VALID` does not vouch for a claim whose cited test file changed since the recorded commit, because only running the test can say whether the changed test still passes; such a claim is listed as `TEST_CHANGED_NOT_RERUN`. A plain `STALE`, `GONE` or `UNVERIFIABLE` is served as history from that check: anchor resolution is the same in a deep check, and a known-rotten belief comes back labelled, never dropped. Recall still never runs tests itself; deep checks come from the Re-check job or `validate_claim` with `rerun_tests` (Defects found in earlier specs, item 2). `SUPERSEDED` and `QUARANTINED` are lifecycle, so they hold at any head and need no check. A claim whose check could not be made, or whose docket still does not point at one made at `head`, is listed in `completeness.unvalidated` and not served.

A claim whose check yields `STALE`, `REFUTED`, `GONE` or `UNVERIFIABLE` is a normal result and is served.

### 4.3 Measured cost

Measured on a scratch fixture built for this spec. The product's fixture builder is deferred to the MCP server spec, so these numbers are for the shape named in the validity spec: a repository of 2,000 commits made with `git fast-import`, 40 anchored Python files, 10 of them edited after their recorded commit, 5 distinct recorded commits, 50 claims. Machine: this one, git 2.56.0, SQLite 3.54.1 under Python 3.13.13. Median of 9 runs.

| Part | Measured | How |
| --- | --- | --- |
| Git, cold recall (no check at head), engine's process set plus recall's head resolution | 22 processes, 181 ms | the exact vectors of validity design section 6.2, run from a script |
| Git, warm recall (every claim has a check at head) | 1 process, about 5 ms (2 processes took 11 ms) | head resolution only |
| Candidate query RQ1 over 5,000 claims and 15,000 anchors, 2 terms, 3,057 matches | 11.7 ms | scratch tables with the store's indexes |
| Write transaction of 50 check rows and 50 docket upserts | 0.3 ms | scratch tables, WAL, `synchronous=NORMAL`, without seals or refresh queries |

Not measured: the engine's Python evaluation (the locator and junit-free classification), the real `trace_store` write path with seals and group refresh, scoring and serialisation. They are small next to the git part, but that is an estimate. Stated budgets, which the benchmark reports and does not gate: cold at most 500 ms, warm at most 100 ms, on the 50-claim screen.

Every commit moves `head` and makes the next recall cold for the claims it touches. That is the cost of the decided rule that a ticket's commit must equal `HEAD`.

## 5. Matching

### 5.1 Tokenising

`terms(query)`:

1. Insert a space at every lowercase-to-uppercase boundary and every letter-digit boundary (`PaymentService2` becomes `Payment Service 2`).
2. Split at every character outside `[A-Za-z0-9]`.
3. ASCII-lowercase (only `A` to `Z` are folded, the same as SQLite's `lower()`).
4. Drop terms shorter than 2 characters and the stop list: `the and for are was how what with this that about does from into our any all of to is in on or an`.
5. Drop duplicates, keeping first occurrences. Keep the first 8.

`"payments service"` gives `payments`, `service`. `"PaymentService.provider"` gives `payment`, `service`, `provider`.

### 5.2 Which fields, and what a term is worth

`lc(x)` is the ASCII-lowercased text of a field. A term `t` matches a field when `t` is a substring of `lc(field)`. The anchor fields are those of every anchor of the claim.

| Field | Weight |
| --- | --- |
| `claims.subject`, `claims.object` | 4 |
| `anchors.symbol` | 4 |
| `anchors.path` | 3 |
| `claims.scope_paths` (the JSON text) | 2 |
| `anchors.test_node` | 2 |
| `claims.predicate` | 1 |

A term's worth is the highest weight among the fields it matches. A claim's score is the sum over the distinct terms. A claim with no matching term is not a match. The same function (`score(terms, view)`) is used by the Python reference matcher and by the scorer, so property RP1 compares the SQL prefilter to it.

### 5.3 Queries and indexes

All use indexes the trace store already has. Recall adds none. Plans were checked on scratch tables with those indexes.

| Q | Query | Index and plan |
| --- | --- | --- |
| RQ1 | `SELECT c.claim_id, c.subject, c.predicate, c.object, c.scope_paths, c.written_at, c.supersedes, d.state FROM claims c LEFT JOIN dockets d ON d.claim_id = c.claim_id WHERE c.repo_id = :r AND (<per term: instr(lower(c.subject), :tN) OR instr(lower(c.object), :tN) OR instr(lower(c.predicate), :tN) OR instr(lower(c.scope_paths), :tN) OR EXISTS (SELECT 1 FROM anchors a WHERE a.claim_id = c.claim_id AND (instr(lower(a.path), :tN) OR instr(lower(a.symbol), :tN) OR instr(lower(a.test_node), :tN)))>) AND <scope clause>` | `SEARCH c USING INDEX idx_claims_repo_claim (repo_id=?)`, `SEARCH a USING INDEX idx_anchors_claim (claim_id=?)`, `SEARCH d USING INDEX sqlite_autoindex_dockets_1 (claim_id=?) LEFT-JOIN`. The substring test is a filter over the repository's claims: linear in them |
| RQ2 | `SELECT claim_id, kind, path, symbol, test_node FROM anchors WHERE claim_id IN (...) ORDER BY claim_id, anchor_id` (chunks of 500) | `SEARCH anchors USING INDEX idx_anchors_claim (claim_id=?)`, no sort |
| RQ3 | `SELECT claim_id, supersedes FROM claims WHERE supersedes IN (...)` | `SEARCH claims USING INDEX idx_claims_supersedes (supersedes=?)` |
| RQ4 | group members through `trace_store.claim_group` | `idx_claims_triple` (store Q9) |
| RQ5 | docket by claim, through `get_docket` | primary key (store Q6) |
| RQ6 | latest check, through `get_latest_check`, and checks by claim through `list_checks` | `idx_checks_claim` (store Q3, Q4) |
| RQ7 | anchors by claim, through `get_anchors` | `idx_anchors_claim` (store Q2) |
| RQ8 | ticket by path hash, through `get_ticket` | primary key (store Q15) |

The scope clause is applied in SQL as `EXISTS (SELECT 1 FROM json_each(c.scope_paths) j, json_each(:scopes) s WHERE j.value = s.value OR substr(j.value, 1, length(s.value) + 1) = s.value || '/' OR substr(s.value, 1, length(j.value) + 1) = j.value || '/')`, and mirrored in the reference matcher.

RQ1 is linear in the repository's claims. On 5,000 claims it took 11.7 ms. The recall path never reads `claim_text`, which is display only.

### 5.4 `fts5`: checked, not used

The check, as it will run on the target interpreter at install: create a virtual table `USING fts5(x)` in `:memory:`, and separately one with `tokenize='trigram'`. On this machine (SQLite 3.54.1 under Python 3.13.13) both are available and the trigram table matches a substring (`ervice` found `PaymentService`). The target is the gateway's Python 3.12 and its bundled SQLite, which I have not checked.

Recall does not use it, for three reasons. The semantics wanted are substring over camel-case identifiers and slash-separated paths, which the default tokenizers do not give (`paymentservice` is one token) and only the trigram tokenizer approximates, with a three-character minimum. An `fts5` table in the store's file would be a third mutable table, which spec 1 forbids, and one in a separate file needs synchronising with an append-only table whose ids are not commit-ordered across processes. And `bm25` scores depend on corpus statistics, which would change the order of existing results when an unrelated claim is added and break R10.5.

If RQ1 becomes slow, the upgrade is a recall-owned trigram index in its own file, rebuilt from `claims` and anchors on demand. It is deferred. Because recall never depended on `fts5`, nothing changes if the check fails.

## 6. Ranking

```python
STATE_RANK = {"VALID": 0, "CONTRADICTED": 1, "REFUTED": 2, "GONE": 3,
              "STALE": 4, "UNVERIFIABLE": 5, "SUPERSEDED": 6}

def order_matches(ms):
    """Before the candidate bound. Total over distinct claim ids."""
    ms = sorted(ms, key=lambda m: m.claim_id, reverse=True)   # newest first
    return sorted(ms, key=lambda m: -m.score)                 # stable: ties keep newest first

def order_units(units):
    """After validation. A unit is an entry or a contradiction group."""
    us = sorted(units, key=lambda u: u.greatest_claim_id, reverse=True)
    us = sorted(us, key=lambda u: STATE_RANK[u.state])
    return sorted(us, key=lambda u: -u.score)                 # unit score = greatest claim score
```

Python's sort is stable, so each pass keeps the order of the previous pass for equal keys. Applied in this order the three passes give: score descending, then state rank, then newest claim, and `claim_id` is unique, so there are no ties left. A pulled-in successor takes `max(own score, predecessor's score)`, and a pulled-in group member takes its own score (0 when none of its text matched), but a group's unit score is its greatest member's.

The state rank puts what changes an agent's behaviour first at equal score: a usable fact, then a conflict to settle, then a failing test, a missing file, drift, unknown, and last a replaced belief. It decides only ties.

Why this meets "two claims sharing a subject and a score": they differ in `claim_id`, so the newer is listed first, which is the more recent belief about the same subject. The score is an integer sum of fixed weights, and nothing in it depends on the rest of the corpus, so adding an unrelated claim cannot reorder existing results.

## 7. Contradictions and the projection

`CONTRADICTED` is computed in `trace_store.project_dockets(claims, checks)`, step 4 of its algorithm: among claims whose base state is `VALID`, group by `(repo_id, subject, predicate)`, and if a group has at least two distinct `object` values every member becomes `CONTRADICTED`. It is applied live by the store's refresh and reproduced by `rebuild_dockets`. Recall reads the result from `dockets` and computes nothing. The comparison is over the stored columns, and `ProjectionClaim` has no `claim_text` field.

What recall adds is assembly. For each served claim whose docket state is `CONTRADICTED`:

1. Take `claim_group(conn, repo_id, subject, predicate)` from snapshot 2.
2. The group's members are those whose docket state is `CONTRADICTED`. A `STALE`, `SUPERSEDED` or `VALID` claim with the same subject and predicate is not a member and is served on its own terms.
3. Build `ContradictionGroup(members)`. The constructor needs at least two. If fewer than two are found, or a member is not in the validated set, every claim of the group is moved to `unvalidated` (`GROUP_CHANGED`).
4. A member that did not match the query is marked `matched: false`.
5. The group is one unit for ranking and for `limit`. It has one group-level `reason`; each member keeps its own `reason` and `evidence_summary`.

Because the group is built from dockets and not from the query, "whichever one is queried" and "whichever was checked first" give the same group. Insertion order cannot matter because `project_dockets` sorts and groups on stored values.

A claim missing a part of the triple is unrepresentable (`NOT NULL` plus a `CHECK` on non-empty). The guard for out-of-band rows lists such a claim as `MALFORMED_TRIPLE` in `unvalidated`.

## 8. `limit` and completeness

### 8.1 Algorithm

`assemble`:

1. Type each served claim by `bucket_of(state)`; build units: one per `current` claim, one per `history` claim, one per contradiction group.
2. `order_units` over all units together.
3. Keep the first `limit` units. Count the rest by bucket as `omitted_by_limit`.
4. Split the kept units into `current`, `history`, `contradictions`, each in unit order.
5. Build `completeness`.

Choosing across buckets means a highly relevant `STALE` claim is not displaced by a barely relevant `VALID` one. When the highest scoring matches are all in `history`, the response has `current: []` and a full `history`, which is the correct answer: nothing relevant is currently true, and here is what was believed and why it no longer holds. A caller who wants more passes a larger `limit` and gets the same prefix (RP2).

### 8.2 Accounting

Every matched claim is counted once:

| Category | Claims counted |
| --- | --- |
| `returned` | matched claims inside kept units |
| `omitted_by_limit` | matched claims inside omitted units |
| `not_validated` | matched claims beyond the candidate bound |
| `withheld` | matched claims whose docket is `QUARANTINED` |
| `unvalidated` | matched claims in the `unvalidated` list |

`completeness.accounting` holds those five numbers and they sum to `matched`. `unvalidated` also lists pulled-in claims, which are not matched claims, so that list can be longer than the accounting number.

`complete` is true exactly when no units were omitted, `not_validated` is 0 and `unvalidated` is empty. Withheld quarantined claims do not make a response incomplete.

### 8.3 Empty results

| Condition | `completeness.empty` | `complete` |
| --- | --- | --- |
| No claim matched | `NO_MATCH` | true |
| Matches exist, all quarantined | `ALL_WITHHELD` | true |
| Matches exist, none could be validated | `NONE_VALIDATED` | false |
| Anything was served | `null` | by 8.2 |

The first two differ because the second means the ledger holds a claim about this and will not show it, which an agent should treat differently from there being nothing. The count reveals neither id nor text.

## 9. The ticket and the gate

### 9.1 What is written

After the response is built, for each distinct normalised path appearing in a `path_blob` or `symbol_span` anchor of a claim in `current`:

- `path_hash(path)` is the store's: the SHA-256 hex of the UTF-8 normalised path.
- The ticket names the first claim, in unit order, among the served `current` claims that cover that path.
- `upsert_ticket(path_hash, claim_id, head, as_of_of_that_claim)` in one `write_txn` for all paths.

`test_node` anchors have no path of their own here, and `config_key` and `external` claims are never `VALID`, so they produce nothing.

A second recall at the same path and head does `ON CONFLICT(path_hash) DO UPDATE`, through the store: one row, now naming the second recall's first claim for that path with that claim's `as_of`. The gate's decision is unchanged by this, because it depends on the head and on the docket of whatever claim is named, and both claims were `VALID` at that head. A recall that serves no `VALID` claim at the path writes nothing and deletes nothing, so an existing ticket persists until its claim stops being `VALID` or the head moves.

The table has no `repo_id`, so two repositories with the same path would share a row. The app holds one repository (`config.json` has one `repoPath`), so this is not handled.

### 9.2 Why there is no wall-clock expiry

The gate compares the ticket's commit to `HEAD`. A commit hash identifies the tree the verdict was computed against. A recall made an hour ago at the same commit is as true as one made a second ago, and a clock cutoff would deny the first for no reason. A recall made a second before a commit is false, and the hash comparison already denies it. Time adds a second rule that can only be wrong in one direction. `checked_at` is stored for display and audit.

What can change at a fixed commit is the claim's docket state, for example when a contradicting claim is recorded. That is why the gate re-reads the docket on every call.

### 9.3 `gate_decision(conn, repo, path, head)`

1. If `head` is falsy: deny.
2. `p = normalize_repo_path(repo_root, path)`. A rejected path: deny.
3. `t = get_ticket(conn, path_hash(p))`. None: deny.
4. `t.commit_sha != head`: deny.
5. `d = get_docket(conn, t.claim_id)`. None, or `d.state != "VALID"`: deny.
6. The check `d.check_id` refers to (from `list_checks`) must have `head_at_check == t.commit_sha`. Otherwise: deny.
7. Allow.

The whole body is inside one `try`; any exception denies. The function writes nothing and starts no process. The caller passes `head`, resolved by the hook or its route, so the gate does not run git.

| Case | Result |
| --- | --- |
| No ticket | deny |
| Ticket at an older commit | deny |
| Ticket at `head`, claim now `STALE`, `CONTRADICTED`, or anything but `VALID` | deny |
| Ticket at `head`, docket's check is at another commit | deny |
| `StoreBusy`, malformed path, any error | deny |
| Ticket at `head`, claim `VALID` at that head | allow |

All denials print the same sentence (Question 17). A timeout or a crash in the hook is the hook's to turn into a block (R15.11). The gate is a nudge with teeth: it cannot stop a call that the harness has already approved, and what stops a stale belief from being read as current is the envelope.

## 10. The deny message

Template, character for character, with U+2014 as the dash:

```
BLOCKED: no recall for <path> at <commit7> — call recall_claims first
```

Sizes: the template with an empty path and a 7-character commit is 61 characters and 63 UTF-8 bytes (the dash is 3 bytes). So 137 bytes remain for the path inside 200. `<commit7>` is `head[:7]`, or `unknown` (also 7 characters) when there is no head. The tool name `recall_claims` is part of the fixed clause.

`fit_path(path)`:

1. If `len(path.encode("utf-8")) <= 137`: return the path unchanged.
2. Otherwise keep a tail of at most 134 bytes (137 minus the 3 bytes of `...`), aligned to a character boundary.
3. If the file name fits in 134 bytes, start the tail at the first `/` inside it, so only whole segments remain. If the file name does not fit, take the last 134 bytes of the name.
4. Return `"..." + tail`.

Which clause carries the meaning: the last one, ` — call recall_claims first`, is the instruction, and a cut at 200 characters removes the end first. So the path is the clause allowed to shrink, and the fixed clauses and the commit are never shortened. The path is the least useful part once the agent knows which file it was about to edit, and the suffix, which holds the file name, is the part kept.

The boundary test (RP4): paths of 137, 138 and 139 bytes; a 137-byte path of multi-byte characters; a 140-byte file name; the fixture's longest path (at least 160 characters, from history HR5). Each message is at most 200 characters and 200 bytes, ends with ` — call recall_claims first`, contains the 7-character commit, and for a path of at most 137 bytes equals the quoted template exactly.

## 11. Failure modes deliberately not handled

- **A very large contradiction group.** Every group member of every candidate is validated. A subject and predicate with hundreds of claims of different objects means hundreds of checks in one recall. There is no cap, because a cap would break "no half a pair".
- **Candidate bound.** Matches beyond the first 50 in text order are counted and not served. A relevant claim ranked 51st by text is not seen.
- **Substring noise.** A short term such as `id` matches many fields. The weights keep exact subject and symbol matches above it, and no stemming or synonym step exists.
- **Non-ASCII text.** Characters outside ASCII are separators, and a query made only of them is `InvalidQuery`.
- **One claim per ticket.** If several valid claims cover a path and the named one later stops being `VALID`, the gate denies even though others remain valid. This errs toward a new recall.
- **No repository in the ticket key.** One repository per store.
- **Races between snapshots.** Another process may write between the two snapshots. A changed group is listed as `GROUP_CHANGED` and not served.
- **`HEAD` moves during a recall.** `head` is fixed at the start. If `check_many` runs at a newer head, its checks are not at `head`, and the affected claims are listed as `DOCKET_NOT_AT_HEAD`.
- **Branch return, accepted for v1** (requirements, "Defects found in earlier specs", item 1). After heads a, b, a, the docket still points at b's check, so recall lists the claim as `DOCKET_NOT_AT_HEAD`, serves nothing for it and writes no ticket. That fails closed. Most of the ledger reads this way after switching back to a branch, until the next commit.
- **Uncommitted edits.** The gate and the engine key on `HEAD`. An edit made after a recall and before the next commit does not invalidate the ticket.
- **Unreadable stored detail.** If `CheckDetail.from_json` raises, the claim is listed as unvalidated (`DETAIL_UNREADABLE`).
- **Scale.** RQ1 reads every claim of the repository per recall. Tens of thousands of claims will want the trigram index.
- **Clock.** Nothing in the response depends on one.

## 12. What I would cut if this had to ship in one day

Keep: `bucket_of`, the three entry types and `to_json` (the envelope), the rule that a `CurrentEntry` needs a check at `head`, reuse of a check at `head` and one `check_many` for the rest, the ticket write and the gate's docket re-read, the deny message with its path elision, and contradiction groups built from dockets. Those are what the demo and property 6 rest on.

Cut, in this order:

1. Pulling in successors. `superseded_by` lists ids only. Group pull-in stays, because without it a pair arrives as half a pair.
2. The `accounting` block and property RP5. Keep the counts.
3. Per-claim retry after a `check_many` failure. One failure fails the call with `ValidationUnavailable`.
4. Directory-prefix scope matching. Exact equality on `scope_paths`, which is what `claims_scoped_to` in the store already does.
5. The two-snapshot reads. Read as you go, and accept that a concurrent write can show up as `GROUP_CHANGED`.
6. Byte-exact elision. Count characters and leave a margin of 10.

Do not cut: the `recorded_text` rename, the head check in `CurrentEntry.admit`, the docket re-read in the gate, and the rule that `QUARANTINED` appears nowhere. Without any of them the envelope no longer enforces anything.
