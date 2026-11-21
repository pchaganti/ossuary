An answer is `VALID` only if every anchor was read, compared and found equal; anything the engine could not read ends in `UNVERIFIABLE`, and the engine never writes a result it did not finish computing.

# Validity engine: design

Status: draft for review. Requirements are in `requirements.md`; R-numbers refer to it. The listings below (types, ranking, argument vectors) are specification, not implementation.

## 1. Resolution of the eight undecided items

| # | Item | Resolution | Section |
| --- | --- | --- | --- |
| 1 | Return type | `ValidationResult(outcome, detail)`, a named tuple. `detail` is a frozen `CheckDetail` of `AnchorFinding`s. `outcome` is derived from the findings by one function, `rank_outcome`, and `from_json` refuses a stored pair that disagrees | 3, 5 |
| 2 | Git argv | Eleven vectors, exit code and stdout only. The commit is established positively first, so a missing path is read from `ls-tree` and never inferred from `rev-parse` failing | 6 |
| 3 | Cheapness | Per-session memo only. Shallow state from `--is-shallow-repository`. Object existence from one `cat-file --batch-check`. No `fsck`. Nothing cached across calls | 6.3 |
| 4 | `rerun_tests` | One pytest process per node, junit XML decides `REFUTED`, exit codes 2 to 5 and `<error>` mean `UNVERIFIABLE`, 60 s timeout, clean work tree required | 8 |
| 5 | The write | Engine computes, store inserts. One `write_txn`, `insert_check`, then `insert_evidence` only if the row was created. Repeat at same claim, head and mode returns the stored row | 9 |
| 6 | Batch | One session, deduplicated git calls, outcome a function of per-claim facts only. At most 25 git processes for the fixture screen | 10 |
| 7 | Interruption | All work precedes one short transaction. No row exists until every anchor has a finding. Process groups are killed in `finally` | 9.3 |
| 8 | Cost at 50,000 commits | Measured: 214 to 336 ms per drifted path without a commit-graph, 20 to 33 ms with one. One mitigation: write the commit-graph with changed-path Bloom filters | 11 |

## 2. Layering

One file, `backend/validity.py`. It imports the standard library and `from . import trace_store`. It does not import `recall`, and `trace_store` does not import it. The engine is a pure core wrapped in two thin shells.

```
facts shell     GitSession      runs git, memoises per session, exposes keyed facts
                TestRunner      runs one pytest process, returns TestRun
pure core       locate, evaluate_claim, rank_outcome, apply_precedence, classify_pytest
store shell     validate, validate_many, check_claim, check_many,
                checker_for, needs_rerun, compute_span_sha
```

`evaluate_claim(claim, anchors, facts, rerun)` takes a `Facts` object with methods `shallow()`, `tree_entry(path)`, `object_exists(sha)`, `read_blob(sha)`, `first_change(commit, path)`, `run_test(node)`. In production `GitSession` implements it. In property tests a dictionary-backed fake implements it, so properties 3 and 7 run with no git and thousands of examples. A few integration tests use real repositories.

Public names:

| Name | Writes to the store | Purpose |
| --- | --- | --- |
| `validate(conn, repo, claim_id, rerun_tests=False, *, python=None, test_timeout_s=60)` | No | Compute `(outcome, detail)` |
| `validate_many(conn, repo, claim_ids, rerun_tests=False, ...)` | No | Same for a list, sorted by `claim_id` |
| `check_claim(...)` / `check_many(...)` | Yes, one `insert_check` per result | Compute and persist. Returns `CheckOutcome` |
| `checker_for(repo, *, python=None)` | Through `check_claim` | The `checker(conn, claim_id) -> None` that `trace_store.record_claim` expects |
| `needs_rerun(conn, repo, claim_id, *, runner=None, head=None)` | No | True when a test anchor's file changed since the recorded commit, or git cannot say. Recall uses it to refuse a plain check for such a claim |
| `compute_span_sha(repo, commit_sha, path, symbol)` | No | The write-time hash for a `symbol_span` anchor |
| `locate(source, language, symbol)` | No | Pure locator |
| `rank_outcome(findings)` | No | The only place the ranking exists |

`CheckOutcome` has `record` (the stored `CheckRecord`, or `None` when `persisted` is false), `created`, `persisted`, and `result` (the `ValidationResult` computed, or `None` when the identity short-circuit skipped the work).

## 3. Types

