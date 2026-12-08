"""Unit tests for srm_ratio_watchdog chi-square and Welford variance monitor."""

import math
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from print_quote_ab.srm_ratio_watchdog import (  # noqa: E402
    SrmRatioWatchdogService,
    WelfordSeriesTracker,
    chi_square_upper_tail_p,
)


class TestSrmRatioWatchdog(unittest.TestCase):
    def setUp(self) -> None:
        self.watchdog = SrmRatioWatchdogService()

    def test_balanced_split_passes_srm_check(self) -> None:
        res = self.watchdog.check_srm(
            observed_counts={"control": 5018, "treatment": 4982},
            expected_ratios={"control": 0.5, "treatment": 0.5},
            alpha=0.001,
        )
        self.assertFalse(res.srm_detected)
        self.assertGreater(res.p_value, 0.5)
        self.assertEqual(res.diagnostic_codes, ("SRM_HEALTHY",))

    def test_skewed_split_triggers_srm_detection(self) -> None:
        res = self.watchdog.check_srm(
            observed_counts={"control": 5800, "treatment": 4200},
            expected_ratios={"control": 0.5, "treatment": 0.5},
            alpha=0.001,
        )
        self.assertTrue(res.srm_detected)
        self.assertLess(res.p_value, 1e-10)
        self.assertEqual(res.diagnostic_codes, ("SRM_DETECTED",))

    def test_multi_arm_chi_square_upper_tail_accuracy(self) -> None:
        # 3-arm (df=2): exp(-chi2 / 2) is exact upper tail for df=2
        chi_sq = 13.815510557964274
        p_val = chi_square_upper_tail_p(chi_sq, df=2)
        self.assertAlmostEqual(p_val, math.exp(-chi_sq / 2.0), places=7)

    def test_welford_large_offset_and_zero_variance(self) -> None:
        base_series = [1.2, 1.5, 1.35, 1.6, 1.4, 1.55]
        shifted_series = [1_000_000.0 + x for x in base_series]
        rep_base = self.watchdog.monitor_delta_e_series(base_series, baseline_mean=1.4)
        rep_shifted = self.watchdog.monitor_delta_e_series(shifted_series, baseline_mean=1_000_001.4)

        self.assertFalse(rep_shifted.zero_variance)
        self.assertAlmostEqual(rep_shifted.variance, rep_base.variance, places=7)
        self.assertAlmostEqual(rep_shifted.std_dev, rep_base.std_dev, places=7)
        self.assertGreater(rep_shifted.variance, 0.0)

        constant_series = [1.85, 1.85, 1.85, 1.85, 1.85]
        rep_const = self.watchdog.monitor_delta_e_series(constant_series, baseline_mean=1.5)
        self.assertTrue(rep_const.zero_variance)
        self.assertEqual(rep_const.variance, 0.0)
        self.assertEqual(rep_const.z_score, 0.0)
        self.assertIn("ZERO_VARIANCE_BUCKET", rep_const.diagnostic_codes)

    def test_empty_and_single_element_series_guards(self) -> None:
        empty_rep = self.watchdog.monitor_delta_e_series([])
        self.assertEqual(empty_rep.sample_count, 0)
        self.assertEqual(empty_rep.diagnostic_codes, ("EMPTY_SERIES",))

        single_rep = self.watchdog.monitor_delta_e_series([2.1], baseline_mean=1.8)
        self.assertEqual(single_rep.sample_count, 1)
        self.assertEqual(single_rep.z_score, 0.0)
        self.assertIn("SINGLE_SAMPLE_SERIES", single_rep.diagnostic_codes)

    def test_zero_traffic_window_srm_safe(self) -> None:
        res = self.watchdog.check_srm(
            observed_counts={"control": 0, "treatment": 0},
            expected_ratios={"control": 0.5, "treatment": 0.5},
        )
        self.assertFalse(res.srm_detected)
        self.assertEqual(res.p_value, 1.0)
        self.assertIn("EMPTY_TRAFFIC_WINDOW", res.diagnostic_codes)

    def test_welford_tracker_rejects_non_finite_input(self) -> None:
        tracker = WelfordSeriesTracker()
        with self.assertRaises(ValueError):
            tracker.update(float("nan"))


if __name__ == "__main__":
    unittest.main()
