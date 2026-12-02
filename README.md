# Ossuary

<img src="assets/icon.png" alt="Ossuary icon" width="128">

A memory ledger for Kiro agents, installed as a Crew app. It reads the repository itself, anchors every claim to the commit it was true at, and retires it when the tree stops agreeing.


Your Kiro agent remembers that `PaymentProviderV1` takes a plain amount. The code moved to `V2` five days ago. The memory is still there, still confident, and the next edit is written against an interface that no longer exists. Git knows exactly when the world changed. Nothing asks it.

Ossuary asks it without being asked: on enable, after every turn, and on the nightly sweep. On enable it indexes the repository: one claim per definition, anchored on the file's blob and the symbol's span, so the Docket has content before any agent has said anything. After every turn the `Stop` hook re-checks the claims the new commit touched, retires the ones that moved, and writes down what is there now. That is the observation layer, and it is labelled as such (`author_agent = index`): it never gates an edit and never crowds a recall answer, because an observation is not a belief.

Beliefs are the smaller, harder set, and what the five tools are for. Each recorded belief carries its evidence: the commit it was formed at, the blob hash of the file, the symbol, the test node. Before the belief is served again, the evidence is rechecked. If the file moved, the claim comes back `STALE`, with the commit where the drift started. If a cited test is re-run and now fails, the claim comes back `REFUTED`. If an anchor cannot be resolved, the claim comes back `UNVERIFIABLE`, because a check that launders uncertainty into fact is worse than no check. And there is no code path that returns a belief without its state: the shape of the response is the policy.

## The demo, in three steps

1. Open the Docket panel. On a fresh install it fills itself; from then on it is already full: every definition in the repository, each pinned to the commit it was read at. Nobody asked for this and no agent wrote it down.
2. Ask the agent to make an ordinary change and commit it. Ossuary's `Stop` hook re-reads the definitions the commit touched.
3. Look again. The definition's old row is `SUPERSEDED`, a new row holds what the file says now, and the Graveyard lists the retired claim with the commit that retired it and the claim that replaced it.

No terminal, no tool call, nothing to remember to run. The `Index repository` button exists for the retry, not for the demo.

