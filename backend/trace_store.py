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
    if _absolute_like(raw):
        raise InvalidAnchorPath(f"absolute paths are rejected: {raw!r}")
    parts = re.split(r"[\\/]", raw)
    if ".." in parts:
        raise InvalidAnchorPath(f"'..' segments are rejected: {raw!r}")
    kept = [p for p in parts if p not in ("", ".")]
    if not kept:
        raise InvalidAnchorPath(f"path names nothing: {raw!r}")
    joined = "/".join(kept)
    if _absolute_like(joined):  # keeps the function idempotent: its output passes its own checks
        raise InvalidAnchorPath(f"absolute paths are rejected: {raw!r}")
    return joined


def _absolute_like(text: str) -> bool:
    return bool(posixpath.isabs(text) or ntpath.isabs(text) or ntpath.splitdrive(text)[0] or text.startswith("\\\\"))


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


# ---------------------------------------------------------------- schema (migration 1)

APPEND_ONLY_TABLES = ("claims", "anchors", "evidence", "checks", "ledger_seals")
_MESSAGES = {
    "claims": "claims are append-only",
    "anchors": "anchors are append-only",
    "evidence": "evidence is append-only",
    "checks": "checks are append-only",
    "ledger_seals": "ledger_seals are append-only",
}
# Which stored row already exists, as an SQL condition over NEW. Closes INSERT OR REPLACE,
# which deletes the old row without firing a DELETE trigger.
_REPLACE_CONFLICT = {
    "claims": "claim_id = NEW.claim_id",
    "anchors": "anchor_id = NEW.anchor_id",
    "evidence": "evidence_id = NEW.evidence_id",
    "checks": "check_id = NEW.check_id OR (claim_id = NEW.claim_id AND head_at_check = NEW.head_at_check "
              "AND reran_tests = NEW.reran_tests)",
    "ledger_seals": "seq = NEW.seq OR (tbl = NEW.tbl AND row_id = NEW.row_id)",
}


def _sql_list(values):
    return ",".join(f"'{v}'" for v in values)


_TABLES = (
    f"""CREATE TABLE claims (
  claim_id      TEXT PRIMARY KEY,
  repo_id       TEXT NOT NULL,
  subject       TEXT NOT NULL,
  predicate     TEXT NOT NULL,
  object        TEXT NOT NULL,
  claim_text    TEXT NOT NULL,
  scope_paths   TEXT NOT NULL,
  task_ref      TEXT,
  author_agent  TEXT NOT NULL,
  commit_sha    TEXT NOT NULL,
  written_at    TEXT NOT NULL,
  supersedes    TEXT REFERENCES claims(claim_id),
  CHECK (length(trim(subject)) > 0 AND length(trim(predicate)) > 0 AND length(trim(object)) > 0
         AND length(trim(repo_id)) > 0 AND length(trim(author_agent)) > 0)
)""",
    f"""CREATE TABLE anchors (
  anchor_id     TEXT PRIMARY KEY,
  claim_id      TEXT NOT NULL REFERENCES claims(claim_id),
  kind          TEXT NOT NULL CHECK (kind IN ({_sql_list(ANCHOR_KINDS)})),
  path          TEXT,
  symbol        TEXT,
  blob_sha      TEXT,
  span_sha      TEXT,
  test_node     TEXT,
  value         TEXT,
  captured_at   TEXT NOT NULL
)""",
    f"""CREATE TABLE evidence (
  evidence_id   TEXT PRIMARY KEY,
  claim_id      TEXT NOT NULL REFERENCES claims(claim_id),
  kind          TEXT NOT NULL CHECK (kind IN ({_sql_list(EVIDENCE_KINDS)})),
  cmd           TEXT,
  exit_code     INTEGER,
  passed        INTEGER,
  failed        INTEGER,
  output_digest TEXT,
  captured_at   TEXT NOT NULL
)""",
    f"""CREATE TABLE checks (
  check_id      TEXT PRIMARY KEY,
  claim_id      TEXT NOT NULL REFERENCES claims(claim_id),
  checked_at    TEXT NOT NULL,
  head_at_check TEXT NOT NULL,
  outcome       TEXT NOT NULL CHECK (outcome IN ({_sql_list(CHECK_OUTCOMES)})),
  detail        TEXT,
  reran_tests   INTEGER NOT NULL DEFAULT 0 CHECK (reran_tests IN (0, 1))
)""",
    f"""CREATE TABLE dockets (
  claim_id      TEXT PRIMARY KEY REFERENCES claims(claim_id),
  state         TEXT NOT NULL CHECK (state IN ({_sql_list(DOCKET_STATES)})),
  since         TEXT NOT NULL,
  check_id      TEXT REFERENCES checks(check_id)
)""",
    """CREATE TABLE tickets (
  path_hash     TEXT PRIMARY KEY,
  claim_id      TEXT NOT NULL REFERENCES claims(claim_id),
  commit_sha    TEXT NOT NULL,
  checked_at    TEXT NOT NULL
)""",
    """CREATE TABLE ledger_seals (
  seq     INTEGER PRIMARY KEY AUTOINCREMENT,
  tbl     TEXT NOT NULL CHECK (tbl IN ('claims','anchors','evidence','checks')),
  row_id  TEXT NOT NULL,
  digest  TEXT NOT NULL,
  UNIQUE (tbl, row_id)
)""",
)


