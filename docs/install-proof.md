# Install proof

One page a judge can read without running anything, in two parts. The run sheet below is what a clean-account install fills: the date is recorded in the Environment table, every block is pasted output rather than a summary, and a block still in angle brackets is a run that has not been made. The appendix holds the capture taken so far, from an isolated Crew home on the development machine.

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

## Appendix: the trust dialog, captured on this machine

Not the clean account. This capture is from an isolated Crew home on the development machine, on December 2, 2026, and it is here because the dialog's own text is evidence this page otherwise only describes. The clean-account run replaces it rather than adding to it.

The dashboard refuses a registry URL for a private repository outright: "Registry-URL install works only for public repos. For a private repo, clone it locally first, then use Install from Path below."

![The Discover page's External Registries dialog, showing the registry-URL warning above the Install from Path field](../assets/install-proof/registry-private-refusal.png)

So this is the path route: the checkout installed with `kirocrew app install <path>` into a fresh isolated Crew home, then Enable on its Apps page.

![The trust dialog headed Trust “Ossuary” to run its own code?, listing the three grants, the two paths it calls (/api/status and /api/lessons), Source: Local install, and the Cancel and Trust this app and enable buttons](../assets/install-proof/trust-dialog.png)

The dialog names the app and only the app, lists the three grants (run its own code, keep a program running, run commands), names the two paths the app calls (`/api/status`, `/api/lessons`), records the source as "Local install", and says Kiro Crew has not reviewed the code. Both buttons are recorded: Cancel leaves the app in place and switched off, and the primary button reads "Trust this app and enable".

![Ossuary's Apps page, Enabled badge, v1.0.0, Local install, Disable, Sync and Uninstall, above the Permissions, MCP Servers, Resources and Details cards](../assets/install-proof/enabled.png)

After that button the page reads Enabled, v1.0.0, source Local install, with Disable, Sync and Uninstall. The cards below record what the enable registered: Permissions lists `/api/status`, `/api/lessons`, `/api/apps/ossuary` and `/api/apps/ossuary/*`, with `Cron: yes`; MCP Servers lists `ossuary` on `python3`; Resources lists the three agents, the skill and the nightly revalidation; Details records the install date, `Origin: Local`, `Resources: Gateway`, `Lifecycle: Gateway` and `Min Kiro Crew: v0.14.0`. Against that install, `scripts/doctor.py` reported `0 problem(s)`, five tools answering, and both hooks on the app's own 3.12.

## What this page does not prove

It is one machine and one run. The host-shape claims were proved on a disposable `kc-probe` app; this page still has to prove them for Ossuary. The trust dialog above was captured from an isolated Crew home, which shows the dialog's text and the enable that follows it, not a clean account. The Stop continuation, the nightly sweep and the replay page are separate checks. A pathless edit is left to the Stop hook, not blocked by PreToolUse. A missing row above is left missing rather than filled from memory.