A recorded session of the earlier belief flow (an agent-recorded belief, a blocked edit, a `STALE` recall) is in [`replay/index.html`](replay/index.html). It is a static transcript of one fixture run and needs no gateway. GitHub Pages serves it at [pchaganti.github.io/ossuary](https://pchaganti.github.io/ossuary/) once the repository is public.

## What it does

- **An index that runs itself.** `backend/indexer.py` reads every tracked Python, JavaScript/TypeScript and Go file, skipping build output under a `dist/` directory. It writes one claim per definition, anchored on the file's blob and the symbol's span. A run is idempotent and capped at 1000 files and 4000 definitions, with a wall-clock budget for a large tree. A name that appears twice is skipped, because a claim about a name that names two things is about neither. A class with methods is represented by its methods: its span contains theirs, so claiming both would report one edit twice. A top-level definition also gets one `test_node` citation when exactly one test calls it, so the Inspector can name that test beside the span.
- **A Stop hook that keeps it true.** After each turn, one `git diff` against the oldest check finds the files the new commit changed. The hook rechecks the claims anchored in those files, supersedes a `STALE` index claim with what is there now, and leaves a definition it can no longer locate `UNVERIFIABLE` rather than inventing a replacement. It is bounded by a wall clock and by the hook's own 10 second timeout.
- **Five tools** over MCP: `record_claim`, `recall_claims`, `validate_claim`, `supersede_claim`, `get_obligations`.
- **Eight states**: `VALID`, `STALE`, `REFUTED`, `GONE`, `UNVERIFIABLE`, `CONTRADICTED`, `SUPERSEDED`, `QUARANTINED`.
- **A gate before the edit, over beliefs only.** A `PreToolUse` hook blocks a write to a path that an agent-recorded claim anchors when no fresh recall covers it and the host supplies the path, and prints the path and the commit. A path with no belief on it passes, and an index claim never covers one: there is nothing to recall about an observation the ledger keeps current by itself. On 0.13.0, dashboard edit tools can omit the path (#32830); the `Stop` hook then refuses the turn. The hook is a nudge with teeth, not the boundary; the envelope, the response shape from the paragraphs above, is the boundary.
- **A nightly sweep.** A scheduled script, with no model in it, revalidates every live claim at 02:00 and writes an obituary of what died overnight. The Auditor agent reviews what it could not settle, when you ask.

## Quick start

Prerequisites: `git`, a Python 3.11 or newer on `PATH` (the lifecycle scripts re-exec into one, so the `python3` the gateway resolves may be older), and **Kiro Crew 0.14.0**. The Crew app runs on the gateway interpreter; it creates no app venv and installs no pip package at enable. `node` is needed only to build the UI.

Run `kirocrew --version` and check the gateway's version in the dashboard before installing: the floor is
checked against the **gateway**, and the `kirocrew` CLI can be a release behind it (0.13.1 against a 0.14.0 gateway
is what this was checked on). A gateway below the floor refuses the install with a message, not a warning.

1. **Install**, or update an install that is already there:

   ```bash
   kirocrew app install https://github.com/pchaganti/ossuary.git   # from the public repo
   kirocrew app install .                                          # or this working tree, uncommitted changes included
   kirocrew app update ossuary                                     # a second install is refused; update in place
   ```

   `app install` refuses when an app of that name is already installed, so a rebuild is `app update ossuary`.
   The update replaces the code and the bundles and **keeps `data/`**: the ledger, its claims and
   `data/config.json` survive it. Take a copy of `data/ledger/` first if the ledger matters to you; the store is
   append-only, and a copy is the only way back from a bad write.

   The local form takes the directory as it is on disk, uncommitted changes and ignored directories included,
   which is what you want while iterating and not what a judge should get: the host drops only `node_modules`,
   `.git`, `.venv` and `__pycache__`, so anything else you keep out of git in that tree is installed with it.
   A local-folder install can skip `setup.onInstall`; the committed `ui/dist/` bundles are the fallback, and
   they are what the demo runs.

2. **Enable** it while the gateway is running, from the dashboard's App Store or with `kirocrew app enable`, and confirm the trust dialog. Third-party apps ship disabled. A bare CLI enable with no gateway records the app as enabled but skips `setup.onEnable`, and boot does not replay it, so it is not the install path. Enabling registers the five MCP tools and both hooks, and `setup.onEnable` runs the indexer first: the Docket fills itself at enable. Open a new chat after enabling; an MCP server added at enable is not delivered to a chat that is already open (#38582).

3. **Point it at a repository.** Set `repoPath` to the repository you want audited. Enable works before this is set; the tools report that no repository is configured until it is, and the Docket indexes on its first empty open once it is set.

Verify the install and the tools in one command:

```bash
python3 scripts/doctor.py
python3 scripts/verify_mcp_registration.py
```

Then the two things worth doing first:

```text
open the Docket tab                        -> the repository, indexed, with no prompt
tell the agent to change something and commit   -> the row is retired on the next look
```

And, for the belief layer:

```text
record a claim about a file
edit that file without recalling it        -> the gate blocks, or Stop refuses when no path is passed
recall the claim again                     -> state first, then the text
```

The clean-account install path is recorded in [`docs/install-proof.md`](docs/install-proof.md).

## What you see

The ledger is the record (`data/ledger/ossuary.db`); the Docket is its list, computed from the record when the panel opens, not a second copy of it.

- **Docket**, a panel beside the chat: claims about this repository, each with its state.
- **Evidence Inspector**, opened from a row: the drift band, the recorded hash against the current one, the check history, the five anchors.
- **Graveyard**, at `/apps/ossuary`: dead beliefs grouped by month, with what replaced them.

No graph view. Three surfaces, and the inspector is where the evidence lives.

## How Kiro was used

| Surface | Artifact |
| --- | --- |
| Specs first | `.kiro/specs/{trace-store,validity-engine,recall-policy,mcp-server}` |
| Steering | `.kiro/steering/` |
| Hooks | `.kiro/hooks/ossuary_hook.py` and `recall-gate.json` (the product's gate), `check-docs.json` (the build's own) |
| MCP | `mcp/{server,tools,schemas}.py`, registered at enable |
| Agents | `agents/archivist.json`, `auditor.json`, `investigator.json` |
| Skills | `skills/state-aware-memory/SKILL.md` |
| Jobs and cron | the `revalidate` durable job behind the Inspector button, the 02:00 `nightly-revalidation` script cron |
| Lessons | `POST /api/apps/ossuary/lesson`, flushed to the host's `POST /api/lessons` |
| UI surfaces | Docket panel tab, Graveyard page at `/apps/ossuary`, file-menu item, review-count badge, gated chat launcher |
| Property-based tests | `tests/properties/` |
| Power | `power/plugin.json` |

## Limits, stated here rather than discovered later

- The gate runs on the Gateway's permission path. On 0.13.0 the Hooks-page hook still blocked a write under YOLO and on a slot that read `trust: true`, so auto-approve does not make it advisory. A call run by another harness outside the Gateway is outside this gate; the Docket reports YOLO from `/api/status`, and per-session trust is not exposed to an app.
- The gate covers the edit tools only when the permission event carries `tool_input.path`. On 0.13.0, dashboard `str_replace` and `fs_write` can omit it (#32830); those writes are caught by Stop at the end of the turn, not before. A write through a shell redirect is also caught at the end.
- A cited test is evidence at the recorded commit. A later failure in code the claim never anchored is not detected until a deep re-check.
- Ossuary checks commits, not the working tree. An edit nobody committed moves no HEAD, so nothing is re-checked until it does. A shallow clone (`git clone --depth 1`) reads `UNVERIFIABLE` for every claim, because the history a claim is anchored in is not in the object database; a full clone, or `git fetch --unshallow`, clears it.
- The index is an observation layer, not the agent's memory. It says where a definition is and what its bytes are; it does not say what the definition means, and a definition it can no longer locate reads `UNVERIFIABLE` rather than `GONE`, because the locator does not guess which it is.
- A citation says a test calls the name, not that the test covers the behaviour: the engine checks that the test selector still resolves, so the anchor is evidence of a link, not of a passing assertion. The index cites only a top-level definition that exactly one test calls, leaves methods uncited (a bare `exit(` would match `sys.exit(`), and drops a test that defines its own function of that name.
- The index is capped per run (1000 files, 4000 definitions) and stops at a wall-clock deadline. A large repository is indexed over several runs, each of which records only what it reached; a press of `Index repository` continues where the last one stopped.
- One repository per install.
- The floor is Kiro Crew `0.14.0`, raised from `0.13.0` on November 30 after the install was enabled and indexed on it. `useChatLauncher` comes from the SDK; the Graveyard button hides when it is absent, and nothing above the floor is assumed. Two things 0.14.0 changed are handled rather than assumed: its hook store reads `a|b` as alternation, where 0.13 read one literal matcher, and the enable step can resolve a `python3` older than the backend's 3.11, which the lifecycle scripts now re-exec out of.
- Validity is computed at read. There is no push that makes a served claim fresher, which is why the sweep is a convenience rather than the guarantee.

## License and disclosure

Apache-2.0, see `LICENSE`.


The planning material predates the implementation. Seed commit `75d99a3` holds the five planning documents written before the build, and `ee9a071` adds the first README and the install proof page. Every commit after those two is implementation, tests or documentation produced during the build.
