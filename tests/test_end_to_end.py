"""End-to-end integration tests for print_quote_ab pipeline, CLI, and HTTP API."""

import http.client
import json
import sys
import tempfile
import threading
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from print_quote_ab.ab_pipeline import PrintQuoteAbPipeline  # noqa: E402
from print_quote_ab.cli import main as cli_main  # noqa: E402
from print_quote_ab.rest_server import create_http_server  # noqa: E402


class TestEndToEndPrintQuoteAb(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "e2e.sqlite3"
        self.export_path = Path(self.tmp_dir.name) / "ledger_snapshot.json"
        self.pipeline = PrintQuoteAbPipeline(
            db_path=self.db_path,
            export_path=self.export_path,
        )

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_clean_demo_flow_and_hash_chain_integrity(self) -> None:
        demo_out = self.pipeline.run_demo()
        self.assertEqual(demo_out["mode"], "demo")
        self.assertEqual(len(demo_out["decisions"]), 5)
        self.assertEqual(demo_out["decisions"][-1]["decision_status"], "OOD_REJECTED_MANUAL_FALLBACK")
        self.assertTrue(demo_out["ledger_chain"]["valid"])
        self.assertFalse(demo_out["guardrail"]["breaker"]["tripped"])

    def test_breaker_rollback_broadcast_invalidates_downstream_caches(self) -> None:
        # Populate downstream caches before tripping breaker
        self.pipeline.route_and_decide(
            {
                "press_order_id": "PO-CACHE-1",
                "shop_tenant_id": "SH_PUXI_01",
                "paper_gsm": "157克",
                "color_spec": "4+4",
                "run_copies": "2000张",
                "sheet_format": "A4",
                "substrate_type": "铜版纸",
                "quote_logits": [4.0, 0.3, -1.0],
            },
            eval_timestamp="2026-10-15T10:00:00Z",
        )
        _ = self.pipeline.ledger.list_entries(limit=10)
        self.assertGreater(self.pipeline.matrix.cache_size, 0)
        self.assertGreater(self.pipeline.ledger.view_cache_size, 0)

        old_hash = self.pipeline.registry.get_active_revision().config_hash
        inv_before_matrix = self.pipeline.matrix.invalidation_count
        inv_before_breaker = self.pipeline.breaker.invalidation_count
        inv_before_ledger = self.pipeline.ledger.invalidation_count

        guard_out = self.pipeline.inspect_guardrails(
            observed_counts={"control": 5920, "treatment": 4080},
            expected_ratios={"control": 0.5, "treatment": 0.5},
            delta_e_series=[3.1, 3.3, 3.4, 3.2],
            telemetry_snapshot={
                "experiment_id": "EXP_ICC_GCR_ECON_A",
                "layer_id": "L_INK_CURVE",
                "avg_delta_e": 3.25,
                "p95_delta_e": 4.95,
                "color_complaint_rate": 0.068,
                "cut_waste_rate": 0.061,
                "sample_size": 380,
                "srm_skewed": True,
            },
        )
        self.assertIsNotNone(guard_out["rollback"])
        new_hash = guard_out["rollback"]["new_config_hash"]
        self.assertNotEqual(new_hash, old_hash)
        self.assertEqual(self.pipeline.matrix.active_config_hash, new_hash)
        self.assertEqual(self.pipeline.breaker.active_config_hash, new_hash)
        self.assertEqual(self.pipeline.ledger.active_config_hash, new_hash)
        self.assertEqual(self.pipeline.matrix.cache_size, 0)
        self.assertEqual(self.pipeline.ledger.view_cache_size, 0)
        self.assertEqual(self.pipeline.matrix.invalidation_count, inv_before_matrix + 1)
        self.assertEqual(self.pipeline.breaker.invalidation_count, inv_before_breaker + 1)
        self.assertEqual(self.pipeline.ledger.invalidation_count, inv_before_ledger + 1)

        post_dec = self.pipeline.route_and_decide(
            {
                "press_order_id": "PO-POST-TRIP",
                "shop_tenant_id": "SH_PUXI_01",
                "paper_gsm": "157克",
                "color_spec": "4+4",
                "run_copies": "2000张",
                "sheet_format": "A4",
                "substrate_type": "铜版纸",
                "quote_logits": [4.0, 0.3, -1.0],
            },
            eval_timestamp="2026-10-15T10:05:00Z",
        )
        self.assertEqual(post_dec["decision_status"], "BREAKER_SAFE_FALLBACK")
        self.assertEqual(post_dec["strategy_code"], "BASELINE_SAFE_IMPOSITION")

    def test_degraded_demo_covers_all_numerical_and_guardrail_edges(self) -> None:
        out = self.pipeline.run_degraded_demo()
        self.assertEqual(out["mode"], "degraded")
        self.assertEqual(out["ood_decision"]["decision_status"], "OOD_REJECTED_MANUAL_FALLBACK")
        self.assertGreater(out["welford_large_offset"]["variance"], 0.0)
        self.assertTrue(out["welford_zero_variance"]["zero_variance"])
        self.assertEqual(len(out["window_overlaps"]), 1)
        self.assertIn("EMPTY_BUCKET", out["empty_uplift_guard"]["guard_codes"])
        self.assertIn("ZERO_CONVERSION_CONTROL", out["zero_conversion_guard"]["guard_codes"])
        self.assertTrue(out["ledger_chain"]["valid"])

    def test_atomic_ledger_snapshot_export_after_pipeline_decisions(self) -> None:
        self.pipeline.run_demo()
        receipt = self.pipeline.export_ledger_snapshot()
        self.assertTrue(receipt["chain_valid"])
        self.assertTrue(self.export_path.is_file())
        exported = json.loads(self.export_path.read_text(encoding="utf-8"))
        self.assertEqual(exported["entry_count"], receipt["entry_count"])

    def test_http_api_healthz_routes_decide_and_stale_conflict(self) -> None:
        server = create_http_server(host="127.0.0.1", port=0, pipeline=self.pipeline)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/healthz")
            resp = conn.getresponse()
            health = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(resp.status, 200)
            self.assertEqual(health["status"], "ok")

            conn.request("GET", "/routes")
            resp = conn.getresponse()
            routes_doc = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(resp.status, 200)
            self.assertGreaterEqual(len(routes_doc["routes"]), 10)

            payload = json.dumps(
                {
                    "expected_version": 99,
                    "policy_payload": {"policy_id": "stale_via_http"},
                }
            )
            conn.request(
                "POST",
                "/api/registry/publish",
                body=payload,
                headers={"Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            _ = resp.read()
            self.assertEqual(resp.status, 409)
            conn.close()
        finally:
            server.shutdown()
            server.server_close()

    def test_cli_demo_and_route_subcommands_exit_zero(self) -> None:
        rc_demo = cli_main(["--db-path", str(self.db_path), "demo"])
        self.assertEqual(rc_demo, 0)
        rc_route = cli_main(
            [
                "--db-path",
                str(self.db_path),
                "route",
                "--order-id",
                "PO-CLI-99",
                "--paper-gsm",
                "157克",
                "--color-spec",
                "4+4",
                "--run-copies",
                "1000张",
            ]
        )
        self.assertEqual(rc_route, 0)

    def test_persisted_ledger_chain_valid_after_reopening_db(self) -> None:
        self.pipeline.run_demo()
        reopened = PrintQuoteAbPipeline(db_path=self.db_path)
        chain = reopened.ledger.verify_chain()
        self.assertTrue(chain.valid)
        self.assertGreaterEqual(chain.checked_count, 5)


if __name__ == "__main__":
    unittest.main()
