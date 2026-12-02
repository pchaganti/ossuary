#!/usr/bin/env python3
"""Seed the store the replay page is built from. Standard library, git and this repository only.

  python3 scripts/seed_replay.py             build the fixture repository and the store, write the store file
  python3 scripts/seed_replay.py --session   also run the recorded session and write replay/session.txt

Steps, in order: materialise fixtures/drift-lab with scripts/make_fixture.py (start commit R); record five
claims at R; apply three commits to the copy (README, the V1 to V2 migration of PaymentService, a docstring edit in
provider_v1.py); run one check of every claim at the new HEAD; record the correction that supersedes the V1 claim.

Two runs give the same store bytes. Claim ids and timestamps are the only places the backend reads the wall clock
and the random source (trace_store.new_ulid and trace_store.datetime), so this script replaces those two names for
its own process with a fixed clock and a counter-driven id source. backend/ is not edited. Every timestamp in the
store, and in the transcript, is that fixed clock: it starts just after the start commit's committer date.

The store is the output. Nothing here runs `git add` or `git commit` in this repository.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, Path(__file__).resolve().parent):
    sys.path.insert(0, str(p))

import make_fixture  # noqa: E402  (scripts/make_fixture.py)
import ossuary_cli  # noqa: E402  (scripts/ossuary_cli.py: the code path the MCP tools share)
from backend import trace_store, validity  # noqa: E402
from tests.gitrepo import GitRepo  # noqa: E402
from tests.repo_builder import T0  # noqa: E402

REPO_ID = "drift-lab"
DEFAULT_WORK = Path("/tmp/replay-work")
DEFAULT_STORE = Path("/tmp/replay-store.db")
SESSION_PATH = ROOT / "replay" / "session.txt"
WANTED = ("STALE", "CONTRADICTED", "SUPERSEDED", "VALID")

SERVICE = "payments/service.py"
CLAIMS_AT_START = (  # (name, subject, predicate, object, anchors)
    ("pay-calls-charge", "PaymentService.pay", "calls", "provider.charge with the amount",
     [f"symbol_span:{SERVICE}::PaymentService.pay"]),
    ("uses-v1", "PaymentService", "uses", "PaymentProviderV1",
     [f"symbol_span:{SERVICE}::PaymentService.__init__"]),
    ("v1-returns-receipt", "PaymentProviderV1.charge", "returns", "a Receipt",
     ["symbol_span:payments/provider_v1.py::PaymentProviderV1.charge"]),
    ("v2-one-call", "PaymentProviderV2", "takes a payment with", "a single charge call",
     ["symbol_span:payments/provider_v2.py::PaymentProviderV2"]),
    ("v2-auth-capture", "PaymentProviderV2", "takes a payment with", "authorize then capture",
     ["symbol_span:payments/provider_v2.py::PaymentProviderV2.capture"]),
)
CORRECTION = ("uses-v2", "PaymentService", "uses", "PaymentProviderV2",
              [f"symbol_span:{SERVICE}::PaymentService.__init__",
               "test_node:tests/test_service.py::test_pay_returns_a_receipt_for_the_amount"])


# ---------------------------------------------------------------- the fixed clock and id source

class FixedClock:
    """Seconds since the epoch; every read advances one second, so time order is call order."""

    def __init__(self, epoch_s: int):
        self.t = epoch_s

    def jump(self, epoch_s: int) -> None:
        if epoch_s < self.t:
            raise ValueError("the fixed clock only moves forward")
        self.t = epoch_s

    def now(self) -> datetime:
        value, self.t = self.t, self.t + 1
        return datetime.fromtimestamp(value, timezone.utc)


@contextlib.contextmanager
def fixed_sources(clock: FixedClock):
    """Replace trace_store's two nondeterministic names for the duration of the block."""
    factory = trace_store.UlidFactory()
    drawn = [0]

    def draw() -> int:
        drawn[0] += 1
        return int.from_bytes(hashlib.sha256(b"ossuary-replay-ulid-%d" % drawn[0]).digest()[:10], "big")

    class _Datetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.now()

    saved = trace_store.datetime, trace_store.new_ulid
    trace_store.datetime = _Datetime
    trace_store.new_ulid = lambda ms=None, rand=None: factory.new(ms=clock.t * 1000 if ms is None else ms,
                                                                 rand=rand or draw)
    try:
        yield
    finally:
        trace_store.datetime, trace_store.new_ulid = saved


