"""SHA-256 hash-chained audit ledger and atomic os.replace JSON exporter."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Any
import uuid

from print_quote_ab.sqlite_ledger import SqliteLedgerStore, canonical_json_bytes, utc_now_iso

from .contracts import (
    ChainVerificationResult,
    GENESIS_HASH,
    LedgerEntry,
    SnapshotExportReceipt,
)


class ImposeAbLedgerService:
    """Maintains tamper-evident SHA-256 hash chain for routing verdicts and breaker events."""

    def __init__(self, store: SqliteLedgerStore, initial_config_hash: str = "bootstrap-v1") -> None:
        self._store = store
        self._config_hash = initial_config_hash
        self._view_cache: dict[str, list[LedgerEntry]] = {}
        self._invalidation_count = 0

    @property
    def active_config_hash(self) -> str:
        """Current config_hash tracked by ledger view cache."""
        return self._config_hash

    @property
    def invalidation_count(self) -> int:
        """Number of cache invalidations received."""
        return self._invalidation_count

    @property
    def view_cache_size(self) -> int:
        """Number of cached view snapshots."""
        return len(self._view_cache)

    def invalidate_cache(self, new_config_hash: str) -> None:
        """Invalidate cached ledger views when active experiment policy changes."""
        self._view_cache.clear()
        self._config_hash = new_config_hash
        self._invalidation_count += 1

    @staticmethod
    def compute_entry_hash(
        seq_no: int,
        entry_id: str,
        entry_type: str,
        press_order_id: str,
        config_hash: str,
        prev_hash: str,
        payload: dict[str, Any],
        created_at_utc: str,
    ) -> str:
        """Compute deterministic SHA-256 digest binding link metadata and canonical payload."""
        material = {
            "seq_no": seq_no,
            "entry_id": entry_id,
            "entry_type": entry_type,
            "press_order_id": press_order_id,
            "config_hash": config_hash,
            "prev_hash": prev_hash,
            "payload": payload,
            "created_at_utc": created_at_utc,
        }
        return hashlib.sha256(canonical_json_bytes(material)).hexdigest()

    def append_entry(
        self,
        entry_type: str,
        press_order_id: str,
        payload: dict[str, Any],
        config_hash: str | None = None,
        entry_id: str | None = None,
    ) -> LedgerEntry:
        """Append a new hash-chained verdict or breaker receipt inside BEGIN IMMEDIATE."""
        with self._store.begin_immediate() as conn:
            return self.append_entry_in_tx(
                conn,
                entry_type=entry_type,
                press_order_id=press_order_id,
                payload=payload,
                config_hash=config_hash,
                entry_id=entry_id,
            )

    def append_entry_in_tx(
        self,
        conn: sqlite3.Connection,
        entry_type: str,
        press_order_id: str,
        payload: dict[str, Any],
        config_hash: str | None = None,
        entry_id: str | None = None,
    ) -> LedgerEntry:
        """Append a chain entry inside a caller-managed write transaction.

        The caller must already hold BEGIN IMMEDIATE on ``conn``; used by the quote
        router to book a voucher and its chain credential in one atomic commit.
        """
        effective_hash = config_hash or self._config_hash
        eid = entry_id or f"LED-{uuid.uuid4().hex[:12].upper()}"
        created = utc_now_iso()

        last_row = conn.execute(
            "SELECT seq_no, entry_hash FROM ab_verdict_chain ORDER BY seq_no DESC LIMIT 1"
        ).fetchone()
        next_seq = (int(last_row["seq_no"]) + 1) if last_row is not None else 1
        prev_hash = str(last_row["entry_hash"]) if last_row is not None else GENESIS_HASH
        entry_hash = self.compute_entry_hash(
            seq_no=next_seq,
            entry_id=eid,
            entry_type=entry_type,
            press_order_id=press_order_id,
            config_hash=effective_hash,
            prev_hash=prev_hash,
            payload=payload,
            created_at_utc=created,
        )
        payload_str = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        conn.execute(
            """
            INSERT INTO ab_verdict_chain (
                seq_no, entry_id, entry_type, press_order_id, config_hash,
                prev_hash, entry_hash, payload_json, created_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (next_seq, eid, entry_type, press_order_id, effective_hash, prev_hash, entry_hash, payload_str, created),
        )
        self._view_cache.clear()
        return LedgerEntry(
            seq_no=next_seq,
            entry_id=eid,
            entry_type=entry_type,
            press_order_id=press_order_id,
            config_hash=effective_hash,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
            payload=dict(payload),
            created_at_utc=created,
        )

    def list_entries(self, limit: int = 100) -> list[LedgerEntry]:
        """Fetch ledger entries using config_hash-scoped read-through view cache."""
        cache_key = f"{self._config_hash}:{limit}"
        if cache_key in self._view_cache:
            return list(self._view_cache[cache_key])
        with self._store.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM ab_verdict_chain ORDER BY seq_no ASC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        entries = [
            LedgerEntry(
                seq_no=int(r["seq_no"]),
                entry_id=str(r["entry_id"]),
                entry_type=str(r["entry_type"]),
                press_order_id=str(r["press_order_id"]),
                config_hash=str(r["config_hash"]),
                prev_hash=str(r["prev_hash"]),
                entry_hash=str(r["entry_hash"]),
                payload=json.loads(r["payload_json"]),
                created_at_utc=str(r["created_at_utc"]),
            )
            for r in rows
        ]
        self._view_cache[cache_key] = entries
        return list(entries)

    def verify_chain(self) -> ChainVerificationResult:
        """Recompute and verify every link in ab_verdict_chain from genesis."""
        with self._store.connection() as conn:
            rows = conn.execute("SELECT * FROM ab_verdict_chain ORDER BY seq_no ASC").fetchall()

        expected_prev = GENESIS_HASH
        head_hash = GENESIS_HASH
        for idx, row in enumerate(rows, start=1):
            seq_no = int(row["seq_no"])
            if seq_no != idx:
                return ChainVerificationResult(
                    valid=False,
                    checked_count=idx - 1,
                    head_hash=head_hash,
                    broken_seq_no=seq_no,
                    failure_reasons=("NON_CONTIGUOUS_SEQ_NO",),
                )
            if str(row["prev_hash"]) != expected_prev:
                return ChainVerificationResult(
                    valid=False,
                    checked_count=idx - 1,
                    head_hash=head_hash,
                    broken_seq_no=seq_no,
                    failure_reasons=("BROKEN_CHAIN_LINK",),
                )
            payload = json.loads(row["payload_json"])
            recomputed = self.compute_entry_hash(
                seq_no=seq_no,
                entry_id=str(row["entry_id"]),
                entry_type=str(row["entry_type"]),
                press_order_id=str(row["press_order_id"]),
                config_hash=str(row["config_hash"]),
                prev_hash=str(row["prev_hash"]),
                payload=payload,
                created_at_utc=str(row["created_at_utc"]),
            )
            if recomputed != str(row["entry_hash"]):
                return ChainVerificationResult(
                    valid=False,
                    checked_count=idx - 1,
                    head_hash=head_hash,
                    broken_seq_no=seq_no,
                    failure_reasons=("TAMPERED_ENTRY_HASH",),
                )
            expected_prev = recomputed
            head_hash = recomputed

        return ChainVerificationResult(
            valid=True,
            checked_count=len(rows),
            head_hash=head_hash,
            broken_seq_no=None,
            failure_reasons=(),
        )

    def export_snapshot_atomic(self, target_path: str | Path) -> SnapshotExportReceipt:
        """Write full ledger snapshot via same-directory temp file + fsync + os.replace."""
        dest = Path(target_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        entries = self.list_entries(limit=100_000)
        chain_check = self.verify_chain()

        snapshot_doc = {
            "exported_at_utc": utc_now_iso(),
            "config_hash": self._config_hash,
            "entry_count": len(entries),
            "chain_valid": chain_check.valid,
            "head_hash": chain_check.head_hash,
            "entries": [e.to_dict() for e in entries],
        }
        raw_bytes = json.dumps(snapshot_doc, ensure_ascii=False, indent=2).encode("utf-8")

        tmp_name: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=str(dest.parent),
                prefix=f".{dest.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_name = tmp_file.name
                tmp_file.write(raw_bytes)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_name, dest)
            tmp_name = None
        finally:
            if tmp_name and os.path.exists(tmp_name):
                os.unlink(tmp_name)

        return SnapshotExportReceipt(
            target_path=str(dest),
            entry_count=len(entries),
            head_hash=chain_check.head_hash,
            config_hash=self._config_hash,
            byte_size=len(raw_bytes),
            chain_valid=chain_check.valid,
        )
