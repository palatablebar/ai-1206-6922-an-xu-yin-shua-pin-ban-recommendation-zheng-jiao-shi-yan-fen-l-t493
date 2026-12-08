"""Data contracts for orthogonal imposition rule matrix and priority arbitration."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class PriorityTier:
    """Explicit arbitration precedence tiers (lower rank wins)."""

    EMERGENCY_STOP = "EMERGENCY_STOP"
    MUTEX_DOMAIN = "MUTEX_DOMAIN"
    ORTHO_LAYER = "ORTHO_LAYER"
    BASELINE_FALLBACK = "BASELINE_FALLBACK"


PRIORITY_TIER_RANK: dict[str, int] = {
    PriorityTier.EMERGENCY_STOP: 0,
    PriorityTier.MUTEX_DOMAIN: 1,
    PriorityTier.ORTHO_LAYER: 2,
    PriorityTier.BASELINE_FALLBACK: 3,
}


@dataclass(frozen=True)
class ImposeRuleSpec:
    """Single experiment or safety rule in the imposition routing matrix."""

    rule_id: str
    layer_id: str
    mutex_domain: str
    tier: str
    priority_boost: int
    bucket_start: int
    bucket_end: int
    start_utc: str
    end_utc: str
    strategy_code: str
    required_color_modes: tuple[str, ...] = ()
    min_gsm: int | None = None
    max_gsm: int | None = None
    enabled: bool = True

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ImposeRuleSpec:
        """Build ImposeRuleSpec from configuration dictionary."""
        return cls(
            rule_id=str(raw["rule_id"]),
            layer_id=str(raw["layer_id"]),
            mutex_domain=str(raw.get("mutex_domain", "DEFAULT")),
            tier=str(raw["tier"]),
            priority_boost=int(raw.get("priority_boost", 0)),
            bucket_start=int(raw.get("bucket_start", 0)),
            bucket_end=int(raw.get("bucket_end", 1000)),
            start_utc=str(raw["start_utc"]),
            end_utc=str(raw["end_utc"]),
            strategy_code=str(raw["strategy_code"]),
            required_color_modes=tuple(str(x) for x in raw.get("required_color_modes", ())),
            min_gsm=int(raw["min_gsm"]) if raw.get("min_gsm") is not None else None,
            max_gsm=int(raw["max_gsm"]) if raw.get("max_gsm") is not None else None,
            enabled=bool(raw.get("enabled", True)),
        )


@dataclass(frozen=True)
class WindowOverlapWarning:
    """Detected overlap between two active rules in the same layer and mutex domain."""

    layer_id: str
    mutex_domain: str
    rule_a: str
    rule_b: str
    overlap_start_epoch: float
    overlap_end_epoch: float
    bucket_overlap_start: int
    bucket_overlap_end: int
    diagnostic_code: str = "TIME_WINDOW_OVERLAP"

    def to_dict(self) -> dict[str, Any]:
        """Serialize overlap warning to dictionary."""
        return {
            "layer_id": self.layer_id,
            "mutex_domain": self.mutex_domain,
            "rule_a": self.rule_a,
            "rule_b": self.rule_b,
            "overlap_start_epoch": self.overlap_start_epoch,
            "overlap_end_epoch": self.overlap_end_epoch,
            "bucket_overlap_start": self.bucket_overlap_start,
            "bucket_overlap_end": self.bucket_overlap_end,
            "diagnostic_code": self.diagnostic_code,
        }


@dataclass(frozen=True)
class ArbitrationConflict:
    """Suppressed candidate rule recorded during deterministic conflict resolution."""

    suppressed_rule_id: str
    suppressed_tier: str
    suppressed_strategy: str
    winner_rule_id: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize conflict audit item to dictionary."""
        return {
            "suppressed_rule_id": self.suppressed_rule_id,
            "suppressed_tier": self.suppressed_tier,
            "suppressed_strategy": self.suppressed_strategy,
            "winner_rule_id": self.winner_rule_id,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ArbitrationDecision:
    """Final deterministic imposition rule selection and conflict audit output."""

    winner_rule_id: str
    winner_tier: str
    winner_layer_id: str
    strategy_code: str
    eval_epoch: float
    matched_rule_ids: tuple[str, ...]
    conflicts: tuple[ArbitrationConflict, ...] = ()
    overlap_warnings: tuple[WindowOverlapWarning, ...] = ()
    config_hash: str = ""
    fallback_used: bool = False
    diagnostics: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize decision to dictionary."""
        return {
            "winner_rule_id": self.winner_rule_id,
            "winner_tier": self.winner_tier,
            "winner_layer_id": self.winner_layer_id,
            "strategy_code": self.strategy_code,
            "eval_epoch": self.eval_epoch,
            "matched_rule_ids": list(self.matched_rule_ids),
            "conflicts": [c.to_dict() for c in self.conflicts],
            "overlap_warnings": [w.to_dict() for w in self.overlap_warnings],
            "config_hash": self.config_hash,
            "fallback_used": self.fallback_used,
            "diagnostics": list(self.diagnostics),
        }
