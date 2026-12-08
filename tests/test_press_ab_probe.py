"""Unit tests for press_ab_probe temperature scaling, ECE, and Helmholtz free-energy OOD."""

import math
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from print_quote_ab.press_ab_probe import (  # noqa: E402
    PressAbProbeService,
    PressProbeInput,
    ProbePolicyConfig,
)


class TestPressAbProbe(unittest.TestCase):
    def setUp(self) -> None:
        self.probe = PressAbProbeService(
            policy=ProbePolicyConfig(temperature=1.4, free_energy_threshold=-2.0)
        )

    def test_free_energy_and_domain_ood_rejection(self) -> None:
        in_dist = PressProbeInput(
            press_order_id="PO-ID-1",
            shop_tenant_id="SH_PUXI_01",
            substrate_type="coated_art",
            color_mode="CMYK_4_4",
            sheet_format="A4",
            paper_gsm=157,
            run_copies=2000,
            quote_logits=(4.5, 0.2, -1.0),
        )
        res_ok = self.probe.evaluate_probe(in_dist)
        self.assertFalse(res_ok.ood_rejected)
        self.assertFalse(res_ok.contaminated)
        self.assertLessEqual(res_ok.helmholtz_free_energy, -2.0)
        self.assertEqual(res_ok.fallback_action, "ELIGIBLE_FOR_AB_ROUTING")

        flat_ood = PressProbeInput(
            press_order_id="PO-OOD-2",
            shop_tenant_id="QA_SYNTHETIC_BOT_9",
            substrate_type="metallic_foil_film",
            color_mode="CMYK_4_0",
            sheet_format="A4",
            paper_gsm=650,
            run_copies=1000,
            quote_logits=(0.15, 0.08, -0.04),
            contamination_tag="replay_probe_dirty",
        )
        res_ood = self.probe.evaluate_probe(flat_ood)
        self.assertTrue(res_ood.ood_rejected)
        self.assertTrue(res_ood.contaminated)
        self.assertGreater(res_ood.helmholtz_free_energy, -2.0)
        self.assertIn("FREE_ENERGY_OOD", res_ood.reason_codes)
        self.assertIn("CONTAMINATED_BUCKET_TAG", res_ood.reason_codes)
        self.assertIn("UNKNOWN_SUBSTRATE", res_ood.reason_codes)
        self.assertIn("OUT_OF_RANGE_GSM", res_ood.reason_codes)
        self.assertEqual(res_ood.fallback_action, "ROUTE_TO_MANUAL_PREPRESS_QUOTE")

    def test_temperature_scaling_softens_distribution_and_sums_to_one(self) -> None:
        logits = [5.0, 1.0, -1.0]
        p_t1 = self.probe.temperature_scale_probs(logits, temperature=1.0)
        p_t2 = self.probe.temperature_scale_probs(logits, temperature=2.5)
        self.assertAlmostEqual(sum(p_t1), 1.0, places=10)
        self.assertAlmostEqual(sum(p_t2), 1.0, places=10)
        self.assertGreater(max(p_t1), max(p_t2))

    def test_helmholtz_free_energy_extreme_logits_stable(self) -> None:
        fe = self.probe.helmholtz_free_energy([500.0, 498.0, 490.0], temperature=1.5)
        self.assertTrue(math.isfinite(fe))
        self.assertLess(fe, -490.0)

    def test_ece_calibration_bounded_between_zero_and_one(self) -> None:
        logits_batch = [
            [4.0, 0.2, -1.0],
            [0.1, 3.8, -0.5],
            [0.2, 0.4, 3.6],
            [2.0, 1.9, 0.0],
        ]
        labels = [0, 1, 2, 1]
        rep = self.probe.compute_ece(logits_batch, labels, temperature=1.4, num_bins=5)
        self.assertEqual(rep.sample_count, 4)
        self.assertGreaterEqual(rep.ece_score, 0.0)
        self.assertLessEqual(rep.ece_score, 1.0)

    def test_missing_logits_forces_manual_quote_fallback(self) -> None:
        order = PressProbeInput(
            press_order_id="PO-NOLOGITS",
            shop_tenant_id="SH_01",
            substrate_type="coated_art",
            color_mode="CMYK_4_0",
            sheet_format="A4",
            paper_gsm=157,
            run_copies=500,
            quote_logits=(),
        )
        res = self.probe.evaluate_probe(order)
        self.assertTrue(res.ood_rejected)
        self.assertIn("MISSING_QUOTE_LOGITS", res.reason_codes)

    def test_invalid_temperature_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            self.probe.temperature_scale_probs([1.0, 2.0], temperature=0.0)

    def test_empty_ece_batch_returns_zero_score(self) -> None:
        rep = self.probe.compute_ece([], [])
        self.assertEqual(rep.sample_count, 0)
        self.assertEqual(rep.ece_score, 0.0)


if __name__ == "__main__":
    unittest.main()
