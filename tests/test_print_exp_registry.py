"""Unit tests for print_exp_registry WAL optimistic locking and cache invalidation."""

import sys
import tempfile
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from print_quote_ab.color_fault_breaker import ColorFaultBreakerService  # noqa: E402
from print_quote_ab.impose_ab_ledger import ImposeAbLedgerService  # noqa: E402
from print_quote_ab.impose_ortho_matrix import ImposeOrthoMatrixService  # noqa: E402
from print_quote_ab.print_exp_registry import (  # noqa: E402
    InvalidPolicyError,
    PrintExpRegistryService,
    RollbackCommand,
    RolloutCommand,
    StaleRevisionError,
)
from print_quote_ab.sqlite_ledger import SqliteLedgerStore  # noqa: E402


class TestPrintExpRegistry(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "registry_test.sqlite3"
        self.store = SqliteLedgerStore(self.db_path)
        self.matrix = ImposeOrthoMatrixService()
        self.breaker = ColorFaultBreakerService()
        self.ledger = ImposeAbLedgerService(self.store)
        self.registry = PrintExpRegistryService(
            store=self.store,
            matrix_service=self.matrix,
            breaker_service=self.breaker,
            ledger_service=self.ledger,
        )

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_initial_revision_seeded_and_hashes_aligned(self) -> None:
        rev = self.registry.get_active_revision()
        self.assertIsNotNone(rev)
        self.assertEqual(rev.version, 1)
        self.assertEqual(self.matrix.active_config_hash, rev.config_hash)
        self.assertEqual(self.breaker.active_config_hash, rev.config_hash)
        self.assertEqual(self.ledger.active_config_hash, rev.config_hash)

    def test_wal_optimistic_lock_rejects_stale_revision(self) -> None:
        rev2, _ = self.registry.publish_revision(
            RolloutCommand(
                expected_version=1,
                policy_payload={"policy_id": "v2", "fallback_strategy": "BASELINE_SAFE_IMPOSITION"},
                operator="engineer_a",
                note="bump to v2",
            )
        )
        self.assertEqual(rev2.version, 2)

        with self.assertRaises(StaleRevisionError) as ctx:
            self.registry.publish_revision(
                RolloutCommand(
                    expected_version=1,
                    policy_payload={"policy_id": "v2_stale", "fallback_strategy": "BASELINE_SAFE_IMPOSITION"},
                    operator="engineer_b",
                    note="stale overwrite attempt",
                )
            )
        self.assertEqual(ctx.exception.expected_version, 1)
        self.assertEqual(ctx.exception.actual_version, 2)
        self.assertEqual(self.registry.get_active_revision().version, 2)

    def test_publish_broadcasts_invalidation_to_three_downstream_modules(self) -> None:
        rev, receipt = self.registry.publish_revision(
            RolloutCommand(
                expected_version=1,
                policy_payload={"policy_id": "v2_pack", "breaker_thresholds": {"max_avg_delta_e": 2.1}},
                operator="ops",
            )
        )
        self.assertEqual(receipt.new_config_hash, rev.config_hash)
        self.assertEqual(
            receipt.invalidated_modules,
            ("impose_ortho_matrix", "color_fault_breaker", "impose_ab_ledger"),
        )
        self.assertEqual(self.matrix.active_config_hash, rev.config_hash)
        self.assertEqual(self.breaker.active_config_hash, rev.config_hash)
        self.assertEqual(self.ledger.active_config_hash, rev.config_hash)

    def test_rollback_updates_breaker_states_and_invalidates_caches(self) -> None:
        rev, receipt = self.registry.trigger_rollback(
            RollbackCommand(
                expected_version=1,
                reason_code="COLOR_COMPLAINT_RATE_EXCEEDED",
                experiment_id="EXP_GCR_A",
                layer_id="L_INK_CURVE",
            )
        )
        self.assertEqual(rev.version, 2)
        self.assertTrue(rev.policy_payload.get("fallback_active"))
        self.assertEqual(self.matrix.active_config_hash, rev.config_hash)
        self.assertEqual(len(receipt.invalidated_modules), 3)

    def test_stale_rollback_rejected_by_optimistic_lock(self) -> None:
        self.registry.publish_revision(
            RolloutCommand(expected_version=1, policy_payload={"policy_id": "v2"})
        )
        with self.assertRaises(StaleRevisionError):
            self.registry.trigger_rollback(
                RollbackCommand(
                    expected_version=1,
                    reason_code="SRM_SKEW",
                    experiment_id="EXP_1",
                    layer_id="L_1",
                )
            )

    def test_invalid_empty_policy_payload_rejected(self) -> None:
        with self.assertRaises(InvalidPolicyError):
            self.registry.publish_revision(RolloutCommand(expected_version=1, policy_payload={}))

    def test_revision_history_and_events_persisted_across_reopen(self) -> None:
        self.registry.publish_revision(
            RolloutCommand(expected_version=1, policy_payload={"policy_id": "v2"}, note="persist check")
        )
        reopened_store = SqliteLedgerStore(self.db_path)
        active = reopened_store.get_active_revision()
        self.assertIsNotNone(active)
        self.assertEqual(active.version, 2)
        events = reopened_store.list_events(limit=10)
        self.assertGreaterEqual(len(events), 2)


if __name__ == "__main__":
    unittest.main()
