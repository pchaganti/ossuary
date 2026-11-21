"""Generated repositories for the histories the specs name. Local git only, fixed dates, no network.

Every builder is a function of a seed and a destination directory and returns a `History`: the repository, the
commit hashes by name, their committer dates, and the values a claim would record. The same seed gives the same
tree contents; commit hashes are equal too, because every date is fixed.

Built here: H1 linear, H2 rename, H3 merge, H4 empty file, H5 binary and non-UTF8, H6 pruned object,
H8 fifty thousand commits (validity-engine requirements, "Generated histories required").
`materialise` builds a repository from committed source snapshots, so `fixtures/drift-lab` is generated from files
and no nested checkout with its own `.git` is ever committed.
"""
from __future__ import annotations

import os
import random
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from tests.gitrepo import ISOLATED, GitRepo

T0 = 1_700_000_000  # the first commit time in GitRepo; fast-import commits continue from here


@dataclass
class History:
    repo: GitRepo
    commits: dict = field(default_factory=dict)   # name -> full commit hash
    dates: dict = field(default_factory=dict)     # name -> committer date, ISO 8601
    paths: dict = field(default_factory=dict)     # role -> repository path
    recorded: dict = field(default_factory=dict)  # role -> what a claim recorded at the recorded commit

    def mark(self, name: str, sha: str) -> str:
        self.commits[name] = sha
        self.dates[name] = self.repo.date_of(sha)
        return sha


def _filler(rng: random.Random, n: int) -> dict:
    return {f"other/f{rng.randrange(10_000)}_{i}.txt": f"filler {rng.randrange(10**9)}\n" for i in range(n)}


def _blob_at(repo: GitRepo, commit: str, path: str) -> str:
    return repo.git("rev-parse", f"{commit}:{path}")


# ---------------------------------------------------------------- H1
PY_BODY = "def cited():\n    return {n}\n\n\ndef neighbour():\n    return 1\n"


def linear(dest, seed: int = 0) -> History:
    """H1. R records P; other files; C1 touches P; other files; C2 touches P."""
    rng = random.Random(seed)
    h = History(GitRepo(dest))
    p = h.paths["P"] = "src/p.py"
    h.mark("R", h.repo.commit({p: PY_BODY.format(n=1), **_filler(rng, 2)}, "R: record"))
    h.recorded["P"] = {"blob": _blob_at(h.repo, h.commits["R"], p)}
    h.mark("O1", h.repo.commit(_filler(rng, 3), "other work"))
    h.mark("C1", h.repo.commit({p: PY_BODY.format(n=2)}, "C1: first drift"))
    h.mark("O2", h.repo.commit(_filler(rng, 2), "more other work"))
    h.mark("C2", h.repo.commit({p: PY_BODY.format(n=3)}, "C2: second change"))
    return h


# ---------------------------------------------------------------- H2
def rename(dest, seed: int = 0) -> History:
    """H2. P is renamed to Q with identical content; the old path is absent afterwards."""
    rng = random.Random(seed)
    h = History(GitRepo(dest))
    p, q = h.paths["P"], h.paths["Q"] = "src/old_name.py", "src/new_name.py"
    h.mark("R", h.repo.commit({p: PY_BODY.format(n=1), **_filler(rng, 1)}, "R: record"))
    h.recorded["P"] = {"blob": _blob_at(h.repo, h.commits["R"], p)}
    h.mark("RENAME", h.repo.commit({q: PY_BODY.format(n=1)}, "rename P to Q", deletes=[p]))
    return h


# ---------------------------------------------------------------- H3
def merge(dest, seed: int = 0, *, keep_one_side: bool = False) -> History:
    """H3. Two branches each touch P and other files and are merged. With keep_one_side the merge takes this
    branch's P and discards the other's (`-s ours`); otherwise the two edits are far apart and merge cleanly."""
    rng = random.Random(seed)
    h = History(GitRepo(dest))
    p = h.paths["P"] = "src/p.py"
    base = "".join(f"line {i}\n" for i in range(40))
    h.mark("R", h.repo.commit({p: base, **_filler(rng, 1)}, "R: record"))
    h.recorded["P"] = {"blob": _blob_at(h.repo, h.commits["R"], p)}
    h.repo.git("checkout", "-q", "-b", "side")
    h.mark("SIDE", h.repo.commit({p: base.replace("line 38\n", "side 38\n"), **_filler(rng, 1)}, "side touches P"))
    h.repo.git("checkout", "-q", "main")
    h.mark("MAIN", h.repo.commit({p: base.replace("line 1\n", "main 1\n"), **_filler(rng, 1)}, "main touches P"))
    args = ["merge", "-q", "--no-commit", "--no-ff"] + (["-s", "ours"] if keep_one_side else [])
    h.repo.git(*args, "side")
    h.mark("MERGE", h.repo.commit(None, "merge side"))
    return h


