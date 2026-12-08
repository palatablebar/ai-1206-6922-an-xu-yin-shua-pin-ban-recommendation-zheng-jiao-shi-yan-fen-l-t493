"""Pearson chi-square SRM detection and single-pass Welford variance monitor."""

from __future__ import annotations

import math
from typing import Sequence

from .contracts import (
    ArmTrafficObservation,
    DeltaEWelfordReport,
    SrmCheckResult,
    WelfordAccumulatorState,
)


def _reg_gamma_series(a: float, x: float, max_iter: int = 200, eps: float = 1e-14) -> float:
    """Compute regularized lower incomplete gamma P(a, x) via power series."""
    if x <= 0.0:
        return 0.0
    ap = a
    term = 1.0 / a
    total = term
    for _ in range(max_iter):
        ap += 1.0
        term *= x / ap
        total += term
        if abs(term) < abs(total) * eps:
            break
    log_prefactor = -x + a * math.log(x) - math.lgamma(a)
    return min(1.0, max(0.0, total * math.exp(log_prefactor)))


def _reg_gamma_cf(a: float, x: float, max_iter: int = 200, eps: float = 1e-14) -> float:
    """Compute regularized upper incomplete gamma Q(a, x) via modified Lentz continued fraction."""
    tiny = 1e-300
    b = x + 1.0 - a
    c = 1.0 / tiny
    d = 1.0 / max(abs(b), tiny)
    if b < 0:
        d = -d
    h = d
    for i in range(1, max_iter + 1):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < tiny:
            d = tiny
        c = b + an / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    log_prefactor = -x + a * math.log(x) - math.lgamma(a)
    return min(1.0, max(0.0, math.exp(log_prefactor) * h))


def chi_square_upper_tail_p(chi_sq: float, df: int) -> float:
    """Compute upper-tail p-value P(X >= chi_sq) for chi-square distribution."""
    if df <= 0:
        raise ValueError("degrees of freedom must be positive")
    if chi_sq <= 0.0:
        return 1.0
    if df == 1:
        return min(1.0, max(0.0, math.erfc(math.sqrt(chi_sq * 0.5))))
    a = 0.5 * df
    x = 0.5 * chi_sq
    if x < a + 1.0:
        return min(1.0, max(0.0, 1.0 - _reg_gamma_series(a, x)))
    return min(1.0, max(0.0, _reg_gamma_cf(a, x)))


class WelfordSeriesTracker:
    """Single-pass Welford online mean and variance accumulator."""

    def __init__(self) -> None:
        self._count = 0
        self._mean = 0.0
        self._m2 = 0.0
        self._min_val: float | None = None
        self._max_val: float | None = None

    def update(self, value: float) -> None:
        """Update running statistics with one observation."""
        x = float(value)
        if not math.isfinite(x):
            raise ValueError("Welford input value must be finite")
        self._count += 1
        delta = x - self._mean
        self._mean += delta / self._count
        delta2 = x - self._mean
        self._m2 += delta * delta2
        self._min_val = x if self._min_val is None else min(self._min_val, x)
        self._max_val = x if self._max_val is None else max(self._max_val, x)

    def extend(self, values: Sequence[float]) -> None:
        """Update running statistics across a sequence."""
        for item in values:
            self.update(item)

    def sample_variance(self, ddof: int = 1) -> float:
        """Compute non-negative sample or population variance."""
        if self._count <= ddof:
            return 0.0
        return max(0.0, self._m2 / (self._count - ddof))

    def snapshot(self) -> WelfordAccumulatorState:
        """Return immutable accumulator snapshot."""
        return WelfordAccumulatorState(
            count=self._count,
            mean=self._mean,
            m2=self._m2,
            min_value=self._min_val,
            max_value=self._max_val,
        )


