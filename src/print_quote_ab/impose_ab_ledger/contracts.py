"""Data contracts for tamper-evident SHA-256 hash-chained A/B verdict ledger."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


GENESIS_HASH = "0" * 64


@dataclass(frozen=True)
class LedgerEntry:
    """Single immutable verdict or circuit-breaker credential in the hash chain."""

    seq_no: int
    entry_id: str
    entry_type: str
    press_order_id: str
    config_hash: str
    prev_hash: str
    entry_hash: str
    payload: dict[str, Any]
    created_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize ledger entry to dictionary."""
        return {
            "seq_no": self.seq_no,
            "entry_id": self.entry_id,
            "entry_type": self.entry_type,
            "press_order_id": self.press_order_id,
            "config_hash": self.config_hash,
            "prev_hash": self.prev_hash,
            "entry_hash": self.entry_hash,
            "payload": dict(self.payload),
            "created_at_utc": self.created_at_utc,
        }


@dataclass(frozen=True)
class ChainVerificationResult:
    """Result of full SHA-256 hash-chain integrity verification."""

    valid: bool
    checked_count: int
    head_hash: str
    broken_seq_no: int | None = None
    failure_reasons: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize verification result."""
        return {
            "valid": self.valid,
            "checked_count": self.checked_count,
            "head_hash": self.head_hash,
            "broken_seq_no": self.broken_seq_no,
            "failure_reasons": list(self.failure_reasons),
        }


@dataclass(frozen=True)
class SnapshotExportReceipt:
    """Metadata receipt returned after atomic os.replace JSON snapshot export."""

    target_path: str
    entry_count: int
    head_hash: str
    config_hash: str
    byte_size: int
    chain_valid: bool

    def to_dict(self) -> dict[str, Any]:
        """Serialize export receipt."""
        return {
            "target_path": self.target_path,
            "entry_count": self.entry_count,
            "head_hash": self.head_hash,
            "config_hash": self.config_hash,
            "byte_size": self.byte_size,
            "chain_valid": self.chain_valid,
        }
