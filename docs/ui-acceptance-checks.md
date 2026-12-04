# Ossuary: UI acceptance checks

Written November 18, 2026, for the November 23 to 26 window. `docs/ui-spec.md` is the authority on what a person sees; this page is how Kiro proves the screens match it without asking anyone to judge a mood.

Every check is one line in the build notes, with one of three marks: **PASS** (the command or observation produced the stated result), **FAIL** (it did not, with the actual output), **BLOCKED** (it could not run, with the reason). "Looks right" is not a mark. Four checks need eyes, and they are marked OBSERVED in section E, because a shell cannot see a layout.

The only instrumentation these checks require is one attribute per surface root: `data-ossuary="docket"`, `"inspector"`, `"graveyard"`. Add it once, keep it in the shipped build, and do not use it to style anything.

## A. Static checks, runnable in the terminal

Run from the repo root with the UI sources at `ui/src`. Each prints a result rather than an empty screen.

**A1. Every colour is in the token table.**

```bash
python3 - <<'PY'
import pathlib, re
allowed = {
 "#14161A","#1B1E24","#22262E","#2A2F38","#E6E8EB","#9AA1AC","#6E7681",
 "#3FB950","#D29922","#DB6D28","#F85149","#BC8CFF","#8B949E","#484F58","#30363D",
 "#FFFFFF","#F6F8FA","#EAEEF2","#D0D7DE","#1F2328","#59636E","#818B98",
 "#1A7F37","#9A6700","#BC4C00","#CF222E","#8250DF","#6E7781","#8C959F",
}
seen = {}
for p in pathlib.Path("ui/src").rglob("*"):
    if p.suffix not in {".css",".ts",".tsx",".mjs"}: continue
    for m in re.finditer(r"#[0-9A-Fa-f]{6}", p.read_text(errors="ignore")):
        seen.setdefault(m.group(0).upper(), set()).add(str(p))
extra = {k: sorted(v) for k, v in seen.items() if k not in allowed}
print(f"{len(seen)} distinct colours, {len(extra)} outside the table")
for k, v in sorted(extra.items()): print(k, v[0])
PY
```

PASS: `0 outside the table`. FAIL: any hex printed. Alpha values may appear only on the state tints at 18% and 45%. This check reads hex only, so review any `rgba()` by eye against the token table.

**A2. Nothing decorative.** No gradients, glow, glass, or looping animation.

```bash
grep -RInE "linear-gradient|radial-gradient|backdrop-filter|drop-shadow|animation:[^;]*infinite" ui/src || echo "none"
```

PASS: `none`. The drift band is a solid bar, not a gradient.

**A3. Type scale and spacing.**

```bash
python3 - <<'PY'
import pathlib, re
ok_size = {"10px","11px","12px","13px","14px"}
ok_space = {"0","1px","2px","4px","8px","12px","16px","24px"}
bad = []
for p in pathlib.Path("ui/src").rglob("*"):
    if p.suffix not in {".css",".ts",".tsx",".mjs"}: continue
    t = p.read_text(errors="ignore")
    for m in re.finditer(r"font-size:\s*([0-9.]+px)", t):
        if m.group(1) not in ok_size: bad.append((str(p), "font-size", m.group(1)))
    for m in re.finditer(r"(?:padding|margin|gap)\s*:([^;{}]+)", t):
        for v in re.findall(r"([0-9]+px)", m.group(1)):
            if v not in ok_space: bad.append((str(p), "space", v))
print("violations:", bad or "none")
PY
```

PASS: `none`. A 6px radius and a 44px or 32px row height are expected and are not spacing violations.

**A4. Every state is a word first.** All eight docket states and all eight chip labels exist as text constants, not only as colours.

```bash
python3 - <<'PY'
import pathlib
src = "\n".join(p.read_text(errors="ignore") for p in pathlib.Path("ui/src").rglob("*")
                if p.suffix in {".ts",".tsx",".mjs"})
states = ["VALID","UNVERIFIABLE","STALE","REFUTED","CONTRADICTED","SUPERSEDED","GONE","QUARANTINED"]
print({s: (s in src) for s in states})
PY
```

PASS: every value `True`.

**A5. No fourth screen, no graph view.** One page route, one panel tab, in the manifest and in the router. This one needs `app.json` from prompt 5; before it exists, mark it BLOCKED.

```bash
python3 -c "import json; m=json.load(open('app.json')); print(len(m['ui']['pages']), len(m['contributes']['panelTabs']))"
grep -RInE "force-graph|d3-force|cytoscape|vis-network" ui/src || echo "no graph library"
```

PASS: `1 1` and `no graph library`.

**A6. No spinner over the local store.** The loading state is skeleton rows.

```bash
grep -RInE "Spinner|loading-spinner|animate-spin" ui/src || echo "no spinner"
```

PASS: `no spinner`.

**A7. The layout contract holds at 380px.** The spec's numbers, asserted where they are declared.

```bash
grep -RInE "min-width:\s*380px|width:\s*380px|overflow-x:\s*auto" ui/src || echo "none"
grep -RInE "min-height:\s*(44|32)px|height:\s*(44|32)px" ui/src | head -5 || true
```

