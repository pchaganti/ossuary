#!/usr/bin/env python3
"""Check the submission-facing markdown. Standard library only. Run from the repo root.

Mechanical checks (the rest of .kiro/steering/spectral-tone.md is review-only):
  - em dashes, against a frozen per-file baseline (a new dash fails even if another
    in the same file was removed). The deny string's dash is asserted, not frozen.
  - banned phrases: exclamation marks, seamless, powerful, revolutionary, "fusing
    X with Y", "not X but Y". Quoted and code spans are mentions and are skipped.
  - markdown links whose target is missing on disk
  - fenced `json` blocks that do not parse (a block holding an ellipsis is a sketch)
  - docs/ files that no other markdown file links to

The first run writes scripts/em_dash_baseline.json. Findings of the other four kinds
that exist on that run are frozen in the same file; only new ones fail afterwards.
Exit 0 on pass, 1 on a violation (violations go to stderr, which the hook shows).
"""
import hashlib
import json
import re
import sys
import urllib.parse
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "scripts" / "em_dash_baseline.json"
ROOT_FILES = ["README.md", "Ossuary - Registration Dossier.md", "Ossuary - Build Runbook.md"]
DIRS = ["docs", "prompts", ".kiro", "power", "skills", "sops", "agents", "mcp", "backend", "tests"]
SKIP_NAMES = {"AGENTS.md"}
SKIP_PARTS = {".git", "node_modules", ".venv", "__pycache__"}
EM = "\u2014"
CLAUSE = "call recall_claims first"
BANNED = {
    "seamless": re.compile(r"\bseamless(ly)?\b", re.I),
    "powerful": re.compile(r"\bpowerful\b", re.I),
    "revolutionary": re.compile(r"\brevolutionary\b", re.I),
    "fusing X with Y": re.compile(r"\bfusing\b.{0,60}?\bwith\b", re.I),
    "not X but Y": re.compile(r"\bnot\s+(?:just\s+|only\s+|merely\s+)?[\w'-]+(?:\s+[\w'-]+)?\s*[,;]?\s+but\b", re.I),
    "exclamation mark": re.compile(r"(?<=[A-Za-z0-9)\]])!(?=\s|$)"),
}
FENCE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")
INLINE_CODE = re.compile(r"`[^`\n]*`")
QUOTED = re.compile(r'"[^"\n]*"|\u201c[^\u201d\n]*\u201d')
LINK = re.compile(r"!?\[[^\]\n]*\]\(([^)\n]+)\)")
REFDEF = re.compile(r"^\s*\[[^\]\n]+\]:\s*(\S+)")
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def sha(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def rel(path):
    return path.relative_to(ROOT).as_posix()


def md_files():
    found = {ROOT / name for name in ROOT_FILES if (ROOT / name).is_file()}
    for d in DIRS:
        if (ROOT / d).is_dir():
            found.update((ROOT / d).rglob("*.md"))
    keep = [p for p in found if p.name not in SKIP_NAMES and not SKIP_PARTS & set(p.relative_to(ROOT).parts)]
    return sorted(keep, key=rel)


def split_blocks(text):
    """Return prose lines [(lineno, text)] and fenced blocks [(lineno, info, body)]."""
    prose, fences, open_fence = [], [], None
    for n, line in enumerate(text.split("\n"), 1):
        m = FENCE.match(line)
        if open_fence is None:
            if m:
                open_fence = (m.group(1), n, m.group(2).strip(), [])
            else:
                prose.append((n, line))
        elif m and m.group(1)[0] == open_fence[0][0] and len(m.group(1)) >= len(open_fence[0]) and not m.group(2).strip():
            fences.append((open_fence[1], open_fence[2], "\n".join(open_fence[3])))
            open_fence = None
        else:
            open_fence[3].append(line)
    if open_fence:
        fences.append((open_fence[1], open_fence[2], "\n".join(open_fence[3])))
    return prose, fences


def dash_contexts(text):
    """Em dashes outside the deny string, as (lineno, context hash)."""
    text = text.replace(" " + EM + " " + CLAUSE, " " + CLAUSE)
    out = []
    for m in re.finditer(EM, text):
        window = re.sub(r"\s+", " ", text[max(0, m.start() - 24): m.end() + 24])
        out.append((text.count("\n", 0, m.start()) + 1, sha(window)))
    return out


def deny_string_findings(text):
    """The deny string is asserted: the action clause must follow a spaced U+2014."""
    lines = text.split("\n")
    for m in re.finditer(re.escape(CLAUSE), text):
        n = text.count("\n", 0, m.start()) + 1
        line = lines[n - 1]
        if text[max(0, m.start() - 3): m.start()] != " " + EM + " " and not re.search(r"BLOCKED: no recall for \.\.\.", line):
            yield n, "deny string drifted: the action clause must follow ' U+2014 ' exactly"
        elif "BLOCKED: no recall for" in line and not re.search(r"BLOCKED: no recall for [^\n]+? at \S+ " + EM + " " + CLAUSE, line) \
                and not re.search(r"BLOCKED: no recall for \.\.\.", line):
            yield n, "deny string drifted: expected 'BLOCKED: no recall for <path> at <commit> U+2014 call recall_claims first'"


def link_targets(prose):
    for n, line in prose:
        line = INLINE_CODE.sub("", line)
        for raw in LINK.findall(line) + ([REFDEF.match(line).group(1)] if REFDEF.match(line) else []):
            raw = raw.strip()
            raw = raw[1: raw.index(">")] if raw.startswith("<") and ">" in raw else re.sub(r'\s+"[^"]*"$', "", raw)
            if not raw or raw.startswith(("#", "//")) or SCHEME.match(raw):
                continue
            yield n, raw, urllib.parse.unquote(raw.split("#")[0].split("?")[0])


def resolve(source, target):
    return (ROOT / target.lstrip("/")) if target.startswith("/") else (source.parent / target)


def analyse():
    dashes, frozen, hard, sketches = {}, {}, [], 0
    linked_from = {}
    paths = md_files()
    for p in paths:
        text = p.read_text(encoding="utf-8", errors="replace")
        name = rel(p)
        prose, fences = split_blocks(text)
        dashes[name] = dash_contexts(text)
        hard += [(name, n, "deny-string", msg) for n, msg in deny_string_findings(text)]
        for n, line in prose:
            plain = QUOTED.sub("", INLINE_CODE.sub("", line))
            for rule, pat in BANNED.items():
                if pat.search(plain):
                    frozen.setdefault("banned", {})[f"{name}|{rule}|{sha(line.strip())}"] = (n, f"banned phrase: {rule}")
        for n, raw, target in link_targets(prose):
            dest = resolve(p, target)
            if target and not dest.exists():
                frozen.setdefault("broken_link", {})[f"{name}|{raw}"] = (n, f"link target not found: {raw}")
            elif target and dest.is_file():
                linked_from.setdefault(dest.resolve(), set()).add(p.resolve())
        for n, info, body in fences:
            if info.split()[:1] == ["json"]:
                try:
                    json.loads(body)
                except ValueError as exc:
                    if "..." in body or "\u2026" in body:
                        sketches += 1
                    else:
                        frozen.setdefault("json", {})[f"{name}|{sha(body)}"] = (n, f"json block does not parse: {exc}")
    for p in sorted((ROOT / "docs").glob("**/*.md")) if (ROOT / "docs").is_dir() else []:
        if not (linked_from.get(p.resolve(), set()) - {p.resolve()}):
            frozen.setdefault("orphan", {})[rel(p)] = (1, "docs file is not linked from any other markdown file")
    return paths, dashes, frozen, hard, sketches


def baseline_doc(dashes, frozen):
    return {
        "version": 1,
        "note": "Written once by the first run of scripts/check_docs.py. Fewer findings than this pass; any new one fails.",
        "em_dashes": {f: {"total": len(v), "contexts": dict(Counter(h for _, h in v))} for f, v in sorted(dashes.items()) if v},
        "frozen": {cat: sorted(items) for cat, items in sorted(frozen.items())},
    }


def main():
    paths, dashes, frozen, hard, sketches = analyse()
    first_run = not BASELINE.exists()
    if first_run:
        doc = baseline_doc(dashes, frozen)
        BASELINE.write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"check_docs: wrote {rel(BASELINE)}")
        for f, v in doc["em_dashes"].items():
            print(f"  frozen em dashes: {v['total']:4d}  {f}")
        for cat, items in doc["frozen"].items():
            print(f"  frozen {cat}: {len(items)}")
    base = json.loads(BASELINE.read_text(encoding="utf-8"))
    problems = list(hard)
    for f, found in dashes.items():
        allowed = Counter(base["em_dashes"].get(f, {}).get("contexts", {}))
        for n, h in found:
            if allowed[h] > 0:
                allowed[h] -= 1
            else:
                problems.append((f, n, "em-dash", "new em dash (use a comma, a colon or a full stop; ranges take an en dash)"))
    for cat, items in frozen.items():
        known = set(base["frozen"].get(cat, []))
        for key, (n, msg) in sorted(items.items()):
            if key not in known:
                problems.append((key.split("|")[0], n, cat, msg))
    if problems:
        for f, n, rule, msg in sorted(problems):
            print(f"{f}:{n}: {rule}: {msg}", file=sys.stderr)
        print(f"check_docs: {len(problems)} violation(s)", file=sys.stderr)
        return 1
    total = sum(v["total"] for v in base["em_dashes"].values())
    debt = sum(len(v) for v in base["frozen"].values())
    print(f"check_docs: ok ({len(paths)} files, {total} frozen em dashes, {debt} frozen findings, {sketches} json sketches skipped)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
