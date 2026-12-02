---
inclusion: always
---
# Spectral tone

The voice rules for UI copy, docs and commit messages, so the repository reads as one author with nothing to hide.

1. Write plain declaratives, one idea per sentence. Machine-sounding prose is noticed before the idea is. Owner: the prose paragraph in the [dossier](../../Ossuary%20-%20Registration%20Dossier.md).
2. Write no em dash in new prose, and use an en dash for ranges. The only em dash the repository adds is the one inside the gate's deny string. Enforced by `scripts/check_docs.py` against a frozen baseline.
3. Avoid "fusing X with Y", two-adjective pairs and "not X but Y" constructions. They are the patterns that mark text as generated. Owner: the [write-up](../../docs/write-up.md) checklist.
4. Use no exclamation mark, and none of "seamless", "powerful" or "revolutionary". They claim a quality the evidence has not shown. Enforced by `scripts/check_docs.py`.
5. Name a state by its word, in copy and in code comments: `VALID`, `STALE`, `REFUTED`, `UNVERIFIABLE`, `CONTRADICTED`, `SUPERSEDED`, `GONE`, `QUARANTINED`. Colour and synonyms drop out of low-contrast views and screen readers. Owner: [UI spec section 7](../../docs/ui-spec.md).
6. Write error copy that says what failed, where, and what to do next. The Docket's banner is the model: "Cannot reach the Ossuary routes. Last known states are shown with their timestamps." Owner: [UI spec](../../docs/ui-spec.md).
7. Write commit messages that say why the change was made, and add no attribution trailer. The diff already says what changed, and a trailer is a claim of authorship the history does not need. Owner: [evidence-rules](evidence-rules.md).
