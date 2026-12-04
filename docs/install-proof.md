# Install proof

One page a judge can read without running anything, in two parts. The run sheet below is what a clean-account install fills: the date is recorded in the Environment table, every block is pasted output rather than a summary, and a block still in angle brackets is a run that has not been made. The appendix holds the captures taken so far, from isolated Crew homes on the development machine.

## The claim

Ossuary installs on Kiro Crew 0.14.0 with `git` and a Python 3.11 or newer on `PATH`, enables without an app venv, and registers five MCP tools and two hooks. The first write whose permission event carries a path and has no recall ticket is refused with the exact block string. A write without a path is left to the Stop hook, which refuses once per session and HEAD while a tracked claim has drifted.

## Environment

| Item | Recorded value |
| --- | --- |
| Date and machine | `<date, clean account or second machine>` |
| Kiro Crew CLI | `kirocrew 0.14.0` |
| Gateway version | `0.14.0`, the one the floor is checked against, not the CLI's |
| Gateway Python | `Python 3.12.16`, the version the hooks and the MCP server run on |
| Shell Python | `<output of python3 -V, and the 3.11+ the lifecycle scripts re-exec into>` |
| Install source | `<public repo URL and commit>` |

The three versions in the middle are properties of the 0.14.0 build, the same on
any machine that runs it; the date, the shell Python and the install source come
from the run that fills this page. Paste the table from one run, never assembled
across runs.

## Install