```
Outcome   = VALID | STALE | REFUTED | GONE | UNVERIFIABLE            (StrEnum, five members)

Verdict   = MATCH | RESOLVED | PASSED | CONTEXT                      neutral
          | DRIFT | GONE | REFUTED | UNRESOLVED                      not neutral

Reason    = SHALLOW | RECORDED_OBJECT_MISSING | TREE_UNREADABLE | SOURCE_UNREADABLE
          | FILE_ABSENT | SYMBOL_NOT_FOUND | UNSUPPORTED_LANGUAGE | UNSUPPORTED_SYMBOL
          | CAP_EXCEEDED | TOO_LARGE | TYPE_CHANGED | NO_REPO_EVIDENCE | UNSUPPORTED_KIND
          | NO_ANCHORS | NOT_RERUN | SPAN_DECIDES
          | TEST_NOT_FOUND | UNSUPPORTED_TEST_FRAMEWORK | TEST_TIMEOUT | TEST_COLLECTION_ERROR
          | TEST_ERROR | TEST_SKIPPED | TEST_NOT_COLLECTED
          | TEST_INTERNAL_ERROR | TEST_NO_REPORT | TEST_INTERPRETER

FirstChange   commit, committed_at | None, subject | None, unavailable: RECORDED_COMMIT_MISSING
              | NO_COMMIT_IN_RANGE | GIT_ERROR | TIMEOUT | None

TestRun       node, argv, exit_code | None, passed | None, failed | None, errors | None,
              skipped | None, duration_ms, timed_out, output_digest, output_bytes, excerpt

AnchorFinding anchor_id, kind, path | None, symbol | None, test_node | None,
              verdict, reason | None, recorded | None, current | None,
              first_change | None, run_ref | None, located | None, candidates | None,
              git_error | None, demoted_by | None

CheckDetail   v = 1, head, recorded_commit, recorded_is_ancestor | None, shallow, rerun_tests,
              locator_version, findings (sorted by anchor_id), decisive (anchor ids),
              runs (sorted by node), truncated
```

All frozen, with slots. `located` is `[start_line, end_line]` of the span at the head, 1-based. `candidates` is the count of landmark matches for an undotted symbol (Question 4). `run_ref` names the entry in `runs`. `CheckDetail` has no `outcome` field; `to_json(outcome)` writes it, and `from_json(d, outcome)` recomputes `rank_outcome` over the parsed findings and raises `DetailMismatch` when they disagree.

Stored JSON is `CheckDetail` with sorted keys and no spaces. It holds hashes, commit ids, paths, symbols, reasons, dates and short excerpts. It holds no source text. Excerpts and subjects are dropped when the document would pass 64 KiB (R1.6).

## 4. Dispatch table as implemented

One function per kind, each returning one `AnchorFinding` and never raising a verdict from an exception.

| Kind | Facts read | Rule, in order | Findings |
| --- | --- | --- | --- |
| `path_blob` | `shallow`, `tree_entry(path)`, `object_exists(blob_sha)` | shallow: `UNRESOLVED/SHALLOW`. Entry absent: `GONE/FILE_ABSENT`. Entry not a blob: `GONE/TYPE_CHANGED`. Tree unreadable: `UNRESOLVED/TREE_UNREADABLE`. Recorded object missing: `UNRESOLVED/RECORDED_OBJECT_MISSING`. Current sha differs: `DRIFT` (plus first change). Else `MATCH` | as listed |
| `symbol_span` | `shallow`, `tree_entry(path)`, `read_blob(sha)` | shallow: `UNRESOLVED/SHALLOW`. Entry absent: `UNRESOLVED/FILE_ABSENT`. Not a blob: `UNRESOLVED/TYPE_CHANGED`. Over 2 MiB: `UNRESOLVED/TOO_LARGE`. Locator miss: `UNRESOLVED/<locator reason>`. Span sha differs: `DRIFT` (plus first change). Else `MATCH` | as listed |
| `test_node` | `tree_entry(file)`, `read_blob(sha)`; with `rerun`: `run_test(node)` | Selector unresolved: `UNRESOLVED/TEST_NOT_FOUND`. Not `.py`: `UNRESOLVED/UNSUPPORTED_TEST_FRAMEWORK`. Not rerun: `RESOLVED/NOT_RERUN`. Rerun: classified by 8.3 | as listed |
| `config_key`, `external` | none | `UNRESOLVED/NO_REPO_EVIDENCE` | one |
| any other | none | `UNRESOLVED/UNSUPPORTED_KIND` | one |

Two things in the table differ from the decided pseudocode on purpose. A `symbol_span` whose file is absent is `UNRESOLVED/FILE_ABSENT`, not `GONE`, as decided (Question 6). The `shallow` row for `path_blob` and `symbol_span` is the decided blanket degradation (Disagreement 1).

### 4.1 Order of operations inside `evaluate_claim`

1. If the claim has no anchors: one synthetic finding, `UNRESOLVED/NO_ANCHORS`.
2. Evaluate every anchor with the table. Collect findings. No early return.
3. `apply_precedence(findings)`: for every `DRIFT` finding of kind `path_blob` whose path equals the path of a `symbol_span` anchor of the same claim, replace it with a copy whose verdict is `CONTEXT`, reason `SPAN_DECIDES`, `demoted_by` the span's anchor id, and keep `recorded` and `current`. No other finding changes.
4. `rank_outcome(findings)`.
5. `decisive` is the ids of the findings whose verdict produced the outcome, sorted, empty for `VALID`.

