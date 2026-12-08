"""Data contracts for SQLite WAL optimistic-lock experiment registry."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class StaleRevisionError(RuntimeError):
    """Raised when a policy update or rollback supplies an outdated expected_version."""

    def __init__(self, expected_version: int, actual_version: int) -> None:
        super().__init__(
            f"stale revision conflict: expected version {expected_version}, active version is {actual_version}"
        )
        self.expected_version = expected_version
        self.actual_version = actual_version


class InvalidPolicyError(ValueError):
    """Raised when an experiment policy payload fails structural validation."""


@dataclass(frozen=True)
class ExperimentRevision:
    """Immutable snapshot of a stored experiment policy revision."""

    version: int
    config_hash: str
    status: str
    operator: str
    note: str
    policy_payload: dict[str, Any]
    updated_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize revision to dictionary."""
        return {
            "version": self.version,
            "config_hash": self.config_hash,
            "status": self.status,
            "operator": self.operator,
            "note": self.note,
            "policy_payload": dict(self.policy_payload),
            "updated_at_utc": self.updated_at_utc,
        }


@dataclass(frozen=True)
class RolloutCommand:
    """Command to publish a new experiment policy revision."""

    expected_version: int
    policy_payload: dict[str, Any]
    operator: str = "release_engineer"
    note: str = "scheduled rollout"


@dataclass(frozen=True)
class RollbackCommand:
    """Command to atomically roll back an active experiment to safe fallback."""

    expected_version: int
    reason_code: str
    experiment_id: str
    layer_id: str
    fallback_strategy: str = "BASELINE_SAFE_IMPOSITION"
    operator: str = "color_fault_breaker"


@dataclass(frozen=True)
class BroadcastReceipt:
    """Confirmation of downstream cache invalidation after revision change."""

    version: int
    new_config_hash: str
    invalidated_modules: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize broadcast receipt."""
        return {
            "version": self.version,
            "new_config_hash": self.new_config_hash,
            "invalidated_modules": list(self.invalidated_modules),
        }
