# Claims and the files that prove them

Every number and quote on the landing page, with the artifact in this repository that backs it. Each row names a file to read; where a command exists, run it instead of trusting the prose.

| The page says | Proves it | Check |
| --- | --- | --- |
| Kiro Crew 0.14.0 or newer | `minKiroCrewVersion` in `app.json` | `python3 scripts/doctor.py` prints the floor it read from the manifest |
| Five MCP tools | `BODIES` in `mcp/tools.py`, one schema per tool in `mcp/schemas.py` | `python3 scripts/verify_mcp_registration.py`, or doctor's line `MCP server ossuary answered ... with 5 tools` |
| Two hooks, PreToolUse and Stop | `HOOK_IDS` in `scripts/register_hooks.py`, both commands in `.kiro/hooks/ossuary_hook.py` | doctor prints both hook ids, their events and the interpreter each one runs on |
| One append-only SQLite ledger | the `*_no_update`, `*_no_delete` and `*_no_replace` triggers in `backend/trace_store.py` | open a copy of `data/ledger/ossuary.db` and run `UPDATE claims SET claim_text = 'x'`; it aborts with `claims are append-only` |
| Eight states, each named in words | `DOCKET_STATES` in `backend/trace_store.py` | the tuple holds `VALID`, `UNVERIFIABLE`, `STALE`, `REFUTED`, `CONTRADICTED`, `SUPERSEDED`, `GONE`, `QUARANTINED` |
| Observation and belief stay separate | the module docstring and `AUTHOR` in `backend/indexer.py`: index claims are written with `author_agent = "index"` and stay out of retrieval and out of the gate | record a belief, then index; the gate answers only for the belief |
| The indexer reads Python, JavaScript/TypeScript and Go, and skips `dist/` | `language_of` in `backend/validity.py`; `_build_output` in `backend/indexer.py` | point `repoPath` at a tree with a `dist/` bundle and index it |
| One claim per definition | `backend/indexer.py` writes one claim per leaf definition and skips a name that appears twice | `POST /api/apps/ossuary/index` returns `files`, `recorded` and `existing`; a second run records nothing |
| The Stop hook rechecks the files the commit changed | the stop branch of `.kiro/hooks/ossuary_hook.py` | after a commit, a moved definition reads `SUPERSEDED` and a definition that cannot be located reads `UNVERIFIABLE` |
| Drift band: `a43104e` at `31794ca`, `51d2669` at `8b54c29`, first change `efa2b90` | `replay/session.txt` and `replay/DOCKET.md`, built by `scripts/seed_replay.py` | `python3 scripts/make_fixture.py <dir> --check` reproduces the start sha in `fixtures/FIXTURE_SHA.txt` |
| Six claims, four commits | `replay/DOCKET.md` lists six rows; `scripts/seed_replay.py` builds the start commit and applies three changes | re-run the seed and count the rows |
| The demo runs 1:09 | the last cue of `assets/ossuary-demo.vtt` ends at `01:09.000` | open the VTT |
| `kirocrew app install <url>` | `name` and `version` in `app.json` | install from the public repository URL on a machine with no credentials for it |
| One install serves any repository a chat works in | `repo_for` in `backend/trace_store.py`, `repo_for` in `.kiro/hooks/ossuary_hook.py`, `resolve_repo` in `mcp/tools.py` | record a claim in a second repository and write to the same path there; the gate blocks against the second one, with `repoPath` still naming the first |
| The panel names the repository it reads | `GET /repos` in `backend/routes.py`, `ui/src/RepoPicker.tsx` | index two repositories and open the Docket; the picker lists both, and `/claims?repo=<second>` returns only that repository's rows |
| The install proof | `docs/install-proof.md`, filled from one clean-account run | repeat its steps and compare each block |

Two claims are deliberately absent. The gate's behaviour under YOLO is host behaviour, and the README records the version it was measured on rather than claiming a re-probe. Freshness of a claim at read time is computed by `backend/validity.py`, so the nightly sweep is a convenience, as the README says.
