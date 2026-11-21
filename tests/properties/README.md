# Property suite, dossier section 9

Nine Hypothesis properties, one file each. Repositories come from `tests/repo_builder.py` and `tests/gitrepo.py`, under `tmp_path`, with fixed commit dates and `GIT_CONFIG_GLOBAL=/dev/null`. No network and no wall clock. `max_examples` is 25, set by `--property-examples`. Every run is derandomized, and every git-touching test has `deadline=None`.

```bash
.venv/bin/python -m pytest tests/properties -q
.venv/bin/python -m pytest tests/properties -q --property-examples 200        # a deeper run
.venv/bin/python -m pytest tests/properties -q --negative-control validate-valid   # must fail property 7 only
.venv/bin/python -m pytest tests/properties -q --negative-control recall-flat      # must fail property 6 only
```

Times are one run, 25 examples each, on the development MacBook (Python 3.13.13, git 2.56.0), from `--durations=0`. The whole directory took 29.40 s.

| # | File | Generator | Time |
| --- | --- | --- | --- |
| 1 | `property_01_scope.py` | 2 to 5 Python files, a random anchor set of `path_blob` and `symbol_span`, random edits and deletions to unanchored files | 4.31 s |
| 2 | `property_02_superseded.py` | 1 to 4 subjects with supersession chains of 1 to 3, random queries | 3.77 s |
| 3 | `property_03_replay.py` | 0 to 6 claims with random lifecycle and anchors, 0 to 12 random checks, no repository | 0.14 s |
| 4 | `property_04_hash.py` | `binary()` content plus empty, NUL and non-UTF8 examples, checked against `git hash-object` | 2.89 s |
| 5 | `property_05_recovery.py` | random original and changed bytes, an edit or a deletion, then the revert and two rechecks | 5.91 s |
| 6 | `property_06_envelope.py` | 1 to 6 claims with random fates (kept, edited, deleted, quarantined, superseded, contradicted), random queries | 3.88 s |
| 7 | `property_07_fail_closed.py` | a pruned blob (file unchanged or edited), a depth-1 clone, a deleted test node or an `external` anchor, plus 0 to 2 resolvable anchors | 3.98 s |
| 8 | `property_08_contradiction.py` | random insertion order, check order and query for two claims with one subject and predicate | 4.35 s |
| 9 | `property_09_lifecycle.py` | 0 to 8 projection claims and 0 to 16 checks, including empty histories, and permutations of both | 0.04 s |

Query words in properties 2, 6 and 8 are letter-only words of two or more letters. The first run drew `s0` and `V1`, which recall's tokeniser splits into nothing it searches. Recall then refused the query with `InvalidQuery` (recall-policy R1) and there was no response to check. The refusal is correct, and the generators were fixed, not the property.

`negative_controls.py` holds the two stubs. It is test code that only `--negative-control` installs; nothing under `backend/` imports it.
