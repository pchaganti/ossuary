---
inclusion: always
---
# Schema discipline

The trace store is append-only, and these rules are what an implementer reads before typing any SQL.

1. Never run `UPDATE`, `DELETE`, `INSERT OR REPLACE` or `ON CONFLICT DO UPDATE` against `claims`, `anchors`, `evidence`, `checks` or `ledger_seals`. The triggers abort each with "is append-only", and one successful edit makes the evidence chain rewritable. A correction is a new row plus a supersession. Owner: [trace-store R3](../specs/trace-store/requirements.md).
2. Treat `dockets` and `tickets` as the only mutable tables. `dockets` is rebuilt from `claims` plus `checks` by `rebuild_dockets` and never edited by hand, or property 3 stops holding. `tickets` is overwritten only by a fresh recall. Owners: [trace-store R11](../specs/trace-store/requirements.md), [recall-policy R14](../specs/recall-policy/requirements.md).
3. Write only inside `write_txn`: WAL on, `BEGIN IMMEDIATE`, `busy_timeout=5000`. Hold no write transaction across a subprocess, an HTTP call or a test run, or one slow git call locks every process out. A lock timeout is `StoreBusy`, never a retry loop. Owner: [trace-store design section 5](../specs/trace-store/design.md).
4. Store the triple and decide on the triple. Nothing reads `claim_text` to decide validity or contradiction, because parsing prose makes the answer depend on wording. Owner: [trace-store R5](../specs/trace-store/requirements.md).
5. Set `supersedes` at insert. `supersede_claim` asserts a link that already exists and never writes one, because a `claims` row cannot change. Owners: [trace-store R5.8](../specs/trace-store/requirements.md), [dossier section 8](../../Ossuary%20-%20Registration%20Dossier.md).
6. Append a check only through `WriteTx.insert_check`, so the check and its docket refresh commit together. Any other route lets `dockets` disagree with `checks`. Owner: [validity-engine R14](../specs/validity-engine/requirements.md).
7. Write timestamps as `YYYY-MM-DDTHH:MM:SS.mmmZ` and ids with `new_ulid`, never UUID. String order must equal time order, because "latest check" is the greatest `check_id`. Owner: [trace-store R4](../specs/trace-store/requirements.md).
8. Make every migration additive. On the five append-only tables it adds nullable or defaulted columns, indexes and triggers; `dockets` and `tickets` may be recreated and rebuilt. If a change needs a column dropped or a row rewritten, stop and write it as a question. Owner: [trace-store R2.9](../specs/trace-store/requirements.md).