PASS: no `overflow-x: auto` in the inspector, and the 44px or 32px row heights appear. A horizontal scroller inside a 380px panel is the failure this check exists for. The 25-row virtualisation threshold is not a static value, so it is proved by the long-list recipe in section C rather than here.

One gutter is held in the same place: `tests/test_ui_contract.py` asserts `--oss-gutter: 24px`, the 16px override below a 768px viewport, and that the bars, the rows, the month headings and the tagline all take their inset from that token. A block that starts at 12px while the host header starts at 24 now fails the suite instead of the eye.

## B. Runtime checks, pasted into the panel's console

The panel is an in-process module, so the dashboard console sees it. With the Docket open, paste each snippet and copy the printed object into the journal.

**B1. No horizontal overflow at the panel's real width.**

```js
(() => {
  const el = document.querySelector('[data-ossuary="inspector"]') || document.querySelector('[data-ossuary="docket"]');
  const r = { width: el.clientWidth, scroll: el.scrollWidth, pass: el.scrollWidth <= el.clientWidth + 1 };
  console.log(JSON.stringify(r)); return r;
})()
```

PASS: `pass: true` at the narrowest width the host allows. Record the actual `width` value: that number answers ui-spec §9 question 6, and it goes into the spec.

**B2. The selection is an accent, not a recolour.**

```js
(() => {
  const row = document.querySelector('[data-ossuary="docket"] [aria-selected="true"]');
  const cs = getComputedStyle(row);
  console.log({ borderLeft: cs.borderLeftWidth + " " + cs.borderLeftColor, bg: cs.backgroundColor, color: cs.color });
})()
```

PASS: a 2px left border and `surface-raised` as the background. The text colour is the same as an unselected row's.

**B3. Focus ring is 2px at the valid tint.**

```js
(() => {
  const row = document.querySelector('[data-ossuary="docket"] [role="row"], [data-ossuary="docket"] button');
  row.focus();
  const cs = getComputedStyle(row);
  console.log({ width: cs.outlineWidth, style: cs.outlineStyle, color: cs.outlineColor });
})()
```

PASS: width `2px`, style not `none`.

**B4. Reduced motion drops both transitions to zero.**

Turn on Rendering, Emulate CSS media feature `prefers-reduced-motion: reduce`, then:

```js
(() => {
  const chip = document.querySelector('[data-ossuary] .oss-chip');
  console.log({ media: matchMedia('(prefers-reduced-motion: reduce)').matches, transition: getComputedStyle(chip).transitionDuration });
})()
```

PASS: `media: true` and `transition: 0s`. If the shell does not propagate the media query, that is ui-spec §9 question 8 answered as "no", and it is written down rather than worked around.

**Results, first pass, 2026-11-21.** Run from the repo root against `ui/src` at the commit that holds this line. B1 to B4 need a mounted panel, which needs `app.json` from prompt 5 and a browser, and none exists in the session that wrote this.

**Results, second pass, 2026-11-22.** The panel mounts after the permission fix and the Docket loads owner-verified data, so B1 to B4 are runnable; their outputs are still unrecorded.

**Results, third pass, 2026-12-03.** The Docket was seen mounted in the desktop app (a screenshot of the tab, the tagline and live claims), so the mount is settled and only the paste is left. The same queries were run against `/apps/ossuary`, the Graveyard page, which shares `.oss-root` and the selection, focus and reduced-motion rules: at a 380px viewport `.oss-page` and `.oss-root` both measured 380 of 380, so nothing overflows; a selected row showed a 2px left border, the raised background and the same text colour as an unselected one; under `prefers-reduced-motion: reduce` the chip's `transitionDuration` read `0s`. The focus query landed on a host button, so B3 did not exercise the app's own ring and stays unmeasured. B1 to B4 remain BLOCKED on the Docket until those snippets are pasted into its console.

| Check | Mark | Output |
| --- | --- | --- |
| A1 | PASS | `29 distinct colours, 0 outside the table` |
| A2 | PASS | `none` |
| A3 | PASS | `violations: none` |
| A4 | PASS | all eight values `True` |
| A5 | PASS | `1 1` and `no graph library`, rerun at T05 once `app.json` existed |
| A6 | PASS | `no spinner` |
| A7 | PASS | no `overflow-x: auto` and no 380px declaration; `height: 44px` and `min-height: 32px` found in `ui/src/ossuary.css` |
| B1 | BLOCKED | mount confirmed again 2026-12-03 by screenshot; the page-surface analogue measured 380 of 380 at a 380px viewport, so the overflow rule holds where it can be checked; paste the snippet against the panel to close it |
| B2 | BLOCKED | mount confirmed again 2026-12-03 by screenshot; the analogue showed a 2px left border, the raised background and an unchanged text colour; paste the snippet against the panel to close it |
| B3 | BLOCKED | mount confirmed again 2026-12-03 by screenshot; the analogue landed on a host button, so the app's own ring is unmeasured; paste the snippet against the panel to close it |
| B4 | BLOCKED | mount confirmed again 2026-12-03 by screenshot; the analogue reported `media: true` and `transition: 0s`; paste the snippet against the panel to close it. The selector stays `.oss-chip`, because the build carries `data-ossuary` and no other data attribute |

