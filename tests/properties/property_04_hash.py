"""Dossier section 9, property 4, hash round-trip.

Property: a blob hash recorded at write equals the hash read from the same commit, for arbitrary content including
empty, binary and non-UTF8.
Generator: Hypothesis `binary()`, plus the empty file, a NUL-laden blob and bytes that are not valid UTF-8.
Asserted on `trace_store.prepare_claim`, the write path that records the hash, against `git hash-object` as the
oracle and `git rev-parse <commit>:<path>` as the read-back. No second implementation of the hash is used.
"""
import subprocess

from hypothesis import example, given, strategies as st

from backend import trace_store as ts
from tests.gitrepo import ISOLATED
from tests.properties import _common as c


def oracle(data: bytes) -> str:
    import os
    return subprocess.run(["git", "hash-object", "--stdin"], input=data, capture_output=True, check=True,
                          env=dict(os.environ, **ISOLATED)).stdout.decode().strip()


@c.prop_settings()
@given(st.binary(max_size=2048))
@example(b"")
@example(b"\x00\x01\xff\xfe binary \x00")
@example(b"caf\xe9 \xff\xfe not utf-8\r\n")
def test_property_4_the_recorded_blob_hash_is_the_hash_of_the_content_at_that_commit(tmp_path, data):
    repo = c.new_repo(tmp_path)
    commit = repo.commit({"data/blob.bin": data}, "write")
    prepared = ts.prepare_claim(repo.path, ts.ClaimInput(
        repo_id=c.REPO_ID, subject="S", predicate="is", object="O", author_agent="p",
        anchors=(ts.AnchorInput("path_blob", path="data/blob.bin"),)))
    recorded = prepared.anchors[0].blob_sha
    assert prepared.commit_sha == commit
    assert recorded == oracle(data) == repo.git("rev-parse", f"{commit}:data/blob.bin")
