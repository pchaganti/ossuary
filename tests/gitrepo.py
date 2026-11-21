"""A small builder for throwaway git repositories with fixed dates.

The generated histories the specs name are built on top of this class in tests/repo_builder.py.
"""
import hashlib
import os
import subprocess
from pathlib import Path

# Throwaway repositories must not inherit the developer's global config: a global init
# template with commit hooks cost about 0.4 s per commit on the machine this was written on.
ISOLATED = {"LC_ALL": "C", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


class GitRepo:
    def __init__(self, path, object_format=None):
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)
        self._t = 1_700_000_000
        args = ["init", "-q", "-b", "main"] + ([f"--object-format={object_format}"] if object_format else [])
        self.git(*args)
        for k, v in (("user.name", "T"), ("user.email", "t@example.com"), ("core.autocrlf", "false"),
                     ("commit.gpgsign", "false"), ("gc.auto", "0")):
            self.git("config", k, v)

    def git(self, *args, input=None, check=True):
        env = dict(os.environ, **ISOLATED)
        p = subprocess.run(["git", "-C", str(self.path), *args], input=input, capture_output=True, env=env)
        if check and p.returncode != 0:
            raise RuntimeError(f"git {args} failed: {p.stderr.decode(errors='replace')}")
        return p.stdout.decode(errors="replace").strip() if input is None or isinstance(input, str) else p.stdout

    def write(self, rel, data):
        p = self.path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data.encode() if isinstance(data, str) else data)

    def delete(self, rel):
        (self.path / rel).unlink()

    def commit(self, files=None, message="c", deletes=()):
        for rel, data in (files or {}).items():
            self.write(rel, data)
        for rel in deletes:
            self.delete(rel)
        self._t += 60
        env = dict(os.environ, **ISOLATED, GIT_AUTHOR_DATE=f"{self._t} +0000", GIT_COMMITTER_DATE=f"{self._t} +0000")
        subprocess.run(["git", "-C", str(self.path), "add", "-A"], check=True, env=env, capture_output=True)
        subprocess.run(["git", "-C", str(self.path), "commit", "-q", "--allow-empty", "-m", message], check=True,
                       env=env, capture_output=True)
        return self.head()

    def head(self):
        return self.git("rev-parse", "HEAD")

    def date_of(self, sha):
        return self.git("log", "-1", "--format=%cI", sha)


def blob_oracle(data: bytes, sha256=False):
    """The object id git gives a blob, computed without git."""
    h = hashlib.sha256() if sha256 else hashlib.sha1()
    h.update(b"blob %d\0" % len(data) + data)
    return h.hexdigest()
