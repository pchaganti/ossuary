"""The trace store: the append-only SQLite record at the centre of Ossuary.

Every write path inserts. The triggers abort UPDATE, DELETE and REPLACE on the
evidence tables, but they stop only the honest path: a writer that drops them
is noticed by `verify_integrity`, not prevented. `dockets` and `tickets` are
the only tables that change; both are derived.

Spec: .kiro/specs/trace-store/. Standard library only.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import ntpath
import os
import posixpath
import re
import secrets
import sqlite3
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, Sequence

DOCKET_STATES = ("VALID", "UNVERIFIABLE", "STALE", "REFUTED", "CONTRADICTED", "SUPERSEDED", "GONE", "QUARANTINED")
CHECK_OUTCOMES = ("VALID", "STALE", "REFUTED", "GONE", "UNVERIFIABLE")
ANCHOR_KINDS = ("path_blob", "symbol_span", "test_node", "config_key", "external")
RESOLVABLE_KINDS = ("path_blob", "symbol_span", "test_node")
EVIDENCE_KINDS = ("test_run", "command", "file_read")


# ---------------------------------------------------------------- errors

class TraceStoreError(Exception):
    """Base class of every error this module raises on purpose."""


class StoreConfigError(TraceStoreError): ...
class SchemaTooNew(TraceStoreError): ...
class UnrecognisedDatabase(TraceStoreError): ...
class SchemaDrift(TraceStoreError): ...
class StoreBusy(TraceStoreError): ...
class NestedTransaction(TraceStoreError): ...
class RepoNotConfigured(TraceStoreError): ...
class InvalidClaim(TraceStoreError): ...
class InvalidAnchor(TraceStoreError): ...
class InvalidAnchorPath(InvalidAnchor): ...
class AnchorNotFound(TraceStoreError): ...
class GitError(TraceStoreError): ...
class UnknownClaim(TraceStoreError): ...
class QuarantinedClaim(TraceStoreError): ...
class InvalidCheck(TraceStoreError): ...
class EvidenceWithoutCheck(TraceStoreError): ...
class CheckNotRecorded(TraceStoreError): ...


class CheckerFailed(TraceStoreError):
    def __init__(self, claim_id, cause):
        super().__init__(f"checker failed for {claim_id}: {cause!r}")
        self.claim_id, self.cause = claim_id, cause


# ---------------------------------------------------------------- ULIDs

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_MS_LIMIT = 2 ** 48
_RAND_LIMIT = 2 ** 80


def _encode(value: int) -> str:
    out = []
    for _ in range(26):
        out.append(_ALPHABET[value & 31])
        value >>= 5
    return "".join(reversed(out))


def _decode(text: str) -> int:
    value = 0
    for ch in text:
        value = (value << 5) | _ALPHABET.index(ch)
    return value


class UlidFactory:
    """48 bits of millisecond time, 80 of randomness, monotonic within one process."""

    def __init__(self):
        self._lock = threading.Lock()
        self._last_ms = -1
        self._last_rand = 0

    def new(self, ms: int | None = None, rand: Callable[[], int] | None = None) -> str:
        ms = time.time_ns() // 1_000_000 if ms is None else ms
        if not 0 <= ms < _MS_LIMIT:
            raise ValueError(f"ulid time out of range: {ms}")
        draw = rand or (lambda: secrets.randbits(80))
        with self._lock:
            if ms <= self._last_ms:
                ms = self._last_ms
                value = self._last_rand + 1
                if value >= _RAND_LIMIT:
                    ms += 1
                    value = draw()
                    if ms >= _MS_LIMIT:
                        raise ValueError("ulid time overflow")
            else:
                value = draw()
            self._last_ms, self._last_rand = ms, value
        return _encode((ms << 80) | value)


_default_ulids = UlidFactory()


def new_ulid(ms: int | None = None, rand: Callable[[], int] | None = None) -> str:
    return _default_ulids.new(ms, rand)


def ulid_time_ms(ulid: str) -> int:
    return _decode(ulid[:10])


def _ulid_increment(ulid: str) -> str:
    value = _decode(ulid) + 1
    if value >= 2 ** 128:
        raise ValueError("ulid overflow")
    return _encode(value)


# ---------------------------------------------------------------- timestamps

_TS_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")
Clock = Callable[[], datetime]


def utc_timestamp(dt: datetime | None = None) -> str:
    dt = dt or datetime.now(timezone.utc)
    dt = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def check_timestamp(value, name="timestamp") -> str:
    if not isinstance(value, str) or not _TS_RE.match(value):
        raise ValueError(f"{name} must match YYYY-MM-DDTHH:MM:SS.mmmZ, got {value!r}")
    return value


# ---------------------------------------------------------------- repository paths

def _lexical_normalise(raw) -> str:
    if not isinstance(raw, str) or not raw or "\0" in raw:
        raise InvalidAnchorPath(f"path must be a non-empty string without NUL: {raw!r}")
    if posixpath.isabs(raw) or ntpath.isabs(raw) or ntpath.splitdrive(raw)[0] or raw.startswith("\\\\"):
        raise InvalidAnchorPath(f"absolute paths are rejected: {raw!r}")
    parts = re.split(r"[\\/]", raw)
    if ".." in parts:
        raise InvalidAnchorPath(f"'..' segments are rejected: {raw!r}")
    kept = [p for p in parts if p not in ("", ".")]
    if not kept:
        raise InvalidAnchorPath(f"path names nothing: {raw!r}")
    return "/".join(kept)


def normalize_repo_path(repo_root, raw) -> str:
    """Repository-relative form of `raw`, or InvalidAnchorPath. Never resolves outside the root."""
    normalised = _lexical_normalise(raw)
    root = os.path.realpath(repo_root)
    real = os.path.realpath(os.path.join(root, normalised))
    if real != root and not real.startswith(root + os.sep):
        raise InvalidAnchorPath(f"path resolves outside the repository: {raw!r}")
    return normalised


# ---------------------------------------------------------------- locations

def store_path(data_dir) -> Path:
    return Path(data_dir) / "ledger" / "ossuary.db"


def data_dir_for(file, levels: int = 1) -> Path:
    """`<app root>/data` for a file that sits `levels` directories below the app root."""
    return Path(file).resolve().parents[levels - 1].parent / "data"


def load_repo_path(data_dir) -> Path:
    cfg = Path(data_dir) / "config.json"
    try:
        value = json.loads(cfg.read_text(encoding="utf-8")).get("repoPath")
    except (OSError, ValueError, AttributeError) as exc:
        raise RepoNotConfigured(f"cannot read repoPath from {cfg}: {exc}") from exc
    if not isinstance(value, str) or not value.strip():
        raise RepoNotConfigured(f"{cfg} has no repoPath")
    path = Path(value)
    try:
        out = subprocess.run(["git", "-C", str(path), "rev-parse", "--is-inside-work-tree"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RepoNotConfigured(f"git failed for {path}: {exc}") from exc
    if out.returncode != 0 or out.stdout.strip() != "true":
        raise RepoNotConfigured(f"{path} is not a git work tree")
    return path
