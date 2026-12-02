#!/usr/bin/env python3
"""Render a store's docket as one markdown table, and the replay page built from it. Standard library and backend/ only.

  python3 scripts/export_docket.py                  write replay/DOCKET.md from /tmp/replay-store.db
  python3 scripts/export_docket.py --stdout         print the table, write nothing
  python3 scripts/export_docket.py --page           also write replay/index.html from DOCKET.md and replay/session.txt
  python3 scripts/export_docket.py --check          fail when index.html differs from what DOCKET.md and session.txt
                                                    produce, or DOCKET.md differs from what the store produces

The table is a function of the store: claims, anchors and checks go through trace_store.project_dockets, so the
`dockets` cache is not read. Rows are in projection order, then claim id. No wall-clock
text is written: every date is a stored value. This script never runs `git add` or `git commit`; the human commits.
"""
from __future__ import annotations

import argparse
import html
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend import recall, trace_store, validity  # noqa: E402

DEFAULT_STORE = Path("/tmp/replay-store.db")
REPLAY = ROOT / "replay"
DOCKET_MD, SESSION_TXT, INDEX_HTML = REPLAY / "DOCKET.md", REPLAY / "session.txt", REPLAY / "index.html"
REPO_URL = "https://github.com/pchaganti/ossuary"
INSTALL_URL = f"{REPO_URL}#quick-start"

# Projection order: the one total order of the eight docket states, most terminal first.
PROJECTION_ORDER = ("QUARANTINED", "SUPERSEDED", "CONTRADICTED", "GONE", "REFUTED", "STALE", "UNVERIFIABLE", "VALID")
if set(PROJECTION_ORDER) != set(trace_store.DOCKET_STATES):
    raise SystemExit("PROJECTION_ORDER no longer lists the docket states; update it to match trace_store.DOCKET_STATES")

COLUMNS = ("Claim", "State", "Claim text", "Reason", "First drift")


class StoreUnreadable(Exception):
    pass


def _open(store_path) -> sqlite3.Connection:
    path = Path(store_path)
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute("SELECT 1 FROM claims LIMIT 1")
        return conn
    except sqlite3.Error as exc:
        raise StoreUnreadable(f"Cannot read the store at {path} ({exc}). Run python3 scripts/seed_replay.py, "
                              "or pass --store with the path of an Ossuary store.") from exc


def _cell(text) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


def _short(sha) -> str:
    return (sha or "")[:7]


def _read(conn):
    kinds: dict = {}
    for r in conn.execute("SELECT claim_id, kind FROM anchors ORDER BY claim_id, anchor_id"):
        kinds.setdefault(r["claim_id"], []).append(r["kind"])
    rows = list(conn.execute("SELECT * FROM claims ORDER BY claim_id"))
    claims = [trace_store.ProjectionClaim(r["claim_id"], r["repo_id"], r["subject"], r["predicate"], r["object"],
                                          r["written_at"], r["supersedes"], tuple(sorted(kinds.get(r["claim_id"], ()))))
              for r in rows]
    checks = [trace_store.ProjectionCheck(r["check_id"], r["claim_id"], r["checked_at"], r["outcome"],
                                          r["head_at_check"], r["reran_tests"])
              for r in conn.execute("SELECT * FROM checks ORDER BY check_id")]
    return rows, claims, checks


def _detail(conn, check_id, outcome):
    if check_id is None:
        return None
    r = conn.execute("SELECT detail FROM checks WHERE check_id = ?", (check_id,)).fetchone()
    if r is None or not r["detail"]:
        return None
    try:
        return validity.CheckDetail.from_json(r["detail"], outcome)
    except (ValueError, KeyError, TypeError):
        return None


def _first_drift(detail):
    """Commit and subject of the first change behind the decisive findings of the speaking check, or None."""
    for f in (detail.findings if detail else ()):
        if f.anchor_id in set(detail.decisive) and f.first_change and f.first_change.commit:
            return f.first_change
    return None


