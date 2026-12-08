"""SQLite WAL persistence store for experiment revisions, breaker state, and hash-chained ledger."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any, Iterator


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted with trailing Z."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical_json_bytes(payload: Any) -> bytes:
    """Serialize payload deterministically to UTF-8 JSON bytes."""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def compute_config_digest(version: int, policy_payload: dict[str, Any]) -> str:
    """Compute canonical SHA-256 config digest for a policy revision."""
    envelope = {"version": version, "policy": policy_payload}
    return hashlib.sha256(canonical_json_bytes(envelope)).hexdigest()


@dataclass(frozen=True)
class StoredRevisionRow:
    """Snapshot row from exp_revisions."""

    version: int
    config_hash: str
    status: str
    operator: str
    note: str
    policy_payload: dict[str, Any]
    updated_at_utc: str


class SqliteLedgerStore:
    """Thread-safe SQLite WAL backend supporting BEGIN IMMEDIATE transactions."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._raw_path = str(db_path)
        self._is_memory = self._raw_path == ":memory:" or self._raw_path.startswith("file::memory:")
        self._lock = threading.RLock()
        if not self._is_memory:
            Path(self._raw_path).parent.mkdir(parents=True, exist_ok=True)
        self._shared_conn: sqlite3.Connection | None = None
        if self._is_memory:
            self._shared_conn = self._open_raw_connection()
        self.initialize_schema()

    def _open_raw_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self._raw_path,
            timeout=10.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        if not self._is_memory:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        """Yield a SQLite connection guarded by an instance lock."""
        with self._lock:
            if self._shared_conn is not None:
                yield self._shared_conn
                return
            conn = self._open_raw_connection()
            try:
                yield conn
            finally:
                conn.close()

    @contextmanager
    def begin_immediate(self) -> Iterator[sqlite3.Connection]:
        """Enter a SQLite BEGIN IMMEDIATE write transaction and commit or rollback cleanly."""
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            else:
                if conn.in_transaction:
                    conn.execute("COMMIT")

    def initialize_schema(self) -> None:
        """Create tables and indexes idempotently if absent."""
        with self.begin_immediate() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS exp_revisions (
                    version INTEGER PRIMARY KEY,
                    config_hash TEXT NOT NULL,
                    status TEXT NOT NULL,
                    operator TEXT NOT NULL,
                    note TEXT NOT NULL,
                    policy_json TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS exp_active_pointer (
                    slot_id INTEGER PRIMARY KEY CHECK (slot_id = 1),
                    active_version INTEGER NOT NULL,
                    config_hash TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    FOREIGN KEY (active_version) REFERENCES exp_revisions(version)
                );

                CREATE TABLE IF NOT EXISTS exp_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    version INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    reason_code TEXT NOT NULL,
                    operator TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    detail_json TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS breaker_states (
                    experiment_id TEXT NOT NULL,
                    layer_id TEXT NOT NULL,
                    state TEXT NOT NULL,
                    consecutive_healthy INTEGER NOT NULL DEFAULT 0,
                    last_reason TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    PRIMARY KEY (experiment_id, layer_id)
                );

                CREATE TABLE IF NOT EXISTS ab_verdict_chain (
                    seq_no INTEGER PRIMARY KEY AUTOINCREMENT,
                    entry_id TEXT NOT NULL UNIQUE,
                    entry_type TEXT NOT NULL,
                    press_order_id TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    prev_hash TEXT NOT NULL,
                    entry_hash TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS quote_vouchers (
                    voucher_seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    voucher_id TEXT NOT NULL UNIQUE,
                    tenant_id TEXT NOT NULL,
                    press_order_id TEXT NOT NULL,
                    config_version INTEGER NOT NULL,
                    config_hash TEXT NOT NULL,
                    cluster_id TEXT NOT NULL,
                    assignment_scope TEXT NOT NULL,
                    group_id INTEGER NOT NULL,
                    group_count INTEGER NOT NULL,
                    strategy_code TEXT NOT NULL,
                    rule_id TEXT NOT NULL,
                    ledger_seq_no INTEGER,
                    receipt_json TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL,
                    UNIQUE (tenant_id, press_order_id, config_version)
                );
                """
            )

    def ensure_initial_revision(
        self,
        policy_payload: dict[str, Any],
        operator: str = "bootstrap",
        note: str = "initial policy seed",
    ) -> StoredRevisionRow:
        """Seed revision 1 if exp_active_pointer is empty, or return current active revision."""
        with self.begin_immediate() as conn:
            ptr = conn.execute("SELECT active_version FROM exp_active_pointer WHERE slot_id = 1").fetchone()
            if ptr is None:
                version = 1
                digest = compute_config_digest(version, policy_payload)
                now = utc_now_iso()
                conn.execute(
                    """
                    INSERT INTO exp_revisions (version, config_hash, status, operator, note, policy_json, updated_at_utc)
                    VALUES (?, ?, 'ACTIVE', ?, ?, ?, ?)
                    """,
                    (version, digest, operator, note, json.dumps(policy_payload, ensure_ascii=False, sort_keys=True), now),
                )
                conn.execute(
                    """
                    INSERT INTO exp_active_pointer (slot_id, active_version, config_hash, updated_at_utc)
                    VALUES (1, ?, ?, ?)
                    """,
                    (version, digest, now),
                )
                conn.execute(
                    """
                    INSERT INTO exp_events (version, event_type, reason_code, operator, config_hash, detail_json, created_at_utc)
                    VALUES (?, 'SEED', 'BOOTSTRAP_INIT', ?, ?, ?, ?)
                    """,
                    (version, operator, digest, json.dumps({"note": note}, ensure_ascii=False), now),
                )
                return StoredRevisionRow(
                    version=version,
                    config_hash=digest,
                    status="ACTIVE",
                    operator=operator,
                    note=note,
                    policy_payload=dict(policy_payload),
                    updated_at_utc=now,
                )
            row = conn.execute(
                "SELECT * FROM exp_revisions WHERE version = ?",
                (int(ptr["active_version"]),),
            ).fetchone()
            return StoredRevisionRow(
                version=int(row["version"]),
                config_hash=str(row["config_hash"]),
                status=str(row["status"]),
                operator=str(row["operator"]),
                note=str(row["note"]),
                policy_payload=json.loads(row["policy_json"]),
                updated_at_utc=str(row["updated_at_utc"]),
            )

    def get_active_revision(self) -> StoredRevisionRow | None:
        """Fetch currently active policy revision."""
        with self.connection() as conn:
            row = conn.execute(
                """
                SELECT r.*
                FROM exp_active_pointer p
                JOIN exp_revisions r ON p.active_version = r.version
                WHERE p.slot_id = 1
                """
            ).fetchone()
            if row is None:
                return None
            return StoredRevisionRow(
                version=int(row["version"]),
                config_hash=str(row["config_hash"]),
                status=str(row["status"]),
                operator=str(row["operator"]),
                note=str(row["note"]),
                policy_payload=json.loads(row["policy_json"]),
                updated_at_utc=str(row["updated_at_utc"]),
            )

    def list_events(self, limit: int = 50) -> list[dict[str, Any]]:
        """List recent revision and rollback audit events."""
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM exp_events ORDER BY event_id DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            return [
                {
                    "event_id": int(r["event_id"]),
                    "version": int(r["version"]),
                    "event_type": str(r["event_type"]),
                    "reason_code": str(r["reason_code"]),
                    "operator": str(r["operator"]),
                    "config_hash": str(r["config_hash"]),
                    "detail": json.loads(r["detail_json"]),
                    "created_at_utc": str(r["created_at_utc"]),
                }
                for r in rows
            ]