## C. State matrix, one recipe each

Force each state, then check the words and the action set. Every row is a check with its own mark.

| State | Recipe | PASS |
| --- | --- | --- |
| Empty docket | Point the engine at an empty database (the path variable from spec 1) and open the panel | The exact empty sentence from spec §3, the dim restart line under it, no zero-count header, no spinner |
| Loading | Open the panel against a store with three or more claims | Three 44px skeletons, no spinner |
| Gateway unreachable | Make the route fail, reopen the panel | Banner naming the route, the last states with timestamps, a retry button that works after restart |
| Never checked | Seed a claim row directly, or import one, so no check exists; `record_claim` now checks at write | "Recorded at `<sha>`, no check yet. The next read checks it." |
| Unresolvable | In a scratch clone, record a claim, rewind the clone, prune, then check | One blob card, the "Anchor missing at `<sha>`" line, `UNVERIFIABLE`, never `VALID` |
| Re-check running | Re-check a claim whose test takes a few seconds | Button reads "Checking…" with the job id, row keeps its old state, no optimistic flip |
| Long list | Seed 30 claims | 25 rendered, newest check first, no pagination control |
| Graveyard empty | Empty database | "Nothing has died here yet." and the same dim restart line under it |
| Graveyard empty, high contrast | Empty repository, then `prefers-contrast: more` in both engines and `forced_colors: active` in Chromium | The restart line stays centered under the tip and readable, and neither the page nor `.oss-root` overflows |
| Graveyard, long repository | 320px viewport with a repository name near the picker's 240px cap | The picker holds the full name, the two buttons wrap under it, and the page, `.oss-root` and `.oss-bar` do not overflow |
| Graveyard error | Make the route fail | Same banner pattern, timestamps kept |

## D. Surfaces

**D1. Badge.** With the Graveyard open, compare the badge number to the store.

```bash
python3 - <<'PY'
import sqlite3
c = sqlite3.connect("ossuary.db")
print(c.execute("select count(*) from dockets where state in ('STALE','REFUTED','GONE','UNVERIFIABLE','CONTRADICTED')").fetchone()[0])
PY
```

PASS: the badge equals that count, or `99+` when it exceeds 99. `VALID`, `SUPERSEDED` and `QUARANTINED` are not awaiting review. If the page is closed, the badge may be stale: that is #24057 and the spec already says so.

**D2. File menu.** Right-click a `.py` file in the tree, choose "Ossuary: claims about this file". PASS: a toast saying `N claims about <path>` whose link opens `/apps/ossuary`; the panel's next mount shows the filter applied once, and a refresh does not reapply it. Right-click a `.md` file: no such row.

**D3. Cmd+K row.** PASS: "Audit a claim" appears, taking text, and the new session runs as the Auditor with the recall prompt for that text in the composer.

**D4. Chat launch, capability gate.** Confirm `useChatLauncher` is present in the SDK at this seam. PASS: on a host without it the button is absent and the Cmd+K row still reaches the prompt; on a host with it the button opens a chat seeded with `recall_claims(<claim>)`. A visible button that throws on click is a FAIL.

**D5. Audit line.** Trigger one refusal, then open the dashboard audit view. PASS: one line, `ossuary denied write <path> (STALE, <sha>)`, readable and not truncated or escaped.

**D6. Panel filter survives a chat switch.** Mount the panel in chat A, open chat B, return to A. PASS: the filter is not applied a second time and the list is not duplicated.

**D7. Auto-approve badge.** With YOLO on, mount the Docket. PASS: a `Badge` reads `Auto-approve on` and its tooltip says auto-approve is on while the Hooks-page recall gate still runs. Turn YOLO off and remount; the badge is absent. Make `/api/status` fail; the badge is absent, not shown as protected. Per-session trust is not visible to the app, so no badge claims it.

## E. Observed by a person, not by a shell

These four are the ones a command cannot answer. Mark them OBSERVED with who looked.

1. Panel width comfort at the host minimum, plus whether the Inspector reads as a drill-down rather than a page.
2. CSS isolation: set a shell accent outside the token table and confirm no Docket control changes colour. If the shell's styles leak in, record which selectors and whether the shell or the app should win.
3. Reduced motion, seen rather than computed: with the OS setting on, a state flip does not animate.
4. The demo read: the drift band is the first thing the eye lands on, and the claim sentence is legible before the metadata.

## F. Done, and what to cut if the window closes early

Done means all of A and B pass, every C row is marked, D is marked, and E has four observations. Journal line format: `UI A3 PASS 0 violations`, `UI C never-checked PASS`, `UI E2 OBSERVED shell leaks .btn`.

If November 26 arrives early, the cut order is the Cmd+K row, then the file-menu item, then the audit mirror. The hooks, the manifest and the Evidence Inspector stay. A cut surface is marked CUT in the journal, not deleted from this file, so the write-up can say what was dropped and why.
