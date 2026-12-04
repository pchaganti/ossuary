<div align="center">

<img src="assets/icon.png" alt="Ossuary icon" width="96">

# Ossuary

**Memory that knows when the code moved.**

An append-only claim ledger, installed as a Kiro Crew app.<br>
Each claim is anchored to the commit it was true at, and retired when the tree stops agreeing.

[Landing page](https://pchaganti.github.io/ossuary/) · [Watch the 69-second demo](https://pchaganti.github.io/ossuary/#demo) · [What it does](#what-it-does) · [Quick start](#quick-start) · [Limits](#limits)

<a href="https://pchaganti.github.io/ossuary/#demo"><img src="assets/ossuary-docket-1153.png" alt="The Docket: one row per claim with its state, the file and span it is anchored to, and the time since its last check" width="860"></a>

</div>

## The problem

Your Kiro agent remembers that `PaymentProviderV1` takes a plain amount. The code moved to `V2` five days ago. The memory is still there, still confident, and the next edit is written against an interface that no longer exists. Git knows exactly when the world changed. Ossuary asks Git.

Two kinds of claim share one ledger.

| Kind | Written by | Anchored to | Gates an edit |
| --- | --- | --- | --- |
| Observation | the index, one per definition | the file's blob and the symbol's span | never |
| Belief | the agent, through five MCP tools | a commit, a file, a symbol, and a test | until a recall covers it |

A belief is rechecked before it is served again, and there is no code path that returns a belief without its state.

## Eight states

Recall returns every claim with its state. Colour is a second channel; the word is always present.

| | State | Meaning |
| --- | --- | --- |
| Still true | `VALID` | Every recorded anchor resolves and matches at HEAD. |
| Wrong now | `STALE` | A deciding path or symbol changed after the claim was recorded. |
| | `REFUTED` | The cited test was re-run at this commit and failed. |
| | `GONE` | The recorded path no longer exists at HEAD. |
| Cannot tell | `UNVERIFIABLE` | One or more anchors could not be resolved, so the check cannot decide. |
| | `QUARANTINED` | Recorded with no anchor that can be resolved, and held out of retrieval. |
| Between claims | `SUPERSEDED` | A newer claim replaced this one. The successor and its commit are recorded. |
| | `CONTRADICTED` | A live claim has the same subject and predicate with a different object. |

## What it does

- **An index that runs itself.** `backend/indexer.py` reads tracked Python, JavaScript/TypeScript and Go, skips `dist/`, and writes one claim per definition, anchored to the file's blob and the symbol's span. It skips duplicate names, represents a class by its methods, and cites a definition to a test when exactly one test calls it.
- **A Stop hook that keeps the index current.** It rechecks the claims anchored in files the new commit changed, and supersedes each `STALE` index claim with what the file says now. A definition it cannot locate stays `UNVERIFIABLE`.
- **A gate before the edit, over beliefs only.** A `PreToolUse` hook blocks a write to a path that an agent-recorded claim anchors, when the host supplies the path and no fresh recall covers it. It reads `Write File`, `write`, `fs_write`, `str_replace`, `Append to File` and `fs_append` as writes. A path with no belief passes, and an index claim never gates one.
- **A nightly sweep.** A script with no model revalidates every live claim at 02:00 Pacific and writes an obituary of what died overnight. Validity is computed at read, so the sweep is a convenience rather than the guarantee.
- **Five tools over MCP:** `record_claim`, `recall_claims`, `validate_claim`, `supersede_claim`, `get_obligations`. Each takes an optional `repo` path.

## What you see

The ledger, `data/ledger/ossuary.db`, is the record. Each screen is computed from it when it opens.

| Screen | Where | Shows |
| --- | --- | --- |
| Docket | a panel beside the chat | claims about this repository, each with its state |
| Evidence Inspector | opened from a Docket row | the drift band, recorded and current hashes, check history, and anchors |
| Graveyard | `/apps/ossuary` | dead beliefs grouped by month, with what replaced them |

The [static replay](https://pchaganti.github.io/ossuary/replay/) renders a recorded session as a page: six claims, their states, and the commit that moved each one. It runs no app code, so it opens with nothing installed.

## The demo, in three steps

1. **Open the Docket panel.** On a fresh install it fills itself: every definition in the repository, each pinned to the commit it was read at.
2. **Ask the agent for an ordinary change** and let it commit.
3. **Look again.** The definition's old row is `SUPERSEDED`, a new row holds what the file says now, and the Graveyard names the commit that retired it and the claim that replaced it.

## Quick start

You need `git`, Python 3.11 or newer on `PATH`, and **Kiro Crew 0.14.0** or newer. The app runs on the gateway's interpreter; it creates no venv and installs nothing at enable. `node` is needed only to rebuild the UI.

> [!NOTE]
> Check the gateway's version in the dashboard. The 0.14.0 floor is checked against the gateway, and `kirocrew --version` can be a release behind it.

**1. Install**

```bash
kirocrew app install https://github.com/pchaganti/ossuary.git
```

| To | Run |
| --- | --- |
| Install this working tree, uncommitted and ignored files included | `kirocrew app install .` |
| Rebuild an existing install in place (a second install is refused) | `kirocrew app update ossuary` |

An update replaces the code and bundles and keeps `data/`. Back up `data/ledger/` first: the store is append-only, so a copy is the only way back from a bad write.

**2. Enable** it while the gateway is running, from the dashboard or with `kirocrew app enable ossuary`, then restart the gateway once: it reads `hooks.json` when it starts, so both hooks are registered but do not fire until the next start. In the desktop app that is Settings, then About, then Restart gateway. Then open a new chat; a chat that was already open does not get the new MCP server.

<details>
<summary>If the enable does not take</summary>

- **The trust dialog.** A CLI enable cannot open it. On a clean install it exits 1 with `blocked by execution policy` and leaves the app disabled until you trust it from the dashboard, or until `agent.apps_trusted` names it (`apps_trusted_local` for a path install).
- **No gateway.** A CLI enable with no gateway records the app but skips `setup.onEnable`, and boot does not replay it. `setup.onEnable` registers the hooks and indexes the repository when `repoPath` is already set.

</details>

**3. Point it at a repository.** Set `repoPath` in the app's `data/config.json` (`~/.kiro/crew/apps/ossuary/data/config.json` by default) to the repository you want audited. Until it is set, the tools report that no repository is configured. The Docket indexes on its first empty open or on `Index repository`. The Graveyard never indexes, so an install opened only there shows zero claims.

One install serves every repository a chat works in. The hooks resolve the work tree from the write path or the turn's `cwd`, each tool takes an optional `repo`, and both screens show a `Repository` picker once the ledger holds two. `repoPath` is the default.

**4. See the gate.** Record a claim about a file, then edit that file without recalling it. The write is blocked before it lands. When the host supplies no path, the Stop hook refuses the turn instead.

**5. Verify the install** from a checkout of this repository. A URL install leaves none on disk, so clone one first: `git clone https://github.com/pchaganti/ossuary.git`. Both scripts read the installed app, not the directory they run from.

```bash
python3 scripts/doctor.py
python3 scripts/verify_mcp_registration.py
```

`doctor.py` reads the installed app, reports its hooks, MCP server, cron and ledger, and compares the installed files with the source they were installed from. `verify_mcp_registration.py` proves the registration points at the installed copy. The recorded installs, and the run sheet for a clean account, are in [`docs/install-proof.md`](docs/install-proof.md). [`docs/claims-checklist.md`](docs/claims-checklist.md) maps every claim on the landing page to the file that proves it.

## Limits

- **Ossuary checks commits, not the working tree.** An uncommitted edit moves no HEAD. A shallow clone reads `UNVERIFIABLE` for every claim; a full clone or `git fetch --unshallow` clears it. The checkout an install makes under the Crew home is shallow, so run `git fetch --unshallow` there before pointing `repoPath` at it.
- **A cited test is evidence at the recorded commit.** A later failure in code the claim never anchored is not detected until a deep re-check. A citation proves that a test selector resolves, not that the test covers the behaviour.
- **The index is capped at 1000 files and 4000 definitions per run** and stops at a wall-clock deadline. A large repository is indexed over several runs; `Index repository` resumes where the last run stopped.
- **A screen shows one repository at a time.** Several repositories share one store. The nightly sweep checks each claim against its own repository's HEAD, and the obituary follows the repository the screen has selected.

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
| UI surfaces | Docket panel tab, Graveyard page, file-menu item, review-count badge, gated chat launcher |
| Property-based tests | `tests/properties/`: nine Hypothesis properties over generated git histories |
| Power | `power/plugin.json` |

Run the properties with `.venv/bin/python -m pytest tests/properties -q`. Each negative control must make one property fail: `--negative-control validate-valid` fails property 7, and `--negative-control recall-flat` fails property 6.

The suite's only dependencies are `pytest` and `hypothesis`. From the checkout: `python3 -m venv .venv`, then `.venv/bin/python -m pip install -r requirements-dev.txt`, then `.venv/bin/python -m pytest -q`.

## License

Apache-2.0, see [`LICENSE`](LICENSE).