# ---------------------------------------------------------------- the repository

def _replace_once(text: str, old: str, new: str) -> str:
    if text.count(old) != 1:
        raise SystemExit(f"fixture drifted from this script: expected exactly one {old!r}; update seed_replay.py")
    return text.replace(old, new)


def build_start(work: Path) -> tuple:
    """(repo path, {"R": sha}). The start commit comes from scripts/make_fixture.py, unchanged."""
    repo_dir = work / "fixture"
    start = make_fixture.materialise(repo_dir)
    recorded = make_fixture.SHA_FILE.read_text(encoding="utf-8").strip()
    if start != recorded:
        raise SystemExit(f"start sha {start} differs from {make_fixture.SHA_FILE.name} {recorded}")
    return repo_dir, {"R": start}


def apply_migrations(repo_dir: Path, shas: dict) -> None:
    """Add the three commits to the copy in /tmp. fixtures/drift-lab itself is never written."""
    repo = GitRepo.__new__(GitRepo)           # adopt the repository; GitRepo.__init__ would init it again
    repo.path, repo._t = repo_dir, T0 + 60    # make_fixture made one commit, which advanced the builder clock once
    readme = (repo_dir / "README.md").read_text(encoding="utf-8")
    shas["M1"] = repo.commit({"README.md": readme + "\nBoth providers return a `Receipt` with `amount` and `reference`.\n"},
                             "readme: say that both providers return the same receipt shape")
    service = (repo_dir / SERVICE).read_text(encoding="utf-8")
    service = _replace_once(service, "from payments.provider_v1 import PaymentProviderV1",
                            "from payments.provider_v2 import PaymentProviderV2")
    service = _replace_once(service, "provider or PaymentProviderV1()", "provider or PaymentProviderV2()")
    service = _replace_once(service, "        charge_amount = amount_cents\n        receipt = self.provider.charge(charge_amount)\n",
                            "        auth = self.provider.authorize(amount_cents)\n        receipt = self.provider.capture(auth)\n")
    shas["M2"] = repo.commit({SERVICE: service}, "service: move PaymentService to PaymentProviderV2 (authorize, then capture)")
    v1 = (repo_dir / "payments/provider_v1.py").read_text(encoding="utf-8")
    v1 = _replace_once(v1, '"""The first payment provider: one call charges an amount and returns a receipt."""',
                       '"""The first payment provider, kept for existing callers: one call charges an amount."""')
    shas["M3"] = repo.commit({"payments/provider_v1.py": v1}, "provider_v1: reword the module docstring")


# ---------------------------------------------------------------- the store