def _trigger_statements():
    out = []
    for t in APPEND_ONLY_TABLES:
        msg = _MESSAGES[t]
        out.append(f"CREATE TRIGGER {t}_no_update BEFORE UPDATE ON {t}\nBEGIN SELECT RAISE(ABORT, '{msg}'); END")
        out.append(f"CREATE TRIGGER {t}_no_delete BEFORE DELETE ON {t}\nBEGIN SELECT RAISE(ABORT, '{msg}'); END")
        out.append(f"CREATE TRIGGER {t}_no_replace BEFORE INSERT ON {t}\n"
                   f"WHEN EXISTS (SELECT 1 FROM {t} WHERE {_REPLACE_CONFLICT[t]})\n"
                   f"BEGIN SELECT RAISE(ABORT, '{msg}'); END")
    out.append("CREATE TRIGGER anchors_sealed BEFORE INSERT ON anchors\n"
               "WHEN EXISTS (SELECT 1 FROM dockets WHERE claim_id = NEW.claim_id)\n"
               "BEGIN SELECT RAISE(ABORT, 'anchors are append-only: claim is sealed'); END")
    return out


_INDEXES = (
    "CREATE INDEX idx_claims_repo_claim ON claims (repo_id, claim_id)",
    "CREATE INDEX idx_claims_triple ON claims (repo_id, subject, predicate, object)",
    "CREATE INDEX idx_claims_supersedes ON claims (supersedes)",
    "CREATE INDEX idx_anchors_claim ON anchors (claim_id, anchor_id)",
    "CREATE INDEX idx_anchors_path ON anchors (path, claim_id)",
    "CREATE UNIQUE INDEX uq_checks_identity ON checks (claim_id, head_at_check, reran_tests)",
    "CREATE INDEX idx_checks_claim ON checks (claim_id, check_id)",
    "CREATE INDEX idx_evidence_claim ON evidence (claim_id, evidence_id)",
    "CREATE INDEX idx_dockets_state ON dockets (state)",
)


@dataclass(frozen=True)
class Migration:
    version: int
    statements: tuple
    rebuild_dockets_after: bool = False


MIGRATIONS = (Migration(1, _TABLES + tuple(_trigger_statements()) + _INDEXES),)


# ---------------------------------------------------------------- connection and migrations

def _busy(exc: sqlite3.OperationalError) -> bool:
    code = getattr(exc, "sqlite_errorcode", None)
    return (code is not None and (code & 0xFF) in (5, 6)) or "database is locked" in str(exc)


def _connect(path, busy_timeout_ms: int = 5000, wal: bool = True) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=busy_timeout_ms / 1000, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        if wal:
            _enable_wal(conn, busy_timeout_ms)
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
    except sqlite3.OperationalError as exc:
        conn.close()
        if _busy(exc):
            raise StoreBusy(str(exc)) from exc
        raise StoreConfigError(str(exc)) from exc
    want = {"foreign_keys": 1, "synchronous": 1, "busy_timeout": int(busy_timeout_ms)}
    if wal:
        want["journal_mode"] = "wal"
    for name, expected in want.items():
        got = conn.execute(f"PRAGMA {name}").fetchone()[0]
        if got != expected:
            conn.close()
            raise StoreConfigError(f"PRAGMA {name} reads back {got!r}, expected {expected!r}")
    return conn


