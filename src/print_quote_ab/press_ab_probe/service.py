"""Temperature scaling, ECE calibration, and Helmholtz free-energy OOD rejection."""

from __future__ import annotations

import math
from typing import Sequence

from .contracts import (
    CONTAMINATION_PREFIXES,
    CalibrationBinStats,
    EceCalibrationReport,
    OodProbeResult,
    PressProbeInput,
    ProbePolicyConfig,
)


class PressAbProbeService:
    """Guards experiment allocation against OOD press orders and contaminated traffic."""

    def __init__(self, policy: ProbePolicyConfig | None = None) -> None:
        self._policy = policy or ProbePolicyConfig()

    @staticmethod
    def temperature_scale_probs(logits: Sequence[float], temperature: float) -> list[float]:
        """Compute numerically stable temperature-scaled softmax probabilities."""
        if not logits:
            raise ValueError("logits must not be empty")
        if temperature <= 0.0:
            raise ValueError("temperature must be positive")
        scaled = [float(z) / temperature for z in logits]
        if any(math.isnan(x) or math.isinf(x) for x in scaled):
            raise ValueError("logits must be finite")
        max_s = max(scaled)
        exps = [math.exp(x - max_s) for x in scaled]
        denom = sum(exps)
        return [e / denom for e in exps]

    @staticmethod
    def helmholtz_free_energy(logits: Sequence[float], temperature: float = 1.0) -> float:
        """Compute Helmholtz free energy E(x; T) = -T * logsumexp(z / T)."""
        if not logits:
            raise ValueError("logits must not be empty")
        if temperature <= 0.0:
            raise ValueError("temperature must be positive")
        scaled = [float(z) / temperature for z in logits]
        if any(math.isnan(x) or math.isinf(x) for x in scaled):
            raise ValueError("logits must be finite")
        max_s = max(scaled)
        lse = max_s + math.log(sum(math.exp(x - max_s) for x in scaled))
        return -temperature * lse

    def compute_ece(
        self,
        logits_batch: Sequence[Sequence[float]],
        labels: Sequence[int],
        temperature: float | None = None,
        num_bins: int = 10,
    ) -> EceCalibrationReport:
        """Compute Expected Calibration Error after temperature scaling."""
        if len(logits_batch) != len(labels):
            raise ValueError("logits_batch and labels length mismatch")
        if num_bins <= 0:
            raise ValueError("num_bins must be positive")
        temp = temperature if temperature is not None else self._policy.temperature
        if not logits_batch:
            return EceCalibrationReport(temperature=temp, sample_count=0, ece_score=0.0, bins=())

        bucket_confs: list[list[float]] = [[] for _ in range(num_bins)]
        bucket_accs: list[list[int]] = [[] for _ in range(num_bins)]

        for logits, true_idx in zip(logits_batch, labels):
            probs = self.temperature_scale_probs(logits, temp)
            pred_idx = max(range(len(probs)), key=lambda i: probs[i])
            conf = probs[pred_idx]
            correct = 1 if pred_idx == int(true_idx) else 0
            bin_idx = min(num_bins - 1, int(conf * num_bins))
            bucket_confs[bin_idx].append(conf)
            bucket_accs[bin_idx].append(correct)

        total = len(logits_batch)
        ece = 0.0
        stats: list[CalibrationBinStats] = []
        for idx in range(num_bins):
            lo = idx / num_bins
            hi = (idx + 1) / num_bins
            cnt = len(bucket_confs[idx])
            if cnt == 0:
                stats.append(CalibrationBinStats(idx, lo, hi, 0, 0.0, 0.0, 0.0))
                continue
            avg_c = sum(bucket_confs[idx]) / cnt
            avg_a = sum(bucket_accs[idx]) / cnt
            gap = abs(avg_a - avg_c)
            ece += (cnt / total) * gap
            stats.append(CalibrationBinStats(idx, lo, hi, cnt, avg_c, avg_a, gap))

        return EceCalibrationReport(
            temperature=temp,
            sample_count=total,
            ece_score=ece,
            bins=tuple(stats),
        )

    def evaluate_probe(
        self,
        probe: PressProbeInput,
        policy_override: ProbePolicyConfig | None = None,
    ) -> OodProbeResult:
        """Evaluate domain whitelist, bucket contamination, and Helmholtz free-energy OOD."""
        cfg = policy_override or self._policy
        reasons: list[str] = []
        contaminated = False

        tenant_lower = probe.shop_tenant_id.strip().lower()
        tag_lower = probe.contamination_tag.strip().lower()
        if any(tenant_lower.startswith(p) for p in CONTAMINATION_PREFIXES) or any(
            p in tag_lower for p in CONTAMINATION_PREFIXES
        ):
            contaminated = True
            reasons.append("CONTAMINATED_BUCKET_TAG")

        if probe.substrate_type not in cfg.allowed_substrates:
            reasons.append("UNKNOWN_SUBSTRATE")
        if probe.color_mode not in cfg.allowed_color_modes:
            reasons.append("UNSUPPORTED_COLOR_MODE")
        if probe.sheet_format not in cfg.allowed_sheet_formats:
            reasons.append("UNSUPPORTED_SHEET_FORMAT")
        if not (cfg.min_gsm <= probe.paper_gsm <= cfg.max_gsm):
            reasons.append("OUT_OF_RANGE_GSM")
        if not (1 <= probe.run_copies <= cfg.max_copies):
            reasons.append("OUT_OF_RANGE_COPIES")

        if not probe.quote_logits:
            reasons.append("MISSING_QUOTE_LOGITS")
            return OodProbeResult(
                press_order_id=probe.press_order_id,
                ood_rejected=True,
                contaminated=contaminated,
                helmholtz_free_energy=0.0,
                free_energy_threshold=cfg.free_energy_threshold,
                calibrated_probabilities=(),
                max_calibrated_confidence=0.0,
                fallback_action="ROUTE_TO_MANUAL_PREPRESS_QUOTE",
                reason_codes=tuple(sorted(set(reasons))),
            )

        probs = self.temperature_scale_probs(probe.quote_logits, cfg.temperature)
        free_energy = self.helmholtz_free_energy(probe.quote_logits, cfg.temperature)
        if free_energy > cfg.free_energy_threshold:
            reasons.append("FREE_ENERGY_OOD")

        rejected = len(reasons) > 0
        if rejected:
            reasons.append("OOD_REJECTED")
            fallback = "ROUTE_TO_MANUAL_PREPRESS_QUOTE"
        else:
            reasons.append("IN_DISTRIBUTION_OK")
            fallback = "ELIGIBLE_FOR_AB_ROUTING"

        return OodProbeResult(
            press_order_id=probe.press_order_id,
            ood_rejected=rejected,
            contaminated=contaminated,
            helmholtz_free_energy=free_energy,
            free_energy_threshold=cfg.free_energy_threshold,
            calibrated_probabilities=tuple(probs),
            max_calibrated_confidence=max(probs),
            fallback_action=fallback,
            reason_codes=tuple(sorted(set(reasons))),
        )
