"""Data contracts for automatic color-complaint and cut-waste circuit breaker."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class BreakerState:
    """Finite state machine states for experiment layer protection."""

    ARMED_ACTIVE = "ARMED_ACTIVE"
    TRIPPED_ROLLED_BACK = "TRIPPED_ROLLED_BACK"
    COOLDOWN_HOLD = "COOLDOWN_HOLD"


@dataclass(frozen=True)
class BreakerThresholdPolicy:
    """Threshold configuration governing automatic experiment rollback."""

    max_avg_delta_e: float = 2.4
    max_p95_delta_e: float = 3.8
    critical_delta_e_ceiling: float = 5.2
    max_color_complaint_rate: float = 0.032
    max_cut_waste_rate: float = 0.045
    min_sample_size: int = 30
    cooldown_windows: int = 2
    auto_trip_on_srm: bool = True
    fallback_strategy: str = "BASELINE_SAFE_IMPOSITION"

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BreakerThresholdPolicy:
        """Build threshold policy from config dictionary."""
        return cls(
            max_avg_delta_e=float(raw.get("max_avg_delta_e", 2.4)),
            max_p95_delta_e=float(raw.get("max_p95_delta_e", 3.8)),
            critical_delta_e_ceiling=float(raw.get("critical_delta_e_ceiling", 5.2)),
            max_color_complaint_rate=float(raw.get("max_color_complaint_rate", 0.032)),
            max_cut_waste_rate=float(raw.get("max_cut_waste_rate", 0.045)),
            min_sample_size=int(raw.get("min_sample_size", 30)),
            cooldown_windows=max(1, int(raw.get("cooldown_windows", 2))),
            auto_trip_on_srm=bool(raw.get("auto_trip_on_srm", True)),
            fallback_strategy=str(raw.get("fallback_strategy", "BASELINE_SAFE_IMPOSITION")),
        )


@dataclass(frozen=True)
class ColorTelemetrySnapshot:
    """Aggregated quality telemetry for one printing imposition experiment window."""

    experiment_id: str
    layer_id: str
    avg_delta_e: float
    p95_delta_e: float
    color_complaint_rate: float
    cut_waste_rate: float
    sample_size: int
    srm_skewed: bool = False

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ColorTelemetrySnapshot:
        """Construct snapshot from incoming JSON payload."""
        return cls(
            experiment_id=str(raw["experiment_id"]),
            layer_id=str(raw["layer_id"]),
            avg_delta_e=float(raw["avg_delta_e"]),
            p95_delta_e=float(raw["p95_delta_e"]),
            color_complaint_rate=float(raw["color_complaint_rate"]),
            cut_waste_rate=float(raw["cut_waste_rate"]),
            sample_size=int(raw["sample_size"]),
            srm_skewed=bool(raw.get("srm_skewed", False)),
        )


@dataclass(frozen=True)
class BreakerEvaluationResult:
    """Circuit breaker evaluation verdict and state transition record."""

    experiment_id: str
    layer_id: str
    previous_state: str
    new_state: str
    tripped: bool
    rollback_required: bool
    target_fallback_strategy: str
    consecutive_healthy_windows: int
    trigger_reasons: tuple[str, ...] = field(default_factory=tuple)
    config_hash: str = ""
    severity_score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """Serialize breaker evaluation verdict."""
        return {
            "experiment_id": self.experiment_id,
            "layer_id": self.layer_id,
            "previous_state": self.previous_state,
            "new_state": self.new_state,
            "tripped": self.tripped,
            "rollback_required": self.rollback_required,
            "target_fallback_strategy": self.target_fallback_strategy,
            "consecutive_healthy_windows": self.consecutive_healthy_windows,
            "trigger_reasons": list(self.trigger_reasons),
            "config_hash": self.config_hash,
            "severity_score": round(self.severity_score, 4),
        }
