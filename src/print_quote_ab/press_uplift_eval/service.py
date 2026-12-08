"""Shifted LogSumExp / softmax stabilization and zero-safe uplift evaluation."""

from __future__ import annotations

import math
from typing import Any, Sequence

from .contracts import ArmMarginBucket, LogSumExpOutput, UpliftEvaluationReport


def shifted_logsumexp(logits: Sequence[float]) -> float:
    """Compute log(sum(exp(x_i))) safely by subtracting max(logits) first."""
    if not logits:
        raise ValueError("logits sequence must not be empty")
    values = [float(x) for x in logits]
    if any(math.isnan(x) for x in values):
        raise ValueError("logits must not contain NaN")
    max_val = max(values)
    if max_val == float("-inf"):
        return float("-inf")
    if max_val == float("inf"):
        return float("inf")
    shifted_sum = sum(math.exp(x - max_val) for x in values)
    return max_val + math.log(shifted_sum)


def shifted_softmax(logits: Sequence[float]) -> list[float]:
    """Compute numerically stable softmax probabilities without overflow or 0/0 underflow."""
    if not logits:
        raise ValueError("logits sequence must not be empty")
    values = [float(x) for x in logits]
    max_val = max(values)
    exps = [math.exp(x - max_val) for x in values]
    denom = sum(exps)
    if denom <= 0.0:
        uniform = 1.0 / len(values)
        return [uniform for _ in values]
    return [e / denom for e in exps]


def wilson_interval(successes: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """Compute Wilson score confidence interval with safe zero-sample handling."""
    if total <= 0:
        return (0.0, 0.0)
    clamped = max(0, min(successes, total))
    p_hat = clamped / total
    z2 = z * z
    denom = 1.0 + z2 / total
    center = (p_hat + z2 / (2.0 * total)) / denom
    half_width = (z * math.sqrt((p_hat * (1.0 - p_hat) + z2 / (4.0 * total)) / total)) / denom
    return (max(0.0, center - half_width), min(1.0, center + half_width))


class PressUpliftEvalService:
    """Evaluates quotation acceptance and gross margin uplift with numerical safeguards."""

    @staticmethod
    def stabilize_logits(logits: Sequence[float]) -> LogSumExpOutput:
        """Compute shifted LogSumExp and softmax probabilities for quote score logits."""
        lse = shifted_logsumexp(logits)
        probs = shifted_softmax(logits)
        return LogSumExpOutput(
            log_sum_exp=lse,
            max_logit=max(float(x) for x in logits),
            probabilities=tuple(probs),
        )

    @staticmethod
    def _validate_bucket(bucket: ArmMarginBucket) -> None:
        if bucket.quotes_count < 0 or bucket.accepted_count < 0:
            raise ValueError(f"negative counts in bucket {bucket.arm_name}")
        if bucket.accepted_count > bucket.quotes_count:
            raise ValueError(f"accepted_count exceeds quotes_count in bucket {bucket.arm_name}")

    def evaluate_uplift(
        self,
        control: ArmMarginBucket | dict[str, Any],
        treatment: ArmMarginBucket | dict[str, Any],
        model_logits: Sequence[float] | None = None,
        alpha: float = 0.05,
    ) -> UpliftEvaluationReport:
        """Compute uplift statistics with explicit empty-bucket and zero-conversion guards."""
        ctrl = control if isinstance(control, ArmMarginBucket) else ArmMarginBucket.from_dict(control)
        trt = treatment if isinstance(treatment, ArmMarginBucket) else ArmMarginBucket.from_dict(treatment)
        self._validate_bucket(ctrl)
        self._validate_bucket(trt)

        logit_summary = self.stabilize_logits(model_logits) if model_logits else None
        guards: list[str] = []

        if ctrl.quotes_count == 0 or trt.quotes_count == 0:
            guards.append("EMPTY_BUCKET")
            ctrl_rate = (ctrl.accepted_count / ctrl.quotes_count) if ctrl.quotes_count > 0 else 0.0
            trt_rate = (trt.accepted_count / trt.quotes_count) if trt.quotes_count > 0 else 0.0
            ctrl_mpq = (ctrl.total_margin_yuan / ctrl.quotes_count) if ctrl.quotes_count > 0 else 0.0
            trt_mpq = (trt.total_margin_yuan / trt.quotes_count) if trt.quotes_count > 0 else 0.0
            return UpliftEvaluationReport(
                control_arm=ctrl.arm_name,
                treatment_arm=trt.arm_name,
                control_rate=ctrl_rate,
                treatment_rate=trt_rate,
                absolute_rate_lift=trt_rate - ctrl_rate,
                relative_rate_lift=None,
                control_margin_per_quote=ctrl_mpq,
                treatment_margin_per_quote=trt_mpq,
                margin_per_quote_lift=trt_mpq - ctrl_mpq,
                control_wilson_ci=wilson_interval(ctrl.accepted_count, ctrl.quotes_count),
                treatment_wilson_ci=wilson_interval(trt.accepted_count, trt.quotes_count),
                z_statistic=0.0,
                p_value=1.0,
                statistically_significant=False,
                logit_summary=logit_summary,
                guard_codes=tuple(guards),
            )

        ctrl_rate = ctrl.accepted_count / ctrl.quotes_count
        trt_rate = trt.accepted_count / trt.quotes_count
        abs_lift = trt_rate - ctrl_rate
        ctrl_mpq = ctrl.total_margin_yuan / ctrl.quotes_count
        trt_mpq = trt.total_margin_yuan / trt.quotes_count
        mpq_lift = trt_mpq - ctrl_mpq

        if ctrl.accepted_count == 0:
            guards.append("ZERO_CONVERSION_CONTROL")
            rel_lift: float | None = None
        else:
            rel_lift = abs_lift / ctrl_rate

        pooled_rate = (ctrl.accepted_count + trt.accepted_count) / (ctrl.quotes_count + trt.quotes_count)
        se_sq = pooled_rate * (1.0 - pooled_rate) * (1.0 / ctrl.quotes_count + 1.0 / trt.quotes_count)

        if se_sq <= 1e-15:
            guards.append("DEGENERATE_ZERO_VARIANCE_UPLIFT")
            z_stat = 0.0
            p_val = 1.0
        else:
            z_stat = abs_lift / math.sqrt(se_sq)
            p_val = min(1.0, max(0.0, math.erfc(abs(z_stat) / math.sqrt(2.0))))

        if not guards:
            guards.append("UPLIFT_EVAL_OK")

        return UpliftEvaluationReport(
            control_arm=ctrl.arm_name,
            treatment_arm=trt.arm_name,
            control_rate=ctrl_rate,
            treatment_rate=trt_rate,
            absolute_rate_lift=abs_lift,
            relative_rate_lift=rel_lift,
            control_margin_per_quote=ctrl_mpq,
            treatment_margin_per_quote=trt_mpq,
            margin_per_quote_lift=mpq_lift,
            control_wilson_ci=wilson_interval(ctrl.accepted_count, ctrl.quotes_count),
            treatment_wilson_ci=wilson_interval(trt.accepted_count, trt.quotes_count),
            z_statistic=z_stat,
            p_value=p_val,
            statistically_significant=(p_val < alpha and "DEGENERATE_ZERO_VARIANCE_UPLIFT" not in guards),
            logit_summary=logit_summary,
            guard_codes=tuple(guards),
        )
