# Ossuary, interface specification

Written November 18, 2026. This replaces adjectives with values. Kiro implements from this page, and the UI window on November 23 starts from it rather than from a mood. Everything here is at the level of layout, tokens and states, because that is the level at which "technical proof of concept" and "complete product" differ.

Supersedes nothing. The specs remain the authority on behaviour; this page is the authority on what a person sees.

## 1. The frame

Three surfaces, no fourth, no graph view. They live inside Crew's own shell, which owns the window chrome, the fonts it loads and the theme it applies. This spec sets the surfaces to inherit the shell first and override only what is listed, so the app reads as native rather than as a guest.

Checked against the App Kit docs on November 18. Each surface maps to a seam the manifest already declares:

- The **Docket** is the `contributes.panelTabs` module beside the chat, one of the eight tabs an app may add, mounted only while the app is enabled. It is never a page.
- The **Evidence Inspector** is a view inside the Docket module, opened from a row. Crew routes do not reach inside a panel tab, so this is component state and not a URL.
- The **Graveyard** is the `ui.pages` route declared in `app.json` (`/apps/ossuary`). A page is the only seam that gives a surface a URL, and the only one where `useNavBadge` can carry a count.

## 2. Tokens

The demo is filmed dark. The app cannot pin a theme: `useTheme()` reports the shell's mode, accent and colour theme, and the manifest has no field to override it. So the surface follows the shell, the table below is the dark set, and the light set follows it. Where Crew already defines a value, Crew wins and this table loses.

| Token | Value | Use |
| --- | --- | --- |
| `bg` | `#14161A` | surface |
| `surface` | `#1B1E24` | cards, rows |
| `surface-raised` | `#22262E` | selected row, popovers |
| `border` | `#2A2F38` | 1px separators, card edge |
| `text` | `#E6E8EB` | primary |
| `text-muted` | `#9AA1AC` | meta, timestamps |
| `text-dim` | `#6E7681` | disabled, footer |
| `valid` | `#3FB950` | restored, passing |
| `unverifiable` | `#D29922` | cannot prove |
| `stale` | `#DB6D28` | drifted |
| `refuted` | `#F85149` | contradicted by test or evidence |
| `contradicted` | `#BC8CFF` | two claims disagree |
| `superseded` | `#8B949E` | retired on purpose |
| `gone` | `#484F58` | anchor missing |
| `quarantined` | hatched `#30363D` | refused at write |

**Colour never carries meaning alone.** Every state is a word first and a tint second, and the chip is a tinted background at 18% with a 1px border at 45%, label in `text`. That is what keeps `gone` and `quarantined` legible at the contrast ratios they actually have.

Light is the same roles on white. Body and meta text hold 4.5:1 against `#FFFFFF`; the state tints sit behind a word label, so each label is checked at 4.5:1 on its tint and the tint itself at 3:1 against the surface. Neutrals: `bg` `#FFFFFF`, `surface` `#F6F8FA`, `surface-raised` `#EAEEF2`, `border` `#D0D7DE`, `text` `#1F2328`, `text-muted` `#59636E`, `text-dim` `#818B98`.

| State | Light |
| --- | --- |
| `valid` | `#1A7F37` |
| `unverifiable` | `#9A6700` |
| `stale` | `#BC4C00` |
| `refuted` | `#CF222E` |
| `contradicted` | `#8250DF` |
| `superseded` | `#6E7781` |
| `gone` | `#8C959F` |
| `quarantined` | hatched `#D0D7DE` |

Type: interface 13/18, claim sentence 14/20, mono 12/16 for paths, hashes and commit ids, chip label 10/14 uppercase with 0.04em tracking, meta 11/16. Numbers tabular everywhere. Mono is SF Mono, since the captions and the terminal already are.

Space: 4, 8, 12, 16, 24. Radius 6. Focus ring 2px `valid` at 60%. Row height 44 for two lines, 32 for meta only.

