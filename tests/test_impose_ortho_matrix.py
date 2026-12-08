"""Unit tests for impose_ortho_matrix priority arbitration and half-open UTC windows."""

import random
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from print_quote_ab.impose_ortho_matrix import (  # noqa: E402
    ImposeOrthoMatrixService,
    ImposeRuleSpec,
    PriorityTier,
)


class TestImposeOrthoMatrix(unittest.TestCase):
    def setUp(self) -> None:
        self.matrix = ImposeOrthoMatrixService(initial_config_hash="hash-v1")

    def test_priority_arbitration_order_invariance(self) -> None:
        rules = [
            ImposeRuleSpec("R_BASE", "L_IMPOSE", "DEFAULT", PriorityTier.BASELINE_FALLBACK, 0, 0, 1000, "2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z", "STRAT_BASE"),
            ImposeRuleSpec("R_ORTHO", "L_IMPOSE", "ORTHO", PriorityTier.ORTHO_LAYER, 40, 0, 1000, "2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z", "STRAT_ORTHO"),
            ImposeRuleSpec("R_MUTEX", "L_IMPOSE", "MUTEX", PriorityTier.MUTEX_DOMAIN, 20, 0, 1000, "2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z", "STRAT_MUTEX"),
            ImposeRuleSpec("R_STOP", "L_IMPOSE", "SAFETY", PriorityTier.EMERGENCY_STOP, 1, 0, 1000, "2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z", "STRAT_STOP"),
        ]
        rng = random.Random(42)
        baseline = self.matrix.arbitrate(
            rules, {"L_IMPOSE": 250}, "2026-06-15T10:00:00Z", cache_key="perm-0"
        )
        self.assertEqual(baseline.winner_rule_id, "R_STOP")
        self.assertEqual(baseline.strategy_code, "STRAT_STOP")
        self.assertEqual(len(baseline.conflicts), 3)

        for idx in range(1, 6):
            shuffled = list(rules)
            rng.shuffle(shuffled)
            decision = self.matrix.arbitrate(
                shuffled, {"L_IMPOSE": 250}, "2026-06-15T10:00:00Z", cache_key=f"perm-{idx}"
            )
            self.assertEqual(decision.winner_rule_id, baseline.winner_rule_id)
            self.assertEqual(
                [c.suppressed_rule_id for c in decision.conflicts],
                [c.suppressed_rule_id for c in baseline.conflicts],
            )

    def test_half_open_utc_boundary_and_overlap_detection(self) -> None:
        # 2026-10-15T08:00:00+08:00 == 2026-10-15T00:00:00Z
        abutting_a = ImposeRuleSpec("R_A", "L_IMPOSE", "DOM_1", PriorityTier.ORTHO_LAYER, 10, 0, 500, "2026-10-15T00:00:00+08:00", "2026-10-15T08:00:00+08:00", "S_A")
        abutting_b = ImposeRuleSpec("R_B", "L_IMPOSE", "DOM_1", PriorityTier.ORTHO_LAYER, 10, 0, 500, "2026-10-15T00:00:00Z", "2026-10-15T06:00:00Z", "S_B")
        self.assertEqual(self.matrix.detect_window_overlaps([abutting_a, abutting_b]), [])

        dec_at_boundary = self.matrix.arbitrate(
            [abutting_a, abutting_b], {"L_IMPOSE": 100}, "2026-10-15T00:00:00Z", cache_key="boundary"
        )
        self.assertEqual(dec_at_boundary.winner_rule_id, "R_B")
        self.assertEqual(dec_at_boundary.matched_rule_ids, ("R_B",))

        overlapping_c = ImposeRuleSpec("R_C", "L_IMPOSE", "DOM_1", PriorityTier.ORTHO_LAYER, 10, 200, 700, "2026-10-15T02:00:00Z", "2026-10-15T05:00:00Z", "S_C")
        overlaps = self.matrix.detect_window_overlaps([abutting_b, overlapping_c])
        self.assertEqual(len(overlaps), 1)
        self.assertEqual(overlaps[0].diagnostic_code, "TIME_WINDOW_OVERLAP")
        self.assertEqual(overlaps[0].bucket_overlap_start, 200)
        self.assertEqual(overlaps[0].bucket_overlap_end, 500)

    def test_mutex_beats_ortho_and_ortho_beats_baseline(self) -> None:
        rules = [
            ImposeRuleSpec("R_BASE", "L_IMPOSE", "DEFAULT", PriorityTier.BASELINE_FALLBACK, 999, 0, 1000, "2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z", "BASE"),
            ImposeRuleSpec("R_ORTHO", "L_IMPOSE", "O1", PriorityTier.ORTHO_LAYER, 500, 0, 1000, "2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z", "ORTHO"),
            ImposeRuleSpec("R_MUTEX", "L_IMPOSE", "M1", PriorityTier.MUTEX_DOMAIN, 1, 0, 1000, "2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z", "MUTEX"),
        ]
        dec = self.matrix.arbitrate(rules, {"L_IMPOSE": 10}, "2026-06-01T00:00:00Z")
        self.assertEqual(dec.winner_rule_id, "R_MUTEX")

    def test_no_matching_rule_triggers_safe_fallback(self) -> None:
        rule = ImposeRuleSpec("R_ONLY_HIGH_GSM", "L_IMPOSE", "M1", PriorityTier.ORTHO_LAYER, 10, 0, 100, "2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z", "S1", min_gsm=300)
        dec = self.matrix.arbitrate([rule], {"L_IMPOSE": 50}, "2026-06-01T00:00:00Z", paper_gsm=120)
        self.assertTrue(dec.fallback_used)
        self.assertEqual(dec.strategy_code, "BASELINE_SAFE_IMPOSITION")
        self.assertIn("NO_RULE_MATCHED_FALLBACK", dec.diagnostics)

    def test_invalid_inverted_time_window_flagged(self) -> None:
        bad_rule = ImposeRuleSpec("R_INV", "L_IMPOSE", "D1", PriorityTier.ORTHO_LAYER, 10, 0, 1000, "2026-06-02T00:00:00Z", "2026-06-01T00:00:00Z", "S_BAD")
        dec = self.matrix.arbitrate([bad_rule], {"L_IMPOSE": 10}, "2026-06-01T12:00:00Z")
        self.assertTrue(dec.fallback_used)
        self.assertIn("R_INV:INVALID_EMPTY_TIME_WINDOW", dec.diagnostics)

    def test_cache_invalidation_clears_compiled_rules_and_updates_hash(self) -> None:
        rule = ImposeRuleSpec("R_1", "L_IMPOSE", "D1", PriorityTier.ORTHO_LAYER, 10, 0, 1000, "2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z", "S1")
        self.matrix.arbitrate([rule], {"L_IMPOSE": 10}, "2026-06-01T00:00:00Z", cache_key="k1")
        self.assertEqual(self.matrix.cache_size, 1)
        self.matrix.invalidate_cache("hash-v2")
        self.assertEqual(self.matrix.cache_size, 0)
        self.assertEqual(self.matrix.active_config_hash, "hash-v2")
        self.assertEqual(self.matrix.invalidation_count, 1)

    def test_color_mode_predicate_filtering(self) -> None:
        spot_rule = ImposeRuleSpec(
            "R_SPOT", "L_INK", "D1", PriorityTier.EMERGENCY_STOP, 50, 0, 1000,
            "2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z", "HALT_SPOT",
            required_color_modes=("CMYK_PLUS_SPOT",),
        )
        dec_cmyk = self.matrix.arbitrate([spot_rule], {"L_INK": 50}, "2026-06-01T00:00:00Z", color_mode="CMYK_4_0")
        self.assertTrue(dec_cmyk.fallback_used)
        dec_spot = self.matrix.arbitrate([spot_rule], {"L_INK": 50}, "2026-06-01T00:00:00Z", color_mode="CMYK_PLUS_SPOT")
        self.assertFalse(dec_spot.fallback_used)
        self.assertEqual(dec_spot.strategy_code, "HALT_SPOT")


if __name__ == "__main__":
    unittest.main()