The first-change lookup happens only for `DRIFT` findings that survive step 3, so a demoted blob does not cost a `rev-list`. To make that possible the precedence step runs on findings that carry `first_change=None`, and first changes are attached to the survivors afterwards. A `path_blob` survivor takes the first A7 candidate. A `symbol_span` survivor takes the first A7 candidate at which its span hash differs from the recorded one (A12), so the drift line names the commit that changed the symbol and never a neighbour edit; this is the precedence rule applied to the timeline.

## 5. The ranking

```python
_ORDER = (                       # most severe first
    (Verdict.GONE,       Outcome.GONE),
    (Verdict.REFUTED,    Outcome.REFUTED),
    (Verdict.DRIFT,      Outcome.STALE),
    (Verdict.UNRESOLVED, Outcome.UNVERIFIABLE),
)

def rank_outcome(findings) -> Outcome:
    if not findings:
        return Outcome.UNVERIFIABLE            # never VALID from nothing
    seen = {f.verdict for f in findings}       # a set: row order cannot matter
    for verdict, outcome in _ORDER:
        if verdict in seen:
            return outcome
    return Outcome.VALID                       # only neutral verdicts remain
```

Why this is total and order-independent: the outcome depends on the set of verdicts present, the iteration order of `_ORDER` is fixed, and every verdict is either in `_ORDER` or neutral. Every finding set therefore maps to exactly one outcome. Property 3 is tested on this function with random verdict multisets and random permutations, and on `evaluate_claim` with random anchor orders.

`CONTRADICTED` is not in `Outcome`, so no code path can return it, and `trace_store.insert_check` would reject it anyway (R9.5 of that spec).

## 6. Git

### 6.1 Environment and runner

All git goes through one function `_git(args, *, stdin=None, timeout)` that builds `["git", "-C", repo, *args]`, runs with `shell=False`, `capture_output`, `LC_ALL=C`, `GIT_OPTIONAL_LOCKS=0`, `GIT_TERMINAL_PROMPT=0`, `GIT_LITERAL_PATHSPECS=1`, `GIT_NO_LAZY_FETCH=1`, and returns `(exit_code, stdout_bytes, stderr_text_truncated)`. A timeout raises `GitTimeout`. The runner is a constructor argument of `GitSession`, so tests substitute one that records every vector and can raise `KeyboardInterrupt` at call number n.

`GIT_LITERAL_PATHSPECS=1` stops a path containing `*` or `:(magic)` from being read as a pattern. Default timeouts: 10 s, and 30 s for `rev-list`.

### 6.2 The argument vectors

`<R>` repository, `<H>` head hash, `<C>` recorded commit hash, `<P>` a path from an anchor. Each was run against a scratch repository while writing this spec.

| Id | Vector | Exit code meaning | Used for |
| --- | --- | --- | --- |
| A1 | `git --version` | 0 and a version of at least 2.30, else `GitUnavailable`. Once per process | minimum version |
| A2 | `rev-parse --verify --quiet HEAD^{commit}` | 0: stdout is `<H>`. 1: no commit yet, `GitUnavailable`. Other: `GitError`. The only place the literal `HEAD` appears | head |
| A3 | `rev-parse --is-shallow-repository` | 0 and stdout `true` or `false`. Anything else: `GitError` | shallow |
| A4 | `ls-tree -z --full-tree <H> -- <P1> ... <Pn>` (n at most 200) | 0: parse `<mode> <type> <sha>\t<path>` records; no record for a path means absent. Non-zero: retry each path alone; a path that still fails is `TREE_UNREADABLE` | path presence, current blob sha, type |
| A5 | `cat-file --batch-check`, stdin one name per line: each recorded `blob_sha`, and `<C>^{commit}` for each recorded commit of a drifted anchor | 0: a line `<name> <type> <size>` or `<name> missing`. Non-zero: `GitError` | object existence, recorded commit existence |
| A6 | `cat-file --batch`, stdin one blob sha per line | 0: for each, `<sha> <type> <size>\n` then `size` bytes then `\n`, or `<sha> missing\n`. A `missing` is `SOURCE_UNREADABLE`. Non-zero: `GitError` | source for the locator and test resolution |
| A7 | `rev-list --reverse <C>..<H> -- <P>` | 0: the whole stdout, oldest first, is the candidate list; for a `path_blob` the first line is the first change; empty means `NO_COMMIT_IN_RANGE`. Non-zero: `first_change` unavailable (`GIT_ERROR`, or `TIMEOUT`), outcome unaffected | first drift candidates |
| A12 | `cat-file --batch`, stdin `<c>:<P>` for every A7 candidate of a drifted `symbol_span` with more than one candidate | parsed as A6; a `missing` counts as a changed span. Non-zero: `GitError` | first commit where the span hash changed |
| A8 | `log --no-walk=unsorted -z --format=%H%x1f%cI%x1f%s <c1> <c2> ...` | 0: NUL-separated records. Non-zero: dates and subjects unavailable, commit ids kept | date and subject |
| A9 | `merge-base --is-ancestor <C> <H>` | 0 ancestor, 1 not an ancestor, other: unknown (`null`) | `recorded_is_ancestor` |
| A10 | `status --porcelain=v1 -z --untracked-files=no --ignore-submodules=all` | 0: empty stdout means clean. Non-zero: `GitError`. Deep checks only | `WorktreeDirty` |
| A11 | `rev-parse --verify --quiet HEAD^{commit}` again after test runs (same as A2) | compared with `<H>`; different: `HeadMoved` | deep checks only |

