#!/usr/bin/env python3
"""setup.onEnable's second step: seed the Docket from the repository. Standard library, git and the app only.

  python3 scripts/index_repo.py                  index the configured repository, print the counts
  python3 scripts/index_repo.py --data-dir D     the same, against another app data directory
  python3 scripts/index_repo.py --repo R         the same, against another repository

Reading a repository is what makes the Docket non-empty before anyone has asked an agent for anything, so this
runs at enable. It is deliberately forgiving: repoPath is often set after the app is enabled, and an enable step
that fails because there is nothing to read would make the whole install look broken. A missing repository is a
note and exit 0; a broken store is a note and exit 1.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from _interpreter import ensure  # noqa: E402

ensure()   # the gateway's python3 can be 3.9 and the backend needs 3.11; re-exec before importing it

from backend import indexer, trace_store  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--data-dir", type=Path, default=None, help="app data directory (default: <app root>/data)")
    ap.add_argument("--repo", type=Path, default=None, help="repository (default: repoPath in <data-dir>/config.json)")
    args = ap.parse_args(argv)
    data_dir = args.data_dir or trace_store.data_dir_for(__file__)
    try:
        repo = str(args.repo or trace_store.load_repo_path(data_dir))
    except trace_store.RepoNotConfigured as exc:
        print(f"ossuary: no repository to index yet ({exc}); set repoPath and open the Docket")
        return 0
    try:
        conn = trace_store.open_store(data_dir)
    except trace_store.TraceStoreError as exc:
        print(f"ossuary: FAIL the ledger at {data_dir} cannot be opened: {exc}")
        return 1
    try:
        out = indexer.index_repo(conn, repo, os.path.realpath(repo))
    except trace_store.TraceStoreError as exc:
        print(f"ossuary: FAIL the index could not read {repo}: {exc}")
        return 1
    finally:
        conn.close()
    cited = f", {out['cited']} cited to a test" if out.get("cited") else ""
    print(f"ossuary: indexed {out['recorded']} definitions in {out['files']} files at {out['head'][:7]}"
          f" ({out['existing']} already claimed, {out['ambiguous']} duplicate names,"
          f" {out['contained']} covered by a member{cited})")
    print(json.dumps(out, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