def render_docket(store_path) -> str:
    """One markdown table of every claim in the store. The same store gives the same bytes."""
    conn = _open(store_path)
    try:
        rows, claims, checks = _read(conn)
        speaking = trace_store.speaking_checks(checks)
        projected = {d.claim_id: d for d in trace_store.project_dockets(claims, checks)}
        by_id = {r["claim_id"]: r for r in rows}
        successors: dict = {}
        for c in claims:
            if c.supersedes:
                successors.setdefault(c.supersedes, []).append(c)
        table = []
        for c in claims:
            state = projected[c.claim_id].state
            chk = speaking.get(c.claim_id)
            detail = _detail(conn, chk.check_id, chk.outcome) if chk else None
            head = (detail.head if detail else chk.head_at_check) if chk else None
            if state == "SUPERSEDED":
                first = min(successors[c.claim_id], key=lambda s: (s.written_at, s.claim_id))
                reason = recall.describe("SUPERSEDED", None, head, successor=(first.claim_id, first.written_at))[0]["summary"]
            elif state == "QUARANTINED":
                reason = "recorded with no anchor that can be resolved"
            elif chk is None:
                reason = "no check has run for this claim"
            else:
                reason = recall.describe(state, detail, head)[0]["summary"]
            if state == "CONTRADICTED":
                others = sorted(m.claim_id for m in claims if m.claim_id != c.claim_id and (m.repo_id, m.subject, m.predicate)
                                == (c.repo_id, c.subject, c.predicate) and projected[m.claim_id].state == "CONTRADICTED")
                reason += f"; same subject and predicate as {', '.join(others)} with a different object"
            fc = _first_drift(detail)
            table.append((PROJECTION_ORDER.index(state), c.claim_id, state, by_id[c.claim_id]["claim_text"], reason,
                          _short(fc.commit) if fc else "none"))
        table.sort(key=lambda t: (t[0], t[1]))
        repo_ids = sorted({c.repo_id for c in claims})
        last = max(checks, key=lambda k: k.check_id) if checks else None
        out = ["# Docket", "",
               f"Repository `{', '.join(repo_ids) or 'none'}`, HEAD at the latest check `{_short(last.head_at_check) if last else 'none'}`, "
               f"{len(table)} claims. Rows are in projection order (terminal states first), then claim id. "
               "Generated by `scripts/export_docket.py` from the store; edit nothing here.", "",
               "| " + " | ".join(COLUMNS) + " |", "| " + " | ".join("---" for _ in COLUMNS) + " |"]
        for _, cid, state, text, reason, drift in table:
            out.append("| " + " | ".join((f"`{cid}`", state, _cell(text), _cell(reason), drift if drift == "none" else f"`{drift}`")) + " |")
        return "\n".join(out) + "\n"
    finally:
        conn.close()


# ---------------------------------------------------------------- the page

STATE_DARK = {"VALID": "#3FB950", "UNVERIFIABLE": "#D29922", "STALE": "#DB6D28", "REFUTED": "#F85149",
              "CONTRADICTED": "#BC8CFF", "SUPERSEDED": "#8B949E", "GONE": "#484F58", "QUARANTINED": "#30363D"}
STATE_LIGHT = {"VALID": "#1A7F37", "UNVERIFIABLE": "#9A6700", "STALE": "#BC4C00", "REFUTED": "#CF222E",
               "CONTRADICTED": "#8250DF", "SUPERSEDED": "#6E7781", "GONE": "#8C959F", "QUARANTINED": "#D0D7DE"}


def _rgba(hex_colour: str, alpha: float) -> str:
    r, g, b = (int(hex_colour[i:i + 2], 16) for i in (1, 3, 5))
    return f"rgba({r},{g},{b},{alpha})"


def _chip_css(colours: dict) -> str:
    return "\n".join(f".chip.{s.lower()}{{background:{_rgba(c, .18)};border-color:{_rgba(c, .45)}}}" for s, c in colours.items())


