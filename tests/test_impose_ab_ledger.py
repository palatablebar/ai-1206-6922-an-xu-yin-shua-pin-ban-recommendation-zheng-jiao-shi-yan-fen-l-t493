"""Unit tests for impose_ab_ledger SHA-256 hash chain and atomic os.replace export."""

import json
import sys
import tempfile
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from print_quote_ab.impose_ab_ledger import GENESIS_HASH, ImposeAbLedgerService  # noqa: E402
from print_quote_ab.sqlite_ledger import SqliteLedgerStore  # noqa: E402


class TestImposeAbLedger(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "ledger_test.sqlite3"
        self.store = SqliteLedgerStore(self.db_path)
        self.ledger = ImposeAbLedgerService(self.store, initial_config_hash="cfg-v1")

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_append_links_genesis_and_previous_hashes(self) -> None:
        e1 = self.ledger.append_entry("ROUTING_VERDICT", "PO-1", {"strategy": "A"})
        e2 = self.ledger.append_entry("ROUTING_VERDICT", "PO-2", {"strategy": "B"})
        self.assertEqual(e1.seq_no, 1)
        self.assertEqual(e1.prev_hash, GENESIS_HASH)
        self.assertEqual(e2.seq_no, 2)
        self.assertEqual(e2.prev_hash, e1.entry_hash)

    def test_verify_chain_succeeds_for_unmodified_entries(self) -> None:
        for i in range(5):
            self.ledger.append_entry("ROUTING_VERDICT", f"PO-{i}", {"idx": i})
        res = self.ledger.verify_chain()
        self.assertTrue(res.valid)
        self.assertEqual(res.checked_count, 5)
        self.assertIsNone(res.broken_seq_no)

    def test_verify_chain_detects_tampered_payload(self) -> None:
        self.ledger.append_entry("ROUTING_VERDICT", "PO-10", {"strategy": "SAFE"})
        self.ledger.append_entry("BREAKER_RECEIPT", "BRK-1", {"tripped": True})
        with self.store.begin_immediate() as conn:
            conn.execute(
                "UPDATE ab_verdict_chain SET payload_json = ? WHERE seq_no = 1",
                ('{"strategy":"TAMPERED"}',),
            )
        res = self.ledger.verify_chain()
        self.assertFalse(res.valid)
        self.assertEqual(res.broken_seq_no, 1)
        self.assertIn("TAMPERED_ENTRY_HASH", res.failure_reasons)

    def test_verify_chain_detects_broken_prev_hash_link(self) -> None:
        self.ledger.append_entry("ROUTING_VERDICT", "PO-20", {"ok": True})
        self.ledger.append_entry("ROUTING_VERDICT", "PO-21", {"ok": True})
        with self.store.begin_immediate() as conn:
            conn.execute(
                "UPDATE ab_verdict_chain SET prev_hash = ? WHERE seq_no = 2",
                ("f" * 64,),
            )
        res = self.ledger.verify_chain()
        self.assertFalse(res.valid)
        self.assertEqual(res.broken_seq_no, 2)
        self.assertIn("BROKEN_CHAIN_LINK", res.failure_reasons)

    def test_atomic_os_replace_export_produces_valid_snapshot_without_tmp_leftover(self) -> None:
        self.ledger.append_entry("ROUTING_VERDICT", "PO-30", {"strategy": "GANG_PACK"})
        export_target = Path(self.tmp_dir.name) / "exports" / "snapshot.json"
        receipt = self.ledger.export_snapshot_atomic(export_target)
        self.assertTrue(export_target.is_file())
        self.assertTrue(receipt.chain_valid)
        self.assertEqual(receipt.entry_count, 1)

        leftovers = list(export_target.parent.glob("*.tmp"))
        self.assertEqual(leftovers, [])

        loaded = json.loads(export_target.read_text(encoding="utf-8"))
        self.assertEqual(loaded["entry_count"], 1)
        self.assertEqual(loaded["entries"][0]["press_order_id"], "PO-30")

    def test_atomic_overwrite_replaces_existing_snapshot_cleanly(self) -> None:
        export_target = Path(self.tmp_dir.name) / "snapshot.json"
        export_target.write_text('{"stale": true}', encoding="utf-8")
        self.ledger.append_entry("ROUTING_VERDICT", "PO-40", {"v": 1})
        self.ledger.append_entry("ROUTING_VERDICT", "PO-41", {"v": 2})
        receipt = self.ledger.export_snapshot_atomic(export_target)
        self.assertEqual(receipt.entry_count, 2)
        loaded = json.loads(export_target.read_text(encoding="utf-8"))
        self.assertEqual(len(loaded["entries"]), 2)

    def test_view_cache_cleared_on_config_invalidation(self) -> None:
        self.ledger.append_entry("ROUTING_VERDICT", "PO-50", {"v": 1})
        _ = self.ledger.list_entries(limit=10)
        self.assertEqual(self.ledger.view_cache_size, 1)
        self.ledger.invalidate_cache("cfg-v2")
        self.assertEqual(self.ledger.view_cache_size, 0)
        self.assertEqual(self.ledger.active_config_hash, "cfg-v2")


if __name__ == "__main__":
    unittest.main()
