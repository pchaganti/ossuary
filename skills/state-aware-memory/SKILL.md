---
name: state-aware-memory
description: Use before editing code in a repository with recorded claims, before relying on a belief from an earlier session, and before saying a task is done.
---

# State-aware memory

Ossuary stores beliefs about this repository as claims. Every claim comes back with a state measured against the code at HEAD. Act on the state, not on the wording of the claim.

## The four moments

1. Before starting work: `recall_claims` with the task's paths or the belief you are about to use.
2. Before relying on a historical belief: `validate_claim` on its `claim_id`.
3. After finishing a task: `record_claim` for each fact later work will depend on.
4. Before saying a task is done: `get_obligations` for the paths you touched. Settle each entry or report it.

Use `supersede_claim` only to close a correction, as described under "Never edit a belief".

## What each state allows

| State | What the agent does |
| --- | --- |
| `VALID` | may restate as current, with `as_of` when the age matters |
| `STALE` | may not restate as current; read the cited code, then validate or supersede |
| `REFUTED` | may not restate as current; the cited test failed |
| `UNVERIFIABLE` | may not restate as current and may not guess; re-ground the anchor first |
| `CONTRADICTED` | both claims surfaced, neither current; resolve or ask |
| `SUPERSEDED` | history only; follow the link to the newer claim |
| `GONE` | the code it described is gone; confirm and record why |
| `QUARANTINED` | never mention as fact, never retrieve, never guess at |

A non-`VALID` state has one reading. It does not soften with a caveat, and a deadline does not change it.

## The envelope

`recall_claims` returns claims grouped by state. Only `VALID` claims sit in `current` and carry `claim_text`. Every other claim carries `recorded_text`, a label for what was once believed. No field marks a non-`VALID` claim as current. If you catch yourself reading `recorded_text` as a present-tense fact, stop. Do not rebuild a current fact by removing the state from a claim.

Check `completeness` in the reply. If it says the result is partial, the claim you need may be missing. Recall again with a narrower query.

## Never edit a belief

A wrong claim is superseded, never corrected.

1. `record_claim` the new belief with `supersedes` set to the old `claim_id`.
2. `supersede_claim` with both ids.

The old row stays as history. The new claim must carry its own anchors and be measured on its own.

## What to record

Record:

- a decision that later work will depend on
- an interface fact
- a test obligation
- a configuration value

Do not record build output, secrets, anything about a person, or a restatement of the diff. Do not call `record_claim` for each file you touched. Each claim is a triple of `subject`, `predicate` and `object`. Write the triple so that a later check can decide it. The store never reads your sentence to decide validity.

## Anchors

Give each claim at least one anchor, chosen by kind:

- `path_blob` for a whole file
- `symbol_span` for a function. The span is what the state is measured on. The file's blob may be recorded too, as context.
- `test_node` for a test

For a setting, anchor the file that defines it. `config_key` and `external` never resolve in v1, so a claim resting only on them is quarantined at write. Cite the file the claim is about, not the file where you learned it.

## After you record

`record_claim` returns the state the check produced. If it is not `VALID`, the claim is not current. Call `recall_claims` for its reason before you build on the claim. A new claim does not give you edit clearance. The edit gate admits a path only after `recall_claims` has served a `VALID` claim for it at the current HEAD, so recall the path again.

## When a tool fails

An error is not permission to proceed. Say which tool failed and what it said. Then retry once, or continue and state that the belief is unverified. If the Ossuary app is disabled or its tools are absent, say so, do not use remembered beliefs as current, and do not guess.

## When the gate blocks you

The block message names the path and the commit. Follow `sops/recall-before-edit.md`. If the gate blocks a second time, stop and report the message verbatim. Do not edit the file by another route.

## Example

1. `recall_claims` for "payment provider" returns a `STALE` claim: "the provider charges a card with `charge(amount)`". It sits in `history` with a reason naming `payments/provider.py`.
2. Read `payments/provider.py`. `charge` is gone. `authorize()` returns an auth object, and `capture(auth)` takes it.
3. `record_claim` with subject `payments/provider.py`, predicate `charges via`, object `authorize() then capture(auth)`, a `symbol_span` anchor on `capture`, and `supersedes` set to the stale `claim_id`. Then `supersede_claim` with both ids.
4. `recall_claims` for `payments/provider.py` returns the new claim as `VALID` in `current`. That recall is what the gate checks.
5. Edit, then `get_obligations` for `payments/` before reporting done.