A7 is the decided command with the literal `HEAD` replaced by the resolved hash. No `-n`, no `--max-count`, no `--first-parent`, no `--follow`. The whole stdout is read before taking the first line, because `--reverse` reorders after traversal. Default history simplification applies, so on a merge whose result discards a side branch's change to the path, that side branch's commit is not listed. The reported commit is still a real change to the path, and may not be the earliest on every branch. This is a documented limit (Failure modes, H3).

In this table, rows A3 to A6 and A8 to A9 are skipped when no anchor needs them. A claim with only `test_node` anchors runs A2, A3 (the shallow flag is still recorded), A4 and A6.

### 6.3 Telling a missing path from a missing commit

`rev-parse HEAD:path` returns the same failure for both. The engine avoids it.

1. The head is a hash obtained by A2 with `^{commit}`, so it exists.
2. Recorded objects and recorded commits are checked by A5, where `missing` is positive evidence for a well-formed hash.
3. The tree is read by A4. Exit 0 with no record for a path means the path is absent from the head tree. Exit non-zero means a tree object along the path could not be read.

At no point is stderr text parsed. Stderr is kept (500 characters) in `git_error` for people.

One quirk found while checking: when the pathspec list contains both a directory and a path under it, `ls-tree` emits only the deeper entry. A `path_blob` on a path that has become a directory, while another anchor names a file inside it, is therefore seen as absent (`GONE/FILE_ABSENT`) rather than `GONE/TYPE_CHANGED`. The outcome is the same.

### 6.4 Cheapness and what is cached

| Fact | Cost | Lifetime |
| --- | --- | --- |
| git version | one process | the Python process (a version does not change under us) |
| head hash, shallow flag | one process each | one session |
| tree entries | one `ls-tree` per 200 paths | one session, keyed by `(H, path)` |
| object existence | one `cat-file --batch-check` for all recorded hashes | one session |
| blob content | one `cat-file --batch` for all needed blobs | one session |
| first change | one `rev-list` per distinct `(C, P)`, plus one `cat-file --batch` per drifted span whose path has more than one candidate | one session |

Nothing survives a session. The repository can change between two checks: a branch moves, a gc prunes an object, a clone is deepened. A cached "this object exists" or "this repo is shallow" would be the exact kind of stale fact the product exists to refuse. The cost is a handful of processes per call, which the batch design (section 10) amortises. `fsck`, `gc`, `count-objects` and `cat-file --batch-all-objects` are never run.

## 7. The symbol locator

About 60 lines, standard library, no parser. All of it is in `locate(source, language, symbol)`.

### 7.1 Language and normalisation

Language from the file extension: `.py` is Python (indentation); `.ts .tsx .js .jsx .mjs .cjs` is JavaScript family (braces); `.go` is Go (braces). Anything else is `UNSUPPORTED_LANGUAGE`.

Decode the blob with `utf-8`, `errors="surrogateescape"`. Strip one leading U+FEFF. Replace `\r\n` with `\n`. Split on `\n`.

`normalise(lines)`: for each line, `rstrip(" \t\r\f\v")`; drop trailing blank lines; join with `\n`; no trailing newline; hash `sha256(text.encode("utf-8", "surrogateescape"))` as lowercase hex. Leading indentation is kept. `LOCATOR_VERSION = 1` is stored in every detail. The normalisation is pinned by a golden test, because changing it turns every recorded `span_sha` into false drift and no column records the version a hash was made with.

### 7.2 Landmarks

`NAME` is `re.escape(name)` followed by a negative look-ahead for an identifier character (`[A-Za-z0-9_]`, plus `$` for JavaScript).

| Language | Landmark, anchored at line start after indentation |
| --- | --- |
| Python | optional `async`, then `def` or `class`, then `NAME` |
| JavaScript family | optional `export`, optional `default`, optional `async`, then `function` (optionally followed by `*`), `const`, `let`, `var` or `class`, then `NAME` |
| Go | `func` then `NAME`, or `const` then `NAME` |