CSS = f"""
:root{{--bg:#14161A;--surface:#1B1E24;--border:#2A2F38;--text:#E6E8EB;--muted:#9AA1AC;--link:#9AA1AC}}
@media (prefers-color-scheme: light){{:root{{--bg:#FFFFFF;--surface:#F6F8FA;--border:#D0D7DE;--text:#1F2328;--muted:#59636E}}}}
body{{margin:0;background:var(--bg);color:var(--text);font:13px/18px -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}}
main{{max-width:1100px;margin:0 auto;padding:24px 16px}}
h1{{font-size:20px;line-height:28px;margin:0 0 4px}}
.tagline{{margin:0 0 12px;color:var(--muted);font-size:14px}}
h2{{font-size:15px;line-height:20px;margin:24px 0 8px}}
p,li{{max-width:75ch}}
.label{{display:inline-block;margin:0 0 12px;padding:2px 8px;border:1px solid var(--border);border-radius:6px;background:var(--surface);color:var(--muted);font-size:11px;line-height:16px}}
.fixture{{padding:8px 12px;border:1px solid var(--border);border-radius:6px;background:var(--surface)}}
code,pre,td.mono{{font:12px/16px ui-monospace,"SF Mono",Menlo,monospace}}
.scroll{{overflow-x:auto}}
table{{border-collapse:collapse;width:100%}}
caption{{text-align:left;color:var(--muted);padding:0 0 8px}}
th,td{{text-align:left;vertical-align:top;padding:6px 8px;border-bottom:1px solid var(--border)}}
th{{color:var(--muted);font-weight:600;font-size:11px;text-transform:uppercase;letter-spacing:.04em}}
.chip{{display:inline-block;padding:0 6px;border:1px solid var(--border);border-radius:6px;font-size:10px;line-height:14px;letter-spacing:.04em}}
@media (prefers-color-scheme: light){{{_chip_css(STATE_LIGHT)}}}
@media (prefers-color-scheme: dark){{{_chip_css(STATE_DARK)}}}
pre{{margin:0;padding:12px;border:1px solid var(--border);border-radius:6px;background:var(--surface);overflow-x:auto;white-space:pre}}
a{{color:var(--text)}}
footer{{margin-top:24px;color:var(--muted)}}
"""

FIXTURE_LINE = "This page replays a recorded session against a seeded fixture repository."
LABEL = "replay of a recorded session"
TAGLINE = "A memory ledger for Kiro agents. Every belief anchored to a commit, a blob, and a test."
TOP_SENTENCE = ("This page shows one recorded run of Ossuary's validity engine over a small fixture repository: "
                "the docket it produced and the commands that produced it.")


def _split_row(line: str) -> list:
    cells = re.split(r"(?<!\\)\|", line.strip())[1:-1]
    return [c.strip().replace("\\|", "|") for c in cells]


def parse_docket(md: str) -> tuple:
    """(intro text, header cells, body rows) from the markdown render_docket writes."""
    lines = md.splitlines()
    table = [ln for ln in lines if ln.startswith("|")]
    intro = " ".join(ln for ln in lines if ln and not ln.startswith(("#", "|")))
    header, rows = _split_row(table[0]), [_split_row(ln) for ln in table[2:]]
    return intro, header, rows


def _inline(text: str) -> str:
    """Escape, then turn `code` spans into <code>."""
    return re.sub(r"`([^`]*)`", lambda m: f"<code>{m.group(1)}</code>", html.escape(text, quote=False))


