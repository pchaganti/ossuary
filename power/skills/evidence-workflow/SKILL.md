---
name: evidence-workflow
description: Use when you are about to rely on a remembered fact about a repository (from an earlier session, a note, a comment or your own summary), or when you have just learned something later work will depend on. Anchors the fact to a commit and a file hash and rechecks it before use.
---
# Evidence workflow

A remembered fact about code is a claim about a file at one moment. The file may have changed since. Treat the fact as a lead until a check has passed against the code at HEAD.

## 1. When to write a belief down

Write one when later work will depend on it and the code does not say it plainly:

- a decision ("retries live in the client, not the service")
- an interface fact ("`charge()` takes cents as an int")
- a test obligation ("changing `refund()` needs `tests/test_refund.py::test_partial`")

Skip anything a reader gets in one look at the file. Skip guesses; a guess is a question, so ask it.

## 2. Anchor it

Commit first, then anchor, so the hash describes committed content. A belief carries:

- the commit: `git rev-parse HEAD`
- the file blob hash: `git rev-parse HEAD:<path>`
- the symbol, when the belief is about one (function, class, constant name)
- the test node, when a test proves or guards it (`path::test_name`)
- one sentence in the form subject, predicate, object

## 3. Check it before relying on it

Preferred path, when the Ossuary MCP tools are present (`recall_claims`, `validate_claim`, `record_claim`, `supersede_claim`, `get_obligations`): use them. They check symbols and tests as well as files and keep the record in a store. Read each tool's schema for its arguments.

Fallback, when those tools are absent: run the script in this power's folder, from inside the repository.

    bin/check-claim <path> <recorded-commit> <recorded-blob-hash>

`bin/check-claim` sits two levels above this skill's folder. It prints one of:

- `VALID`: HEAD holds the recorded blob. The file is unchanged since the anchor.
- `STALE`: the blob differs. It names the first commit after the recorded one that touched the path.
- `GONE`: the path is not in HEAD.

What the fallback loses: it compares file hashes only. It does not see symbols, so a file can be `STALE` while your symbol is unchanged, and the reverse cannot happen. It does not run tests, so a test obligation is checked by running the test node yourself. It keeps no record, so you store the belief in a place you choose. It reads HEAD, so uncommitted edits are invisible to it.

## 4. When the check fails

1. Read the current code at the path. Start from the commit the script named: `git show <sha> -- <path>`.
2. Decide whether the belief is still true, changed, or gone.
3. Record the corrected belief with a fresh anchor, as in step 2.
4. Mark the old belief superseded by the new one. Keep the old text. A superseded belief is history, and deleting it hides that you once believed it.
5. If the corrected belief changes your plan, say so before acting.

A `STALE` result on a file you have not read is not a reason to stop. Read it, then decide.

## 5. Where to keep beliefs without the app

Use the notes file the project already has. If it has none, ask before creating one. One belief per line is enough:

    subject | predicate | object | path | commit | blob | symbol | test | status

`status` is `VALID`, `STALE`, `GONE` or `SUPERSEDED`. A superseded line names the line that replaced it.

## The one prohibition

Never state a belief as current without a check that passed in this session. "I remember" and "my notes say" are not checks. If you cannot run one, say the belief is unchecked and give its anchor commit.