# ---------------------------------------------------------------- H4
def empty_file(dest, seed: int = 0) -> History:
    """H4. P holds zero bytes at R. Then content is added (ADDED), then P is emptied again (EMPTIED)."""
    rng = random.Random(seed)
    h = History(GitRepo(dest))
    p = h.paths["P"] = "src/empty.txt"
    h.mark("R", h.repo.commit({p: b"", **_filler(rng, 1)}, "R: record an empty file"))
    h.recorded["P"] = {"blob": _blob_at(h.repo, h.commits["R"], p)}
    h.mark("ADDED", h.repo.commit({p: "now it has content\n"}, "add content"))
    h.mark("EMPTIED", h.repo.commit({p: b""}, "empty it again"))
    return h


# ---------------------------------------------------------------- H5
BINARY = b"\x00\x01\xff\xfe binary \x00 tail \x80\x81"
LATIN1_PY = b"# caf\xe9 \xff comment in latin-1\ndef cited():\n    return 1\n"


def binary(dest, seed: int = 0) -> History:
    """H5. P holds NUL and invalid UTF-8 bytes; PY is a Python file with a non-UTF8 comment above `cited`."""
    rng = random.Random(seed)
    h = History(GitRepo(dest))
    p, py = h.paths["P"], h.paths["PY"] = "data/blob.bin", "src/latin.py"
    h.mark("R", h.repo.commit({p: BINARY, py: LATIN1_PY, **_filler(rng, 1)}, "R: record binary and latin-1"))
    h.recorded["P"] = {"blob": _blob_at(h.repo, h.commits["R"], p)}
    h.recorded["PY"] = {"blob": _blob_at(h.repo, h.commits["R"], py)}
    return h


# ---------------------------------------------------------------- H6
def _remove_loose(repo: GitRepo, sha: str) -> Path:
    obj = repo.path / ".git" / "objects" / sha[:2] / sha[2:]
    if not obj.exists():
        raise RuntimeError(f"{sha} is not a loose object; the builder needs gc.auto=0 and no repack")
    os.chmod(obj, 0o644)
    obj.unlink()
    return obj


def pruned(dest, seed: int = 0, *, changed: bool = False) -> History:
    """H6. The loose blob for P is removed from .git/objects. By default the tree still names it (current equals
    recorded). With changed=True P was edited first, so the recorded blob is unreferenced by HEAD and removed."""
    rng = random.Random(seed)
    h = History(GitRepo(dest))
    p = h.paths["P"] = "src/p.py"
    h.mark("R", h.repo.commit({p: PY_BODY.format(n=1), **_filler(rng, 1)}, "R: record"))
    h.recorded["P"] = {"blob": _blob_at(h.repo, h.commits["R"], p)}
    if changed:
        h.mark("C1", h.repo.commit({p: PY_BODY.format(n=2)}, "C1: P changes"))
    _remove_loose(h.repo, h.recorded["P"]["blob"])
    return h


# ---------------------------------------------------------------- H8
def fifty_thousand(dest, seed: int = 0, *, commits: int = 50_000, hot_touches: int = 249, cold_touches: int = 2) -> History:
    """H8, built with `git fast-import`. The root adds 200 files under pkg/, src/target.py and src/hot.py. After it,
    src/target.py changes `cold_touches` times and src/hot.py `hot_touches` times; the other commits touch pkg/ files.
    The recorded commit is the root, the worst case for the first-drift query."""
    rng = random.Random(seed)
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    git = lambda *a, **kw: subprocess.run(["git", "-C", str(dest), *a], check=True, capture_output=True,
                                          env=dict(os.environ, **ISOLATED), **kw)
    git("init", "-q", "-b", "main")
    for k, v in (("user.name", "T"), ("user.email", "t@example.com"), ("core.autocrlf", "false"), ("gc.auto", "0")):
        git("config", k, v)
    if commits < 1 + hot_touches + cold_touches:
        raise ValueError("commits is too small for the requested touches")
    hot_at = set(rng.sample(range(1, commits), hot_touches))
    cold_at = set(rng.sample([i for i in range(1, commits) if i not in hot_at], cold_touches))
    out = bytearray()

    def commit(i: int, files: dict, msg: str):
        ts = T0 + 60 * (i + 1)
        out.extend(f"commit refs/heads/main\ncommitter T <t@example.com> {ts} +0000\ndata {len(msg)}\n{msg}\n".encode())
        for path, data in files.items():
            raw = data.encode()
            out.extend(f"M 100644 inline {path}\ndata {len(raw)}\n".encode() + raw + b"\n")
        out.extend(b"\n")

    root = {f"pkg/f{i}.txt": f"file {i}\n" for i in range(200)}
    root["src/target.py"] = "def target():\n    return 0\n"
    root["src/hot.py"] = "def hot():\n    return 0\n"
    commit(0, root, "root")
    for i in range(1, commits):
        if i in hot_at:
            commit(i, {"src/hot.py": f"def hot():\n    return {i}\n"}, f"hot {i}")
        elif i in cold_at:
            commit(i, {"src/target.py": f"def target():\n    return {i}\n"}, f"cold {i}")
        else:
            commit(i, {f"pkg/f{i % 200}.txt": f"file {i % 200} rev {i}\n"}, f"c{i}")
    subprocess.run(["git", "-C", str(dest), "fast-import", "--quiet"], input=bytes(out), check=True,
                   capture_output=True, env=dict(os.environ, **ISOLATED))
    git("reset", "-q", "--hard", "main")
    repo = GitRepo.__new__(GitRepo)   # adopt the repository fast-import filled; GitRepo.__init__ would re-init it
    repo.path, repo._t = dest, T0 + 60 * (commits + 1)
    h = History(repo)
    h.paths.update({"COLD": "src/target.py", "HOT": "src/hot.py"})
    first = repo.git("rev-list", "--max-parents=0", "HEAD")
    h.mark("R", first)
    h.mark("HEAD", repo.head())
    h.recorded["COLD"] = {"touches": cold_touches, "blob": _blob_at(repo, first, "src/target.py")}
    h.recorded["HOT"] = {"touches": hot_touches, "blob": _blob_at(repo, first, "src/hot.py")}
    return h


