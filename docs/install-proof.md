# Install proof

One page a judge can read without running anything. It is filled from a clean macOS account any time before December 2, and every block is pasted output rather than a summary.

## The claim

Ossuary installs on Kiro Crew 0.13.0 with `git` and the gateway's Python, enables without an app venv, and registers five MCP tools and two hooks. The first write whose permission event carries a path and has no recall ticket is refused with the exact block string. A write without a path is recorded as a Stop-only refusal.

## Environment

| Item | Recorded value |
| --- | --- |
| Date and machine | `<date, clean account or second machine>` |
| Kiro Crew | `<output of kirocrew --version>` |
| Gateway Python | `<version from the enable output or doctor>` |
| Shell Python | `<output of python3 -V>` |
| Install source | `<public repo URL and commit>` |

## Install

Paste the command and its output, first line to last. Install from the public git URL, not the checkout folder; 0.13.0 skips `setup.onInstall` on a local folder (#10599).

```text
<kirocrew app install ...>
```

## Enable

Paste the enable output, including the trust dialog result and any warning. A warning is recorded, not edited out. Enable while the gateway is running, from the dashboard App Store or with `kirocrew app enable`: 0.13.0 runs `setup.onEnable` on both paths when the gateway is reachable. A bare CLI enable with no gateway records the app but skips the script and does not replay it at boot.

```text
<enable output>
```

## Doctor

`scripts/doctor.py` is stdlib-only. It prints the manifest paths, both hook ids, the `ossuary:ossuary` MCP entry, the resolved command and server operand, and the handler's fail-closed exit code. The November 19 probe showed the host stores the bundled Python 3.12 with `-s` and an absolute launcher path; that resolved shape is expected. Paste the whole output.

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

Paste the exact refusal. The path and commit vary; the prefix and the instruction do not.

```text
<BLOCKED: no recall for ... at ... - call recall_claims first>
```

Record the approval mode and whether `tool_input.path` was present. The November 19 probe saw a live `tool_name: Write File` with `tool_input.path` and `tool_input.text`, and the block landed before any approval card. The same hook blocked under `--approval yolo`, under `interactive`, and on a slot whose `trust` read `true` immediately before the send. A call run by another harness outside the Gateway is outside this gate. If the path was absent, this is a Stop refusal, not a PreToolUse block; label it that way.

## The surfaces

| Surface | Evidence |
| --- | --- |
| Docket and Inspector | `<panel mount, row selection, drift band>` |
| File menu | `<toast on a .py file; no row on a .md file>` |
| Auto-approve badge | `<visible when /api/status reports yolo: true; absent when off or on error>` |
| Disable and re-enable | `<hook store and MCP entry before and after>` |

## What this page does not prove

It is one machine and one run. The host-shape claims were proved on a disposable `kc-probe` app; this page still has to prove them for Ossuary. The Stop continuation, the nightly sweep and the replay page are separate checks. A pathless edit is a Stop refusal, not a PreToolUse block. A missing row above is left missing rather than filled from memory.