def _enable_wal(conn, busy_timeout_ms: int) -> None:
    """Switching to WAL needs an exclusive moment and SQLite does not apply the busy timeout to it.
    Wait out contention for at most the busy timeout, then fail with StoreBusy."""
    deadline = time.monotonic() + busy_timeout_ms / 1000
    while True:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as exc:
            if not _busy(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(0.02)


def _begin_immediate(conn) -> None:
    if conn.in_transaction:
        raise NestedTransaction("a transaction is already open on this connection")
    try:
        conn.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as exc:
        if _busy(exc):
            raise StoreBusy(f"write lock not acquired within the busy timeout: {exc}") from exc
        raise


def schema_fingerprint(conn) -> dict:
    """Triggers, indexes and table columns, ignoring table SQL text (ADD COLUMN rewrites it)."""
    squash = lambda s: re.sub(r"\s+", " ", s or "").strip()
    out = {"triggers": {}, "indexes": {}, "tables": {}}
    for r in conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"):
        if r["type"] == "trigger":
            out["triggers"][r["name"]] = squash(r["sql"])
        elif r["type"] == "index":
            out["indexes"][r["name"]] = squash(r["sql"])
        elif r["type"] == "table":
            cols = conn.execute(f"PRAGMA table_info({r['name']})").fetchall()
            out["tables"][r["name"]] = sorted((c["name"], c["type"], c["notnull"], c["pk"]) for c in cols)
    return out


def _fresh_fingerprint(migrations) -> dict:
    mem = _connect(":memory:", wal=False)
    try:
        for m in migrations:
            for stmt in m.statements:
                mem.execute(stmt)
        return schema_fingerprint(mem)
    finally:
        mem.close()


def _backup(conn, from_version: int, to_version: int):
    row = conn.execute("PRAGMA database_list").fetchone()
    db_file = row["file"] if row else ""
    if not db_file:
        return None
    dest = Path(db_file + f".pre-v{from_version}-to-v{to_version}.bak")
    if dest.exists():
        dest = Path(str(dest) + "." + new_ulid())
    target = sqlite3.connect(str(dest))
    try:
        conn.backup(target)
    finally:
        target.close()
    return dest


def migrate(conn, *, migrations=None) -> None:
    migrations = tuple(migrations or MIGRATIONS)
    latest = migrations[-1].version
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version == latest:
        return
    if version > latest:
        raise SchemaTooNew(f"store is at version {version}, this build knows {latest}")
    if version >= 1:
        _backup(conn, version, latest)
    _begin_immediate(conn)
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == latest:
            conn.execute("COMMIT")
            return
        if version > latest:
            raise SchemaTooNew(f"store is at version {version}, this build knows {latest}")
        if version == 0 and conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
            raise UnrecognisedDatabase("database has schema objects but user_version 0")
        for m in migrations:
            if m.version <= version:
                continue
            for stmt in m.statements:
                conn.execute(stmt)
            conn.execute(f"PRAGMA user_version = {int(m.version)}")
            if m.rebuild_dockets_after:
                _rebuild_in_tx(conn)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    if schema_fingerprint(conn) != _fresh_fingerprint(migrations):
        raise SchemaDrift("schema after migration differs from a fresh build")


def open_store(data_dir, *, busy_timeout_ms: int = 5000) -> sqlite3.Connection:
    path = store_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = _connect(path, busy_timeout_ms)
    try:
        migrate(conn)
    except BaseException:
        conn.close()
        raise
    return conn


_PROTECTED = re.compile(r"(CLAIMS|ANCHORS|EVIDENCE|CHECKS|LEDGER_SEALS)")


def lint_migrations(migrations) -> list:
    """Problems a migration must not have against the append-only tables (R2.9)."""
    problems = []
    for m in migrations:
        stmts = [re.sub(r"\s+", " ", s).strip().upper() for s in m.statements]
        for i, s in enumerate(stmts):
            head = re.match(r"^(UPDATE|DELETE FROM|INSERT OR REPLACE INTO|REPLACE INTO|DROP TABLE(?: IF EXISTS)?) (\w+)", s)
            if head and _PROTECTED.fullmatch(head.group(2)):
                problems.append((m.version, s, "rewrites or drops an append-only table"))
            alter = re.match(r"^ALTER TABLE (\w+) (DROP|RENAME)", s)
            if alter and _PROTECTED.fullmatch(alter.group(1)):
                problems.append((m.version, s, "drops or renames on an append-only table"))
            add = re.match(r"^ALTER TABLE (\w+) ADD COLUMN", s)
            if add and "NOT NULL" in s and "DEFAULT" not in s:
                problems.append((m.version, s, "added column is neither nullable nor defaulted"))
            drop = re.match(r"^DROP TRIGGER (?:IF EXISTS )?(\w+)", s)
            if drop and not any(re.match(rf"^CREATE TRIGGER {drop.group(1)}\b", later) for later in stmts[i + 1:]):
                problems.append((m.version, s, "trigger dropped and not recreated"))
    return problems


def _rebuild_in_tx(conn) -> None:  # replaced by the real rebuild in task 6
    raise NotImplementedError("rebuild_dockets arrives in task 6")


# ---------------------------------------------------------------- the docket projection

@dataclass(frozen=True)
class ProjectionClaim:
    """What the projection may read of a claim. There is no claim_text field on purpose."""
    claim_id: str
    repo_id: str
    subject: str
    predicate: str
    object: str
    written_at: str
    supersedes: str | None
    anchor_kinds: tuple


@dataclass(frozen=True)
class ProjectionCheck:
    check_id: str
    claim_id: str
    checked_at: str
    outcome: str


@dataclass(frozen=True)
class DocketRow:
    claim_id: str
    state: str
    since: str
    check_id: str | None


def project_dockets(claims: Sequence[ProjectionClaim], checks: Sequence[ProjectionCheck]) -> list:
    """Pure: the docket of every claim, from claims (with anchor kinds) and checks.

    Precedence: QUARANTINED > SUPERSEDED > CONTRADICTED > the latest check's outcome.
    CONTRADICTED applies only among claims whose base state is VALID.
    """
    latest: dict = {}
    for c in checks:
        cur = latest.get(c.claim_id)
        if cur is None or c.check_id > cur.check_id:
            latest[c.claim_id] = c
    successors = {c.supersedes for c in claims if c.supersedes}
    base: dict = {}
    for c in claims:
        if not any(k in RESOLVABLE_KINDS for k in c.anchor_kinds):
            base[c.claim_id] = "QUARANTINED"
        elif c.claim_id in successors:
            base[c.claim_id] = "SUPERSEDED"
        elif c.claim_id not in latest:
            base[c.claim_id] = "UNVERIFIABLE"
        else:
            base[c.claim_id] = latest[c.claim_id].outcome
    groups: dict = {}
    for c in claims:
        if base[c.claim_id] == "VALID":
            groups.setdefault((c.repo_id, c.subject, c.predicate), []).append(c)
    contradicted = set()
    for members in groups.values():
        if len({m.object for m in members}) >= 2:
            contradicted.update(m.claim_id for m in members)
    rows = []
    for c in claims:
        state = "CONTRADICTED" if c.claim_id in contradicted else base[c.claim_id]
        chk = None if state == "QUARANTINED" else latest.get(c.claim_id)
        rows.append(DocketRow(c.claim_id, state, chk.checked_at if chk else c.written_at, chk.check_id if chk else None))
    return sorted(rows, key=lambda r: r.claim_id)


def serialize_dockets(rows) -> bytes:
    """Canonical bytes of a docket set: what 'byte-identical' means for rebuild (R11.4)."""
    lines = []
    for r in sorted(rows, key=lambda r: r.claim_id):
        lines.append(json.dumps({"check_id": r.check_id, "claim_id": r.claim_id, "since": r.since, "state": r.state},
                                sort_keys=True, separators=(",", ":"), ensure_ascii=False))
    return ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