def cli(data: Path, repo: Path, *args) -> dict:
    """Run scripts/ossuary_cli.py in this process, so the fixed clock applies; return its JSON."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = ossuary_cli.main(["--data-dir", str(data), "--repo", str(repo), "--repo-id", REPO_ID, *args])
    if code != 0:
        raise SystemExit(f"ossuary_cli {' '.join(args)} exited {code}: {err.getvalue().strip()}")
    return json.loads(out.getvalue())


def record(data: Path, repo: Path, claim, supersedes=None) -> str:
    name, subject, predicate, obj, anchors = claim
    args = ["record", "--subject", subject, "--predicate", predicate, "--object", obj, "--author", "replay-seed"]
    for a in anchors:
        args += ["--anchor", a]
        path = a.partition(":")[2].partition("::")[0]
        args += ["--scope", path]
    if supersedes:
        args += ["--supersedes", supersedes]
    return cli(data, repo, *args)["claim_id"]


def seal(db: Path) -> None:
    """Fold the WAL into the file and leave a single-file journal mode, so the bytes stand alone."""
    conn = sqlite3.connect(str(db))
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("PRAGMA journal_mode=DELETE")
    finally:
        conn.close()


def seed(work: Path, store: Path) -> dict:
    if ROOT in work.resolve().parents or not work.name.startswith("replay-"):
        raise SystemExit(f"refusing to clear {work}: the work directory must be named replay-* and sit outside this checkout")
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    repo, shas = build_start(work)
    data = work / "data"
    clock = FixedClock(T0 + 61)                       # one second after the start commit's committer time
    ids = {}
    with fixed_sources(clock):
        for claim in CLAIMS_AT_START:                 # HEAD is R, so each record-time check runs at R
            ids[claim[0]] = record(data, repo, claim)
        apply_migrations(repo, shas)                  # HEAD moves; the recorded claims have not been re-read yet
        clock.jump(T0 + 3600)                         # an hour after the last migration commit
        conn = trace_store.open_store(data)
        try:
            validity.check_many(conn, str(repo), sorted(ids.values()))     # the one check, every claim at HEAD
        finally:
            conn.close()
        ids[CORRECTION[0]] = record(data, repo, CORRECTION, supersedes=ids["uses-v1"])
    db = trace_store.store_path(data)
    seal(db)
    store.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(db, store)
    return {"repo": repo, "data": data, "ids": ids, "shas": shas, "db": db}


def roster(ids: dict, db: Path) -> list:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        states = dict(conn.execute("SELECT claim_id, state FROM dockets"))
    finally:
        conn.close()
    return [(states[cid], cid, name) for name, cid in ids.items()]


# ---------------------------------------------------------------- the recorded session

def session_commands(seeded: dict) -> list:
    base = ["python3", "scripts/ossuary_cli.py", "--data-dir", str(seeded["data"]), "--repo", str(seeded["repo"]),
            "--repo-id", REPO_ID]
    cmds = [base + ["recall", "PaymentService"], base + ["recall", "PaymentProviderV2"]]
    cmds += [base + ["validate", cid] for cid in seeded["ids"].values()]
    cmds.append(["python3", "scripts/export_docket.py", "--store", str(seeded["db"]), "--stdout"])
    return cmds


def record_session(seeded: dict, path: Path) -> list:
    env = dict(os.environ, LC_ALL="C", PYTHONDONTWRITEBYTECODE="1")
    head = [
        "# Recorded by `python3 scripts/seed_replay.py --session`. Commands run from the repository root; output is",
        "# stdout and stderr as the terminal showed it. Timestamps come from the seed's fixed clock, which is set from",
        f"# the fixture's commit dates ({datetime.fromtimestamp(T0, timezone.utc):%Y-%m-%d}), not from the day this was recorded.",
        f"# Fixture start commit {seeded['shas']['R']}; HEAD at the check {seeded['shas']['M3']}.",
        "",
    ]
    lines, exits = list(head), []
    for argv in session_commands(seeded):
        p = subprocess.run(argv, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        exits.append(p.returncode)
        lines += ["$ " + " ".join(shlex.quote(a) for a in argv), p.stdout.rstrip("\n"), f"[exit {p.returncode}]", ""]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return exits


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--work", type=Path, default=DEFAULT_WORK, help="scratch directory, cleared on every run (default %(default)s)")
    ap.add_argument("--store", type=Path, default=DEFAULT_STORE, help="where the sealed store file goes (default %(default)s)")
    ap.add_argument("--session", action="store_true", help=f"also run the recorded session into {SESSION_PATH.relative_to(ROOT)}")
    args = ap.parse_args(argv)
    seeded = seed(args.work, args.store)
    rows = roster(seeded["ids"], seeded["db"])
    for state, cid, name in sorted(rows):
        print(f"{state:<13} {cid}  {name}")
    missing = [s for s in WANTED if s not in {r[0] for r in rows}]
    if missing:
        print(f"FAIL: the store holds no claim in state {', '.join(missing)}", file=sys.stderr)
        return 1
    print(f"store {args.store} sha256 {hashlib.sha256(args.store.read_bytes()).hexdigest()}")
    if args.session:
        exits = record_session(seeded, SESSION_PATH)
        print(f"session written to {SESSION_PATH.relative_to(ROOT)}; exit codes {exits}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
