"""Experiment rollout controller with SQLite WAL BEGIN IMMEDIATE optimistic locking."""

from __future__ import annotations

import json
from typing import Any, Callable

from print_quote_ab.color_fault_breaker.service import ColorFaultBreakerService
from print_quote_ab.impose_ab_ledger.service import ImposeAbLedgerService
from print_quote_ab.impose_ortho_matrix.service import ImposeOrthoMatrixService
from print_quote_ab.sqlite_ledger import (
    SqliteLedgerStore,
    compute_config_digest,
    utc_now_iso,
)

from .contracts import (
    BroadcastReceipt,
    ExperimentRevision,
    InvalidPolicyError,
    RollbackCommand,
    RolloutCommand,
    StaleRevisionError,
)


class PrintExpRegistryService:
    """Manages versioned experiment policies and broadcasts config_hash invalidations."""

    def __init__(
        self,
        store: SqliteLedgerStore,
        matrix_service: ImposeOrthoMatrixService,
        breaker_service: ColorFaultBreakerService,
        ledger_service: ImposeAbLedgerService,
        initial_policy: dict[str, Any] | None = None,
    ) -> None:
        self._store = store
        self._matrix_service = matrix_service
        self._breaker_service = breaker_service
        self._ledger_service = ledger_service
        self._extra_listeners: list[tuple[str, Callable[[str], None]]] = []

        seed_payload = initial_policy or {
            "policy_id": "print_impose_ab_v1",
            "fallback_strategy": "BASELINE_SAFE_IMPOSITION",
            "breaker_thresholds": {},
        }
        seeded = self._store.ensure_initial_revision(seed_payload)
        self._sync_downstream_caches(seeded.config_hash)

    def register_listener(self, name: str, callback: Callable[[str], None]) -> None:
        """Attach an additional cache invalidation callback."""
        self._extra_listeners.append((name, callback))

    def _sync_downstream_caches(self, new_config_hash: str) -> BroadcastReceipt:
        invalidated: list[str] = []
        self._matrix_service.invalidate_cache(new_config_hash)
        invalidated.append("impose_ortho_matrix")
        self._breaker_service.invalidate_cache(new_config_hash)
        invalidated.append("color_fault_breaker")
        self._ledger_service.invalidate_cache(new_config_hash)
        invalidated.append("impose_ab_ledger")
        for listener_name, cb in self._extra_listeners:
            cb(new_config_hash)
            invalidated.append(listener_name)
        rev = self.get_active_revision()
        return BroadcastReceipt(
            version=rev.version if rev else 0,
            new_config_hash=new_config_hash,
            invalidated_modules=tuple(invalidated),
        )

    @staticmethod
    def _validate_policy_payload(payload: dict[str, Any]) -> None:
        if not isinstance(payload, dict) or not payload:
            raise InvalidPolicyError("policy_payload must be a non-empty dictionary")
        if "policy_id" not in payload and "rules" not in payload and "breaker_thresholds" not in payload:
            raise InvalidPolicyError("policy_payload must contain policy_id, rules, or breaker_thresholds")

    def get_active_revision(self) -> ExperimentRevision | None:
        """Return currently active experiment policy revision."""
        row = self._store.get_active_revision()
        if row is None:
            return None
        return ExperimentRevision(
            version=row.version,
            config_hash=row.config_hash,
            status=row.status,
            operator=row.operator,
            note=row.note,
            policy_payload=row.policy_payload,
            updated_at_utc=row.updated_at_utc,
        )

    def publish_revision(self, command: RolloutCommand) -> tuple[ExperimentRevision, BroadcastReceipt]:
        """Publish next policy revision under BEGIN IMMEDIATE optimistic version check."""
        self._validate_policy_payload(command.policy_payload)
        now = utc_now_iso()

        with self._store.begin_immediate() as conn:
            ptr = conn.execute("SELECT active_version FROM exp_active_pointer WHERE slot_id = 1").fetchone()
            actual_version = int(ptr["active_version"]) if ptr is not None else 0
            if command.expected_version != actual_version:
                raise StaleRevisionError(command.expected_version, actual_version)

            next_version = actual_version + 1
            new_hash = compute_config_digest(next_version, command.policy_payload)
            policy_str = json.dumps(command.policy_payload, ensure_ascii=False, sort_keys=True)

            conn.execute("UPDATE exp_revisions SET status = 'SUPERSEDED' WHERE version = ?", (actual_version,))
            conn.execute(
                """
                INSERT INTO exp_revisions (version, config_hash, status, operator, note, policy_json, updated_at_utc)
                VALUES (?, ?, 'ACTIVE', ?, ?, ?, ?)
                """,
                (next_version, new_hash, command.operator, command.note, policy_str, now),
            )
            conn.execute(
                """
                UPDATE exp_active_pointer
                SET active_version = ?, config_hash = ?, updated_at_utc = ?
                WHERE slot_id = 1
                """,
                (next_version, new_hash, now),
            )
            conn.execute(
                """
                INSERT INTO exp_events (version, event_type, reason_code, operator, config_hash, detail_json, created_at_utc)
                VALUES (?, 'ROLLOUT', 'POLICY_PUBLISHED', ?, ?, ?, ?)
                """,
                (
                    next_version,
                    command.operator,
                    new_hash,
                    json.dumps({"expected_version": command.expected_version, "note": command.note}, ensure_ascii=False),
                    now,
                ),
            )

        broadcast = self._sync_downstream_caches(new_hash)
        revision = ExperimentRevision(
            version=next_version,
            config_hash=new_hash,
            status="ACTIVE",
            operator=command.operator,
            note=command.note,
            policy_payload=dict(command.policy_payload),
            updated_at_utc=now,
        )
        return revision, broadcast

    def trigger_rollback(self, command: RollbackCommand) -> tuple[ExperimentRevision, BroadcastReceipt]:
        """Atomically roll back active experiment to safe fallback and invalidate caches."""
        now = utc_now_iso()
        with self._store.begin_immediate() as conn:
            ptr = conn.execute("SELECT active_version FROM exp_active_pointer WHERE slot_id = 1").fetchone()
            actual_version = int(ptr["active_version"]) if ptr is not None else 0
            if command.expected_version != actual_version:
                raise StaleRevisionError(command.expected_version, actual_version)

            cur_row = conn.execute("SELECT policy_json FROM exp_revisions WHERE version = ?", (actual_version,)).fetchone()
            base_policy = json.loads(cur_row["policy_json"]) if cur_row is not None else {}
            rollback_policy = dict(base_policy)
            rollback_policy["fallback_active"] = True
            rollback_policy["fallback_strategy"] = command.fallback_strategy
            rollback_policy["rolled_back_experiment"] = command.experiment_id
            rollback_policy["rolled_back_layer"] = command.layer_id
            rollback_policy["rollback_reason"] = command.reason_code

            next_version = actual_version + 1
            new_hash = compute_config_digest(next_version, rollback_policy)
            policy_str = json.dumps(rollback_policy, ensure_ascii=False, sort_keys=True)

            conn.execute("UPDATE exp_revisions SET status = 'ROLLED_BACK' WHERE version = ?", (actual_version,))
            conn.execute(
                """
                INSERT INTO exp_revisions (version, config_hash, status, operator, note, policy_json, updated_at_utc)
                VALUES (?, ?, 'ACTIVE', ?, ?, ?, ?)
                """,
                (
                    next_version,
                    new_hash,
                    command.operator,
                    f"auto_rollback:{command.reason_code}",
                    policy_str,
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE exp_active_pointer
                SET active_version = ?, config_hash = ?, updated_at_utc = ?
                WHERE slot_id = 1
                """,
                (next_version, new_hash, now),
            )
            conn.execute(
                """
                INSERT INTO breaker_states (
                    experiment_id, layer_id, state, consecutive_healthy, last_reason, config_hash, updated_at_utc
                ) VALUES (?, ?, 'TRIPPED_ROLLED_BACK', 0, ?, ?, ?)
                ON CONFLICT(experiment_id, layer_id) DO UPDATE SET
                    state = 'TRIPPED_ROLLED_BACK',
                    consecutive_healthy = 0,
                    last_reason = excluded.last_reason,
                    config_hash = excluded.config_hash,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (command.experiment_id, command.layer_id, command.reason_code, new_hash, now),
            )
            conn.execute(
                """
                INSERT INTO exp_events (version, event_type, reason_code, operator, config_hash, detail_json, created_at_utc)
                VALUES (?, 'AUTO_ROLLBACK', ?, ?, ?, ?, ?)
                """,
                (
                    next_version,
                    command.reason_code,
                    command.operator,
                    new_hash,
                    json.dumps(
                        {
                            "experiment_id": command.experiment_id,
                            "layer_id": command.layer_id,
                            "fallback_strategy": command.fallback_strategy,
                        },
                        ensure_ascii=False,
                    ),
                    now,
                ),
            )

        broadcast = self._sync_downstream_caches(new_hash)
        revision = ExperimentRevision(
            version=next_version,
            config_hash=new_hash,
            status="ACTIVE",
            operator=command.operator,
            note=f"auto_rollback:{command.reason_code}",
            policy_payload=rollback_policy,
            updated_at_utc=now,
        )
        return revision, broadcast

    def list_revision_history(self, limit: int = 20) -> list[ExperimentRevision]:
        """List stored revisions in descending version order."""
        with self._store.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM exp_revisions ORDER BY version DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        return [
            ExperimentRevision(
                version=int(r["version"]),
                config_hash=str(r["config_hash"]),
                status=str(r["status"]),
                operator=str(r["operator"]),
                note=str(r["note"]),
                policy_payload=json.loads(r["policy_json"]),
                updated_at_utc=str(r["updated_at_utc"]),
            )
            for r in rows
        ]
