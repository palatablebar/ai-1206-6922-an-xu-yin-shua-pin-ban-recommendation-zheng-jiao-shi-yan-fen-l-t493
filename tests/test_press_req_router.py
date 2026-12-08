"""Unit tests for press_req_router normalization and deterministic salted bucketing."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from print_quote_ab.press_req_router import (  # noqa: E402
    LayerSaltConfig,
    PressOrderInput,
    PressReqRouterService,
)


class TestPressReqRouter(unittest.TestCase):
    def setUp(self) -> None:
        self.router = PressReqRouterService()
        self.layers = [
            LayerSaltConfig("L_IMPOSE_PACK", "salt-pack-1", 1000),
            LayerSaltConfig("L_INK_CURVE", "salt-ink-2", 1000),
        ]

    def test_fullwidth_and_unit_normalization(self) -> None:
        order = self.router.normalize_order(
            {
                "press_order_id": "ＰＯ－１００１",
                "shop_tenant_id": "SH_PRESS_01",
                "paper_gsm": "１５７克",
                "color_spec": "ＣＭＹＫ＋专色",
                "run_copies": "2,500张",
                "sheet_format": "Ａ４",
                "substrate_type": "铜版纸",
            }
        )
        self.assertTrue(order.valid)
        self.assertEqual(order.press_order_id, "PO-1001")
        self.assertEqual(order.paper_gsm, 157)
        self.assertEqual(order.color_mode, "CMYK_PLUS_SPOT")
        self.assertEqual(order.run_copies, 2500)
        self.assertEqual(order.sheet_format, "A4")
        self.assertEqual(order.substrate_type, "coated_art")

    def test_deterministic_salted_bucketing_repeatability(self) -> None:
        raw = PressOrderInput(
            press_order_id="PO-8812",
            shop_tenant_id="SZ_PRESS_03",
            paper_gsm=250,
            color_spec="4+4",
            run_copies=1200,
            sheet_format="对开",
            substrate_type="白卡纸",
        )
        alloc_a = self.router.route_order(raw, self.layers)
        alloc_b = self.router.route_order(raw, self.layers)
        self.assertEqual([a.bucket_id for a in alloc_a], [b.bucket_id for b in alloc_b])
        self.assertTrue(all(0 <= a.bucket_id < 1000 for a in alloc_a))

    def test_orthogonal_layers_differ_under_distinct_salts(self) -> None:
        key = "TENANT_1|PO-900|coated_art|A4|CMYK_4_0|157"
        b1 = self.router.compute_bucket(key, "L_IMPOSE_PACK", "alpha-salt-1", 1000)
        b2 = self.router.compute_bucket(key, "L_INK_CURVE", "beta-salt-2", 1000)
        self.assertNotEqual(b1, b2)

    def test_dirty_out_of_range_gsm_and_copies_flagged(self) -> None:
        order = self.router.normalize_order(
            {
                "press_order_id": "PO-BAD-1",
                "shop_tenant_id": "SH_01",
                "paper_gsm": "650g",
                "color_spec": "4+0",
                "run_copies": "0张",
                "sheet_format": "A4",
                "substrate_type": "双胶纸",
            }
        )
        self.assertFalse(order.valid)
        self.assertIn("OUT_OF_RANGE_GSM", order.reason_codes)
        self.assertIn("OUT_OF_RANGE_COPIES", order.reason_codes)

    def test_unknown_substrate_and_color_mode_diagnostics(self) -> None:
        order = self.router.normalize_order(
            {
                "press_order_id": "PO-UNK-2",
                "shop_tenant_id": "GZ_02",
                "paper_gsm": 120,
                "color_spec": "七色霓虹荧光",
                "run_copies": 500,
                "sheet_format": "特规卷材",
                "substrate_type": "metallic_foil",
            }
        )
        self.assertFalse(order.valid)
        self.assertIn("UNSUPPORTED_COLOR_MODE", order.reason_codes)
        self.assertIn("UNSUPPORTED_SHEET_FORMAT", order.reason_codes)
        self.assertIn("UNKNOWN_SUBSTRATE", order.reason_codes)

    def test_missing_identifiers_and_invalid_urgency_defaulted(self) -> None:
        order = self.router.normalize_order(
            {
                "press_order_id": "",
                "shop_tenant_id": "",
                "paper_gsm": "abc",
                "color_spec": "1+0",
                "run_copies": "xyz",
                "sheet_format": "16K",
                "substrate_type": "牛皮纸",
                "urgency_tier": "HYPER",
            }
        )
        self.assertFalse(order.valid)
        self.assertIn("MISSING_ORDER_ID", order.reason_codes)
        self.assertIn("MISSING_SHOP_TENANT_ID", order.reason_codes)
        self.assertIn("INVALID_PAPER_GSM", order.reason_codes)
        self.assertIn("INVALID_RUN_COPIES", order.reason_codes)
        self.assertEqual(order.urgency_tier, "STANDARD")

    def test_uniform_distribution_across_thousand_orders(self) -> None:
        counts = [0] * 10
        for idx in range(1000):
            b = self.router.compute_bucket(f"SHOP|ORD-{idx}|A4|CMYK", "L_IMPOSE_PACK", "uniform-seed", 10)
            counts[b] += 1
        self.assertTrue(all(c >= 65 for c in counts), f"skewed counts: {counts}")


if __name__ == "__main__":
    unittest.main()
