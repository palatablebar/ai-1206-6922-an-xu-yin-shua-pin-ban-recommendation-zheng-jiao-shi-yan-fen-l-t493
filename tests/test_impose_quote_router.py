"""Unit tests for impose_quote_router grouping, targeting, vouchers, and idempotency."""

import http.client
import json
import sys
import tempfile
import threading
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from print_quote_ab.ab_pipeline import PrintQuoteAbPipeline  # noqa: E402
from print_quote_ab.impose_ab_ledger import ImposeAbLedgerService  # noqa: E402
from print_quote_ab.impose_quote_router import (  # noqa: E402
    GROUP_NOT_TARGETED,
    ORDER_KIND_PROBE,
    RULE_DISABLED,
    SHEET_FORMAT_MISMATCH,
    SUBSTRATE_MISMATCH,
    ImposeQuoteRouterService,
    QuoteRouterPolicy,
    QuoteTargetingRule,
)
from print_quote_ab.press_req_router import PressReqRouterService  # noqa: E402
from print_quote_ab.rest_server import create_http_server  # noqa: E402
from print_quote_ab.sqlite_ledger import SqliteLedgerStore  # noqa: E402


def _order(order_id: str, tenant: str = "SH_TEST_01", gsm: str = "157克", color: str = "4+4",
           sheet: str = "A4", substrate: str = "铜版纸", copies: str = "2000张") -> dict:
    return {
        "press_order_id": order_id,
        "shop_tenant_id": tenant,
        "paper_gsm": gsm,
        "color_spec": color,
        "run_copies": copies,
        "sheet_format": sheet,
        "substrate_type": substrate,
        "quote_logits": [3.5, 0.2, -0.8],
    }


class TestSpecClusterGrouping(unittest.TestCase):
    def setUp(self) -> None:
        self.router = PressReqRouterService()
        self.store = SqliteLedgerStore(":memory:")
        self.ledger = ImposeAbLedgerService(self.store)
        self.svc = ImposeQuoteRouterService(store=self.store, ledger=self.ledger)
        self.policy = QuoteRouterPolicy(
            salt="test-quote-salt",
            default_group_count=8,
            gsm_band_width=50,
            whale_tenants=("WHALE_PRINT_01",),
        )

    def _assignment(self, order: dict, version: int = 3):
        norm = self.router.normalize_order(order)
        self.assertTrue(norm.valid)
        return self.svc.compute_assignment(norm, self.policy, version)

    def test_same_tenant_same_spec_different_order_ids_reproduces_group(self) -> None:
        assignments = [self._assignment(_order(f"PO-RECHK-{i:03d}")) for i in range(40)]
        keys = {a.assignment_key for a in assignments}
        groups = {a.group_id for a in assignments}
        self.assertEqual(len(keys), 1)
        self.assertEqual(len(groups), 1)
        self.assertEqual(assignments[0].assignment_scope, "TENANT_CLUSTER")

    def test_assignment_key_excludes_order_id(self) -> None:
        a = self._assignment(_order("PO-KEY-CHECK-1"))
        self.assertNotIn("PO-KEY-CHECK-1", a.assignment_key)
        self.assertIn("SH_TEST_01", a.assignment_key)
        self.assertEqual(a.cluster_id, "coated_art|A4")

    def test_full_half_width_variants_share_group(self) -> None:
        a_half = self._assignment(_order("PO-W-1", gsm="157克", sheet="A4"))
        a_full = self._assignment(_order("PO-W-2", gsm="１５７克", sheet="Ａ４"))
        self.assertEqual(a_half.assignment_key, a_full.assignment_key)
        self.assertEqual(a_half.group_id, a_full.group_id)

    def test_whale_tenant_sharded_across_groups_while_small_tenant_stays_together(self) -> None:
        whale_groups, whale_keys = set(), set()
        small_groups, small_keys = set(), set()
        colors = ["4+0", "4+4", "专色"]
        for idx, gsm in enumerate(range(70, 490, 30)):
            for cidx, color in enumerate(colors):
                whale = self._assignment(_order(f"PO-WHALE-{idx}-{cidx}", tenant="WHALE_PRINT_01",
                                                gsm=f"{gsm}克", color=color))
                small = self._assignment(_order(f"PO-SMALL-{idx}-{cidx}", tenant="SH_TEST_01",
                                                gsm=f"{gsm}克", color=color))
                whale_groups.add(whale.group_id)
                whale_keys.add(whale.assignment_key)
                small_groups.add(small.group_id)
                small_keys.add(small.assignment_key)
                self.assertEqual(whale.assignment_scope, "TENANT_SPEC_SHARD")
                self.assertEqual(small.assignment_scope, "TENANT_CLUSTER")
        self.assertGreater(len(whale_keys), 4)
        self.assertGreaterEqual(len(whale_groups), 2)
        self.assertEqual(len(small_keys), 1)
        self.assertEqual(len(small_groups), 1)

    def test_whale_shard_still_reproducible_across_order_ids(self) -> None:
        a1 = self._assignment(_order("PO-WHALE-A", tenant="WHALE_PRINT_01", gsm="300克"))
        a2 = self._assignment(_order("PO-WHALE-B", tenant="WHALE_PRINT_01", gsm="300克"))
        self.assertEqual(a1.assignment_key, a2.assignment_key)
        self.assertEqual(a1.group_id, a2.group_id)

    def test_compute_group_rejects_non_positive_group_count(self) -> None:
        with self.assertRaises(ValueError):
            ImposeQuoteRouterService.compute_group("k", 1, "salt", 0)