class SrmRatioWatchdogService:
    """Monitors A/B split balance via Pearson chi-square and delta-E stability via Welford."""

    @staticmethod
    def check_srm(
        observed_counts: dict[str, int],
        expected_ratios: dict[str, float],
        alpha: float = 0.001,
    ) -> SrmCheckResult:
        """Run Pearson chi-square goodness-of-fit test on observed vs expected split counts."""
        if not observed_counts or not expected_ratios:
            raise ValueError("observed_counts and expected_ratios must be non-empty")
        if set(observed_counts.keys()) != set(expected_ratios.keys()):
            raise ValueError("observed_counts and expected_ratios keys must match")
        if len(observed_counts) < 2:
            raise ValueError("SRM check requires at least two arms")
        if not (0.0 < alpha < 1.0):
            raise ValueError("alpha must be in (0, 1)")

        total = 0
        for arm, cnt in observed_counts.items():
            if cnt < 0:
                raise ValueError(f"negative count for arm {arm}")
            total += int(cnt)

        ratio_sum = sum(float(v) for v in expected_ratios.values())
        if ratio_sum <= 0.0 or any(float(v) <= 0.0 for v in expected_ratios.values()):
            raise ValueError("all expected ratios must be strictly positive")

        if total == 0:
            arms = tuple(
                ArmTrafficObservation(
                    arm_name=arm,
                    observed_count=0,
                    expected_count=0.0,
                    expected_ratio=float(expected_ratios[arm]) / ratio_sum,
                    relative_deviation=0.0,
                )
                for arm in sorted(observed_counts)
            )
            return SrmCheckResult(
                chi_square_stat=0.0,
                degrees_of_freedom=len(observed_counts) - 1,
                p_value=1.0,
                alpha=alpha,
                srm_detected=False,
                total_observed=0,
                worst_arm=arms[0].arm_name,
                arms=arms,
                diagnostic_codes=("EMPTY_TRAFFIC_WINDOW",),
            )

        chi_sq = 0.0
        arms_list: list[ArmTrafficObservation] = []
        worst_arm = ""
        worst_dev = -1.0

        for arm in sorted(observed_counts):
            obs = int(observed_counts[arm])
            norm_ratio = float(expected_ratios[arm]) / ratio_sum
            exp_cnt = total * norm_ratio
            chi_sq += ((obs - exp_cnt) ** 2) / exp_cnt
            rel_dev = (obs - exp_cnt) / exp_cnt
            arms_list.append(
                ArmTrafficObservation(
                    arm_name=arm,
                    observed_count=obs,
                    expected_count=exp_cnt,
                    expected_ratio=norm_ratio,
                    relative_deviation=rel_dev,
                )
            )
            if abs(rel_dev) > worst_dev:
                worst_dev = abs(rel_dev)
                worst_arm = arm

        df = len(observed_counts) - 1
        p_val = chi_square_upper_tail_p(chi_sq, df)
        skewed = p_val < alpha
        codes = ("SRM_DETECTED",) if skewed else ("SRM_HEALTHY",)
        return SrmCheckResult(
            chi_square_stat=chi_sq,
            degrees_of_freedom=df,
            p_value=p_val,
            alpha=alpha,
            srm_detected=skewed,
            total_observed=total,
            worst_arm=worst_arm,
            arms=tuple(arms_list),
            diagnostic_codes=codes,
        )

    @staticmethod
    def monitor_delta_e_series(
        series: Sequence[float],
        baseline_mean: float = 0.0,
        eps: float = 1e-12,
    ) -> DeltaEWelfordReport:
        """Compute Welford mean, variance, and z-score safely for shifted/constant delta-E series."""
        if not series:
            return DeltaEWelfordReport(
                sample_count=0,
                mean=0.0,
                variance=0.0,
                std_dev=0.0,
                z_score=0.0,
                baseline_mean=float(baseline_mean),
                zero_variance=True,
                diagnostic_codes=("EMPTY_SERIES",),
            )

        tracker = WelfordSeriesTracker()
        tracker.extend(series)
        snap = tracker.snapshot()
        if snap.count == 1:
            return DeltaEWelfordReport(
                sample_count=1,
                mean=snap.mean,
                variance=0.0,
                std_dev=0.0,
                z_score=0.0,
                baseline_mean=float(baseline_mean),
                zero_variance=True,
                diagnostic_codes=("SINGLE_SAMPLE_SERIES", "ZERO_VARIANCE_BUCKET"),
            )

        variance = tracker.sample_variance(ddof=1)
        if variance <= eps:
            return DeltaEWelfordReport(
                sample_count=snap.count,
                mean=snap.mean,
                variance=0.0,
                std_dev=0.0,
                z_score=0.0,
                baseline_mean=float(baseline_mean),
                zero_variance=True,
                diagnostic_codes=("ZERO_VARIANCE_BUCKET",),
            )

        std_dev = math.sqrt(variance + eps)
        se = std_dev / math.sqrt(snap.count)
        z_score = (snap.mean - float(baseline_mean)) / max(se, eps)
        return DeltaEWelfordReport(
            sample_count=snap.count,
            mean=snap.mean,
            variance=variance,
            std_dev=std_dev,
            z_score=z_score,
            baseline_mean=float(baseline_mean),
            zero_variance=False,
            diagnostic_codes=("WELFORD_SERIES_OK",),
        )