Go methods (`func (r *T) name`), Go types, and TypeScript class methods have no landmark in v1. They return `SYMBOL_NOT_FOUND`.

### 7.3 Python, undotted

The first line in file order that matches the landmark, at any indentation, is the hit. `candidates` records how many lines matched.

### 7.4 Python, dotted

`Outer.name` (and deeper, `A.B.name`):

1. Locate `class Outer` as in 7.3.
2. Compute its block (7.5). The class body's indentation is that of the first non-blank, non-comment line after the header.
3. Search only the block, and only lines whose indentation equals the body's, for a `def` or `class` named `name`. The first is the hit.
4. For further segments repeat inside the previous hit's block.

A same-named definition outside the block, or in a nested function inside the block, is never matched. That is what makes `CliRunner.__init__` hash `CliRunner`'s own method in H10.

### 7.5 Python block end

Let `h` be the hit line and `ind(h)` its indentation with tabs expanded to 8.

1. Header. From `h`, track bracket depth over `([{` and `)]}`, ignoring characters inside simple quotes on the same line and everything after a `#` outside quotes. The header ends at the first line where depth is zero or less. Cap 400 lines, else `CAP_EXCEEDED`.
2. Body. From the line after the header, advance while the line is blank or `ind(line) > ind(h)`.
3. The slice is `lines[h : j]` with trailing blank lines removed.

Step 1 corrects the decided rule (Disagreement 2). Without it, black-style output
```
    def __init__(
        self,
        input=None,
    ) -> None:
        ...
```
ends at `) -> None:`, because that line is at the `def`'s indentation, and the slice would exclude the body.

Known limits: a line of a multi-line string that starts in column 0 ends the block early; decorators above the `def` are not part of the span; a comment at a lower indentation than the body ends the block.

### 7.6 Brace languages

From the hit line, scan for the first `{`. If a line ending in `;` is reached before any `{` and no brace has opened, the slice ends at that line. Otherwise count `{` and `}` from the first `{`; the slice ends at the line where the depth returns to zero. Cap 400 lines from the hit, else `CAP_EXCEEDED`. Braces in strings, template literals and comments are counted. The H15 history documents the case where a brace in a template literal changes the span.

### 7.7 Test selectors

`test_selector_resolves(file_source, node_parts)` is the locator applied to the `::`-separated parts: classes through 7.4, the last part with any trailing `[...]` removed. It is a static check. Pytest is not started.

## 8. Test nodes and `rerun_tests`

### 8.1 One node, one process

`a.test_node` is `"<path>::<part>[::<part>...]"`. The file part passed the store's path normalisation at write. The argument vector is

```
<python> -m pytest -p no:cacheprovider -q --junitxml=<tmp>/report.xml --rootdir <R> -- <node>
```

with `cwd=<R>`, `stdin` closed, output merged into one temporary file, `start_new_session=True` so the process leads its own group, and the caller's environment with `PYTHONDONTWRITEBYTECODE=1` added. The node is one argument, after `--`, so a node starting with `-` cannot become an option and nothing passes through a shell. The repository's own pytest configuration is left in place. `-o addopts=` is not passed, because a repository that needs a plugin flag to run its tests has to be run the way it runs them, and a failure to do so is `UNVERIFIABLE`.

On timeout the engine calls `os.killpg(pgid, SIGKILL)`, waits, and records `timed_out`. The process group is also killed in a `finally` on any other exit, including `KeyboardInterrupt`.

### 8.2 Before running

1. The claim has at least one `test_node` anchor that resolved statically. A node that did not resolve is never run.
2. A10: the tracked work tree is clean, else `WorktreeDirty`. Untracked files do not count.
3. After all runs, A11: the head is unchanged, else `HeadMoved`.

### 8.3 Classification, in this order

| Condition | Verdict, reason |
| --- | --- |
| Interpreter not found, or process did not start | `UNRESOLVED`, `TEST_INTERPRETER` |
| Timed out | `UNRESOLVED`, `TEST_TIMEOUT` |
| Exit 5 | `UNRESOLVED`, `TEST_NOT_COLLECTED` |
| Exit 4 or exit 2 | `UNRESOLVED`, `TEST_COLLECTION_ERROR`. pytest is unpinned in this repository, so both codes take one label. Measured with pytest 9.2.0: a node id in a module that will not import exits 4 ("found no collectors"); the same module run by file exits 2. Exit 4 also covers a bad node id, an unknown option and a missing plugin flag |
| Exit 3 | `UNRESOLVED`, `TEST_INTERNAL_ERROR` |
| Exit 0 or 1, report missing or unparseable | `UNRESOLVED`, `TEST_NO_REPORT`. Includes `No module named pytest`, which exits 1 with no report |
| Report has at least one `<failure>` | `REFUTED` |
| Report has `<error>` and no `<failure>` (fixture or setup error) | `UNRESOLVED`, `TEST_ERROR` |
| Report has a passing case, no failure, no error | `PASSED` |
| Report has only skipped or expected-to-fail cases | `UNRESOLVED`, `TEST_SKIPPED` |
| Report has no cases | `UNRESOLVED`, `TEST_NOT_COLLECTED` |
| Any other exit code | `UNRESOLVED`, `TEST_INTERNAL_ERROR` |