class TestQuoteTargeting(unittest.TestCase):
    def setUp(self) -> None:
        self.router = PressReqRouterService()
        self.store = SqliteLedgerStore(":memory:")
        self.ledger = ImposeAbLedgerService(self.store)
        self.svc = ImposeQuoteRouterService(store=self.store, ledger=self.ledger)
        self.policy = QuoteRouterPolicy(salt="t", default_group_count=8)
        self.rules = [
            QuoteTargetingRule(rule_id="R_IVORY_ONLY", strategy_code="CARD_V2",
                               target_substrates=("ivory_card",), priority_boost=999),
            QuoteTargetingRule(rule_id="R_A3_ONLY", strategy_code="A3_PACK",
                               target_sheet_formats=("A3",), priority_boost=500),
            QuoteTargetingRule(rule_id="R_DISABLED", strategy_code="OFF",
                               priority_boost=1000, enabled=False),
            QuoteTargetingRule(rule_id="R_COATED_A4", strategy_code="GANG_PACK_HYBRID_B",
                               target_substrates=("coated_art",), target_sheet_formats=("A4",),
                               priority_boost=10, quote_params={"curve": "hybrid_b"}),
            QuoteTargetingRule(rule_id="R_CATCH_ALL", strategy_code="BASELINE_SAFE_IMPOSITION",
                               priority_boost=0),
        ]

    def _norm(self, order: dict):
        norm = self.router.normalize_order(order)
        self.assertTrue(norm.valid)
        return norm

    def test_mismatched_substrate_and_format_rules_never_participate(self) -> None:
        norm = self._norm(_order("PO-T-1"))
        group = self.svc.compute_assignment(norm, self.policy, 1).group_id
        winner, exclusions = self.svc.select_rule(self.rules, norm, group)
        self.assertIsNotNone(winner)
        self.assertEqual(winner.rule_id, "R_COATED_A4")
        excl = {e.rule_id: e.reason for e in exclusions}
        self.assertEqual(excl["R_IVORY_ONLY"], SUBSTRATE_MISMATCH)
        self.assertEqual(excl["R_A3_ONLY"], SHEET_FORMAT_MISMATCH)
        self.assertEqual(excl["R_DISABLED"], RULE_DISABLED)

    def test_group_not_targeted_exclusion(self) -> None:
        norm = self._norm(_order("PO-T-2"))
        group = self.svc.compute_assignment(norm, self.policy, 1).group_id
        rules = [
            QuoteTargetingRule(rule_id="R_HIT_GROUP", strategy_code="S_HIT",
                               target_group_ids=(group,), priority_boost=5),
            QuoteTargetingRule(rule_id="R_MISS_GROUP", strategy_code="S_MISS",
                               target_group_ids=((group + 1) % 8,), priority_boost=999),
        ]
        winner, exclusions = self.svc.select_rule(rules, norm, group)
        self.assertEqual(winner.rule_id, "R_HIT_GROUP")
        self.assertEqual(exclusions[0].rule_id, "R_MISS_GROUP")
        self.assertEqual(exclusions[0].reason, GROUP_NOT_TARGETED)

    def test_receipt_states_targeting_hit(self) -> None:
        norm = self._norm(_order("PO-T-3"))
        receipt = self.svc.quote_order(norm, self.rules, self.policy, 1, "cfg-hash", order_kind="FORMAL")
        self.assertEqual(receipt.decision_status, "QUOTED")
        self.assertEqual(receipt.strategy_code, "GANG_PACK_HYBRID_B")
        hit = receipt.targeting_hit
        self.assertEqual(hit["rule_id"], "R_COATED_A4")
        self.assertTrue(hit["substrate_target_hit"])
        self.assertTrue(hit["sheet_format_target_hit"])
        self.assertTrue(hit["group_target_hit"])
        self.assertEqual(hit["quote_params"], {"curve": "hybrid_b"})
        excluded = {e.rule_id for e in receipt.excluded_rules}
        self.assertIn("R_IVORY_ONLY", excluded)
        self.assertIn("R_A3_ONLY", excluded)

    def test_no_targeted_rule_falls_back_to_baseline(self) -> None:
        norm = self._norm(_order("PO-T-4"))
        rules = [QuoteTargetingRule(rule_id="R_IVORY_ONLY", strategy_code="CARD_V2",
                                    target_substrates=("ivory_card",), priority_boost=99)]
        receipt = self.svc.quote_order(norm, rules, self.policy, 1, "cfg-hash", order_kind="FORMAL")
        self.assertEqual(receipt.decision_status, "QUOTED_FALLBACK")
        self.assertEqual(receipt.strategy_code, "BASELINE_SAFE_IMPOSITION")
        self.assertIsNone(receipt.targeting_hit)
        self.assertIn("NO_TARGETED_RULE_FALLBACK", receipt.diagnostics)


