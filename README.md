<!-- Draft, November 18, 2026. Top rewritten November 22 after the Docket rendered. Replace every <...> before December 3, and delete this comment. -->

# Ossuary

<img src="assets/icon.png" alt="Ossuary icon" width="128">

A memory ledger for Kiro agents, installed as a Crew app. Every belief is anchored to a commit, a blob and a test, and it is refused when the chain breaks.

Your Kiro agent remembers that `PaymentProviderV1` takes a plain amount. The code moved to `V2` five days ago. The memory is still there, still confident, and the next edit is written against an interface that no longer exists. Git knows exactly when the world changed. Nothing asks it.

Ossuary sits between Kiro's memory and the code. Each recorded belief carries its evidence: the commit it was formed at, the blob hash of the file, the symbol, the test node. Before the belief is served again, the evidence is rechecked. If the file moved, the claim comes back `STALE`, with the commit where the drift started. If a cited test is re-run and now fails, the claim comes back `REFUTED`. If an anchor cannot be resolved, the claim comes back `UNVERIFIABLE`, because a check that launders uncertainty into fact is worse than no check. And there is no code path that returns a belief without its state: the shape of the response is the policy.

## The demo, in sixty seconds

1. The Kiro agent records a belief about a file. Ossuary stores the commit, the blob, the symbol span and the test node, and checks it once at write.
2. Someone edits the file without recalling first. The write gate blocks, naming the path and the commit the belief was last checked against.
3. The Kiro agent recalls the same belief. It arrives `STALE`, with the first change and the reason, before any edit lands.

Then open the third screen, the Graveyard: everything that died overnight, each with the commit that killed it.

A recorded session of those three steps, with the Docket beside the chat, renders offline at [`replay/index.html`](replay/index.html).

## What it does

- **Five tools** over MCP: `record_claim`, `recall_claims`, `validate_claim`, `supersede_claim`, `get_obligations`.
- **Eight states**: `VALID`, `STALE`, `REFUTED`, `GONE`, `UNVERIFIABLE`, `CONTRADICTED`, `SUPERSEDED`, `QUARANTINED`.
- **A gate before the edit, with a Stop backstop.** A `PreToolUse` hook blocks a write to a path with a claim anchored to it when no fresh recall covers it and the host supplies the path, and prints the path and the commit. A path with no claim passes: there is nothing to recall. On 0.13.0, dashboard edit tools can omit the path (#32830); the `Stop` hook then refuses the turn. The hook is a nudge with teeth, not the boundary; the envelope, the response shape from the paragraphs above, is the boundary.
- **A nightly sweep.** A scheduled script, with no model in it, revalidates every live claim at 02:00 and writes an obituary of what died overnight. The Auditor agent reviews what it could not settle, when you ask.

## Quick start

Prerequisites: `git`, `python3` for the lifecycle scripts and doctor, and Kiro Crew 0.13.0. The Crew app runs on the gateway interpreter; it creates no app venv and installs no pip package at enable. `node` is needed only to build the UI.

Run `kirocrew --version` before installing. 0.13.0 is the floor, and the install command below was recorded on `<version, December 1>`.

1. **Install** the app:

   ```bash
   <install command, verified December 1>
   ```

   Install from the public git URL. On 0.13.0 a local-folder install skips `setup.onInstall` (#10599); the committed `ui/dist/` bundles are the fallback.

2. **Enable** it while the gateway is running, from the dashboard's App Store or with `kirocrew app enable`, and confirm the trust dialog. Third-party apps ship disabled. A bare CLI enable with no gateway records the app as enabled but skips `setup.onEnable`, and boot does not replay it, so it is not the install path. Enabling registers the five MCP tools and both hooks. Open a new chat after enabling; 0.13.0 does not deliver an MCP server change to chats that are already open (#38582).

3. **Point it at a repository.** Set `repoPath` to the repository you want audited. Enable works before this is set; the tools report that no repository is configured until it is.

Verify the install and the tools in one command:

```bash
python3 scripts/doctor.py
<paste the tools/list output or scripts/verify_mcp_registration.py output, December 2>
```

Then the three things worth doing first:

```text
record a claim about a file
edit that file without recalling it        -> the gate blocks, or Stop refuses when no path is passed
recall the claim again                     -> state first, then the text
```


## What you see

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
| Surface comparison | `docs/kiro-surfaces.md` |

The longer write-up is `<link, December 3>`.

## Limits, stated here rather than discovered later

- The gate runs on the Gateway's permission path. On 0.13.0 the Hooks-page hook still blocked a write under YOLO and on a slot that read `trust: true`, so auto-approve does not make it advisory. A call run by another harness outside the Gateway is outside this gate; the Docket reports YOLO from `/api/status`, and per-session trust is not exposed to an app.
- The gate covers the edit tools only when the permission event carries `tool_input.path`. On 0.13.0, dashboard `str_replace` and `fs_write` can omit it (#32830); those writes are caught by Stop at the end of the turn, not before. A write through a shell redirect is also caught at the end.
- A cited test is evidence at the recorded commit. A later failure in code the claim never anchored is not detected until a deep re-check.
- One repository per install.
- The floor is Kiro Crew `0.13.0`, the first stable of the 0.13 line, published November 19. `useChatLauncher` comes from the 0.13.0 SDK; the Graveyard button hides when it is absent, and nothing above the floor is assumed.
- Validity is computed at read. There is no push that makes a served claim fresher, which is why the sweep is a convenience rather than the guarantee.

## License and disclosure

Apache-2.0, see `LICENSE`.

