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
from dataclasses import dataclass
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


_VERB = re.compile(r"UPDATE(?: OR (?:IGNORE|REPLACE|FAIL|ABORT|ROLLBACK))?|DELETE FROM|INSERT OR REPLACE INTO|"
                    r"REPLACE INTO|DROP TABLE(?: IF EXISTS)?|ALTER TABLE|DROP TRIGGER|CREATE TRIGGER")


def _main_verb(s):
    """The statement's leading verb at paren depth 0, so UPDATE OR IGNORE and a WITH prefix cannot hide it."""
    depth, found = 0, None
    for m in re.finditer(r"\(|\)|\b(?:" + _VERB.pattern + r")\b", s):
        tok = m.group(0)
        if tok == "(":
            depth += 1
        elif tok == ")":
            depth = max(0, depth - 1)
        elif depth == 0 and found is None:
            found = (tok, s[m.end():].lstrip())
    return found or (None, None)


def lint_migrations(migrations) -> list:
    """Problems a migration must not have against the append-only tables (R2.9)."""
    problems = []
    for m in migrations:
        stmts = [re.sub(r"\s+", " ", s).strip().upper() for s in m.statements]
        for i, s in enumerate(stmts):
            verb, rest = _main_verb(s)
            if (verb or '').startswith('UPDATE'):
                verb = 'UPDATE'  # UPDATE OR IGNORE and kin rewrite just the same
            table = rest.split(" ", 1)[0] if rest else ""
            if verb in ("UPDATE", "DELETE FROM", "INSERT OR REPLACE INTO", "REPLACE INTO") or \
                    (verb or "").startswith("DROP TABLE"):
                if _PROTECTED.fullmatch(table):
                    problems.append((m.version, s, "rewrites or drops an append-only table"))
            elif verb == "ALTER TABLE":
                what = rest.split(" ", 2)
                if len(what) >= 2 and what[1] in ("DROP", "RENAME") and _PROTECTED.fullmatch(what[0]):
                    problems.append((m.version, s, "drops or renames on an append-only table"))
                if len(what) >= 2 and what[1] == "ADD" and "NOT NULL" in s and "DEFAULT" not in s:
                    problems.append((m.version, s, "added column is neither nullable nor defaulted"))
            elif verb == "DROP TRIGGER":
                name = rest.split(" ", 2)
                name = name[2] if name[:2] == ["IF", "EXISTS"] else name[0]
                if not any(re.match(rf"^CREATE TRIGGER {name}\b", later) for later in stmts[i + 1:]):
                    problems.append((m.version, s, "trigger dropped and not recreated"))
    return problems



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
    head_at_check: str | None = None
    reran_tests: int = 0


@dataclass(frozen=True)
class DocketRow:
    claim_id: str
    state: str
    since: str
    check_id: str | None


def speaking_checks(checks: Sequence[ProjectionCheck]) -> dict:
    """The check that speaks for each claim. The latest check (greatest check_id) fixes the HEAD; among the checks
    at that HEAD a deep one (reran_tests=1) is preferred, and recency breaks ties within the same depth only."""
    latest: dict = {}
    for c in checks:
        cur = latest.get(c.claim_id)
        if cur is None or c.check_id > cur.check_id:
            latest[c.claim_id] = c
    speak: dict = {}
    for c in checks:
        if c.head_at_check != latest[c.claim_id].head_at_check:
            continue
        cur = speak.get(c.claim_id)
        if cur is None or (c.reran_tests, c.check_id) > (cur.reran_tests, cur.check_id):
            speak[c.claim_id] = c
    return speak


def project_dockets(claims: Sequence[ProjectionClaim], checks: Sequence[ProjectionCheck]) -> list:
    """Pure: the docket of every claim, from claims (with anchor kinds) and checks.

    Precedence: QUARANTINED > SUPERSEDED > CONTRADICTED > the speaking check's outcome (see speaking_checks).
    CONTRADICTED applies only among claims whose base state is VALID.
    """
    latest = speaking_checks(checks)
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


# ---------------------------------------------------------------- named queries

