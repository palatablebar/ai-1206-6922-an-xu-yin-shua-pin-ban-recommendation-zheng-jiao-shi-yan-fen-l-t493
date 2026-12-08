"""Unit tests for press_uplift_eval shifted LogSumExp and zero/empty bucket guards."""

from decimal import Decimal, getcontext
import math
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from print_quote_ab.press_uplift_eval import (  # noqa: E402
    ArmMarginBucket,
    PressUpliftEvalService,
    shifted_logsumexp,
    shifted_softmax,
    wilson_interval,
)


class TestPressUpliftEval(unittest.TestCase):
    def setUp(self) -> None:
        self.uplift = PressUpliftEvalService()

    def test_shifted_logsumexp_extreme_logits_precision(self) -> None:
        getcontext().prec = 60
        for logits in ([500.0, 497.5, 489.0], [-500.0, -503.0, -510.0]):
            lse = shifted_logsumexp(logits)
            probs = shifted_softmax(logits)
            self.assertTrue(math.isfinite(lse))
            self.assertAlmostEqual(sum(probs), 1.0, places=10)

            oracle_sum = sum(Decimal(str(x)).exp() for x in logits)
            oracle_lse = float(oracle_sum.ln())
            self.assertLess(abs(lse - oracle_lse), 1e-6)

    def test_empty_and_zero_conversion_bucket_guards(self) -> None:
        empty_report = self.uplift.evaluate_uplift(
            control=ArmMarginBucket("CTRL", 40, 10, 1200.0),
            treatment=ArmMarginBucket("TRT", 0, 0, 0.0),
        )
        self.assertIn("EMPTY_BUCKET", empty_report.guard_codes)
        self.assertIsNone(empty_report.relative_rate_lift)
        self.assertEqual(empty_report.p_value, 1.0)
        self.assertEqual(empty_report.treatment_wilson_ci, (0.0, 0.0))

        zero_ctrl = self.uplift.evaluate_uplift(
            control=ArmMarginBucket("CTRL", 60, 0, 0.0),
            treatment=ArmMarginBucket("TRT", 62, 6, 1800.0),
        )
        self.assertIn("ZERO_CONVERSION_CONTROL", zero_ctrl.guard_codes)
        self.assertIsNone(zero_ctrl.relative_rate_lift)
        self.assertGreater(zero_ctrl.absolute_rate_lift, 0.0)

    def test_degenerate_all_zero_and_all_hundred_conversion(self) -> None:
        all_zero = self.uplift.evaluate_uplift(
            ArmMarginBucket("C", 50, 0, 0.0),
            ArmMarginBucket("T", 50, 0, 0.0),
        )
        self.assertIn("DEGENERATE_ZERO_VARIANCE_UPLIFT", all_zero.guard_codes)
        self.assertFalse(all_zero.statistically_significant)

        all_one = self.uplift.evaluate_uplift(
            ArmMarginBucket("C", 50, 50, 5000.0),
            ArmMarginBucket("T", 50, 50, 5200.0),
        )
        self.assertIn("DEGENERATE_ZERO_VARIANCE_UPLIFT", all_one.guard_codes)
        self.assertEqual(all_one.z_statistic, 0.0)

    def test_significant_positive_margin_uplift_detected(self) -> None:
        rep = self.uplift.evaluate_uplift(
            control=ArmMarginBucket("BASE", 1200, 300, 42000.0),
            treatment=ArmMarginBucket("HYBRID", 1200, 396, 61000.0),
            model_logits=[4.0, 1.0, -2.0],
        )
        self.assertTrue(rep.statistically_significant)
        self.assertLess(rep.p_value, 0.001)
        self.assertGreater(rep.margin_per_quote_lift, 10.0)
        self.assertIsNotNone(rep.logit_summary)

    def test_wilson_interval_bounds_valid(self) -> None:
        lo, hi = wilson_interval(25, 100)
        self.assertGreater(lo, 0.15)
        self.assertLess(hi, 0.35)
        self.assertLess(lo, 0.25)
        self.assertGreater(hi, 0.25)

    def test_invalid_accepted_exceeds_quotes_raises(self) -> None:
        with self.assertRaises(ValueError):
            self.uplift.evaluate_uplift(
                ArmMarginBucket("C", 10, 15, 100.0),
                ArmMarginBucket("T", 10, 5, 100.0),
            )

    def test_empty_logits_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            shifted_logsumexp([])


if __name__ == "__main__":
    unittest.main()
