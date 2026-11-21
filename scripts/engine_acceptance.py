#!/usr/bin/env python3
"""Run the checks in docs/engine-acceptance.md against generated repositories and print the raw evidence.

Every check drives scripts/ossuary_cli.py (the functions the MCP tools will call) or git directly, prints each
command and its output, then PASS or FAIL. Nothing touches the network; repositories are built in a temporary
directory with the global git config ignored. Exit 0 only if every check passes. Standard library only.

    .venv/bin/python scripts/engine_acceptance.py
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLI = ROOT / "scripts" / "ossuary_cli.py"
sys.path.insert(0, str(ROOT))
from backend import trace_store as ts, validity as v  # noqa: E402

GIT_ENV = dict(os.environ, LC_ALL="C", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
SVC = 'class PaymentService:\n    def resolve(self):\n        return "v1"\n\n    def other(self):\n        return 0\n'
TESTS = "def test_pay():\n    assert True\n\n\ndef test_old():\n    assert True\n"
RESULTS: list = []
_clock = [1_795_200_000]


def show(cmd: str, out: str) -> None:
    print(f"$ {cmd}")
    print(out.rstrip() if out.strip() else "(no output)")


def git(repo, *args, show_it=False) -> str:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=GIT_ENV)
    if p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {p.stderr}")
    if show_it:
        show("git " + " ".join(args), p.stdout)
    return p.stdout.strip()


def commit(repo, files=None, message="c", deletes=()):
    for rel, data in (files or {}).items():
        path = Path(repo) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
    for rel in deletes:
        (Path(repo) / rel).unlink()
    _clock[0] += 60
    env = dict(GIT_ENV, GIT_AUTHOR_DATE=f"{_clock[0]} +0000", GIT_COMMITTER_DATE=f"{_clock[0]} +0000")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, env=env, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", message], check=True, env=env, capture_output=True)
    return git(repo, "rev-parse", "HEAD")


def cli(data, *args, repo=None):
    extra = ["--repo", str(repo)] if repo else []
    argv = [sys.executable, str(CLI), "--data-dir", str(data), *extra, *args]
    p = subprocess.run(argv, capture_output=True, text=True, timeout=300)
    show("ossuary_cli " + " ".join(([f"--repo {Path(repo).name}"] if repo else []) + list(args)),
         p.stdout + (p.stderr if p.returncode else ""))
    if p.returncode != 0:
        raise RuntimeError(f"ossuary_cli exited {p.returncode}: {p.stderr}")
    return json.loads(p.stdout)


def rows(data, sql, params=()):
    c = sqlite3.connect(ts.store_path(data))
    c.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in c.execute(sql, params)]
    finally:
        c.close()


def check(name, fn):
    print(f"\n=== {name}")
    try:
        ok, note = fn()
    except Exception as exc:  # report the failure as the check's result, never hide it
        ok, note = False, f"{type(exc).__name__}: {exc}"
    RESULTS.append((name, ok, note))
    print(f"{'PASS' if ok else 'FAIL'}: {note}")


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="ossuary-acceptance-"))
    repo, data = work / "repo", work / "data"
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, env=GIT_ENV)
    for k, val in (("user.name", "acceptance"), ("user.email", "a@example.com"), ("core.autocrlf", "false"), ("gc.auto", "0")):
        git(repo, "config", k, val)
    commit(repo, {"src/payments/service.py": SVC, "src/payments/config.py": "RETRIES = 3\n", "tests/test_pay.py": TESTS,
                  "notes.txt": "pruned later\n"}, "Add payments")
    data.mkdir()
    (data / "config.json").write_text(json.dumps({"repoPath": str(repo)}))
    print(f"workspace: {work}")
    gitv = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout.strip()
    print(f"python {sys.version.split()[0]}, {gitv}, sqlite {sqlite3.sqlite_version}")
    s: dict = {}

    # 1. A claim at HEAD validates
    def c1():
        r = cli(data, "record", "--subject", "Payments.retries", "--predicate", "is", "--object", "3",
                "--anchor", "path_blob:src/payments/config.py", "--anchor", "test_node:tests/test_pay.py::test_pay")
        s["A"], s["A_recorded"] = r["claim_id"], git(repo, "rev-parse", "HEAD")
        out = cli(data, "validate", s["A"])
        return out["state"] == "VALID" and out["drift"] == [], f"state {out['state']}, drift {out['drift']}"
    check("A claim at HEAD validates", c1)

    # 12. The write path is append-only: a repeat at the same claim and HEAD returns the existing row
    def c12():
        q = "SELECT check_id, head_at_check, reran_tests, outcome FROM checks WHERE claim_id = ? ORDER BY check_id"
        before = rows(data, q, (s["A"],))
        show(f"sqlite3 ossuary.db '{q}'  # before", "\n".join(json.dumps(r) for r in before))
        cli(data, "validate", s["A"])
        after = rows(data, q, (s["A"],))
        show(f"sqlite3 ossuary.db '{q}'  # after", "\n".join(json.dumps(r) for r in after))
        try:
            c = sqlite3.connect(ts.store_path(data))
            c.execute("UPDATE checks SET outcome = 'STALE' WHERE claim_id = ?", (s["A"],))
            trig = "UPDATE was accepted"
        except sqlite3.IntegrityError as exc:
            trig = f"UPDATE refused: {exc}"
        finally:
            c.close()
        show("sqlite3 ossuary.db \"UPDATE checks SET outcome = 'STALE' ...\"", trig)
        return before == after and len(after) == 1 and "append-only" in trig, \
            f"{len(before)} row before, {len(after)} after, same row; {trig}"
    check("The write path is append-only", c12)

    # 2 and 3. A file edit makes the claim stale, and the first-drift query is the reverse range
    def c2():
        commit(repo, {"notes2.txt": "noise\n"}, "Unrelated note")
        s["c1"] = commit(repo, {"src/payments/config.py": "RETRIES = 5\n"}, "Raise retries to 5")
        commit(repo, {"notes2.txt": "more noise\n"}, "Another unrelated note")
        s["c2"] = commit(repo, {"src/payments/config.py": "RETRIES = 7\n"}, "Raise retries to 7")
        out = cli(data, "validate", s["A"])
        (d,) = out["drift"]
        s["A_reported"] = d["first_change"]["commit"]
        return out["state"] == "STALE", f"state {out['state']}, reported first change {s['A_reported'][:7]}"
    check("A file edit makes the claim stale", c2)

    def c3():
        rng = f"{s['A_recorded']}..HEAD"
        rev = subprocess.run(f"git -C {repo} rev-list --reverse {rng} -- src/payments/config.py | head -1", shell=True,
                             capture_output=True, text=True, env=GIT_ENV).stdout.strip()
        show(f"git rev-list --reverse {s['A_recorded'][:7]}..HEAD -- src/payments/config.py | head -1", rev)
        latest = git(repo, "log", "-1", "--format=%H", rng, "--", "src/payments/config.py")
        show(f"git log -1 --format=%H {s['A_recorded'][:7]}..HEAD -- src/payments/config.py  # the wrong end", latest)
        show("reported by validate", s["A_reported"])
        ok = s["A_reported"] == rev == s["c1"] != latest == s["c2"]
        return ok, f"reported {s['A_reported'][:7]} = reverse-range first {rev[:7]}; latest {latest[:7]} differs"
    check("The first-drift query uses the reverse range", c3)

    # 4. A deleted test node is unresolvable
    def c4():
        r = cli(data, "record", "--subject", "Payments.legacy", "--predicate", "tested_by", "--object", "test_old",
                "--anchor", "test_node:tests/test_pay.py::test_old")
        commit(repo, {"tests/test_pay.py": "def test_pay():\n    assert True\n"}, "Delete test_old")
        plain = cli(data, "validate", r["claim_id"])
        deep = cli(data, "validate", r["claim_id"], "--rerun-tests")
        ok = plain["state"] == deep["state"] == "UNVERIFIABLE"
        return ok, f"plain {plain['state']}, with --rerun-tests {deep['state']} (not REFUTED)"
    check("A deleted test node is unresolvable", c4)

    # 5. A failing test with rerun_tests is refuted
    def c5():
        r = cli(data, "record", "--subject", "Payments.suite", "--predicate", "passes", "--object", "test_pay",
                "--anchor", "test_node:tests/test_pay.py::test_pay")
        commit(repo, {"tests/test_pay.py": "def test_pay():\n    assert 1 == 2\n"}, "Break test_pay")
        out = cli(data, "validate", r["claim_id"], "--rerun-tests")
        q = "SELECT kind, cmd, exit_code, passed, failed, output_digest FROM evidence WHERE claim_id = ?"
        ev = rows(data, q, (r["claim_id"],))
        show(f"sqlite3 ossuary.db '{q}'", "\n".join(json.dumps(e) for e in ev))
        ok = out["state"] == "REFUTED" and len(ev) == 1 and ev[0]["failed"] == 1 and len(ev[0]["output_digest"]) == 64
        return ok, f"state {out['state']}, evidence exit {ev[0]['exit_code'] if ev else None}, " \
                   f"digest {ev[0]['output_digest'][:12] if ev else None}"
    check("A failing test with rerun_tests is refuted", c5)

    # 8. A neighbouring function edit stays valid (and the span edit names the span commit)
    def c8():
        r = cli(data, "record", "--subject", "PaymentService.provider", "--predicate", "uses", "--object", "PaymentProviderV1",
                "--anchor", "path_blob:src/payments/service.py",
                "--anchor", "symbol_span:src/payments/service.py::PaymentService.resolve")
        s["D"] = r["claim_id"]
        commit(repo, {"src/payments/service.py": SVC.replace("return 0", "return 1")}, "Tune other")
        first = cli(data, "validate", s["D"])
        span = commit(repo, {"src/payments/service.py": SVC.replace("return 0", "return 1").replace('"v1"', '"v2"')},
                      "Switch resolve to the v2 provider")
        second = cli(data, "validate", s["D"])
        named = second["drift"][0]["first_change"]["commit"] if second["drift"] else None
        ok = first["state"] == "VALID" and second["state"] == "STALE" and named == span
        return ok, f"neighbour edit {first['state']}; span edit {second['state']}, first change {str(named)[:7]} = span commit"
    check("A neighbouring function edit stays valid", c8)

    # 9. recall_claims serves non-VALID claims labelled
    def c9():
        j = cli(data, "recall", "payments retries")
        hist = [h for h in j["history"] if h["claim_id"] == s["A"]]
        cur = [c for c in j["current"] if c["claim_id"] == s["A"]]
        ok = len(hist) == 1 and not cur and hist[0]["state"] == "STALE" and hist[0]["reason"]["code"] == "ANCHOR_DRIFT" \
            and "claim_text" not in hist[0] and s["c1"][:7] in hist[0]["reason"]["summary"]
        return ok, f"history state {hist[0]['state'] if hist else None}: {hist[0]['reason']['summary'] if hist else ''}"
    check("recall_claims serves non-VALID claims labelled", c9)

    # 10. Two identical recalls agree
    def c10():
        outs = []
        for i in (1, 2):
            p = subprocess.run([sys.executable, str(CLI), "--data-dir", str(data), "recall", "payments", "--limit", "20"],
                               capture_output=True, text=True)
            (work / f"recall{i}.json").write_text(p.stdout)
            outs.append(p.stdout)
        d = subprocess.run(["diff", str(work / "recall1.json"), str(work / "recall2.json")], capture_output=True, text=True)
        show("ossuary_cli recall payments --limit 20 > recall1.json; ... > recall2.json; diff recall1.json recall2.json",
             d.stdout or f"(identical, {len(outs[0])} bytes, exit {d.returncode})")
        units = [e["claim_id"] for e in json.loads(outs[0])["history"]]
        return d.returncode == 0 and outs[0] == outs[1], f"identical bytes and order ({len(units)} history units)"
    check("Two identical recalls agree", c10)

    # 11. Batch validation is order-independent
    def c11():
        conn = ts.open_store(data)
        try:
            ids = [r["claim_id"] for r in rows(data, "SELECT claim_id FROM claims ORDER BY claim_id")]
            a = [(r.claim_id, r.outcome.value) for r in v.validate_many(conn, repo, ids)]
            b = [(r.claim_id, r.outcome.value) for r in v.validate_many(conn, repo, list(reversed(ids)) + ids[:2])]
        finally:
            conn.close()
        show("validate_many(ids)", "\n".join(f"{c} {o}" for c, o in a))
        show("validate_many(reversed(ids) + ids[:2])", "\n".join(f"{c} {o}" for c, o in b))
        return a == b, f"{len(a)} claims, same outcomes in the same canonical order"
    check("Batch validation is order-independent", c11)

    # 6. A pruned object fails closed (on a copy, so the main repository stays whole)
    def c6():
        copy, data2 = work / "repo-pruned", work / "data-pruned"
        shutil.copytree(repo, copy)
        data2.mkdir()
        r = cli(data2, "record", "--subject", "Notes.body", "--predicate", "is", "--object", "pruned later",
                "--anchor", "path_blob:notes.txt", repo=copy)
        sha = git(copy, "rev-parse", "HEAD:notes.txt")
        # Move HEAD first: `git add -A` re-hashes a copied file and would write the blob back.
        commit(copy, {"other.txt": "moves HEAD\n"}, "Move HEAD")
        (copy / ".git" / "objects" / sha[:2] / sha[2:]).unlink()
        show(f"rm .git/objects/{sha[:2]}/{sha[2:]}  # the recorded blob; notes.txt is unchanged", "(removed)")
        gone = subprocess.run(["git", "-C", str(copy), "cat-file", "-e", sha], capture_output=True, text=True, env=GIT_ENV)
        show(f"git cat-file -e {sha[:12]}; echo $?", (gone.stderr or "") + f"exit {gone.returncode}")
        now = git(copy, "rev-parse", "HEAD:notes.txt")
        show("git rev-parse HEAD:notes.txt  # the tree still names the recorded blob", now)
        out = cli(data2, "validate", r["claim_id"], repo=copy)
        ok = gone.returncode != 0 and now == sha and out["state"] == "UNVERIFIABLE"
        return ok, f"recorded {r['state']}; object gone, current hash equals recorded; after pruning {out['state']}"
    check("A pruned object fails closed", c6)

    # 7. A shallow clone fails closed for history anchors
    def c7():
        clone, data3 = work / "repo-shallow", work / "data-shallow"
        p = subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{repo}", str(clone)], capture_output=True,
                           text=True, env=GIT_ENV)
        show(f"git clone --depth 1 file://.../repo repo-shallow", p.stderr or "(cloned)")
        git(clone, "rev-parse", "--is-shallow-repository", show_it=True)
        data3.mkdir()
        blob = cli(data3, "record", "--subject", "Config.retries", "--predicate", "is", "--object", "7",
                   "--anchor", "path_blob:src/payments/config.py", repo=clone)
        span = cli(data3, "record", "--subject", "PaymentService.resolve", "--predicate", "returns", "--object", "v2",
                   "--anchor", "symbol_span:src/payments/service.py::PaymentService.resolve", repo=clone)
        tnode = cli(data3, "record", "--subject", "Payments.suite", "--predicate", "has", "--object", "test_pay",
                    "--anchor", "test_node:tests/test_pay.py::test_pay", repo=clone)
        ok = blob["state"] == span["state"] == "UNVERIFIABLE" and tnode["state"] == "VALID"
        return ok, f"path_blob {blob['state']}, symbol_span {span['state']}; test_node evaluated normally: {tnode['state']}"
    check("A shallow clone fails closed for history anchors", c7)

    # 13. The cost is measured: one check on a 2,000-commit generated fixture
    def c13():
        fx, data4 = work / "fixture", work / "data-fixture"
        subprocess.run(["git", "init", "-q", "-b", "main", str(fx)], check=True, env=GIT_ENV)
        lines, t = [], 1_700_000_000
        for i in range(1, 2001):
            t += 60
            files = {f"docs/n{i % 50}.md": f"n {i}\n"}
            if i == 1:
                files.update({"src/target.py": SVC, **{f"src/m{k}.py": f"x = {k}\n" for k in range(40)}})
            if i in (700, 1400, 1999):
                files["src/target.py"] = SVC.replace("return 0", f"return {i}") if i != 1999 else SVC.replace('"v1"', '"v9"')
            msg = f"fixture commit {i}"
            lines.append(f"commit refs/heads/main\ncommitter F <f@x> {t} +0000\ndata {len(msg)}\n{msg}\n")
            if i == 1:
                lines.append("deleteall\n")
            for path, body in files.items():
                lines.append(f"M 100644 inline {path}\ndata {len(body.encode())}\n{body}\n")
        subprocess.run(["git", "-C", str(fx), "fast-import", "--quiet"], input="".join(lines).encode(), check=True, env=GIT_ENV)
        subprocess.run(["git", "-C", str(fx), "reset", "-q", "--hard", "main"], check=True, env=GIT_ENV)
        root = git(fx, "rev-list", "--max-parents=0", "HEAD")
        show("git rev-list --count HEAD", git(fx, "rev-list", "--count", "HEAD"))
        data4.mkdir()
        conn = ts.open_store(data4)
        try:
            span = v.compute_span_sha(fx, root, "src/target.py", "PaymentService.resolve")
            with ts.write_txn(conn) as tx:
                cid = tx.insert_claim(ts.PreparedClaim(
                    repo_id="fixture", subject="PaymentService.provider", predicate="uses", object="PaymentProviderV1",
                    author_agent="acceptance", commit_sha=root, anchors=(
                        ts.PreparedAnchor("path_blob", path="src/target.py", blob_sha=git(fx, "rev-parse", f"{root}:src/target.py")),
                        ts.PreparedAnchor("symbol_span", path="src/target.py", symbol="PaymentService.resolve", span_sha=span)))).claim_id
        finally:
            conn.close()
        print(f"(claim recorded at the root commit {root[:7]}, 1,999 commits behind HEAD)")
        argv = ["/usr/bin/time", "-p", sys.executable, str(CLI), "--data-dir", str(data4), "--repo", str(fx), "validate", cid]
        t0 = time.perf_counter()
        p = subprocess.run(argv, capture_output=True, text=True)
        wall = (time.perf_counter() - t0) * 1000
        show(f"time ossuary_cli --repo fixture validate {cid}", p.stdout + p.stderr)
        out = json.loads(p.stdout)
        named = out["drift"][0]["first_change"]["subject"] if out["drift"] else None
        return out["state"] == "STALE", f"{wall:.0f} ms wall for one check including interpreter start; " \
                                         f"state {out['state']}, span first change at commit {named}"
    check("The cost is measured", c13)

    print("\n=== Summary")
    for name, ok, note in RESULTS:
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {note}")
    passed = sum(ok for _, ok, _ in RESULTS)
    print(f"\n{passed}/{len(RESULTS)} checks passed; workspace {work}")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
