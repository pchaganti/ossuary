"""Shared helpers for the property files. Repositories come from tests/repo_builder.py and tests/gitrepo.py only.

MAX_EXAMPLES is set from `--property-examples` (default 25) before the property modules are imported.
Every git-touching test uses `deadline=None`, and every run is derandomized so a pasted result can be reproduced.
"""
import itertools
import json
from pathlib import Path

from hypothesis import HealthCheck, settings

from backend import trace_store as ts
from tests import repo_builder as rb
from tests.gitrepo import GitRepo

MAX_EXAMPLES = 25
REPO_ID = "r"
_counter = itertools.count()


def prop_settings(**kw):
    return settings(max_examples=MAX_EXAMPLES, deadline=None, derandomize=True, database=None,
                    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow,
                                           HealthCheck.data_too_large], **kw)


def fresh(tmp_path: Path, name: str = "x") -> Path:
    """A new directory under tmp_path for one Hypothesis example."""
    p = tmp_path / f"{name}{next(_counter)}"
    p.mkdir(parents=True)
    return p


def new_repo(tmp_path: Path) -> GitRepo:
    return GitRepo(fresh(tmp_path, "repo"))


def new_store(tmp_path: Path):
    return ts.open_store(fresh(tmp_path, "data"))


def prepared(repo: GitRepo, anchors, *, subject="S", predicate="uses", obj="O", commit=None, supersedes=None,
             repo_id=REPO_ID):
    """A PreparedClaim recorded at `commit` (default HEAD), with each anchor's value read the way the engine records
    it: blob hashes from git, span hashes from repo_builder.symbol_span."""
    commit = commit or repo.head()
    out = []
    for a in anchors:
        kind = a[0]
        if kind == "path_blob":
            out.append(ts.PreparedAnchor("path_blob", path=a[1], blob_sha=repo.git("rev-parse", f"{commit}:{a[1]}")))
        elif kind == "symbol_span":
            out.append(ts.PreparedAnchor("symbol_span", path=a[1], symbol=a[2],
                                         span_sha=rb.symbol_span(repo, a[1], a[2], commit)))
        elif kind == "test_node":
            out.append(ts.PreparedAnchor("test_node", test_node=a[1]))
        else:
            out.append(ts.PreparedAnchor(kind, value=a[1]))
    return ts.PreparedClaim(repo_id=repo_id, subject=subject, predicate=predicate, object=obj, author_agent="property",
                            commit_sha=commit, anchors=tuple(out), scope_paths=(), supersedes=supersedes)


def insert(conn, claim) -> str:
    with ts.write_txn(conn) as tx:
        return tx.insert_claim(claim).claim_id


def walk(node, visit, path=()):
    """Call visit(path, dict) for every dict in a JSON value."""
    if isinstance(node, dict):
        visit(path, node)
        for k, v in node.items():
            walk(v, visit, path + (k,))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            walk(v, visit, path + (i,))


def as_bytes(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