The junit report is the discriminator because pytest's exit code 1 covers both a failed assertion and a fixture error, and the report separates them (`<failure>` and `<error>`). `passed` is cases minus failures, errors and skips, and `failed` is failures plus errors; both are NULL when no report was read. A `ModuleNotFoundError` raised inside a test body is a `<failure>` and so is `REFUTED`. The cited behaviour is gone in that case, and the engine does not read exception text to decide otherwise.

### 8.4 Why it is off by default

A test run takes seconds where the static checks take milliseconds. It executes repository code in the gateway's environment. It depends on an interpreter, installed plugins and the machine. A flaky test would make the same claim disagree with itself, which breaks the determinism claim, and the result is then fixed at that head by the check-identity rule. Recall never passes `rerun_tests`. The Re-check job passes it for claims where `needs_rerun` is true.

`needs_rerun(conn, repo, claim_id)`: for each `test_node` anchor, `git rev-list -1 <C>..<H> -- <file>` is non-empty. It does not change any outcome.

## 9. Persistence

### 9.1 Who owns the insert

The engine computes. The store inserts. The engine never writes SQL.

```mermaid
sequenceDiagram
    participant J as caller (tool, job, record_claim)
    participant E as validity
    participant G as git / pytest
    participant S as trace_store
    J->>E: check_many(conn, repo, ids, rerun)
    E->>G: A2 head, A3 shallow
    E->>S: get_claim, get_anchors, get_docket, list_checks (reads)
    Note over E: identity exists for (claim, head, mode)? use stored row, skip work
    Note over E: QUARANTINED? compute only, persisted=False
    E->>G: A4 A5 A6 A7 A8 A9 (batched, no transaction open)
    opt rerun_tests
        E->>G: A10 status, one pytest per node, A11 head
    end
    Note over E: evaluate every claim, rank, build CheckDetail
    E->>S: write_txn
    loop each result
        E->>S: insert_check(claim, head, outcome, detail, reran)
        opt created and test runs
            E->>S: insert_evidence(kind=test_run, cmd, exit, passed, failed, digest)
        end
    end
    S-->>E: commit (checks, evidence, dockets, seals together)
    E-->>J: [CheckOutcome]
```

### 9.2 The row

`insert_check(claim_id, head_at_check=<H>, outcome=<Outcome value>, detail=<CheckDetail.to_json(outcome)>, reran_tests=<mode>)`. `<H>` is the hash resolved at the start of the session, not the head at commit time. `checked_at` is left to the store's clock.

For each `TestRun` in the detail: `insert_evidence(claim_id, kind="test_run", cmd=<shlex-joined argv>, exit_code, passed, failed, output_digest)`, called only if `insert_check` returned `created=True`. The store refuses evidence otherwise (`EvidenceWithoutCheck`), so the engine cannot add duplicate evidence on a repeat. Because the store keeps no link from evidence to a check, each finding's `run_ref` carries the `output_digest`, and the Inspector can join on it.

Same claim twice within a second:

1. The second call's identity read (`list_checks`, filtered in Python by head and mode) finds the first row and returns it with `created=False`. No git, no test.
2. If both calls got past the read at the same moment, both compute, both reach `insert_check`, the store's unique index lets one create the row, and the other receives that row with `created=False`. Its computed result is discarded, and it writes no evidence. If the two outcomes differ, the stored one is the answer.
3. If `HEAD` moved between the calls, or the mode differs, the identity differs and a second row is appended. That is intended.
4. The only failure is `StoreBusy` after 5 s, with no row written.

### 9.3 Interruption

There is no state in which a row exists and the check is unfinished. Everything slow happens before the transaction, and the transaction holds only inserts. Specifically:

- A timeout, signal, `KeyboardInterrupt` or exception during git or pytest propagates out of `check_many` before `write_txn` is entered. Nothing was written.
- `KeyboardInterrupt` inside `write_txn` rolls back (Question 11). `SIGKILL` during the transaction leaves an uncommitted WAL frame that recovery discards.
- Child process groups are killed in `finally`. Temporary directories are removed in `finally`.
- No "started" or "running" marker is ever written.

### 9.4 Quarantined claims