QUERIES = {
    "Q1": "SELECT * FROM claims WHERE claim_id = ?",
    "Q2": "SELECT * FROM anchors WHERE claim_id = ? ORDER BY anchor_id",
    "Q3": "SELECT * FROM checks WHERE claim_id = ? ORDER BY check_id DESC LIMIT 1",
    "Q4": "SELECT * FROM checks WHERE claim_id = ? ORDER BY check_id",
    "Q5": "SELECT * FROM checks WHERE claim_id = ? AND head_at_check = ? AND reran_tests = ?",
    "Q6": "SELECT * FROM dockets WHERE claim_id = ?",
    "Q7": "SELECT d.* FROM claims c JOIN dockets d ON d.claim_id = c.claim_id WHERE c.repo_id = ? AND d.state IN ({marks})",
    "Q8": "SELECT claim_id FROM dockets WHERE state = ?",
    "Q9": "SELECT * FROM claims WHERE repo_id = ? AND subject = ? AND predicate = ?",
    "Q10": "SELECT claim_id FROM claims WHERE supersedes = ?",
    "Q11": "SELECT DISTINCT a.claim_id FROM anchors a JOIN claims c ON c.claim_id = a.claim_id WHERE a.path = ? AND c.repo_id = ?",
    "Q12": "SELECT c.claim_id FROM claims c, json_each(c.scope_paths) j WHERE c.repo_id = ? AND j.value = ?",
    "Q13": "SELECT * FROM claims WHERE repo_id = ? AND claim_id < ? ORDER BY claim_id DESC LIMIT ?",
    "Q14": "SELECT * FROM evidence WHERE claim_id = ? ORDER BY evidence_id",
    "Q15": "SELECT * FROM tickets WHERE path_hash = ?",
    "Q16": "SELECT digest FROM ledger_seals WHERE seq = (SELECT max(seq) FROM ledger_seals)",
    "Q17": "SELECT max(check_id) FROM checks WHERE claim_id = ?",
}


# ---------------------------------------------------------------- records

@dataclass(frozen=True)
class ClaimRecord:
    claim_id: str
    repo_id: str
    subject: str
    predicate: str
    object: str
    claim_text: str
    scope_paths: tuple
    task_ref: str | None
    author_agent: str
    commit_sha: str
    written_at: str
    supersedes: str | None


@dataclass(frozen=True)
class AnchorRecord:
    anchor_id: str
    claim_id: str
    kind: str
    path: str | None
    symbol: str | None
    blob_sha: str | None
    span_sha: str | None
    test_node: str | None
    value: str | None
    captured_at: str


@dataclass(frozen=True)
class CheckRecord:
    check_id: str
    claim_id: str
    checked_at: str
    head_at_check: str
    outcome: str
    detail: str | None
    reran_tests: int


@dataclass(frozen=True)
class EvidenceRecord:
    evidence_id: str
    claim_id: str
    kind: str
    cmd: str | None
    exit_code: int | None
    passed: int | None
    failed: int | None
    output_digest: str | None
    captured_at: str


@dataclass(frozen=True)
class TicketRow:
    path_hash: str
    claim_id: str
    commit_sha: str
    checked_at: str


def _claim(row) -> ClaimRecord:
    d = dict(row)
    d["scope_paths"] = tuple(json.loads(d["scope_paths"]))
    return ClaimRecord(**d)


def _anchor(row) -> AnchorRecord:
    return AnchorRecord(**dict(row))


def _check(row) -> CheckRecord:
    return CheckRecord(**dict(row))


# ---------------------------------------------------------------- git

