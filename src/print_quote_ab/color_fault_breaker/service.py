"""Automatic color-complaint and cut-waste circuit breaker state machine."""

from __future__ import annotations

from typing import Any

from .contracts import (
    BreakerEvaluationResult,
    BreakerState,
    BreakerThresholdPolicy,
    ColorTelemetrySnapshot,
)


class ColorFaultBreakerService:
    """Evaluates color delta-E, complaint rate, and cut waste to trip automatic rollback."""

    def __init__(
        self,
        default_policy: BreakerThresholdPolicy | None = None,
        initial_config_hash: str = "bootstrap-v1",
    ) -> None:
        self._config_hash = initial_config_hash
        self._default_policy = default_policy or BreakerThresholdPolicy()
        self._policy_cache: dict[str, BreakerThresholdPolicy] = {}
        self._states: dict[tuple[str, str], str] = {}
        self._healthy_streaks: dict[tuple[str, str], int] = {}
        self._invalidation_count = 0

    @property
    def active_config_hash(self) -> str:
        """Current config_hash tracked by breaker cache."""
        return self._config_hash

    @property
    def invalidation_count(self) -> int:
        """Number of cache invalidation broadcasts received."""
        return self._invalidation_count

    @property
    def cache_size(self) -> int:
        """Number of cached policy definitions."""
        return len(self._policy_cache)

    def invalidate_cache(self, new_config_hash: str) -> None:
        """Clear cached threshold policies and adopt updated config_hash."""
        self._policy_cache.clear()
        self._config_hash = new_config_hash
        self._invalidation_count += 1

    def get_state(self, experiment_id: str, layer_id: str) -> str:
        """Return current breaker state for (experiment_id, layer_id)."""
        return self._states.get((experiment_id, layer_id), BreakerState.ARMED_ACTIVE)

    def _resolve_policy(self, policy_override: BreakerThresholdPolicy | dict[str, Any] | None) -> BreakerThresholdPolicy:
        if isinstance(policy_override, BreakerThresholdPolicy):
            self._policy_cache[self._config_hash] = policy_override
            return policy_override
        if isinstance(policy_override, dict):
            parsed = BreakerThresholdPolicy.from_dict(policy_override)
            self._policy_cache[self._config_hash] = parsed
            return parsed
        if self._config_hash in self._policy_cache:
            return self._policy_cache[self._config_hash]
        self._policy_cache[self._config_hash] = self._default_policy
        return self._default_policy

    @staticmethod
    def _collect_breaches(
        snapshot: ColorTelemetrySnapshot,
        policy: BreakerThresholdPolicy,
    ) -> tuple[list[str], float]:
        reasons: list[str] = []
        severity = 0.0

        # Critical delta-E ceiling trips immediately regardless of sample floor
        if snapshot.p95_delta_e >= policy.critical_delta_e_ceiling:
            reasons.append("CRITICAL_DELTA_E_CEILING")
            severity += (snapshot.p95_delta_e / max(policy.critical_delta_e_ceiling, 0.1)) * 2.0

        has_sufficient_samples = snapshot.sample_size >= policy.min_sample_size
        if has_sufficient_samples:
            if snapshot.color_complaint_rate > policy.max_color_complaint_rate:
                reasons.append("COLOR_COMPLAINT_RATE_EXCEEDED")
                severity += snapshot.color_complaint_rate / max(policy.max_color_complaint_rate, 1e-6)
            if snapshot.avg_delta_e > policy.max_avg_delta_e:
                reasons.append("AVG_DELTA_E_EXCEEDED")
                severity += snapshot.avg_delta_e / max(policy.max_avg_delta_e, 1e-6)
            if snapshot.p95_delta_e > policy.max_p95_delta_e:
                reasons.append("P95_DELTA_E_EXCEEDED")
                severity += snapshot.p95_delta_e / max(policy.max_p95_delta_e, 1e-6)
            if snapshot.cut_waste_rate > policy.max_cut_waste_rate:
                reasons.append("CUT_WASTE_RATE_EXCEEDED")
                severity += snapshot.cut_waste_rate / max(policy.max_cut_waste_rate, 1e-6)
            if policy.auto_trip_on_srm and snapshot.srm_skewed:
                reasons.append("SRM_RATIO_SKEW_GUARD")
                severity += 1.5
        elif not reasons:
            reasons.append("INSUFFICIENT_SAMPLE_NO_TRIP")

        return reasons, severity

    def evaluate(
        self,
        snapshot: ColorTelemetrySnapshot | dict[str, Any],
        policy_override: BreakerThresholdPolicy | dict[str, Any] | None = None,
    ) -> BreakerEvaluationResult:
        """Evaluate incoming color/cut-waste telemetry and advance breaker state machine."""
        snap = snapshot if isinstance(snapshot, ColorTelemetrySnapshot) else ColorTelemetrySnapshot.from_dict(snapshot)
        policy = self._resolve_policy(policy_override)
        key = (snap.experiment_id, snap.layer_id)
        prev_state = self.get_state(snap.experiment_id, snap.layer_id)
        prev_streak = self._healthy_streaks.get(key, 0)

        raw_reasons, severity = self._collect_breaches(snap, policy)
        trip_reasons = [r for r in raw_reasons if r != "INSUFFICIENT_SAMPLE_NO_TRIP"]

        if trip_reasons:
            new_state = BreakerState.TRIPPED_ROLLED_BACK
            self._states[key] = new_state
            self._healthy_streaks[key] = 0
            return BreakerEvaluationResult(
                experiment_id=snap.experiment_id,
                layer_id=snap.layer_id,
                previous_state=prev_state,
                new_state=new_state,
                tripped=True,
                rollback_required=(prev_state != BreakerState.TRIPPED_ROLLED_BACK or True),
                target_fallback_strategy=policy.fallback_strategy,
                consecutive_healthy_windows=0,
                trigger_reasons=tuple(trip_reasons),
                config_hash=self._config_hash,
                severity_score=severity,
            )

        # No trip condition met
        if raw_reasons == ["INSUFFICIENT_SAMPLE_NO_TRIP"]:
            return BreakerEvaluationResult(
                experiment_id=snap.experiment_id,
                layer_id=snap.layer_id,
                previous_state=prev_state,
                new_state=prev_state,
                tripped=False,
                rollback_required=False,
                target_fallback_strategy="",
                consecutive_healthy_windows=prev_streak,
                trigger_reasons=("INSUFFICIENT_SAMPLE_HOLD",),
                config_hash=self._config_hash,
                severity_score=0.0,
            )

        streak = prev_streak + 1
        if prev_state == BreakerState.TRIPPED_ROLLED_BACK:
            new_state = BreakerState.COOLDOWN_HOLD
        elif prev_state == BreakerState.COOLDOWN_HOLD:
            new_state = (
                BreakerState.ARMED_ACTIVE if streak >= policy.cooldown_windows else BreakerState.COOLDOWN_HOLD
            )
        else:
            new_state = BreakerState.ARMED_ACTIVE

        self._states[key] = new_state
        self._healthy_streaks[key] = streak if new_state != BreakerState.ARMED_ACTIVE else 0
        diag = "HEALTHY_COOLDOWN_STEP" if new_state == BreakerState.COOLDOWN_HOLD else "HEALTHY_ARMED"
        return BreakerEvaluationResult(
            experiment_id=snap.experiment_id,
            layer_id=snap.layer_id,
            previous_state=prev_state,
            new_state=new_state,
            tripped=False,
            rollback_required=False,
            target_fallback_strategy="",
            consecutive_healthy_windows=self._healthy_streaks[key],
            trigger_reasons=(diag,),
            config_hash=self._config_hash,
            severity_score=0.0,
        )
