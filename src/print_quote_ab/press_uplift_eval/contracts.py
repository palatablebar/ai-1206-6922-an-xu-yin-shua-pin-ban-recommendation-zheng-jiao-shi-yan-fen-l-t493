"""Data contracts for shifted LogSumExp scoring and printing margin uplift evaluation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ArmMarginBucket:
    """Aggregated quotation acceptance and gross margin metrics for one arm."""

    arm_name: str
    quotes_count: int
    accepted_count: int
    total_margin_yuan: float

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ArmMarginBucket:
        """Build ArmMarginBucket from JSON dictionary."""
        return cls(
            arm_name=str(raw["arm_name"]),
            quotes_count=int(raw["quotes_count"]),
            accepted_count=int(raw["accepted_count"]),
            total_margin_yuan=float(raw.get("total_margin_yuan", 0.0)),
        )


@dataclass(frozen=True)
class LogSumExpOutput:
    """Numerically stabilized LogSumExp and softmax probability output."""

    log_sum_exp: float
    max_logit: float
    probabilities: tuple[float, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize LogSumExp output."""
        return {
            "log_sum_exp": self.log_sum_exp,
            "max_logit": self.max_logit,
            "probabilities": list(self.probabilities),
        }


@dataclass(frozen=True)
class UpliftEvaluationReport:
    """Gross margin and quote acceptance uplift report with zero/empty bucket guards."""

    control_arm: str
    treatment_arm: str
    control_rate: float
    treatment_rate: float
    absolute_rate_lift: float
    relative_rate_lift: float | None
    control_margin_per_quote: float
    treatment_margin_per_quote: float
    margin_per_quote_lift: float
    control_wilson_ci: tuple[float, float]
    treatment_wilson_ci: tuple[float, float]
    z_statistic: float
    p_value: float
    statistically_significant: bool
    logit_summary: LogSumExpOutput | None = None
    guard_codes: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize uplift report to dictionary."""
        return {
            "control_arm": self.control_arm,
            "treatment_arm": self.treatment_arm,
            "control_rate": round(self.control_rate, 6),
            "treatment_rate": round(self.treatment_rate, 6),
            "absolute_rate_lift": round(self.absolute_rate_lift, 6),
            "relative_rate_lift": round(self.relative_rate_lift, 6) if self.relative_rate_lift is not None else None,
            "control_margin_per_quote": round(self.control_margin_per_quote, 4),
            "treatment_margin_per_quote": round(self.treatment_margin_per_quote, 4),
            "margin_per_quote_lift": round(self.margin_per_quote_lift, 4),
            "control_wilson_ci": [round(self.control_wilson_ci[0], 6), round(self.control_wilson_ci[1], 6)],
            "treatment_wilson_ci": [round(self.treatment_wilson_ci[0], 6), round(self.treatment_wilson_ci[1], 6)],
            "z_statistic": round(self.z_statistic, 6),
            "p_value": self.p_value,
            "statistically_significant": self.statistically_significant,
            "logit_summary": self.logit_summary.to_dict() if self.logit_summary is not None else None,
            "guard_codes": list(self.guard_codes),
        }