`trace_store.project_dockets` decides quarantine: a claim with no `path_blob`, `symbol_span` or `test_node` anchor is `QUARANTINED`, and `WriteTx.insert_claim` writes that docket, and `record_claim` does not call a checker for it. The engine does not repeat the rule. It reads `get_docket(claim_id).state`. If it is `QUARANTINED`, the engine still computes (every anchor then resolves to `UNRESOLVED/NO_REPO_EVIDENCE`, so the answer is `UNVERIFIABLE`, "the same answer by a slower road") but returns `persisted=False` and never calls `insert_check`, which would raise `QuarantinedClaim`.

## 10. Batch

`validate_many(conn, repo, claim_ids, rerun_tests=False)`:

1. De-duplicate ids. Raise `UnknownClaim` for any missing, before git.
2. One session: A2, A3.
3. Load each claim's anchors. Collect the distinct set of paths (`path_blob`, `symbol_span`, and the file part of each `test_node`), the distinct recorded blob hashes, and the distinct recorded commits.
4. A4 over the paths in chunks of 200. A5 once over the hashes and recorded commits that matter. A6 once over the distinct blobs that a `symbol_span` or `test_node` anchor needs, skipping any that A5 or A4 already showed unreadable.
5. Evaluate each claim against the memoised facts. Drift anchors request A7 for their `(C, P)`; a memo means each pair runs once. A drifted span with more than one candidate adds one A12, memoised by `(C, P, symbol, span_sha)`. After all claims, one A8 for all first-change commits and one A9 per distinct recorded commit.
6. Return results sorted by `claim_id`.

Outcome independence: a claim's findings are a function of its own anchors and of memoised facts keyed by `(head, path)`, `sha` or `(commit, path)`. No fact is an accumulator, and the memo is filled the same way whatever the visiting order. Property V1 permutes ids and compares to single `validate` calls.

Budget for the fixture screen (50 claims, 40 distinct paths, 10 drifted paths, 5 distinct recorded commits):

| Process | Count |
| --- | --- |
| A2 head | 1 |
| A3 shallow | 1 |
| A4 `ls-tree` | 1 (40 paths, one chunk) |
| A5 `cat-file --batch-check` | 1 |
| A6 `cat-file --batch` | 1 |
| A7 `rev-list` | at most 10 |
| A8 `log --no-walk` | 1 |
| A9 `merge-base` | at most 5 |
| A12 span walk | 0 (each drifted path has one candidate) |
| Total | at most 21; stated bound 25 |

The wall-time target is 500 ms on the 2,000-commit fixture, which at roughly 5 to 10 ms per process is the same arithmetic. The count is asserted in the test suite and the time is reported by a non-gating benchmark, because time varies by machine and the count does not.

`check_many` runs `validate_many`'s steps, then one `write_txn` for the batch (R16.6). A batch with a `QUARANTINED` claim returns it with `persisted=False` and inserts the rest.

## 11. Cost on a repository with 50,000 commits

The first-drift query is one `rev-list` per drifted path. I built a 50,000-commit repository with `git fast-import` (200 files in `pkg/`, one `src/target.py` touched in 3 commits, one `pkg/f1.txt` touched 250 times), git 2.56.0 on this machine, and timed `git rev-list --reverse <root>..main -- <path> ` with the recorded commit at the root, the worst case. The repository has a flat tree, so deeper trees would cost more.

| Case | No commit-graph | Commit-graph with changed-path Bloom filters |
| --- | --- | --- |
| Path with 2 changes after the root | 214 ms | 20 ms |
| Path with 249 changes | 318 to 336 ms | 32 to 33 ms |
| Recorded commit 100 back from head | 7 ms | 7 ms |

"No commit-graph" was forced with `-c core.commitGraph=false`. My first, unforced run took 20 to 26 ms, which suggests the freshly built repository already had a commit-graph from automatic maintenance. Not every clone will.

Cost therefore follows the length of the range `<recorded>..<head>`, not the size of the repository, and ranges are normally short. The case that hurts is an old claim in a large repository.

The single mitigation, if the Evidence Inspector feels slow: run `git commit-graph write --reachable --changed-paths` once after a clone or fetch (or let `git maintenance` do it). It cuts the measured time by roughly ten times and adds no code and no cache to the engine. Scheduling it belongs to the sweep and is deferred.

## 12. Interface consumed from `trace_store`

Exactly what the engine calls, and the behaviour it relies on.

