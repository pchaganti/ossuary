# Ossuary

<img src="assets/icon.png" alt="Ossuary icon" width="128">

A memory ledger for Kiro agents, installed as a Crew app. It reads the repository, anchors every claim to the commit it was true at, and retires it when the tree stops agreeing.

[Quick start](#quick-start) · [What it does](#what-it-does) · [Recorded replay](https://pchaganti.github.io/ossuary/replay/) · [Limits](#limits)

Your Kiro agent remembers that `PaymentProviderV1` takes a plain amount. The code moved to `V2` five days ago. The memory is still there, still confident, and the next edit is written against an interface that no longer exists. Git knows exactly when the world changed. Ossuary asks it.

Two kinds of claim share one ledger. The index writes observations: one claim per definition, anchored to the file's blob and the symbol's span. Agents write beliefs through five MCP tools: what they think the code does, anchored to a commit, a file, a symbol, and a test. An observation never gates an edit. A belief is rechecked before it is served again.

A file that moved comes back `STALE`. A cited test that now fails comes back `REFUTED`. An anchor that cannot be resolved comes back `UNVERIFIABLE`. There is no code path that returns a belief without its state.

## The demo, in three steps

1. Open the Docket panel. On a fresh install it fills itself: every definition in the repository, each pinned to the commit it was read at.
2. Ask the agent to make an ordinary change and commit it.
3. Look again. The definition's old row is `SUPERSEDED`, a new row holds what the file says now, and the Graveyard names the commit that retired it and the claim that replaced it.

The 69-second demo and the recorded replay are at [pchaganti.github.io/ossuary](https://pchaganti.github.io/ossuary/). The replay is a static transcript of one fixture run and needs no gateway.

## Quick start

Prerequisites: `git`, Python 3.11 or newer on `PATH`, and **Kiro Crew 0.14.0**. The app runs on the gateway interpreter, creates no venv and installs no pip package at enable. `node` is needed only to build the UI.

Check the gateway's version in the dashboard, not only `kirocrew --version`: the floor is checked against the gateway, and the CLI can be a release behind it.

1. **Install**, or update an existing install:

   ```bash
   kirocrew app install https://github.com/pchaganti/ossuary.git   # clean checkout
   kirocrew app install .                                          # this working tree, uncommitted and ignored files included
   kirocrew app update ossuary                                     # rebuild in place; a second install is refused
   ```

   An update replaces the code and bundles and keeps `data/`. Back up `data/ledger/` first if the ledger matters: the store is append-only, and a copy is the only way back from a bad write. Use the URL form for a clean install; the path form copies the directory as it is on disk.

2. **Enable** it while the gateway is running, from the dashboard or with `kirocrew app enable`, and confirm the trust dialog. A CLI enable cannot open that dialog: on a clean install it exits 1 with `blocked by execution policy` and leaves the app disabled until the app is trusted from the dashboard, or until `agent.apps_trusted` names it (`apps_trusted_local` for a path install). A CLI enable with no gateway records the app but skips `setup.onEnable`, and boot does not replay it. `setup.onEnable` registers the hooks, and indexes the repository when `repoPath` is already set. Open a new chat after enabling, because a chat that is already open is not given the new MCP server (#38582).

3. **Point it at a repository.** Set `repoPath` to the repository you want audited. Enable works before this is set; the tools report that no repository is configured until it is, and the Docket indexes on its first empty open once it is set, or on `Index repository`. The Graveyard page does neither, so an install that has only been opened there still reads zero.

   One install can serve every repository a chat works in. The hooks resolve the session's own work tree from the write path or the turn's `cwd`, so a write in a second repository is gated against that repository. The tools take an optional `repo`. Once the ledger holds two repositories, the Docket and the Graveyard draw a `Repository` picker, and their reads carry the choice as `?repo=`. `repoPath` remains the default for anything that names none.

Verify the install:

```bash
python3 scripts/doctor.py
python3 scripts/verify_mcp_registration.py
```

Run both from the checkout. `doctor.py` reads the installed app and reports its hooks, MCP server, cron and ledger; `verify_mcp_registration.py` proves the registration points at the installed copy. The clean-account install path is documented in [`docs/install-proof.md`](docs/install-proof.md), and every claim on the landing page is mapped to the file that proves it in [`docs/claims-checklist.md`](docs/claims-checklist.md).

To see the belief gate, record a claim about a file, then edit that file without recalling it. The gate blocks the write, or Stop refuses the turn when the host supplies no path.

## What it does

- **An index that runs itself.** `backend/indexer.py` reads tracked Python, JavaScript/TypeScript and Go, skips `dist/`, and writes one claim per definition, anchored to the file's blob and the symbol's span. It skips names that appear twice, represents a class by its methods, and cites a top-level definition to a test when exactly one test calls it. A run is idempotent.
- **A Stop hook that keeps the index current.** It finds the files the new commit changed, rechecks the claims anchored there, supersedes a `STALE` index claim with what the file says now, and leaves a definition it cannot locate `UNVERIFIABLE` rather than inventing a replacement.
- **A gate before the edit, over beliefs only.** A `PreToolUse` hook blocks a write to a path an agent-recorded claim anchors when no fresh recall covers it and the host supplies the path. A path with no belief passes, and an index claim never covers one. The hook is a nudge with teeth; the recall envelope is the boundary.
- **A nightly sweep.** A script with no model in it revalidates every live claim at 02:00 Pacific and writes an obituary of what died overnight. Validity is computed at read, so the sweep is a convenience rather than the guarantee.
- **Five tools** over MCP: `record_claim`, `recall_claims`, `validate_claim`, `supersede_claim`, `get_obligations`. Every tool that reads or writes a repository takes an optional `repo` path; without it, a named claim's own repository decides, then an absolute anchor's tree, then `repoPath`.
- **Eight states**: `VALID`, `STALE`, `REFUTED`, `GONE`, `UNVERIFIABLE`, `CONTRADICTED`, `SUPERSEDED`, `QUARANTINED`.

## What you see

The ledger is the record (`data/ledger/ossuary.db`). The Docket is computed from it when the panel opens, not a second copy.

- **Docket**, a panel beside the chat: claims about this repository, each with its state.
- **Evidence Inspector**, opened from a row: the drift band, recorded and current hashes, check history, and anchors.
- **Graveyard**, at `/apps/ossuary`: dead beliefs grouped by month, with what replaced them.

## How Kiro was used

| Surface | Artifact |
| --- | --- |
| Specs first | `.kiro/specs/{trace-store,validity-engine,recall-policy,mcp-server}` |
| Steering | `.kiro/steering/` |
| Hooks | `.kiro/hooks/ossuary_hook.py` and `recall-gate.json` (the product's gate), `check-docs.json` (the build's own) |
| MCP | `mcp/{server,tools,schemas}.py`, registered at enable |
| Agents | `agents/archivist.json`, `auditor.json`, `investigator.json` |
| Skills | `skills/state-aware-memory/SKILL.md` |
| Jobs and cron | the `revalidate` durable job behind the Inspector button, the 02:00 Pacific `nightly-revalidation` script cron |
| Lessons | `POST /api/apps/ossuary/lesson`, flushed to the host's `POST /api/lessons` |
| UI surfaces | Docket panel tab, Graveyard page, file-menu item, review-count badge, gated chat launcher |
| Property-based tests | `tests/properties/` |
| Power | `power/plugin.json` |

## Limits

- The gate runs on the Gateway's permission path. On 0.13.0 the Hooks-page hook still blocked under YOLO and on a slot that read `trust: true`; 0.14.0 shipped on November 30, 2026 and has no recorded re-probe. A call run by another harness is outside the gate. When a dashboard edit omits `tool_input.path`, Stop catches the write at the end of the turn instead of PreToolUse blocking it first.
- Ossuary checks commits, not the working tree. An edit nobody committed moves no HEAD. A shallow clone reads `UNVERIFIABLE` for every claim; a full clone or `git fetch --unshallow` clears it.
- A cited test is evidence at the recorded commit. A later failure in code the claim never anchored is not detected until a deep re-check. A citation proves that a test selector resolves, not that the test covers the behaviour.
- The index is capped at 1000 files and 4000 definitions per run and stops at a wall-clock deadline. A large repository is indexed over several runs; `Index repository` continues where the last one stopped. One install holds claims about as many repositories as it is pointed at, but a screen shows one at a time. The nightly sweep checks each claim against its own repository and HEAD, so one store can hold several, and the obituary follows the repository a screen has selected.

## License and disclosure

Apache-2.0, see `LICENSE`.

The fixture under `fixtures/drift-lab` is purpose-built for the demo, materialised from committed source by `scripts/make_fixture.py`.

The planning material predates the implementation. Commit `d594589` adds the four planning documents written before the build, and `bd26c36` adds the first README and install proof page. Every commit after those two is build work.
