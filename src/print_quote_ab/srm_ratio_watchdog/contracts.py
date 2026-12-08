"""Data contracts for SRM chi-square traffic checks and Welford color-delta monitoring."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ArmTrafficObservation:
    """Observed vs expected traffic count for a single experiment arm."""

    arm_name: str
    observed_count: int
    expected_count: float
    expected_ratio: float
    relative_deviation: float

    def to_dict(self) -> dict[str, Any]:
        """Serialize arm traffic stats."""
        return {
            "arm_name": self.arm_name,
            "observed_count": self.observed_count,
            "expected_count": round(self.expected_count, 4),
            "expected_ratio": round(self.expected_ratio, 6),
            "relative_deviation": round(self.relative_deviation, 6),
        }


@dataclass(frozen=True)
class SrmCheckResult:
    """Pearson chi-square Sample Ratio Mismatch check outcome."""

    chi_square_stat: float
    degrees_of_freedom: int
    p_value: float
    alpha: float
    srm_detected: bool
    total_observed: int
    worst_arm: str
    arms: tuple[ArmTrafficObservation, ...]
    diagnostic_codes: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize SRM result to dictionary."""
        return {
            "chi_square_stat": round(self.chi_square_stat, 6),
            "degrees_of_freedom": self.degrees_of_freedom,
            "p_value": self.p_value,
            "alpha": self.alpha,
            "srm_detected": self.srm_detected,
            "total_observed": self.total_observed,
            "worst_arm": self.worst_arm,
            "arms": [a.to_dict() for a in self.arms],
            "diagnostic_codes": list(self.diagnostic_codes),
        }


@dataclass(frozen=True)
class WelfordAccumulatorState:
    """Immutable snapshot of a single-pass Welford mean/M2 accumulator."""

    count: int
    mean: float
    m2: float
    min_value: float | None
    max_value: float | None


@dataclass(frozen=True)
class DeltaEWelfordReport:
    """Numerically stable single-pass Welford monitor report for color delta-E / complaint series."""

    sample_count: int
    mean: float
    variance: float
    std_dev: float
    z_score: float
    baseline_mean: float
    zero_variance: bool
    diagnostic_codes: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize Welford monitor report."""
        return {
            "sample_count": self.sample_count,
            "mean": self.mean,
            "variance": self.variance,
            "std_dev": self.std_dev,
            "z_score": self.z_score,
            "baseline_mean": self.baseline_mean,
            "zero_variance": self.zero_variance,
            "diagnostic_codes": list(self.diagnostic_codes),
        }