One gutter: every bar, row and the tagline start on the host header's own left edge, 24px, and 16px below a 768px viewport (`--oss-gutter` in `ui/src/ossuary.css`). That number is measured from the host's `PageHeader`, not chosen here, so the title and the first column share one edge and the panel never shows two.

Motion: 120ms ease-out when a chip changes, 180ms when the drift band collapses. Nothing loops, nothing bounces, and `prefers-reduced-motion` sets both to 0ms.

## 3. The Docket

```
┌ Ossuary ────────────────────────── 3 need review ┐
│ [All] [Needs review] [Valid]                 ⟳   │
├──────────────────────────────────────────────────┤
│ STALE          PaymentProviderV1 is used by      │
│                PaymentService.resolve            │
│                src/payments/service.py · 2d ago  │
├──────────────────────────────────────────────────┤
│ CONTRADICTED   PaymentProviderV2 is used by      │
│                PaymentService.resolve            │
│                src/payments/service.py · now     │
├──────────────────────────────────────────────────┤
│ VALID          Retries default to three          │
│                src/config.py · 6h ago            │
└──────────────────────────────────────────────────┘
```

Header carries the count of claims needing review, three filters and one refresh. When the ledger holds claims about more than one repository, the bar also carries a `Repository` select: the label, then one option per repository (`Configured repository` for `repoPath`, then each repository's directory name and its claim count, full path in the tooltip). The choice is remembered on that surface and sent as `?repo=` on the list and count reads, and the index button posts the same path. With one repository the select is not drawn, so a single-repo install looks as it did. When `GET /api/status` returns `yolo: true`, a `Badge` below the filters reads `Auto-approve on`; its tooltip is `Auto-approve is on; the Hooks-page recall gate still runs.` The badge is omitted when the request fails or the field is absent. The app cannot see per-session trust, so it claims nothing about trust. A row is a chip, the claim sentence, then one meta line: path, relative age, and the reason truncated to the row width. Selection is a 2px left accent plus `surface-raised`, never a colour change on the text.

| State | What it shows |
| --- | --- |
| Empty | "No claims yet. Ossuary reads this repository and writes down every definition it finds." Beside it, one button: `Index repository`, which shows `Indexing…` while the run is in flight. A first open on an empty ledger runs the same index once by itself; the button is the retry, and its outcome line reads `Indexed N definitions in M files.`, `Nothing to index here. Every definition already has a claim, or none is in a language Ossuary reads.`, or `Could not read the repository. Set repoPath in data/config.json, then try again.` Under the row, one dim line: "Just enabled? Restart the gateway so the two hooks load. Until they do, writes are not gated." |
| Loading | Three skeleton rows at 44px, no spinner, because a spinner on a local store reads as a network fault |
| Error | Inline banner above the list: "Cannot reach the Ossuary routes. Last known states are shown with their timestamps." Retry button. The panel still opens, because an app that hides its failure is worse than one that shows it |
| Long list | Virtualised at 25 rows, newest check first, no pagination control |

## 4. The Evidence Inspector

```
┌ Evidence ─────────────────────────────── STALE ──┐
│ PaymentProviderV1 is used by PaymentService…     │
├──────────────────────────────────────────────────┤
│ PaymentService.resolve, symbol span              │
│ RECORDED d41a…   ██ drift ██   CURRENT 7be2…     │
│ at a73f21c                     at HEAD c3d90e4   │
│ first change  b02c915 · Nov 17, 14:22            │
│ file blob 9c1f… 4e88…, context only              │
├──────────────────────────────────────────────────┤
│ CHECKS    c3d90e4  STALE   span d41a → 7be2      │
│           a73f21c  VALID   anchors resolved      │
├──────────────────────────────────────────────────┤
│ ANCHORS   path_blob moved · symbol_span moved,   │
│           deciding · test_node resolves          │
├──────────────────────────────────────────────────┤
│ [Re-check]   [Copy evidence]                     │
└──────────────────────────────────────────────────┘
```

The drift band is the hero. Two cards, the recorded hash on the left at four characters plus ellipsis, the current on the right, a red band between them sized to the claim's width. Under each card sits the commit it belongs to: the commit the claim was recorded at, and the HEAD the latest check ran at. Those are different commits from the one that first changed the symbol, which is the next line, as commit plus local time. On a symbol claim the two cards are span hashes and the header line names the symbol, because the span is what decides the state. The file's blob sits under the band as one muted line, `file blob 9c1f… 4e88…, context only`, never coloured: a blob that moved while the span held is not drift, and the panel must not imply that it is. The mock draws all three kinds of hash with different values on purpose, so a build cannot pass by showing one hash twice. Under it, the check history newest first, one line each: the HEAD the check ran at, an outcome chip, and what changed. A record-time check reads `anchors resolved`, never `test passed`, because a shallow check proves the test node still resolves and does not run it. Under that, the anchors this claim records, in words: `resolves` for an anchor that resolves and matches, `moved, deciding` for one that moved or failed and decides the state, `moved` for a `path_blob` that moved as context beside the `symbol_span` on the same path, and `not recorded` for a kind the claim does not hold. The two schema-only kinds, `config_key` and `external`, are not drawn at all: they are never recorded in v1, so drawing them put two constant labels on every claim. The whole screen fits one panel width without horizontal scrolling at 380px.

| State | What it shows |
| --- | --- |
| Never checked | "Recorded at `a73f21c`, no check yet. The next read checks it." A claim imported or seeded without a check, or one whose first check failed to run. `record_claim` itself runs a check, so a freshly recorded claim is not in this state |
| Unresolvable | The band collapses to one card and a line: "Anchor missing at `b02c915`. `UNVERIFIABLE`, not valid." Never an empty panel |
| Gateway unreachable | Banner plus the last computed state and its timestamp. Fabricating freshness here would undo the entire product |
| Loading | Band skeleton, 180ms, then content. If the routes answer inside 120ms, no skeleton |
| Re-check running | The button becomes "Checking…" with the job id beside it, and the row keeps its old state until the job returns. No optimistic flip |

## 5. The Graveyard

Grouped by month, one row per dead belief: the claim, its terminal state, what replaced it, and the commit that settled it. No headstones, no illustration. The joke is in the name, and spending the UI budget on drawing it would take the budget from the band.

```
┌ Graveyard ──────────────────────────── 4 dead ───┐
│ November 2026                                    │
│ SUPERSEDED  PaymentService uses ProviderV1       │
│             → uses ProviderV2 · b02c915          │
│ REFUTED     Retries default to five              │
│             failed test_provider_retry · 9a1c0de │
│ October 2026                                     │
│ GONE        LegacyAuth is enabled                │
│             anchor missing at 4e88c1a            │
└──────────────────────────────────────────────────┘
```

| State | What it shows |
| --- | --- |
| Empty | "Nothing has died here yet." Under it: "Open the Docket in the side panel of a chat and choose Index repository. This page fills as the claims it writes are retired." The page indexes nothing itself, so an install that has only been opened here must be told where indexing lives. Under it, the same dim line the Docket's empty state carries: "Just enabled? Restart the gateway so the two hooks load. Until they do, writes are not gated." |
| Error | Same banner pattern, same rule about timestamps |

The same `Repository` select sits above the list when the ledger holds more than one, and filters the list and the Died overnight section in place. Two actions sit above the list. **Run sweep now** starts the same nightly job by id, so the button and the schedule cannot drift. **Audit a claim** opens an unsent draft chat with the Auditor agent, seeded with the recall prompt for the selected row, which is the page's one way back into the conversation. That second button is drawn only when the SDK's `useChatLauncher` is present, which is the call 0.13.0 ships at seam 9 (`openChat` takes `message`, `autoSend: false` and `agent`); `createChat` and `permissions.chatLaunch` belong to a later seam and are not in this release, and a host without the launcher keeps the same action one keystroke away in the Cmd+K row rather than showing an error. Text buttons, no icons.

## 6. Native affordances

- **Badge.** `useNavBadge` on the Graveyard page: claims awaiting review, capped at `99+`. App code runs only while one of its surfaces is mounted (#24057, open and not planned), so the count is computed on mount and again after the page starts a run, because no job event exists to refresh it. The badge is a shortcut, not a guarantee.
- **File menu item.** "Ossuary: claims about this file". The row declares `when.extensions: ["py", "ts", "tsx", "js"]`, so it does not appear on a README or an image. The host posts the selected path to our endpoint and does not navigate, so the endpoint stores the path as the Docket's pending filter and answers `{"message": "3 claims about src/payments/service.py", "url": "/apps/ossuary"}`, which the host draws as a toast with a link. The panel applies the stored filter the next time it mounts.
- **Command row.** "Audit a claim", text argument, opens a new session as the Auditor (the manifest's `agent` field) with `recall_claims(<arg>)` in the composer.
- **Audit line.** One line per refusal in Crew's audit log: `ossuary denied write src/payments/service.py (STALE, b02c915)`.

## 7. What Kiro must not invent

- No fourth screen, no graph view, no force-directed layout, no dashboard tiles.
- No icon set beyond the state chips and three action labels.
- No gradients, no glow, no glass, no illustration.
- No animation that loops, and no spinner over a local store.
- No colour that is not in the token table.
- No state without its word.

## 8. Where each surface appears in the video

| Surface | Beats |
| --- | --- |
| Terminal and `git log` | 0, 3, 4, 7, 10 |
| Docket panel | 1, 6 |
| Evidence Inspector and drift band | 2, 5 |
| State flip back to `VALID` | 5 |
| Obituary | 8 |
| Replay page | 11 |
| Graveyard | none, and that is deliberate |

## 9. Open questions to settle on day 1

Settled from the App Kit docs, so these are facts and not questions:

1. Theme and components. `useTheme()` gives mode, accent and colour theme, and `@kirocrew/app-sdk/ui` gives `Card`, `Badge`, `EmptyState`, `PageHeader`, `Skeleton` and `SegmentedControl`. This spec uses those before it defines anything of its own.
2. Which surfaces exist. Panel tab, page, file menu item, session control, Cmd+K row, badge, chat launch, cron control, durable job and in-gateway backend hooks are all documented seams. The ones in use are mapped in §1, §5 and §6.
3. `permissions.api` is enforced and the rest are advisory. Reads go to the in-gateway routes, which import the engine and call it in process; anything needing `ctx` (job start, audit, cron run) uses the same routes. The Pages site carries the landing page, with the demo video embedded in it. No page links the static replay; the replay directory is a capture of a recorded session and runs no app code. `/api/status` and the app's own prefix are both declared; the prefix is redundant, not required, per F6.
4. Panel tabs are mounted per chat, and the host publishes that chat as `useAppInfo().session` (#29441, merged November 14 and shipped in 0.13.0). The floor is 0.14.0, so the Docket narrows to the session whenever `session` is present and falls back to the repo-wide docket only when it is not.

Still open, and each is a check rather than a design decision:

5. Settled from the manifest reference: a panel tab is declared like a page and mounted through the same in-process ESM host, never an iframe, so the same hooks and components load there and the proxy fallback is not needed. The remaining unknown is the panel's width.
6. Panel minimum and maximum width, since the Inspector is drawn for 380px.
7. Is the panel's CSS isolated from the shell, and if not, what are the collision rules?
8. Does the shell honour `prefers-reduced-motion`?
9. Does `ctx.audit.record` accept a free-text `resources` string at the length above, and does the dashboard audit view render it?
10. Answered on November 19: no event. Nothing in 0.13.0 raises `task_complete`, so the panel does not listen for it and re-reads on mount and after it starts a run. This changes the refresh path, not the data.
11. Answered on November 19 from the installed source: 0.13.0 has no `permissions.chatLaunch` and no `createChat`. Its seam is 9 and the launcher is `useChatLauncher()`, so the button is gated on that and `app.json` carries no chat-launch permission.

Each answer either confirms a value above or replaces one. None of them change the layout.

The runnable form of these checks, with one mark per result, is `docs/ui-acceptance-checks.md`.
