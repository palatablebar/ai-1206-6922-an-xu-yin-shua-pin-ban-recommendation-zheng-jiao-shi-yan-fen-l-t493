"""Unit tests for color_fault_breaker state machine and cache invalidation."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from print_quote_ab.color_fault_breaker import (  # noqa: E402
    BreakerState,
    BreakerThresholdPolicy,
    ColorFaultBreakerService,
    ColorTelemetrySnapshot,
)


class TestColorFaultBreaker(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = BreakerThresholdPolicy(
            max_avg_delta_e=2.4,
            max_p95_delta_e=3.8,
            critical_delta_e_ceiling=5.2,
            max_color_complaint_rate=0.032,
            max_cut_waste_rate=0.045,
            min_sample_size=30,
            cooldown_windows=2,
            auto_trip_on_srm=True,
        )
        self.breaker = ColorFaultBreakerService(default_policy=self.policy, initial_config_hash="h-v1")

    def test_healthy_window_stays_armed(self) -> None:
        res = self.breaker.evaluate(
            ColorTelemetrySnapshot("EXP_1", "L_INK", 1.7, 2.5, 0.012, 0.02, 200, False)
        )
        self.assertFalse(res.tripped)
        self.assertFalse(res.rollback_required)
        self.assertEqual(res.new_state, BreakerState.ARMED_ACTIVE)

    def test_color_complaint_rate_spike_trips_rollback(self) -> None:
        res = self.breaker.evaluate(
            ColorTelemetrySnapshot("EXP_1", "L_INK", 2.0, 3.0, 0.055, 0.02, 180, False)
        )
        self.assertTrue(res.tripped)
        self.assertTrue(res.rollback_required)
        self.assertEqual(res.new_state, BreakerState.TRIPPED_ROLLED_BACK)
        self.assertIn("COLOR_COMPLAINT_RATE_EXCEEDED", res.trigger_reasons)

    def test_cut_waste_and_srm_skew_trip_jointly(self) -> None:
        res = self.breaker.evaluate(
            ColorTelemetrySnapshot("EXP_2", "L_IMPOSE", 1.9, 2.9, 0.015, 0.072, 150, True)
        )
        self.assertTrue(res.tripped)
        self.assertIn("CUT_WASTE_RATE_EXCEEDED", res.trigger_reasons)
        self.assertIn("SRM_RATIO_SKEW_GUARD", res.trigger_reasons)

    def test_low_sample_size_suppresses_non_critical_trip(self) -> None:
        res = self.breaker.evaluate(
            ColorTelemetrySnapshot("EXP_3", "L_INK", 2.9, 4.1, 0.08, 0.08, 12, False)
        )
        self.assertFalse(res.tripped)
        self.assertEqual(res.new_state, BreakerState.ARMED_ACTIVE)
        self.assertIn("INSUFFICIENT_SAMPLE_HOLD", res.trigger_reasons)

    def test_critical_delta_e_ceiling_trips_even_on_small_sample(self) -> None:
        res = self.breaker.evaluate(
            ColorTelemetrySnapshot("EXP_4", "L_INK", 4.5, 5.8, 0.01, 0.01, 5, False)
        )
        self.assertTrue(res.tripped)
        self.assertIn("CRITICAL_DELTA_E_CEILING", res.trigger_reasons)

    def test_cooldown_recovery_transitions_after_two_healthy_windows(self) -> None:
        self.breaker.evaluate(ColorTelemetrySnapshot("EXP_5", "L_INK", 3.1, 4.4, 0.06, 0.02, 100, False))
        self.assertEqual(self.breaker.get_state("EXP_5", "L_INK"), BreakerState.TRIPPED_ROLLED_BACK)

        r1 = self.breaker.evaluate(ColorTelemetrySnapshot("EXP_5", "L_INK", 1.5, 2.2, 0.01, 0.01, 100, False))
        self.assertEqual(r1.new_state, BreakerState.COOLDOWN_HOLD)

        r2 = self.breaker.evaluate(ColorTelemetrySnapshot("EXP_5", "L_INK", 1.4, 2.1, 0.01, 0.01, 100, False))
        self.assertEqual(r2.new_state, BreakerState.ARMED_ACTIVE)

    def test_cache_invalidation_resets_policy_cache_and_updates_hash(self) -> None:
        self.breaker.evaluate(ColorTelemetrySnapshot("EXP_6", "L_INK", 1.5, 2.1, 0.01, 0.01, 80, False))
        self.assertEqual(self.breaker.cache_size, 1)
        self.breaker.invalidate_cache("h-v2")
        self.assertEqual(self.breaker.cache_size, 0)
        self.assertEqual(self.breaker.active_config_hash, "h-v2")
        self.assertEqual(self.breaker.invalidation_count, 1)


if __name__ == "__main__":
    unittest.main()