Paste the command and its output, first line to last. Install from the public git URL, not the checkout folder; a local folder can skip `setup.onInstall` (#10599). A second `app install` for a name that is already there is refused with the installed version and a pointer to update in place, and `kirocrew app update ossuary`, with the gateway running, is the path from then on; it keeps `data/`, ledger included. Paste the update, or the refusal and the update that followed it.

```text
<kirocrew app install ...>
<kirocrew app update ossuary, if this account already had the app>
```

## Enable

Paste the enable output, including the trust dialog result and any warning. A warning is recorded, not edited out. Enable while the gateway is running, from the dashboard App Store or with `kirocrew app enable`: 0.14.0 runs `setup.onEnable` on both paths when the gateway is reachable. A bare CLI enable with no gateway records the app but skips the script and does not replay it at boot. `setup.onEnable` chains the indexer, and runs it before registering hooks, so a fresh install needs no ledger already on disk for the enable to succeed. The 0.14.0 CLI summary prints only the registration counts, and the gateway's captured `onEnable` output can stop before the indexer's first line; neither is the check. Confirm indexing from the ledger's claim total, read in the Index section below.

```text
<enable output>
```

## Index

`setup.onEnable` chains the indexer, and the ledger's claim total is the one product of it a judge can see. Read the total after enable and before any chat or probe records a claim, so the number cannot be this page's own writing: `<claim total> claims` for the configured repository, in the run behind this page. A configured repository that still shows zero is an install failure, not a slow index.

```text
<claim total, and the command or page that read it>
```

## Doctor

`scripts/doctor.py` is stdlib-only. It checks the manifest's declared paths and prints each hook id, the `ossuary:ossuary` MCP entry, the resolved command and server operand, and the handler's fail-closed exit code. It also compares the installed files with the source the install records, by name and by content, so a tree carrying material the repository never shipped fails this check instead of passing quietly. The installed 0.14.0 entry stores the bundled Python 3.12 with `-s` and an absolute launcher path, and the command line prints that resolved command and server operand. Paste the whole output.

```text
<python3 scripts/doctor.py output>
```

## Five tools

Paste the `ossuary:ossuary` registration read-back and one real call from a new chat, opened after enable. The names must be exactly `record_claim`, `recall_claims`, `validate_claim`, `supersede_claim` and `get_obligations`.

```text
<python3 scripts/verify_mcp_registration.py output>
<tools/list output from a chat>
<recall_claims response for one known claim>
```

## The suite

The tests need two packages and nothing else: `pytest` and `hypothesis`, both declared in `requirements-dev.txt`. From a clone, create a venv, install them there, and run the suite; paste the commands and the result line. A fresh clone collects 786 tests, because the 33 tests in the ignored video-production files never ship.

```text
<python3 -m venv .venv && .venv/bin/python -m pip install -r requirements-dev.txt>
<.venv/bin/python -m pytest -q output: 786 passed in ...>
```

## The gate

Paste the exact refusal. The path and commit vary; the prefix and the instruction do not. The app separates them with an em dash, which this page's style forbids, so the template above shows a hyphen.

```text
<BLOCKED: no recall for ... at ... - call recall_claims first>
```

Record the approval mode and whether `tool_input.path` was present. The November 19 probe on 0.13.0 saw a live `tool_name: Write File` with `tool_input.path` and `tool_input.text`, and the block landed before any approval card. The same hook blocked under `--approval yolo`, under `interactive`, and on a slot whose `trust` read `true` before and after the blocked turn. 0.14.0 shipped on November 30, 2026 and has no recorded re-probe of this gate, so the probe above is evidence for 0.13.0 only. A call run by another harness outside the Gateway is outside this gate. If the path was absent, this is a Stop refusal, not a PreToolUse block; label it that way.

## The surfaces

| Surface | Evidence |
| --- | --- |
| Docket and Inspector | `<panel mount, row selection, drift band>` |
| File menu | `<toast on a .py file; no row on a .md file>` |
| Auto-approve badge | `<visible when /api/status reports yolo: true; absent when off or on error>` |
| Disable and re-enable | `<hook store and MCP entry before and after>` |

## What this page does not prove

It is one machine and one run. The host-shape claims were proved on a disposable probe app; the December 3 run in the appendix proves the install for Ossuary, and the handler and real-chat probes at the end of that appendix prove the block, the recall ticket, the retry and the Stop refusal at the installed hook entry. The panel, the Stop continuation, the nightly sweep and the replay page are separate checks. A pathless edit is left to the Stop hook, not blocked by PreToolUse. A missing row above is left missing rather than filled from memory.

## Appendix: installs run on this machine

Not the clean account. These captures are from isolated Crew homes on the development machine, on December 2 and December 3, 2026, and they are here because the dialog's own text and one whole install are evidence this page otherwise only describes. The clean-account run replaces them rather than adding to them.

### December 3: the public URL, in a fresh Crew home

The repository is public, so the URL route is open. One temp directory served as `HOME` and `KIROCREW_HOME`, with no configuration of any kind:

```text
Cloning https://github.com/pchaganti/ossuary.git with your git credentials...
Cloning into '/private/tmp/ossuary-proof/.kiro/crew/app-git-checkouts/ossuary-k3_hmmdu'...
   Fetched ossuary at cfb3b3430d42 into /private/tmp/ossuary-proof/.kiro/crew/app-git-checkouts/ossuary-k3_hmmdu
✅ installed ossuary v1.0.0

   Run: kirocrew app enable ossuary
   To update it later: git -C /private/tmp/ossuary-proof/.kiro/crew/app-git-checkouts/ossuary-k3_hmmdu pull, then kirocrew app update ossuary
```

The first enable was refused, which is the execution policy doing its job:

```text
❌ gateway refused: blocked by execution policy: third-party app execution is disabled; trust this app alone from the dashboard's App Store, whose install, update and enable prompts ask for it (agent.apps_trusted), or set agent.apps_allow_third_party=true to allow every third-party app's Python, backend, and manifest shell code. Toggle the app in the dashboard instead.
```

With `agent.apps_trusted` naming only this app, the same command enabled it against a gateway on port 5491:

```text
… applying enable for ossuary through the running gateway (may take up to 5 minutes)
✅ enabled ossuary
   Agents registered: 3
   Skills registered: 1
```

`repoPath` was set to the checkout the install came from, and the app's own index route read the tree:

```text
{"head": "cfb3b3430d42495e15688d8cb493c6fd5ef3aac5", "files": 102, "existing": 0, "ambiguous": 187, "contained": 48, "cited": 55, "recorded": 1386}
```

`scripts/doctor.py` from that checkout:

```text
ossuary doctor: app root /private/tmp/ossuary-proof/.kiro/crew/app-git-checkouts/ossuary-k3_hmmdu, python 3.13.13
ok    app.json parses: ossuary 1.0.0, minKiroCrewVersion 0.14.0
ok    10 declared paths exist
ok    hook ossuary-recall-gate (PreToolUse, matcher '*', enabled True): /Applications/KiroCrew.app/Contents/Resources/backend-dist/kirocrew-backend/bin/python3.12 /private/tmp/ossuary-proof/.kiro/crew/apps/ossuary/.kiro/hooks/ossuary_hook.py pre-tool-use
ok    hook ossuary-recall-gate runs on /Applications/KiroCrew.app/Contents/Resources/backend-dist/kirocrew-backend/bin/python3.12 (the app's own)
ok    hook ossuary-stop-gate (Stop, matcher '', enabled True): /Applications/KiroCrew.app/Contents/Resources/backend-dist/kirocrew-backend/bin/python3.12 /private/tmp/ossuary-proof/.kiro/crew/apps/ossuary/.kiro/hooks/ossuary_hook.py stop
ok    hook ossuary-stop-gate runs on /Applications/KiroCrew.app/Contents/Resources/backend-dist/kirocrew-backend/bin/python3.12 (the app's own)
ok    ossuary:ossuary entry: {"args": ["-s", "/private/tmp/ossuary-proof/.kiro/crew/apps/ossuary/mcp/server.py"], "command": "/Applications/KiroCrew.app/Contents/Resources/backend-dist/kirocrew-backend/bin/python3.12", "x-kirocrew-app-source": "ossuary:ossuary"}
ok    MCP command resolves: /Applications/KiroCrew.app/Contents/Resources/backend-dist/kirocrew-backend/bin/python3.12; server operand /private/tmp/ossuary-proof/.kiro/crew/apps/ossuary/mcp/server.py
ok    MCP server ossuary answered from /tmp with 5 tools
ok    hook handler exits 2 on an empty PreToolUse event
ok    cron nightly-revalidation: scripts/nightly_sweep.py defines run(ctx); it reads /tmp/ossuary-proof/.kiro/crew/apps/ossuary/data/config.json
ok    repoPath is '/tmp/ossuary-proof/.kiro/crew/app-git-checkouts/ossuary-k3_hmmdu', from the installed app at /tmp/ossuary-proof/.kiro/crew/apps/ossuary: /tmp/ossuary-proof/.kiro/crew/apps/ossuary/data/config.json
ok    ledger at /tmp/ossuary-proof/.kiro/crew/apps/ossuary/data/ledger/ossuary.db (the installed app at /tmp/ossuary-proof/.kiro/crew/apps/ossuary) holds 1386 claim(s) for repoPath '/tmp/ossuary-proof/.kiro/crew/app-git-checkouts/ossuary-k3_hmmdu'
ok    no claim in /tmp/ossuary-proof/.kiro/crew/apps/ossuary/data/ledger/ossuary.db (the installed app at /tmp/ossuary-proof/.kiro/crew/apps/ossuary) anchors build output
ok    installed tree /tmp/ossuary-proof/.kiro/crew/apps/ossuary matches its source /private/tmp/ossuary-proof/.kiro/crew/app-git-checkouts/ossuary-k3_hmmdu at cfb3b34: 166 files, same bytes
note  gateway running, pid 42027
ok    0 problem(s)
```

`scripts/verify_mcp_registration.py` from the same checkout, its verdict lines after the registration JSON it echoes:

```text
PASS: command resolves to /Applications/KiroCrew.app/Contents/Resources/backend-dist/kirocrew-backend/bin/python3.12
PASS: server operand is /private/tmp/ossuary-proof/.kiro/crew/apps/ossuary/mcp/server.py
PASS: initialize answered, protocolVersion 2025-06-18
PASS: tools/list returned get_obligations, recall_claims, record_claim, supersede_claim, validate_claim
PASS: get_obligations returned 0 entries
```

What this proves: a cold install from the public URL with no credentials for the repository, an enable that ran `setup.onEnable` on the gateway's own 3.12, both hooks registered on that interpreter, five tools answering, 1386 claims in the ledger for the configured path, and an installed tree byte-identical to its source at `cfb3b34`. What it does not prove: a chat, the gate, the panel, the Stop continuation, or a clean account.

### December 2: the trust dialog, while the repository was private

The dashboard then refused a registry URL for a private repository outright: "Registry-URL install works only for public repos. For a private repo, clone it locally first, then use Install from Path below."

![The Discover page's External Registries dialog, showing the registry-URL warning above the Install from Path field](../assets/install-proof/registry-private-refusal.png)

That refusal is why this capture is a path install: the checkout path installed into a fresh isolated Crew home, then Enable on its Apps page.

![The trust dialog headed Trust “Ossuary” to run its own code?, listing the three grants, the two paths it calls (/api/status and /api/lessons), Source: Local install, and the Cancel and Trust this app and enable buttons](../assets/install-proof/trust-dialog.png)

The dialog names the app and only the app, lists the three grants (run its own code, keep a program running, run commands), names the two paths the app calls (`/api/status`, `/api/lessons`), records the source as "Local install", and says Kiro Crew has not reviewed the code. Both buttons are recorded: Cancel leaves the app in place and switched off, and the primary button reads "Trust this app and enable".

![Ossuary's Apps page, Enabled badge, v1.0.0, Local install, Disable, Sync and Uninstall, above the Permissions, MCP Servers, Resources and Details cards](../assets/install-proof/enabled.png)

After that button the page reads Enabled, v1.0.0, source Local install, with Disable, Sync and Uninstall. The cards below record what the enable registered: Permissions lists `/api/status`, `/api/lessons`, `/api/apps/ossuary` and `/api/apps/ossuary/*`, with `Cron: yes`; MCP Servers lists `ossuary` on `python3`; Resources lists the three agents, the skill and the nightly revalidation; Details records the install date, `Origin: Local`, `Resources: Gateway`, `Lifecycle: Gateway` and `Min Kiro Crew: v0.14.0`. Against that install, `scripts/doctor.py` reported `0 problem(s)`, five tools answering, and both hooks on the app's own 3.12.

### December 3, the final check at c2d53e2

Two isolated Crew homes on the development machine, one per install route, each with a gateway on a spare port and no credentials for the repository. The repository audited here is a full clone, because the checkout an install makes is shallow; that limit and its remedy are at the end of this page.

URL install, then enable:

```text
$ kirocrew app install https://github.com/pchaganti/ossuary.git
Cloning https://github.com/pchaganti/ossuary.git with your git credentials...
Cloning into '/private/tmp/judge-final/.kiro/crew/app-git-checkouts/ossuary-k29hpkni'...
… applying install for /private/tmp/judge-final/.kiro/crew/app-git-checkouts/ossuary-k29hpkni through the running gateway (may take up to 5 minutes)
   Fetched ossuary at c2d53e2ceef9 into /private/tmp/judge-final/.kiro/crew/app-git-checkouts/ossuary-k29hpkni
✅ installed ossuary v1.0.0
   Decided by the running gateway, Kiro Crew 0.14.0.

   Run: kirocrew app enable ossuary
   To update it later: git -C /private/tmp/judge-final/.kiro/crew/app-git-checkouts/ossuary-k29hpkni pull, then kirocrew app update ossuary

$ kirocrew app enable ossuary
… applying enable for ossuary through the running gateway (may take up to 5 minutes)
✅ enabled ossuary
   Agents registered: 3
   Skills registered: 1
```

In the first home a second install was refused, and `app update` kept the ledger at 1386 claims:

```text
$ kirocrew app install https://github.com/pchaganti/ossuary.git
Cloning https://github.com/pchaganti/ossuary.git with your git credentials...
Cloning into '/private/tmp/judge-check/.kiro/crew/app-git-checkouts/ossuary-a9u_3iea'...
❌ app 'ossuary' is already installed; update it with `kirocrew app update ossuary`, or uninstall it first

$ kirocrew app update ossuary
… applying update for ossuary through the running gateway (may take up to 5 minutes)
✅ updated ossuary v1.0.0 -> v1.0.0
   Decided by the running gateway, Kiro Crew 0.14.0.
   Agents registered: 3
   Skills registered: 1
```

Index, read from `POST /api/apps/ossuary/index` and then `GET /api/apps/ossuary/claims`:

```text
{"head": "c2d53e2ceef9dc87daf1a847928b94173e4f100c", "files": 102, "existing": 0, "ambiguous": 187, "contained": 48, "cited": 55, "recorded": 1386}
total 1386
```

`scripts/doctor.py` from a plain clone of the repository, which is what a judge has after a URL install:

```text
ossuary doctor: app root /private/tmp/ossuary-judge-clean, python 3.13.13
ok    app.json parses: ossuary 1.0.0, minKiroCrewVersion 0.14.0
ok    10 declared paths exist
ok    hook ossuary-recall-gate (PreToolUse, matcher '*', enabled True): /Applications/KiroCrew.app/Contents/Resources/backend-dist/kirocrew-backend/bin/python3.12 /private/tmp/judge-final/.kiro/crew/apps/ossuary/.kiro/hooks/ossuary_hook.py pre-tool-use
ok    hook ossuary-recall-gate runs on /Applications/KiroCrew.app/Contents/Resources/backend-dist/kirocrew-backend/bin/python3.12 (the app's own)
ok    hook ossuary-stop-gate (Stop, matcher '', enabled True): /Applications/KiroCrew.app/Contents/Resources/backend-dist/kirocrew-backend/bin/python3.12 /private/tmp/judge-final/.kiro/crew/apps/ossuary/.kiro/hooks/ossuary_hook.py stop
ok    hook ossuary-stop-gate runs on /Applications/KiroCrew.app/Contents/Resources/backend-dist/kirocrew-backend/bin/python3.12 (the app's own)
ok    ossuary:ossuary entry: {"args": ["-s", "/private/tmp/judge-final/.kiro/crew/apps/ossuary/mcp/server.py"], "command": "/Applications/KiroCrew.app/Contents/Resources/backend-dist/kirocrew-backend/bin/python3.12", "x-kirocrew-app-source": "ossuary:ossuary"}
ok    MCP command resolves: /Applications/KiroCrew.app/Contents/Resources/backend-dist/kirocrew-backend/bin/python3.12; server operand /private/tmp/judge-final/.kiro/crew/apps/ossuary/mcp/server.py
ok    MCP server ossuary answered from /tmp with 5 tools
ok    hook handler exits 2 on an empty PreToolUse event
ok    cron nightly-revalidation: scripts/nightly_sweep.py defines run(ctx); it reads /tmp/judge-final/.kiro/crew/apps/ossuary/data/config.json
ok    repoPath is '/tmp/ossuary-judge-clean', from the installed app at /tmp/judge-final/.kiro/crew/apps/ossuary: /tmp/judge-final/.kiro/crew/apps/ossuary/data/config.json
ok    ledger at /tmp/judge-final/.kiro/crew/apps/ossuary/data/ledger/ossuary.db (the installed app at /tmp/judge-final/.kiro/crew/apps/ossuary) holds 1386 claim(s) for repoPath '/tmp/ossuary-judge-clean'
ok    no claim in /tmp/judge-final/.kiro/crew/apps/ossuary/data/ledger/ossuary.db (the installed app at /tmp/judge-final/.kiro/crew/apps/ossuary) anchors build output
ok    installed tree /tmp/judge-final/.kiro/crew/apps/ossuary matches its source /private/tmp/judge-final/.kiro/crew/app-git-checkouts/ossuary-k29hpkni at c2d53e2: 166 files, same bytes
note  gateway running, pid 12818
ok    0 problem(s)
```

`scripts/verify_mcp_registration.py` from the same clone:

```text
ossuary:ossuary from /tmp/judge-final/.kiro/agents/kirocrew.json:
{
  "args": [
    "-s",
    "/private/tmp/judge-final/.kiro/crew/apps/ossuary/mcp/server.py"
  ],
  "command": "/Applications/KiroCrew.app/Contents/Resources/backend-dist/kirocrew-backend/bin/python3.12",
  "x-kirocrew-app-source": "ossuary:ossuary"
}
PASS: command resolves to /Applications/KiroCrew.app/Contents/Resources/backend-dist/kirocrew-backend/bin/python3.12
PASS: server operand is /private/tmp/judge-final/.kiro/crew/apps/ossuary/mcp/server.py
PASS: initialize answered, protocolVersion 2025-06-18
PASS: tools/list returned get_obligations, recall_claims, record_claim, supersede_claim, validate_claim
PASS: get_obligations returned 0 entries
```

The gate, probed through the installed hook entry rather than a model turn. A belief recorded with the installed MCP server over `backend/recall.py` at `c2d53e2` read `VALID`, and a `PreToolUse` event shaped as the host sends one exited 2 with:

```text
BLOCKED: no recall for backend/recall.py at c2d53e2 — call recall_claims first
```

`recall_claims` for `backend/recall.py` returned that claim as `VALID`, the same event then exited 0, and one commit that changed the file made the Stop hook answer:

```text
{"decision": "block", "reason": "backend/recall.py changed; record the belief or say why not"}
```

The handler was fired with `tool_name: Write File` and a relative `tool_input.path`, and the block also landed for an absolute path. What this does not show is a model turn: the host's own pathless-write and approval-mode behaviour is the 0.13.0 record above.

The path route installed the same commit with `kirocrew app install .`, enabled, indexed 1386 claims, and passed the same two checks with `0 problem(s)` and five PASS lines.

### The checkout an install makes is shallow

`kirocrew app install <url>` clones with a shallow history, so a belief recorded against that checkout read `UNVERIFIABLE`, with `"reason":"SHALLOW"` in its check detail, while the same claim against a full clone of the same commit read `VALID`. After `git fetch --unshallow` in the installed checkout, a fresh claim read `VALID`, and `recall_claims` served the earlier one as current `VALID` with the `UNVERIFIABLE` check left in history. A judge who points `repoPath` at the install's own checkout needs that fetch first; the README's Limits section says so.

### The gate in a real chat, and when the hooks load

A `kirocrew chat --headless` turn in the same isolated home was asked to replace `src/p.py` with the file write tool. The first attempt succeeded, because the gateway had started before the enable wrote `hooks.json`: a running gateway reads the hook store when it starts and does not reload it. After stopping and starting the gateway in that home, the same request was refused before the write ran:

```text
Tool: Write File
input: {"path": "/private/tmp/gate-chat/repo/src/p.py", "text": "x"}

Blocked: Write File: BLOCKED: no recall for src/p.py at 76b14f2 — call recall_claims first
```

The agent then called `@ossuary:ossuary/recall_claims` with `scope_paths` `["src/p.py"]`, and the repeated write landed. That is the whole loop: block, recall, retry, with the agent's own words in the turn naming the recall it had to run first. The lesson for an install is that the hooks load when the gateway starts, so the first enable needs one restart before the gate can fire; the README says so in step 2.

The desktop app's own gateway, started on December 3 with the hook store already on disk, blocked the same turn in a second throwaway repository. `record_claim` read `VALID`, `Write File` was refused with

```text
Blocked: Write File: BLOCKED: no recall for src/q.py at 60106ba — call recall_claims first
```

and `@ossuary:ossuary/recall_claims` released the retry. That turn ran headless against the app's gateway rather than through its window, so the panel and the approval card remain unrecorded.

### December 4: the dependency commit, in a fresh Crew home

`requirements-dev.txt` was added in `d9c9ae5`, so this run repeats the URL install and adds the suite. Same isolation: one temp directory as `HOME` and `KIROCREW_HOME`, a gateway on a spare port, no credentials for the repository.

```text
Cloning https://github.com/pchaganti/ossuary.git with your git credentials...
Cloning into '/private/tmp/judge2-home/.kiro/crew/app-git-checkouts/ossuary-knlahgks'...
… applying install for /private/tmp/judge2-home/.kiro/crew/app-git-checkouts/ossuary-knlahgks through the running gateway (may take up to 5 minutes)
   Fetched ossuary at d9c9ae57e6e2 into /private/tmp/judge2-home/.kiro/crew/app-git-checkouts/ossuary-knlahgks
✅ installed ossuary v1.0.0
   Decided by the running gateway, Kiro Crew 0.14.0.

$ kirocrew app enable ossuary
… applying enable for ossuary through the running gateway (may take up to 5 minutes)
✅ enabled ossuary
   Agents registered: 3
   Skills registered: 1
```

The `ossuary:ossuary` entry was absent from `~/.kiro/agents/kirocrew.json` after the install and present after the enable, which is the evidence for the README's "registered at enable". `repoPath` was set to a full clone of the same commit, and the index route read:

```text
{"head": "d9c9ae57e6e20da8a9dcf1e290b753cc08df7a67", "files": 102, "existing": 0, "ambiguous": 187, "contained": 48, "cited": 55, "recorded": 1387}
```

`scripts/doctor.py` from that clone, its last lines:

```text
ok    ledger at /tmp/judge2-home/.kiro/crew/apps/ossuary/data/ledger/ossuary.db (the installed app at /tmp/judge2-home/.kiro/crew/apps/ossuary) holds 1387 claim(s) for repoPath '/tmp/ossuary-judge2'
ok    installed tree /tmp/judge2-home/.kiro/crew/apps/ossuary matches its source /private/tmp/judge2-home/.kiro/crew/app-git-checkouts/ossuary-knlahgks at d9c9ae5: 167 files, same bytes
note  gateway running, pid 71136
ok    0 problem(s)
```

`scripts/verify_mcp_registration.py` answered five PASS lines, including `tools/list returned get_obligations, recall_claims, record_claim, supersede_claim, validate_claim`.

The suite, in a venv built from `requirements-dev.txt` and nothing else, on the same clone:

```text
786 passed in 164.19s (0:02:44)
```

The gate through the installed hook entry, with a belief over `backend/routes.py` at `d9c9ae5`: all six write tool names exited 2 with

```text
BLOCKED: no recall for backend/routes.py at d9c9ae5 — call recall_claims first
```

and so did an absolute path. A path whose claims came only from the index passed, and after a `recall_claims` issued the ticket the same event exited 0.

The docs-only commit `09fc729` came after this run and changes no install output.