_GIT_ENV = {"LC_ALL": "C", "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
_SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


def _run_git(repo, args, *, input=None, timeout=10):
    """The one place the store starts git. No shell, bounded time, no transaction may be open."""
    try:
        p = subprocess.run(["git", "-C", str(repo), *args], input=input, capture_output=True,
                           env=dict(os.environ, **_GIT_ENV), timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git {' '.join(args)} timed out after {timeout}s") from exc
    except OSError as exc:
        raise GitError(f"git could not be started: {exc}") from exc
    return p.returncode, p.stdout, p.stderr.decode("utf-8", "replace")[:500]


def resolve_head(repo) -> str:
    code, out, err = _run_git(repo, ["rev-parse", "--verify", "--quiet", "HEAD^{commit}"])
    sha = out.decode().strip()
    if code != 0 or not _SHA_RE.match(sha):
        raise GitError(f"HEAD does not resolve to a commit in {repo}: {err or 'no commits yet'}")
    return sha


def repo_root(repo) -> str:
    code, out, err = _run_git(repo, ["rev-parse", "--show-toplevel"])
    if code != 0:
        raise GitError(f"{repo} is not inside a git work tree: {err}")
    return os.path.realpath(out.decode().strip())


def repo_for(start) -> str | None:
    """The work tree containing `start`, realpathed, or None when it is not inside one.

    One install answers for whichever repository a session is working in, so the gate and the Stop hook ask the
    file (or the turn's working directory) which tree it belongs to. `repoPath` is the fallback for a host that
    supplies neither, not the only answer.
    """
    try:
        return repo_root(start)
    except (GitError, OSError, ValueError):
        return None


def git_blob_sha(repo, commit: str, path: str) -> str:
    """`git rev-parse <commit>:<path>`, checked to be a blob. Captured once at write, never re-derived."""
    if not _SHA_RE.match(commit):
        raise GitError(f"not a full commit hash: {commit!r}")
    code, out, err = _run_git(repo, ["rev-parse", "--verify", f"{commit}:{path}"])
    sha = out.decode().strip()
    if code != 0 or not _SHA_RE.match(sha):
        raise AnchorNotFound(f"{path} does not exist at {commit[:7]}")
    code, out, err = _run_git(repo, ["cat-file", "-t", sha])
    if code != 0 or out.decode().strip() != "blob":
        raise AnchorNotFound(f"{path} at {commit[:7]} is not a file")
    return sha


# ---------------------------------------------------------------- claims to write

def render_claim_text(subject: str, predicate: str, object: str) -> str:
    """Display text, derived from the stored triple. Nothing ever parses it back."""
    return f"{subject} {predicate} {object}"


@dataclass(frozen=True)
class AnchorInput:
    kind: str
    path: str | None = None
    symbol: str | None = None
    span_sha: str | None = None
    test_node: str | None = None
    value: str | None = None


@dataclass(frozen=True)
class ClaimInput:
    repo_id: str
    subject: str
    predicate: str
    object: str
    author_agent: str
    anchors: tuple = ()
    scope_paths: tuple = ()
    task_ref: str | None = None
    supersedes: str | None = None


_SPAN_RE = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class PreparedAnchor:
    kind: str
    path: str | None = None
    symbol: str | None = None
    blob_sha: str | None = None
    span_sha: str | None = None
    test_node: str | None = None
    value: str | None = None

    def __post_init__(self):
        k = self.kind
        fields = {"path": self.path, "symbol": self.symbol, "blob_sha": self.blob_sha, "span_sha": self.span_sha,
                  "test_node": self.test_node, "value": self.value}
        need = {"path_blob": ("path", "blob_sha"), "symbol_span": ("path", "symbol", "span_sha"),
                "test_node": ("test_node",), "config_key": ("value",), "external": ("value",)}
        if k not in need:
            raise InvalidAnchor(f"unknown anchor kind {k!r}")
        for name, v in fields.items():
            present = v is not None
            if name in need[k] and not (isinstance(v, str) and v.strip()):
                raise InvalidAnchor(f"{k} anchor needs a non-empty {name}")
            if name not in need[k] and present:
                raise InvalidAnchor(f"{k} anchor must not carry {name}")
        if self.path is not None and _lexical_normalise(self.path) != self.path:
            raise InvalidAnchorPath(f"anchor path is not normalised: {self.path!r}")
        if self.blob_sha is not None and not _SHA_RE.match(self.blob_sha):
            raise InvalidAnchor("blob_sha must be a full hexadecimal object id")
        if self.span_sha is not None and not _SPAN_RE.match(self.span_sha):
            raise InvalidAnchor("span_sha must be 64 lowercase hex digits")
        if k == "test_node":
            file_part, sep, rest = self.test_node.partition("::")
            if not sep or not rest.strip() or _lexical_normalise(file_part) != file_part:
                raise InvalidAnchor(f"test_node must be '<normalised path>::<name>': {self.test_node!r}")


@dataclass(frozen=True)
class PreparedClaim:
    """Every check that needs no database. No unvalidated claim can reach insert_claim."""
    repo_id: str
    subject: str
    predicate: str
    object: str
    author_agent: str
    commit_sha: str
    anchors: tuple = ()
    scope_paths: tuple = ()
    task_ref: str | None = None
    supersedes: str | None = None

    def __post_init__(self):
        put = lambda name, value: object_setattr(self, name, value)
        for name in ("subject", "predicate", "object"):
            v = getattr(self, name)
            if not isinstance(v, str) or not v.strip():
                raise InvalidClaim(f"{name} must be a non-empty string")
            put(name, v.strip())
        put("predicate", self.predicate.lower())
        for name in ("repo_id", "author_agent"):
            v = getattr(self, name)
            if not isinstance(v, str) or not v.strip():
                raise InvalidClaim(f"{name} must be a non-empty string")
            put(name, v.strip())
        if not _SHA_RE.match(self.commit_sha or ""):
            raise InvalidClaim("commit_sha must be a full hexadecimal commit id")
        if self.task_ref is not None and not isinstance(self.task_ref, str):
            raise InvalidClaim("task_ref must be a string or None")
        if self.supersedes is not None and not isinstance(self.supersedes, str):
            raise InvalidClaim("supersedes must be a claim id or None")
        scopes = []
        for p in self.scope_paths:
            if not isinstance(p, str):
                raise InvalidClaim(f"scope_paths entries must be strings, got {p!r}")
            if _lexical_normalise(p) != p:
                raise InvalidAnchorPath(f"scope path is not normalised: {p!r}")
            scopes.append(p)
        put("scope_paths", tuple(sorted(set(scopes))))
        anchors = tuple(self.anchors)
        if not all(isinstance(a, PreparedAnchor) for a in anchors):
            raise InvalidAnchor("anchors must be PreparedAnchor instances")
        put("anchors", anchors)


object_setattr = object.__setattr__


def prepare_claim(repo_path, ci: ClaimInput) -> PreparedClaim:
    """Resolve HEAD, normalise paths against the repository, capture blob hashes. No database access."""
    root = repo_root(repo_path)
    commit = resolve_head(repo_path)
    anchors = []
    for a in ci.anchors:
        if a.kind == "path_blob":
            path = normalize_repo_path(root, a.path)
            anchors.append(PreparedAnchor("path_blob", path=path, blob_sha=git_blob_sha(repo_path, commit, path)))
        elif a.kind == "symbol_span":
            anchors.append(PreparedAnchor("symbol_span", path=normalize_repo_path(root, a.path), symbol=a.symbol, span_sha=a.span_sha))
        elif a.kind == "test_node":
            file_part, sep, rest = (a.test_node or "").partition("::")
            if not sep:
                raise InvalidAnchor(f"test_node must be '<path>::<name>': {a.test_node!r}")
            anchors.append(PreparedAnchor("test_node", test_node=normalize_repo_path(root, file_part) + "::" + rest))
        else:
            anchors.append(PreparedAnchor(a.kind, value=a.value))
    scopes = tuple(normalize_repo_path(root, p) for p in ci.scope_paths)
    return PreparedClaim(ci.repo_id, ci.subject, ci.predicate, ci.object, ci.author_agent, commit, tuple(anchors),
                         scopes, ci.task_ref, ci.supersedes)


# ---------------------------------------------------------------- seals

SEALED_COLUMNS = {
    "claims": ("claim_id", "repo_id", "subject", "predicate", "object", "claim_text", "scope_paths", "task_ref",
               "author_agent", "commit_sha", "written_at", "supersedes"),
    "anchors": ("anchor_id", "claim_id", "kind", "path", "symbol", "blob_sha", "span_sha", "test_node", "value", "captured_at"),
    "evidence": ("evidence_id", "claim_id", "kind", "cmd", "exit_code", "passed", "failed", "output_digest", "captured_at"),
    "checks": ("check_id", "claim_id", "checked_at", "head_at_check", "outcome", "detail", "reran_tests"),
}
SEAL_PK = {"claims": "claim_id", "anchors": "anchor_id", "evidence": "evidence_id", "checks": "check_id"}
SEAL_SELECT = {t: f"SELECT {', '.join(cols)} FROM {t} WHERE {SEAL_PK[t]} = ?" for t, cols in SEALED_COLUMNS.items()}
GENESIS_DIGEST = "0" * 64


def canonical_row(table: str, row) -> str:
    return json.dumps({c: row[c] for c in SEALED_COLUMNS[table]}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def chain_digest(previous: str, table: str, canonical: str) -> str:
    return hashlib.sha256((previous + "\n" + table + "\n" + canonical).encode("utf-8")).hexdigest()


def _seal(conn, table: str, row_id: str) -> None:
    row = conn.execute(SEAL_SELECT[table], (row_id,)).fetchone()
    prev = conn.execute(QUERIES["Q16"]).fetchone()
    digest = chain_digest(prev[0] if prev else GENESIS_DIGEST, table, canonical_row(table, row))
    conn.execute("INSERT INTO ledger_seals(tbl, row_id, digest) VALUES (?, ?, ?)", (table, row_id, digest))


# ---------------------------------------------------------------- the write transaction

class WriteTx:
    """One BEGIN IMMEDIATE transaction. Every insert, seal and docket refresh of a write happens inside it."""

    def __init__(self, conn, clock: Clock | None = None):
        self.conn = conn
        self.now = utc_timestamp(clock() if clock else None)
        self._created_checks: set = set()

    # -- claims
    def insert_claim(self, p: PreparedClaim) -> ClaimRecord:
        c = self.conn
        if p.supersedes is not None:
            pred = c.execute(QUERIES["Q1"], (p.supersedes,)).fetchone()
            if pred is None:
                raise UnknownClaim(f"supersedes names no claim: {p.supersedes}")
            if pred["repo_id"] != p.repo_id:
                raise InvalidClaim("a claim can only supersede a claim of the same repository")
        claim_id = new_ulid()
        c.execute("INSERT INTO claims(claim_id, repo_id, subject, predicate, object, claim_text, scope_paths, task_ref, "
                  "author_agent, commit_sha, written_at, supersedes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (claim_id, p.repo_id, p.subject, p.predicate, p.object, render_claim_text(p.subject, p.predicate, p.object),
                   json.dumps(list(p.scope_paths), separators=(",", ":")), p.task_ref, p.author_agent, p.commit_sha,
                   self.now, p.supersedes))
        _seal(c, "claims", claim_id)
        for a in p.anchors:
            anchor_id = new_ulid()
            c.execute("INSERT INTO anchors(anchor_id, claim_id, kind, path, symbol, blob_sha, span_sha, test_node, value, "
                      "captured_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (anchor_id, claim_id, a.kind, a.path, a.symbol, a.blob_sha, a.span_sha, a.test_node, a.value, self.now))
            _seal(c, "anchors", anchor_id)
        _refresh(self, [claim_id])
        return _claim(c.execute(QUERIES["Q1"], (claim_id,)).fetchone())


@contextlib.contextmanager
def write_txn(conn, *, clock: Clock | None = None) -> Iterator[WriteTx]:
    """BEGIN IMMEDIATE, commit on success, roll back on anything (including KeyboardInterrupt)."""
    _begin_immediate(conn)
    try:
        yield WriteTx(conn, clock)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


# ---------------------------------------------------------------- live docket refresh

def _projection_claim(conn, row) -> ProjectionClaim:
    kinds = tuple(sorted(r["kind"] for r in conn.execute(QUERIES["Q2"], (row["claim_id"],))))
    return ProjectionClaim(row["claim_id"], row["repo_id"], row["subject"], row["predicate"], row["object"],
                           row["written_at"], row["supersedes"], kinds)


def _projection_check(r) -> ProjectionCheck:
    return ProjectionCheck(r["check_id"], r["claim_id"], r["checked_at"], r["outcome"], r["head_at_check"], r["reran_tests"])


def _refresh(tx: WriteTx, claim_ids) -> None:
    """Recompute the dockets of the groups a write touched (design 6.4): the group of each claim and of its predecessor."""
    conn = tx.conn
    keys = set()
    for cid in claim_ids:
        row = conn.execute(QUERIES["Q1"], (cid,)).fetchone()
        keys.add((row["repo_id"], row["subject"], row["predicate"]))
        if row["supersedes"]:
            pred = conn.execute(QUERIES["Q1"], (row["supersedes"],)).fetchone()
            keys.add((pred["repo_id"], pred["subject"], pred["predicate"]))
    members = {}
    for k in sorted(keys):
        for r in conn.execute(QUERIES["Q9"], k):
            members[r["claim_id"]] = r
    pool = dict(members)
    for cid in list(members):                      # successors outside the groups complete the supersession picture
        for s in conn.execute(QUERIES["Q10"], (cid,)):
            if s["claim_id"] not in pool:
                pool[s["claim_id"]] = conn.execute(QUERIES["Q1"], (s["claim_id"],)).fetchone()
    claims = [_projection_claim(conn, r) for r in pool.values()]
    checks = []
    for cid in pool:   # the latest check fixes the HEAD; a deep check at that HEAD, if any, is the other candidate
        r = conn.execute(QUERIES["Q3"], (cid,)).fetchone()
        if r is None:
            continue
        checks.append(_projection_check(r))
        deep = conn.execute(QUERIES["Q5"], (cid, r["head_at_check"], 1)).fetchone()
        if deep is not None and deep["check_id"] != r["check_id"]:
            checks.append(_projection_check(deep))
    for row in project_dockets(claims, checks):
        if row.claim_id in members:
            conn.execute("INSERT INTO dockets(claim_id, state, since, check_id) VALUES (?,?,?,?) "
                         "ON CONFLICT(claim_id) DO UPDATE SET state = excluded.state, since = excluded.since, "
                         "check_id = excluded.check_id", (row.claim_id, row.state, row.since, row.check_id))


# ---------------------------------------------------------------- checks, evidence, tickets

def path_hash(path: str) -> str:
    """sha256 hex of the normalised repository-relative path."""
    return hashlib.sha256(_lexical_normalise(path).encode("utf-8")).hexdigest()


def _allocate_check_id(conn, claim_id: str) -> str:
    """Strictly greater than every check_id of the claim, whatever the clocks did (design 10.2)."""
    candidate = new_ulid()
    prev = conn.execute(QUERIES["Q17"], (claim_id,)).fetchone()[0]
    if prev is not None and candidate <= prev:
        candidate = _ulid_increment(prev)
    return candidate


def _canonical_detail(detail) -> str | None:
    if detail is None:
        return None
    if isinstance(detail, str):
        try:
            detail = json.loads(detail)
        except ValueError as exc:
            raise InvalidCheck(f"detail is not JSON: {exc}") from exc
    if not isinstance(detail, dict):
        raise InvalidCheck("detail must be a JSON object")
    try:
        return json.dumps(detail, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise InvalidCheck(f"detail is not JSON-serialisable: {exc}") from exc


def _insert_check(self: WriteTx, claim_id: str, *, head_at_check: str, outcome: str, detail=None,
                  reran_tests: bool = False, checked_at: str | None = None):
    """Append one check, or return the existing row for the same (claim, head, mode). Returns (record, created)."""
    c = self.conn
    if outcome not in CHECK_OUTCOMES:
        raise InvalidCheck(f"outcome must be one of {CHECK_OUTCOMES}, got {outcome!r}")
    if not isinstance(head_at_check, str) or not _SHA_RE.match(head_at_check):
        raise InvalidCheck("head_at_check must be a full hexadecimal commit id")
    mode = 1 if reran_tests else 0
    detail_json = _canonical_detail(detail)
    checked_at = check_timestamp(checked_at, "checked_at") if checked_at is not None else self.now
    if c.execute(QUERIES["Q1"], (claim_id,)).fetchone() is None:
        raise UnknownClaim(f"no claim {claim_id}")
    docket = c.execute(QUERIES["Q6"], (claim_id,)).fetchone()
    if docket is not None and docket["state"] == "QUARANTINED":
        raise QuarantinedClaim(f"{claim_id} is quarantined and is never checked")
    existing = c.execute(QUERIES["Q5"], (claim_id, head_at_check, mode)).fetchone()
    if existing is not None:
        return _check(existing), False
    check_id = _allocate_check_id(c, claim_id)
    try:
        c.execute("SAVEPOINT check_insert")
        c.execute("INSERT INTO checks(check_id, claim_id, checked_at, head_at_check, outcome, detail, reran_tests) "
                  "VALUES (?,?,?,?,?,?,?)", (check_id, claim_id, checked_at, head_at_check, outcome, detail_json, mode))
        c.execute("RELEASE check_insert")
    except sqlite3.IntegrityError:
        c.execute("ROLLBACK TO check_insert")
        c.execute("RELEASE check_insert")
        existing = c.execute(QUERIES["Q5"], (claim_id, head_at_check, mode)).fetchone()
        if existing is None:
            raise
        return _check(existing), False
    _seal(c, "checks", check_id)
    _refresh(self, [claim_id])
    self._created_checks.add(claim_id)
    return _check(c.execute("SELECT * FROM checks WHERE check_id = ?", (check_id,)).fetchone()), True


def _insert_evidence(self: WriteTx, claim_id: str, *, kind: str, cmd=None, exit_code=None, passed=None, failed=None,
                     output_digest=None) -> EvidenceRecord:
    """Evidence commits with the check that produced it, in that check's transaction, or not at all."""
    if claim_id not in self._created_checks:
        raise EvidenceWithoutCheck(f"no check was created for {claim_id} in this transaction")
    if kind not in EVIDENCE_KINDS:
        raise InvalidCheck(f"evidence kind must be one of {EVIDENCE_KINDS}")
    evidence_id = new_ulid()
    self.conn.execute("INSERT INTO evidence(evidence_id, claim_id, kind, cmd, exit_code, passed, failed, output_digest, "
                      "captured_at) VALUES (?,?,?,?,?,?,?,?,?)",
                      (evidence_id, claim_id, kind, cmd, exit_code, passed, failed, output_digest, self.now))
    _seal(self.conn, "evidence", evidence_id)
    return EvidenceRecord(**dict(self.conn.execute("SELECT * FROM evidence WHERE evidence_id = ?", (evidence_id,)).fetchone()))


def _upsert_ticket(self: WriteTx, path_hash_: str, claim_id: str, commit_sha: str, checked_at: str) -> TicketRow:
    """One row per path hash; a newer recall overwrites it. tickets is derived state, not evidence."""
    if not re.fullmatch(r"[0-9a-f]{64}", path_hash_ or ""):
        raise ValueError("path_hash must be a sha256 hex digest")
    check_timestamp(checked_at, "checked_at")
    self.conn.execute("INSERT INTO tickets(path_hash, claim_id, commit_sha, checked_at) VALUES (?,?,?,?) "
                      "ON CONFLICT(path_hash) DO UPDATE SET claim_id = excluded.claim_id, commit_sha = excluded.commit_sha, "
                      "checked_at = excluded.checked_at", (path_hash_, claim_id, commit_sha, checked_at))
    return TicketRow(path_hash_, claim_id, commit_sha, checked_at)


WriteTx.insert_check = _insert_check
WriteTx.insert_evidence = _insert_evidence
WriteTx.upsert_ticket = _upsert_ticket


def upsert_ticket(conn, path_hash_: str, claim_id: str, commit_sha: str, checked_at: str) -> TicketRow:
    with write_txn(conn) as tx:
        return tx.upsert_ticket(path_hash_, claim_id, commit_sha, checked_at)


# ---------------------------------------------------------------- rebuild

@dataclass(frozen=True)
class RebuildResult:
    rows: int
    digest: str


def _all_projection_inputs(conn):
    kinds: dict = {}
    for r in conn.execute("SELECT claim_id, kind FROM anchors ORDER BY claim_id, anchor_id"):
        kinds.setdefault(r["claim_id"], []).append(r["kind"])
    claims = [ProjectionClaim(r["claim_id"], r["repo_id"], r["subject"], r["predicate"], r["object"], r["written_at"],
                              r["supersedes"], tuple(sorted(kinds.get(r["claim_id"], ()))))
              for r in conn.execute("SELECT claim_id, repo_id, subject, predicate, object, written_at, supersedes FROM claims")]
    checks = [_projection_check(r) for r in
              conn.execute("SELECT check_id, claim_id, checked_at, outcome, head_at_check, reran_tests FROM checks")]
    return claims, checks


def _rebuild_in_tx(conn) -> RebuildResult:
    rows = project_dockets(*_all_projection_inputs(conn))
    conn.execute("DELETE FROM dockets")
    conn.executemany("INSERT INTO dockets(claim_id, state, since, check_id) VALUES (?,?,?,?)",
                     [(r.claim_id, r.state, r.since, r.check_id) for r in rows])
    return RebuildResult(len(rows), hashlib.sha256(serialize_dockets(rows)).hexdigest())


def rebuild_dockets(conn) -> RebuildResult:
    """Throw the docket cache away and recompute it from claims (with anchors) plus checks. Leaves tickets alone."""
    with write_txn(conn):
        return _rebuild_in_tx(conn)


def current_dockets(conn) -> list:
    return [DocketRow(r["claim_id"], r["state"], r["since"], r["check_id"])
            for r in conn.execute("SELECT * FROM dockets ORDER BY claim_id")]


# ---------------------------------------------------------------- record_claim

@dataclass(frozen=True)
class RecordResult:
    claim_id: str
    state: str
    since: str
    check_id: str | None
    anchors: tuple


def record_claim(conn, repo_path, claim_input: ClaimInput, *, checker: Callable, clock: Clock | None = None) -> RecordResult:
    """Prepare (git, no transaction), insert (one transaction), then run one check at HEAD before answering.

    The checker is injected so this module never imports the validity engine.
    """
    if not callable(checker):
        raise TypeError("record_claim needs a checker(conn, claim_id)")
    prepared = prepare_claim(repo_path, claim_input)
    with write_txn(conn, clock=clock) as tx:
        claim = tx.insert_claim(prepared)
    docket = get_docket(conn, claim.claim_id)
    if docket.state != "QUARANTINED":
        try:
            checker(conn, claim.claim_id)
        except Exception as exc:
            raise CheckerFailed(claim.claim_id, exc) from exc
        if get_latest_check(conn, claim.claim_id) is None:
            raise CheckNotRecorded(f"the checker returned without recording a check for {claim.claim_id}")
        docket = get_docket(conn, claim.claim_id)
    return RecordResult(claim.claim_id, docket.state, docket.since, docket.check_id, tuple(get_anchors(conn, claim.claim_id)))


# ---------------------------------------------------------------- read path

def get_claim(conn, claim_id):
    r = conn.execute(QUERIES["Q1"], (claim_id,)).fetchone()
    return _claim(r) if r else None


def get_anchors(conn, claim_id) -> list:
    return [_anchor(r) for r in conn.execute(QUERIES["Q2"], (claim_id,))]


def get_docket(conn, claim_id):
    r = conn.execute(QUERIES["Q6"], (claim_id,)).fetchone()
    return DocketRow(r["claim_id"], r["state"], r["since"], r["check_id"]) if r else None


def get_latest_check(conn, claim_id):
    r = conn.execute(QUERIES["Q3"], (claim_id,)).fetchone()
    return _check(r) if r else None


def list_checks(conn, claim_id) -> list:
    return [_check(r) for r in conn.execute(QUERIES["Q4"], (claim_id,))]


def list_evidence(conn, claim_id) -> list:
    return [EvidenceRecord(**dict(r)) for r in conn.execute(QUERIES["Q14"], (claim_id,))]


def list_claims(conn, repo_id, *, before: str | None = None, limit: int = 50) -> list:
    """Newest first, paginated by claim_id."""
    return [_claim(r) for r in conn.execute(QUERIES["Q13"], (repo_id, before or "\x7f", limit))]


def list_dockets(conn, repo_id, states: Sequence[str] = DOCKET_STATES) -> list:
    states = tuple(states)
    if not states:
        return []
    sql = QUERIES["Q7"].format(marks=",".join("?" * len(states))) + " ORDER BY d.claim_id"
    return [DocketRow(r["claim_id"], r["state"], r["since"], r["check_id"]) for r in conn.execute(sql, (repo_id, *states))]


def claims_anchored_at(conn, repo_id, path) -> list:
    """Claims with an anchor at `path`. Validity uses this, never scope_paths."""
    return sorted(r[0] for r in conn.execute(QUERIES["Q11"], (_lexical_normalise(path), repo_id)))


def claims_scoped_to(conn, repo_id, path) -> list:
    """Claims whose scope_paths contain `path` exactly. Retrieval scoping only."""
    return sorted(r[0] for r in conn.execute(QUERIES["Q12"], (repo_id, _lexical_normalise(path))))


def get_ticket(conn, path_hash_):
    r = conn.execute(QUERIES["Q15"], (path_hash_,)).fetchone()
    return TicketRow(**dict(r)) if r else None


def claim_group(conn, repo_id, subject, predicate) -> list:
    """Every claim sharing (repo_id, subject, predicate), ordered by claim_id."""
    return sorted((_claim(r) for r in conn.execute(QUERIES["Q9"], (repo_id, subject, predicate))), key=lambda c: c.claim_id)


# ---------------------------------------------------------------- integrity self-check

@dataclass(frozen=True)
class Finding:
    kind: str
    table: str | None
    row_id: str | None
    detail: str


@dataclass(frozen=True)
class IntegrityReport:
    ok: bool
    findings: tuple


def verify_integrity(conn, *, deep: bool = False) -> IntegrityReport:
    """Report out-of-band changes. Detects, does not prevent. Read-only: no write lock, no write.

    Not detected: deletion of the chain's tail together with the rows it sealed; a writer who
    recomputes every later digest (there is no secret); edits to dockets or tickets; columns
    added by a later migration that did not extend SEALED_COLUMNS.
    """
    found: list = []
    add = lambda kind, table, row_id, detail: found.append(Finding(kind, table, row_id, detail))
    conn.execute("BEGIN")  # deferred: one read snapshot, no write lock
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        expected = _fresh_fingerprint([m for m in MIGRATIONS if m.version <= version])
        actual = schema_fingerprint(conn)
        for part in ("triggers", "indexes", "tables"):
            for name in sorted(set(expected[part]) | set(actual[part])):
                if expected[part].get(name) != actual[part].get(name):
                    add("SCHEMA_DRIFT", None, name, f"{part[:-1]} {name} differs from a fresh build at version {version}")
        have_tables = set(actual["tables"])
        sealed_ids: dict = {t: set() for t in SEALED_COLUMNS}
        if "ledger_seals" in have_tables:
            prev_digest, prev_ok, expect_seq = GENESIS_DIGEST, True, 1
            for s in conn.execute("SELECT seq, tbl, row_id, digest FROM ledger_seals ORDER BY seq").fetchall():
                if s["seq"] != expect_seq:
                    add("CHAIN_BREAK", "ledger_seals", str(s["seq"]), f"sequence jumps from {expect_seq - 1} to {s['seq']}")
                    prev_ok = False
                expect_seq = s["seq"] + 1
                table = s["tbl"]
                if table not in SEALED_COLUMNS or table not in have_tables:
                    add("CHAIN_BREAK", table, s["row_id"], "seal names an unknown table")
                    prev_digest, prev_ok = s["digest"], False
                    continue
                sealed_ids[table].add(s["row_id"])
                row = conn.execute(SEAL_SELECT[table], (s["row_id"],)).fetchone()
                if row is None:
                    add("ROW_MISSING", table, s["row_id"], "a sealed row is gone")
                    prev_digest, prev_ok = s["digest"], False
                    continue
                if chain_digest(prev_digest, table, canonical_row(table, row)) != s["digest"]:
                    if prev_ok:
                        add("ROW_DIGEST_MISMATCH", table, s["row_id"], "row or seal differs from what was sealed")
                    else:
                        add("CHAIN_BREAK", table, s["row_id"], "link to the previous seal is broken")
                    prev_ok = False
                else:
                    prev_ok = True
                prev_digest = s["digest"]
        for table, pk in SEAL_PK.items():
            if table not in have_tables:
                continue
            for r in conn.execute(f"SELECT {pk} FROM {table}"):
                if r[0] not in sealed_ids[table]:
                    add("UNSEALED_ROW", table, r[0], "row has no seal")
        if {"claims", "dockets", "anchors", "checks"} <= have_tables:
            for r in conn.execute("SELECT c.claim_id FROM claims c LEFT JOIN dockets d ON d.claim_id = c.claim_id "
                                  "WHERE d.claim_id IS NULL"):
                add("INVARIANT_VIOLATION", "dockets", r[0], "claim has no docket row")
            for r in conn.execute("SELECT claim_id FROM dockets WHERE state = 'QUARANTINED' AND check_id IS NOT NULL"):
                add("INVARIANT_VIOLATION", "dockets", r[0], "QUARANTINED docket references a check")
            kinds = _sql_list(RESOLVABLE_KINDS)
            for r in conn.execute(f"SELECT DISTINCT k.claim_id FROM checks k WHERE NOT EXISTS (SELECT 1 FROM anchors a "
                                  f"WHERE a.claim_id = k.claim_id AND a.kind IN ({kinds}))"):
                add("INVARIANT_VIOLATION", "checks", r[0], "claim without a resolvable anchor has a check")
        if deep:
            for r in conn.execute("PRAGMA integrity_check"):
                if r[0] != "ok":
                    add("STORAGE", None, None, r[0])
            for r in conn.execute("PRAGMA foreign_key_check"):
                add("FOREIGN_KEY", r[0], str(r[1]), f"references missing {r[2]}")
            if {"claims", "anchors", "checks", "dockets"} <= have_tables:
                want = {r.claim_id: r for r in project_dockets(*_all_projection_inputs(conn))}
                have = {r.claim_id: r for r in current_dockets(conn)}
                for cid in sorted(set(want) | set(have)):
                    if want.get(cid) != have.get(cid):
                        add("DOCKET_DRIFT", "dockets", cid, f"stored {have.get(cid)} differs from projected {want.get(cid)}")
    finally:
        conn.execute("COMMIT")
    return IntegrityReport(not found, tuple(found))
