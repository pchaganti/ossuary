#!/usr/bin/env python3
"""Materialise fixtures/drift-lab as a git repository and print its start sha. Standard library and
tests/repo_builder.py only.

  python3 scripts/make_fixture.py <dest>            build the repository at <dest> and print the start sha
  python3 scripts/make_fixture.py <dest> --check    also fail unless the sha equals fixtures/FIXTURE_SHA.txt

The source tree is committed in this repository; the repository built from it never is, because git cannot track a
nested `.git`. The commit date, author and committer are fixed by tests/gitrepo.py and the files are copied in byte
for byte in sorted order, so every materialisation of the same source gives the same sha. <dest> must be outside
this checkout and must not exist yet.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "fixtures" / "drift-lab"
SHA_FILE = ROOT / "fixtures" / "FIXTURE_SHA.txt"
MESSAGE = "drift-lab start"
SKIP = {"__pycache__", ".pytest_cache"}

sys.path.insert(0, str(ROOT))
from tests import repo_builder  # noqa: E402


def source_files() -> dict:
    out = {}
    for p in sorted(SOURCE.rglob("*")):
        rel = p.relative_to(SOURCE)
        if p.is_file() and not SKIP & set(rel.parts):
            out[rel.as_posix()] = p.read_bytes()
    return out


def materialise(dest) -> str:
    dest = Path(dest).resolve()
    if dest == ROOT or ROOT in dest.parents:
        raise SystemExit(f"refusing {dest}: it is inside {ROOT}, and a nested repository must never be committed")
    if dest.exists():
        raise SystemExit(f"refusing {dest}: it already exists; each run starts from a fresh directory")
    history = repo_builder.materialise(dest, [(MESSAGE, source_files())])
    return history.commits["R"]


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("dest", type=Path)
    p.add_argument("--check", action="store_true", help="fail unless the sha equals fixtures/FIXTURE_SHA.txt")
    args = p.parse_args(argv)
    sha = materialise(args.dest)
    print(sha)
    if args.check:
        recorded = SHA_FILE.read_text(encoding="utf-8").strip()
        if sha != recorded:
            print(f"start sha {sha} differs from {SHA_FILE.name} {recorded}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