# ---------------------------------------------------------------- committed source snapshots
def materialise(dest, snapshots) -> History:
    """Build a repository from `snapshots`, a list of (message, {path: content}) pairs applied in order, with an
    optional third element, an iterable of paths to delete. The first commit is named R, the others C1, C2, ..."""
    h = History(GitRepo(dest))
    for i, snap in enumerate(snapshots):
        message, files, *rest = snap
        sha = h.repo.commit(files, message, deletes=tuple(rest[0]) if rest else ())
        h.mark("R" if i == 0 else f"C{i}", sha)
    return h


# ---------------------------------------------------------------- prompt 12: three operations the property suite needs
def prune(repo: GitRepo, object_sha: str) -> Path:
    """Remove one loose object from the object store. The repository must hold it loose (gc.auto=0, no repack)."""
    return _remove_loose(repo, object_sha)


def shallow_clone(repo: GitRepo, depth: int, dest) -> Path:
    """A clone of `repo` with history truncated to `depth` commits. A plain local path ignores --depth, so the source
    is passed as a file:// URL; nothing leaves the machine."""
    dest = Path(dest)
    subprocess.run(["git", "clone", "-q", "--no-local", f"--depth={int(depth)}", repo.path.resolve().as_uri(), str(dest)],
                   check=True, capture_output=True, env=dict(os.environ, **ISOLATED))
    return dest


_PY_HEADER = r"^[ \t]*(?:async[ \t]+)?(?:def|class)[ \t]+{name}(?![A-Za-z0-9_])"


def symbol_span(repo: GitRepo, path: str, symbol: str, commit: str = "HEAD") -> str:
    """The span hash the validity engine records for a top-level Python `def` or `class` named `symbol` in `path`
    at `commit`: the header line through the last line indented deeper than it, trailing blank lines dropped,
    trailing whitespace stripped per line, joined with LF, SHA-256 of the UTF-8 bytes (surrogateescape).
    Written without importing backend/. It handles single-line headers and undotted names only; a dotted symbol or
    a multi-line signature raises ValueError instead of guessing. If this and the engine disagree, this is wrong."""
    import hashlib
    import re
    if "." in symbol:
        raise ValueError("symbol_span handles undotted names only")
    raw = repo.git("cat-file", "blob", f"{commit}:{path}", input=b"")
    text = raw.decode("utf-8", "surrogateescape")
    if text.startswith("\ufeff"):
        text = text[1:]
    lines = text.replace("\r\n", "\n").split("\n")
    header = re.compile(_PY_HEADER.format(name=re.escape(symbol)))
    starts = [i for i, ln in enumerate(lines) if header.match(ln)]
    if not starts:
        raise ValueError(f"{symbol} not found in {path} at {commit}")
    h = starts[0]
    if lines[h].count("(") != lines[h].count(")"):
        raise ValueError("symbol_span handles single-line headers only")
    indent = lambda ln: len(ln.expandtabs(8)) - len(ln.expandtabs(8).lstrip(" "))
    base, k = indent(lines[h]), h + 1
    while k < len(lines) and (not lines[k].strip() or indent(lines[k]) > base):
        k += 1
    span = [ln.rstrip(" \t\r\f\v") for ln in lines[h:k]]
    while span and not span[-1]:
        span.pop()
    return hashlib.sha256("\n".join(span).encode("utf-8", "surrogateescape")).hexdigest()