| Call | Behaviour relied on |
| --- | --- |
| `get_claim(conn, claim_id)` | returns an object with `claim_id`, `repo_id`, `commit_sha`, or `None` |
| `get_anchors(conn, claim_id)` | returns anchors ordered by `anchor_id`, each with `anchor_id`, `kind`, `path`, `symbol`, `blob_sha`, `span_sha`, `test_node`, `value` |
| `get_docket(conn, claim_id)` | returns a row with `state`, or `None` |
| `list_checks(conn, claim_id)` | returns checks with `head_at_check` and `reran_tests`, for the identity short-circuit |
| `write_txn(conn)` | `BEGIN IMMEDIATE`; commit on exit; roll back on exception (and, by Question 11, on `BaseException`); raises `NestedTransaction` if a transaction is open; raises `StoreBusy` after the busy timeout |
| `WriteTx.insert_check(claim_id, *, head_at_check, outcome, detail, reran_tests, checked_at=None)` | returns `(CheckRecord, created)`; returns the existing row with `created=False` for a repeat identity; refreshes dockets in the same transaction; rejects outcomes outside the five; raises `QuarantinedClaim` and `UnknownClaim` |
| `WriteTx.insert_evidence(claim_id, *, kind, cmd, exit_code, passed, failed, output_digest)` | only after a created check in the same transaction |
| `utc_timestamp` | the millisecond `Z` format |

Non-blocking gaps found in the trace-store spec (none needs a change before this one can be built):

1. The record types are "frozen dataclasses" with no field list. Assumed to mirror the columns.
2. There is no read of a check by identity. `list_checks` plus a Python filter does the job.
3. The type of `CheckRecord.detail` on read is not stated. The engine accepts a string or a dict.
4. Evidence is not linked to its check. The engine puts the output digest in the finding.
5. `write_txn` rolling back on `BaseException` is implied by "any exception" and should be confirmed.

## 13. Failure modes deliberately not handled

- **Repository code runs during a deep check.** pytest imports the repository's modules. There is no sandbox, no network denial, and no resource limit beyond the timeout and process-group kill. A hostile repository can do harm.
- **Frozen answers.** Anything that makes a check `UNVERIFIABLE` at one head and is later fixed without moving `HEAD` (a deepened clone, a restored object, a corrected interpreter, a flaky timeout) stays `UNVERIFIABLE` for that head and mode (Disagreement 4).
- **Dirty work tree for static checks.** Static checks read the head tree, not the work tree. A belief formed on uncommitted edits was recorded against the committed blob, and the engine cannot know. The same note appears in the trace-store spec.
- **Renames.** A renamed file is `GONE` at its old path. There is no rename tracking and no `--follow`.
- **Merges.** The first-drift query uses default history simplification and may omit a side branch's commit when the merge discards it (H3).
- **Moved functions.** A function moved to another file is `UNVERIFIABLE` at the old path, not located elsewhere.
- **Locator limits.** Column-0 lines inside multi-line strings, decorators, comments at a lower indentation, braces inside strings and template literals, Go methods and types, TypeScript class methods, and dotted symbols outside Python.
- **Normalisation changes.** A future change to normalisation turns recorded span hashes into false drift. A golden test guards the current rules, and nothing records the version a hash was made with.
- **Partial clones.** Where the installed git ignores `GIT_NO_LAZY_FETCH` (before 2.44), a missing object in a partial clone can trigger a network fetch.
- **Case-insensitive filesystems.** Tree lookup is case sensitive, so a case-only rename is `GONE`.
- **Test selection.** Only pytest. Parametrised nodes run as a group. A repository configuration that deselects the node gives `TEST_NOT_COLLECTED`.
- **Submodules and worktrees.** A path inside a submodule is a `commit` entry, so it is `GONE/TYPE_CHANGED`. Linked worktrees are not specially treated.
- **Detail over 64 KiB.** Excerpts and subjects are dropped first. A claim with thousands of anchors would still produce a large row.
- **Clock.** Durations and timeouts use a monotonic clock. Commit dates come from git and are not validated.

## 14. What I would cut if this had to ship in one day

Keep: the ranking function, the per-anchor dispatch for `path_blob`, `symbol_span` and `test_node` without rerun, the precedence rule, fail-closed handling, the one `insert_check` write, and the interruption behaviour. Those are the claims the demo makes.

Cut, in this order:

1. `rerun_tests` and all of section 8. Leave the parameter and raise `NotImplementedError` for `True`. `REFUTED` stays in the enum and is unreachable, which the write-up must say.
2. Batch dedup. `validate_many` becomes a loop over `validate`. Cost goes from about 20 processes to about 5 per claim, and the 25-process test goes.
3. The `merge-base` call and `recorded_is_ancestor`.
4. Dates and subjects (A8). Show the first-change commit hash only.
5. The `ls-tree` per-path retry. A non-zero exit marks all paths in the chunk `TREE_UNREADABLE`.
6. `needs_rerun`, `compute_span_sha` as a separate export, and the brace-language locator (TypeScript, Go). Python only, others `UNSUPPORTED_LANGUAGE`.

Do not cut: the empty-anchor guard, the object-existence check before the hash comparison, the multi-line-header rule in the locator, the "no transaction across a subprocess" rule, and the single `rank_outcome` function. Skipping any of them yields an engine that looks right and returns `VALID` when it should not.