def render_page(docket_md: str, session: str) -> str:
    intro, header, rows = parse_docket(docket_md)
    th = "".join(f"<th scope=\"col\">{html.escape(h)}</th>" for h in header)
    body = []
    for cells in rows:
        tds = []
        for h, c in zip(header, cells):
            if h == "State":
                tds.append(f"<td><span class=\"chip {c.lower()}\">{html.escape(c)}</span></td>")
            elif h in ("Claim", "First drift"):
                tds.append(f"<td class=\"mono\">{html.escape(c.strip('`'))}</td>")
            else:
                tds.append(f"<td>{html.escape(c)}</td>")
        body.append("<tr>" + "".join(tds) + "</tr>")
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="description" content="One recorded run of Ossuary's validity engine over a seeded fixture: the docket, the claims, and the commands that produced them.">
<meta name="color-scheme" content="dark light">
<link rel="icon" href="../assets/icon.png" type="image/png">
<title>Ossuary: {LABEL}</title>
<style>{CSS}</style>
</head>
<body>
<main>
<h1>Ossuary</h1>
<p class="tagline">{html.escape(TAGLINE)}</p>
<p class="label">{LABEL}</p>
<p>{html.escape(TOP_SENTENCE)}</p>
<p class="fixture">{html.escape(FIXTURE_LINE)} <a href="{INSTALL_URL}">Install the Crew app</a> to audit your own.</p>
<h2>What the run did</h2>
<p><code>scripts/seed_replay.py</code> recorded five claims at the fixture's start commit, then applied three commits to a copy of the fixture: a README edit, a migration of <code>PaymentService</code> from <code>PaymentProviderV1</code> to <code>PaymentProviderV2</code>, and a docstring edit in <code>provider_v1.py</code>. It checked every claim at the new HEAD and recorded one correction that supersedes the V1 claim. The session below recalled the claims, validated each one and read the docket.</p>
<h2>Docket</h2>
<p>{_inline(intro)}</p>
<div class="scroll">
<table>
<caption>Docket states from the recorded run</caption>
<thead><tr>{th}</tr></thead>
<tbody>
{chr(10).join(body)}
</tbody>
</table>
</div>
<h2>Session transcript</h2>
<p>Each command ran from the repository root. The line <code>[exit N]</code> is the command's exit status, read by the script that ran it.</p>
<pre>{html.escape(session)}</pre>
<h2>What this page leaves out</h2>
<p>The Evidence Inspector (the drift band and the check history of one claim), the Graveyard, and the re-check and sweep actions are screens of the app. They need a running gateway, so they are absent here. Nothing on this page runs a check.</p>
<h2>Limits</h2>
<p>This is one run on one machine over one synthetic repository. Two seeds produced identical store bytes on that machine. Timestamps in the transcript come from the seed's fixed clock, so they are not the date of the recording. The page shows what the engine reported for this history. It shows nothing about a repository of your own.</p>
<footer>
<p><a href="../index.html">Overview and demo</a> · <a href="{INSTALL_URL}">Install the app</a> · <a href="{REPO_URL}">Source repository</a></p>
<p>Regenerate with <code>python3 scripts/seed_replay.py --session</code>, then <code>python3 scripts/export_docket.py --page</code>.</p>
</footer>
</main>
</body>
</html>
"""


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SystemExit(f"Cannot read {path.relative_to(ROOT)} ({exc.strerror}). "
                         "Run python3 scripts/seed_replay.py --session and python3 scripts/export_docket.py first.")


def check(store: Path) -> int:
    problems = []
    page = render_page(_read_text(DOCKET_MD), _read_text(SESSION_TXT))
    if page != _read_text(INDEX_HTML):
        problems.append("replay/index.html differs from what replay/DOCKET.md and replay/session.txt produce")
    if store.exists():
        if render_docket(store) != _read_text(DOCKET_MD):
            problems.append(f"replay/DOCKET.md differs from what {store} produces")
    else:
        print(f"note: {store} is absent, so DOCKET.md was not compared with a store", file=sys.stderr)
    for p in problems:
        print(f"FAIL: {p}", file=sys.stderr)
    if not problems:
        print("replay files match their sources")
    return 1 if problems else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--store", type=Path, default=DEFAULT_STORE, help="the store file (default %(default)s)")
    ap.add_argument("--stdout", action="store_true", help="print the table and write nothing")
    ap.add_argument("--page", action="store_true", help="also write replay/index.html")
    ap.add_argument("--check", action="store_true", help="compare the committed replay files with their sources")
    args = ap.parse_args(argv)
    try:
        if args.check:
            return check(args.store)
        text = render_docket(args.store)
        if args.stdout:
            sys.stdout.write(text)
            return 0
        REPLAY.mkdir(exist_ok=True)
        DOCKET_MD.write_text(text, encoding="utf-8")
        print(f"wrote {DOCKET_MD.relative_to(ROOT)}")
        if args.page:
            INDEX_HTML.write_text(render_page(text, _read_text(SESSION_TXT)), encoding="utf-8")
            print(f"wrote {INDEX_HTML.relative_to(ROOT)}")
        return 0
    except StoreUnreadable as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