class TestQuoteVoucherBooking(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "quote.sqlite3"
        self.quote_cfg_path = Path(self.tmp_dir.name) / "quote_targeting.json"
        self.quote_cfg_path.write_text(
            json.dumps(
                {
                    "quote_router": {
                        "salt": "test-quote-salt",
                        "default_group_count": 8,
                        "gsm_band_width": 50,
                        "whale_tenants": ["WHALE_PRINT_01"],
                        "fallback_strategy": "BASELINE_SAFE_IMPOSITION",
                    },
                    "quote_rules": [
                        {
                            "rule_id": "QR_COATED_A4",
                            "strategy_code": "GANG_PACK_HYBRID_B",
                            "target_substrates": ["coated_art"],
                            "target_sheet_formats": ["A4"],
                            "priority_boost": 30,
                            "quote_params": {"curve": "hybrid_b"},
                            "enabled": True,
                        },
                        {
                            "rule_id": "QR_CATCH_ALL",
                            "strategy_code": "BASELINE_SAFE_IMPOSITION",
                            "priority_boost": 0,
                            "enabled": True,
                        },
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        self.pipeline = PrintQuoteAbPipeline(db_path=self.db_path, quote_config_path=self.quote_cfg_path)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def _voucher_rows(self) -> list[dict]:
        with self.pipeline.store.connection() as conn:
            rows = conn.execute("SELECT * FROM quote_vouchers ORDER BY voucher_seq ASC").fetchall()
        return [dict(r) for r in rows]

    def _chain_entries(self, entry_type: str) -> list[dict]:
        with self.pipeline.store.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM ab_verdict_chain WHERE entry_type = ? ORDER BY seq_no ASC",
                (entry_type,),
            ).fetchall()
        return [dict(r) for r in rows]

    def test_concurrent_retries_of_same_formal_order_book_exactly_once(self) -> None:
        order = _order("PO-CONCURRENT-1")
        results: list[dict] = []
        errors: list[Exception] = []

        def worker() -> None:
            try:
                results.append(self.pipeline.quote_and_decide(order))
            except Exception as exc:  # pragma: no cover - surfaced via assertion
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 8)
        voucher_ids = {r["voucher_id"] for r in results}
        receipt_ids = {r["receipt_id"] for r in results}
        self.assertEqual(len(voucher_ids), 1)
        self.assertEqual(len(receipt_ids), 1)
        fresh = [r for r in results if not r["idempotent_replay"]]
        replays = [r for r in results if r["idempotent_replay"]]
        self.assertEqual(len(fresh), 1)
        self.assertEqual(len(replays), 7)
        for r in replays:
            self.assertEqual(r["decision_status"], "DUPLICATE_REPLAY")
            self.assertEqual(r["original_decision_status"], "QUOTED")
        self.assertEqual(len(self._voucher_rows()), 1)
        self.assertEqual(len(self._chain_entries("QUOTE_VOUCHER")), 1)
        self.assertTrue(self.pipeline.ledger.verify_chain().valid)

    def test_sequential_retry_replays_same_voucher(self) -> None:
        order = _order("PO-RETRY-1")
        first = self.pipeline.quote_and_decide(order)
        second = self.pipeline.quote_and_decide(order)
        self.assertEqual(first["decision_status"], "QUOTED")
        self.assertFalse(first["idempotent_replay"])
        self.assertTrue(second["idempotent_replay"])
        self.assertEqual(second["voucher_id"], first["voucher_id"])
        self.assertEqual(second["receipt_id"], first["receipt_id"])
        self.assertEqual(second["spec_cluster"]["group_id"], first["spec_cluster"]["group_id"])
        self.assertEqual(len(self._voucher_rows()), 1)

    def test_same_tenant_same_spec_new_order_ids_reproduce_group_via_pipeline(self) -> None:
        r1 = self.pipeline.quote_and_decide(_order("PO-GROUP-1"))
        r2 = self.pipeline.quote_and_decide(_order("PO-GROUP-2"))
        self.assertEqual(r1["spec_cluster"]["group_id"], r2["spec_cluster"]["group_id"])
        self.assertEqual(r1["spec_cluster"]["assignment_key"], r2["spec_cluster"]["assignment_key"])
        self.assertNotEqual(r1["voucher_id"], r2["voucher_id"])

    def test_probe_order_never_consumes_formal_voucher(self) -> None:
        formal_a = self.pipeline.quote_and_decide(_order("PO-PROBE-A"))
        self.assertEqual(formal_a["decision_status"], "QUOTED")
        self.assertTrue(formal_a["voucher_id"].endswith("-000001"))

        probe = self.pipeline.quote_and_decide(_order("PO-PROBE-B"), order_kind="PROBE")
        self.assertEqual(probe["decision_status"], "PROBE_SIMULATED")
        self.assertIsNone(probe["voucher_id"])
        self.assertIsNone(probe["ledger_seq_no"])
        self.assertIn("PROBE_SIMULATION_NO_VOUCHER", probe["diagnostics"])
        self.assertEqual(
            probe["spec_cluster"]["group_id"],
            self.pipeline.quote_and_decide(_order("PO-PROBE-B2"), order_kind="PROBE")["spec_cluster"]["group_id"],
        )

        formal_c = self.pipeline.quote_and_decide(_order("PO-PROBE-C"))
        self.assertTrue(formal_c["voucher_id"].endswith("-000002"))
        self.assertEqual(len(self._voucher_rows()), 2)
        self.assertEqual(len(self._chain_entries("QUOTE_VOUCHER")), 2)

    def test_is_probe_flag_aliases_probe_kind(self) -> None:
        order = _order("PO-PROBE-FLAG")
        order["is_probe"] = True
        receipt = self.pipeline.quote_and_decide(order)
        self.assertEqual(receipt["decision_status"], "PROBE_SIMULATED")
        self.assertEqual(len(self._voucher_rows()), 0)

    def test_same_order_under_new_version_books_new_voucher(self) -> None:
        order = _order("PO-VER-1")
        first = self.pipeline.quote_and_decide(order)
        self.assertEqual(first["config_version"], 1)

        self.pipeline.publish_policy(
            expected_version=1,
            policy_payload={
                "policy_id": "print_impose_ab_v2",
                "quote_router": {
                    "salt": "test-quote-salt",
                    "default_group_count": 8,
                    "gsm_band_width": 50,
                    "whale_tenants": ["WHALE_PRINT_01"],
                    "fallback_strategy": "BASELINE_SAFE_IMPOSITION",
                },
                "quote_rules": [
                    {
                        "rule_id": "QR_CATCH_ALL",
                        "strategy_code": "BASELINE_SAFE_IMPOSITION",
                        "priority_boost": 0,
                        "enabled": True,
                    }
                ],
            },
            operator="tester",
            note="version bump for voucher test",
        )
        second = self.pipeline.quote_and_decide(order)
        self.assertEqual(second["config_version"], 2)
        self.assertFalse(second["idempotent_replay"])
        self.assertNotEqual(second["voucher_id"], first["voucher_id"])
        self.assertEqual(len(self._voucher_rows()), 2)
        # Within the new version, retries dedupe again.
        third = self.pipeline.quote_and_decide(order)
        self.assertTrue(third["idempotent_replay"])
        self.assertEqual(third["voucher_id"], second["voucher_id"])
        self.assertEqual(len(self._voucher_rows()), 2)

    def test_invalid_order_rejected_without_booking(self) -> None:
        order = _order("PO-INVALID-1", gsm="650克")
        receipt = self.pipeline.quote_and_decide(order)
        self.assertEqual(receipt["decision_status"], "INVALID_ORDER_REJECTED")
        self.assertIsNone(receipt["voucher_id"])
        self.assertIn("OUT_OF_RANGE_GSM", receipt["diagnostics"])
        self.assertEqual(len(self._voucher_rows()), 0)
        self.assertEqual(len(self._chain_entries("QUOTE_VOUCHER")), 0)

    def test_ood_formal_order_gets_audit_entry_but_no_voucher(self) -> None:
        order = _order("PO-OOD-1")
        order["contamination_tag"] = "replay_probe_dirty"
        receipt = self.pipeline.quote_and_decide(order)
        self.assertEqual(receipt["decision_status"], "OOD_REJECTED_MANUAL_FALLBACK")
        self.assertEqual(receipt["strategy_code"], "MANUAL_PREPRESS_QUOTE")
        self.assertIsNone(receipt["voucher_id"])
        self.assertIsNotNone(receipt["ledger_seq_no"])
        self.assertEqual(len(self._voucher_rows()), 0)
        self.assertEqual(len(self._chain_entries("OOD_REJECTION")), 1)

        probe_ood = self.pipeline.quote_and_decide(order, order_kind="PROBE")
        self.assertEqual(probe_ood["decision_status"], "OOD_REJECTED_MANUAL_FALLBACK")
        self.assertIsNone(probe_ood["ledger_seq_no"])
        self.assertEqual(len(self._chain_entries("OOD_REJECTION")), 1)

    def test_breaker_fallback_forces_baseline_strategy_on_quote(self) -> None:
        from print_quote_ab.print_exp_registry import RollbackCommand

        self.pipeline.registry.trigger_rollback(
            RollbackCommand(
                expected_version=1,
                reason_code="COLOR_COMPLAINT_RATE_EXCEEDED",
                experiment_id="EXP_Q",
                layer_id="L_IMPOSE_PACK",
                fallback_strategy="BASELINE_SAFE_IMPOSITION",
                operator="tester",
            )
        )
        receipt = self.pipeline.quote_and_decide(_order("PO-FALLBACK-1"))
        self.assertEqual(receipt["decision_status"], "QUOTED_FALLBACK")
        self.assertEqual(receipt["strategy_code"], "BASELINE_SAFE_IMPOSITION")
        self.assertIn("BREAKER_FALLBACK_ACTIVE", receipt["diagnostics"])
        self.assertIsNotNone(receipt["voucher_id"])


class TestQuoteHttpApi(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "quote_http.sqlite3"
        self.pipeline = PrintQuoteAbPipeline(db_path=self.db_path)
        self.server = create_http_server(host="127.0.0.1", port=0, pipeline=self.pipeline)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp_dir.cleanup()

    def _post(self, path: str, payload: dict) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("POST", path, body=json.dumps(payload), headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        body = json.loads(resp.read().decode("utf-8"))
        conn.close()
        return resp.status, body

    def test_quote_decide_formal_replay_and_probe_over_http(self) -> None:
        status, routes = self._get("/routes")
        paths = {r["path"] for r in routes["routes"]}
        self.assertIn("/api/quote/decide", paths)

        status, first = self._post("/api/quote/decide", {"order": _order("PO-HTTP-1")})
        self.assertEqual(status, 200)
        self.assertEqual(first["decision_status"], "QUOTED")
        self.assertTrue(first["voucher_id"].startswith("QVH-"))
        self.assertIsNotNone(first["targeting_hit"])

        status, replay = self._post("/api/quote/decide", {"order": _order("PO-HTTP-1")})
        self.assertEqual(status, 200)
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(replay["voucher_id"], first["voucher_id"])

        status, probe = self._post(
            "/api/quote/decide", {"order": _order("PO-HTTP-2"), "order_kind": "PROBE"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(probe["decision_status"], "PROBE_SIMULATED")
        self.assertIsNone(probe["voucher_id"])

    def _get(self, path: str) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", path)
        resp = conn.getresponse()
        body = json.loads(resp.read().decode("utf-8"))
        conn.close()
        return resp.status, body


if __name__ == "__main__":
    unittest.main()
