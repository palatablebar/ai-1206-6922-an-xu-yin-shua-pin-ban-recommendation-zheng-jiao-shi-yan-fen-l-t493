"""End-to-end orchestrator wiring all 8 independent print_quote_ab subpackages."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from print_quote_ab.color_fault_breaker import (
    BreakerThresholdPolicy,
    ColorFaultBreakerService,
    ColorTelemetrySnapshot,
)
from print_quote_ab.impose_ab_ledger import ImposeAbLedgerService
from print_quote_ab.impose_ortho_matrix import ImposeOrthoMatrixService, ImposeRuleSpec
from print_quote_ab.impose_quote_router import (
    ORDER_KIND_FORMAL,
    ORDER_KIND_PROBE,
    ImposeQuoteRouterService,
    QuoteRouterPolicy,
    QuoteTargetingRule,
)
from print_quote_ab.press_ab_probe import PressAbProbeService, PressProbeInput, ProbePolicyConfig
from print_quote_ab.press_req_router import LayerSaltConfig, PressReqRouterService
from print_quote_ab.press_uplift_eval import PressUpliftEvalService
from print_quote_ab.print_exp_registry import (
    PrintExpRegistryService,
    RollbackCommand,
    RolloutCommand,
)
from print_quote_ab.sqlite_ledger import SqliteLedgerStore, utc_now_iso
from print_quote_ab.srm_ratio_watchdog import SrmRatioWatchdogService


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


class PrintQuoteAbPipeline:
    """Coordinates intake bucketing, OOD probing, matrix arbitration, guardrails, and ledgering."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        policy_path: str | Path | None = None,
        layers_path: str | Path | None = None,
        export_path: str | Path | None = None,
        quote_config_path: str | Path | None = None,
    ) -> None:
        root = _default_project_root()
        self._policy_path = Path(policy_path or os.getenv("PRINT_AB_POLICY_PATH") or (root / "configs" / "print_ab_policy.json"))
        self._layers_path = Path(layers_path or os.getenv("PRINT_AB_LAYERS_PATH") or (root / "configs" / "press_layers.json"))
        self._export_path = Path(export_path or os.getenv("PRINT_AB_LEDGER_EXPORT_PATH") or "/tmp/print_ab_ledger_snapshot.json")
        self._quote_cfg_path = Path(
            quote_config_path or os.getenv("PRINT_AB_QUOTE_CONFIG_PATH") or (root / "configs" / "quote_targeting.json")
        )

        self._policy_cfg = self._load_json(self._policy_path) if self._policy_path.is_file() else {
            "policy_id": "print_impose_ab_v1",
            "version": 1,
            "breaker_thresholds": {},
            "probe_guard": {},
            "fallback_strategy": "BASELINE_SAFE_IMPOSITION",
        }
        self._layers_cfg = self._load_json(self._layers_path) if self._layers_path.is_file() else {
            "layers": [{"layer_id": "L_IMPOSE_PACK", "salt": "impose-pack-salt-2026", "total_slots": 1000}],
            "rules": [],
        }
        self._quote_cfg = self._load_json(self._quote_cfg_path) if self._quote_cfg_path.is_file() else {
            "quote_router": {},
            "quote_rules": [],
        }

        effective_db = db_path if db_path is not None else os.getenv("PRINT_AB_DB_PATH", ":memory:")
        self.store = SqliteLedgerStore(effective_db)
        self.router = PressReqRouterService()
        self.matrix = ImposeOrthoMatrixService()
        self.watchdog = SrmRatioWatchdogService()
        self.breaker = ColorFaultBreakerService(
            default_policy=BreakerThresholdPolicy.from_dict(self._policy_cfg.get("breaker_thresholds", {}))
        )
        self.uplift = PressUpliftEvalService()
        self.ledger = ImposeAbLedgerService(self.store)
        self.probe = PressAbProbeService(
            policy=ProbePolicyConfig.from_dict(self._policy_cfg.get("probe_guard", {}))
        )
        self.quote_router = ImposeQuoteRouterService(store=self.store, ledger=self.ledger)

        initial_bundle = {
            "policy_id": self._policy_cfg.get("policy_id", "print_impose_ab_v1"),
            "breaker_thresholds": self._policy_cfg.get("breaker_thresholds", {}),
            "fallback_strategy": self._policy_cfg.get("fallback_strategy", "BASELINE_SAFE_IMPOSITION"),
            "rules": self._layers_cfg.get("rules", []),
        }
        self.registry = PrintExpRegistryService(
            store=self.store,
            matrix_service=self.matrix,
            breaker_service=self.breaker,
            ledger_service=self.ledger,
            initial_policy=initial_bundle,
        )

    @staticmethod
    def _load_json(path: Path) -> dict[str, Any]:
        return json.loads(path.read_text(encoding="utf-8"))

    def active_layers(self) -> list[LayerSaltConfig]:
        """Return configured orthogonal experiment layer salts."""
        raw_layers = self._layers_cfg.get("layers", [])
        return [
            LayerSaltConfig(
                layer_id=str(item["layer_id"]),
                salt=str(item["salt"]),
                total_slots=int(item.get("total_slots", 1000)),
                description=str(item.get("description", "")),
            )
            for item in raw_layers
        ]

    def active_rules(self) -> list[ImposeRuleSpec]:
        """Return active rules from current registry policy revision or default config."""
        rev = self.registry.get_active_revision()
        raw_rules = (rev.policy_payload.get("rules") if rev else None) or self._layers_cfg.get("rules", [])
        return [ImposeRuleSpec.from_dict(r) for r in raw_rules]

    def active_quote_policy(self) -> QuoteRouterPolicy:
        """Return spec-cluster grouping policy from active revision or default config."""
        rev = self.registry.get_active_revision()
        raw = (rev.policy_payload.get("quote_router") if rev else None) or self._quote_cfg.get("quote_router", {})
        return QuoteRouterPolicy.from_dict(raw)

    def active_quote_rules(self) -> list[QuoteTargetingRule]:
        """Return active quote targeting rules from registry revision or default config."""
        rev = self.registry.get_active_revision()
        raw_rules = (rev.policy_payload.get("quote_rules") if rev else None) or self._quote_cfg.get("quote_rules", [])
        return [QuoteTargetingRule.from_dict(r) for r in raw_rules]

    def quote_and_decide(
        self,
        raw_order: dict[str, Any],
        order_kind: str | None = None,
        eval_timestamp: str | float | int | None = None,
    ) -> dict[str, Any]:
        """Targeted imposition quote: reproducible spec-cluster group plus voucher booking.

        Formal orders are booked idempotently under UNIQUE(tenant, order, version);
        probe orders are pure simulations and never consume a formal voucher.
        """
        rev = self.registry.get_active_revision()
        config_version = rev.version if rev else 0
        config_hash = rev.config_hash if rev else "bootstrap-v1"
        policy = self.active_quote_policy()
        rules = self.active_quote_rules()

        norm = self.router.normalize_order(raw_order)
        kind = str(order_kind or raw_order.get("order_kind", ORDER_KIND_FORMAL)).upper()
        if bool(raw_order.get("is_probe", False)):
            kind = ORDER_KIND_PROBE
        if kind not in (ORDER_KIND_FORMAL, ORDER_KIND_PROBE):
            kind = ORDER_KIND_FORMAL

        if not norm.valid:
            receipt = self.quote_router.reject_invalid_order(norm, config_version, config_hash, kind)
            return receipt.to_dict()

        probe_input = PressProbeInput(
            press_order_id=norm.press_order_id,
            shop_tenant_id=norm.shop_tenant_id,
            substrate_type=norm.substrate_type,
            color_mode=norm.color_mode,
            sheet_format=norm.sheet_format,
            paper_gsm=norm.paper_gsm,
            run_copies=norm.run_copies,
            quote_logits=tuple(float(x) for x in raw_order.get("quote_logits", [3.5, 0.2, -0.8])),
            contamination_tag=str(raw_order.get("contamination_tag", "")),
        )
        probe_res = self.probe.evaluate_probe(probe_input)
        if probe_res.ood_rejected:
            receipt = self.quote_router.ood_rejected_receipt(
                norm, config_version, config_hash, kind, probe_res.reason_codes
            )
            out = receipt.to_dict()
            out["probe_result"] = probe_res.to_dict()
            if kind == ORDER_KIND_FORMAL:
                entry = self.ledger.append_entry(
                    entry_type="OOD_REJECTION",
                    press_order_id=norm.press_order_id or "UNKNOWN",
                    payload={"quote_receipt": out, "probe_result": probe_res.to_dict()},
                    config_hash=config_hash,
                )
                out["ledger_seq_no"] = entry.seq_no
                out["ledger_entry_hash"] = entry.entry_hash
            return out

        force_fallback = bool(rev and rev.policy_payload.get("fallback_active", False))
        fallback_reason = str(rev.policy_payload.get("rollback_reason", "")) if (rev and force_fallback) else ""
        receipt = self.quote_router.quote_order(
            norm,
            rules=rules,
            policy=policy,
            config_version=config_version,
            config_hash=config_hash,
            order_kind=kind,
            force_fallback=force_fallback,
            fallback_reason=fallback_reason,
        )
        out = receipt.to_dict()
        out["probe_result"] = probe_res.to_dict()
        return out

    def route_and_decide(
        self,
        raw_order: dict[str, Any],
        eval_timestamp: str | float | int | None = None,
    ) -> dict[str, Any]:
        """Normalize order, run OOD probe, arbitrate orthogonal layers, and record ledger entry."""
        rev = self.registry.get_active_revision()
        active_hash = rev.config_hash if rev else self.matrix.active_config_hash
        fallback_active = bool(rev and rev.policy_payload.get("fallback_active", False))
        fallback_strategy = str(
            (rev.policy_payload.get("fallback_strategy") if rev else None)
            or self._policy_cfg.get("fallback_strategy", "BASELINE_SAFE_IMPOSITION")
        )

        allocations = self.router.route_order(raw_order, self.active_layers())
        norm = allocations[0].normalized_order
        layer_buckets = {alloc.layer_id: alloc.bucket_id for alloc in allocations}

        probe_input = PressProbeInput(
            press_order_id=norm.press_order_id,
            shop_tenant_id=norm.shop_tenant_id,
            substrate_type=norm.substrate_type,
            color_mode=norm.color_mode,
            sheet_format=norm.sheet_format,
            paper_gsm=norm.paper_gsm,
            run_copies=norm.run_copies,
            quote_logits=tuple(float(x) for x in raw_order.get("quote_logits", [3.5, 0.2, -0.8])),
            contamination_tag=str(raw_order.get("contamination_tag", "")),
        )
        probe_res = self.probe.evaluate_probe(probe_input)

        if probe_res.ood_rejected or not norm.valid:
            payload = {
                "normalized_order": norm.to_dict(),
                "probe_result": probe_res.to_dict(),
                "strategy_code": "MANUAL_PREPRESS_QUOTE",
                "layer_buckets": layer_buckets,
            }
            entry = self.ledger.append_entry(
                entry_type="OOD_REJECTION",
                press_order_id=norm.press_order_id or "UNKNOWN",
                payload=payload,
                config_hash=active_hash,
            )
            return {
                "decision_status": "OOD_REJECTED_MANUAL_FALLBACK",
                "strategy_code": "MANUAL_PREPRESS_QUOTE",
                "config_hash": active_hash,
                "normalized_order": norm.to_dict(),
                "layer_buckets": layer_buckets,
                "probe_result": probe_res.to_dict(),
                "arbitration": None,
                "ledger_seq_no": entry.seq_no,
                "ledger_entry_hash": entry.entry_hash,
            }

        if fallback_active:
            payload = {
                "normalized_order": norm.to_dict(),
                "probe_result": probe_res.to_dict(),
                "strategy_code": fallback_strategy,
                "layer_buckets": layer_buckets,
                "fallback_reason": rev.policy_payload.get("rollback_reason", "BREAKER_FALLBACK") if rev else "FALLBACK",
            }
            entry = self.ledger.append_entry(
                entry_type="ROUTING_VERDICT",
                press_order_id=norm.press_order_id,
                payload=payload,
                config_hash=active_hash,
            )
            return {
                "decision_status": "BREAKER_SAFE_FALLBACK",
                "strategy_code": fallback_strategy,
                "config_hash": active_hash,
                "normalized_order": norm.to_dict(),
                "layer_buckets": layer_buckets,
                "probe_result": probe_res.to_dict(),
                "arbitration": None,
                "ledger_seq_no": entry.seq_no,
                "ledger_entry_hash": entry.entry_hash,
            }

        ts = eval_timestamp or utc_now_iso()
        arb = self.matrix.arbitrate(
            rules=self.active_rules(),
            layer_buckets=layer_buckets,
            eval_timestamp=ts,
            paper_gsm=norm.paper_gsm,
            color_mode=norm.color_mode,
            cache_key="pipeline",
            fallback_strategy=fallback_strategy,
        )
        payload = {
            "normalized_order": norm.to_dict(),
            "layer_buckets": layer_buckets,
            "probe_result": probe_res.to_dict(),
            "arbitration": arb.to_dict(),
        }
        entry = self.ledger.append_entry(
            entry_type="ROUTING_VERDICT",
            press_order_id=norm.press_order_id,
            payload=payload,
            config_hash=active_hash,
        )
        return {
            "decision_status": "ARBITRATED_ACTIVE",
            "strategy_code": arb.strategy_code,
            "config_hash": active_hash,
            "normalized_order": norm.to_dict(),
            "layer_buckets": layer_buckets,
            "probe_result": probe_res.to_dict(),
            "arbitration": arb.to_dict(),
            "ledger_seq_no": entry.seq_no,
            "ledger_entry_hash": entry.entry_hash,
        }

    def inspect_guardrails(
        self,
        observed_counts: dict[str, int],
        expected_ratios: dict[str, float],
        delta_e_series: list[float],
        telemetry_snapshot: dict[str, Any],
        srm_alpha: float = 0.001,
        baseline_delta_e: float = 1.6,
    ) -> dict[str, Any]:
        """Run SRM chi-square, Welford delta-E monitor, breaker evaluation, and auto-rollback."""
        srm_res = self.watchdog.check_srm(observed_counts, expected_ratios, alpha=srm_alpha)
        welford_res = self.watchdog.monitor_delta_e_series(delta_e_series, baseline_mean=baseline_delta_e)

        snap_dict = dict(telemetry_snapshot)
        snap_dict["srm_skewed"] = bool(snap_dict.get("srm_skewed", False) or srm_res.srm_detected)
        snap = ColorTelemetrySnapshot.from_dict(snap_dict)

        rev = self.registry.get_active_revision()
        thresholds = (rev.policy_payload.get("breaker_thresholds") if rev else None) or self._policy_cfg.get("breaker_thresholds", {})
        breaker_res = self.breaker.evaluate(snap, policy_override=thresholds)

        rollback_info: dict[str, Any] | None = None
        if breaker_res.rollback_required and rev is not None:
            reason = "+".join(breaker_res.trigger_reasons)
            new_rev, broadcast = self.registry.trigger_rollback(
                RollbackCommand(
                    expected_version=rev.version,
                    reason_code=reason,
                    experiment_id=snap.experiment_id,
                    layer_id=snap.layer_id,
                    fallback_strategy=breaker_res.target_fallback_strategy or "BASELINE_SAFE_IMPOSITION",
                    operator="color_fault_breaker",
                )
            )
            receipt_entry = self.ledger.append_entry(
                entry_type="BREAKER_RECEIPT",
                press_order_id=f"BREAKER-{snap.experiment_id}",
                payload={
                    "srm": srm_res.to_dict(),
                    "welford": welford_res.to_dict(),
                    "breaker": breaker_res.to_dict(),
                    "new_version": new_rev.version,
                    "broadcast": broadcast.to_dict(),
                },
                config_hash=new_rev.config_hash,
            )
            rollback_info = {
                "rolled_back_to_version": new_rev.version,
                "new_config_hash": new_rev.config_hash,
                "broadcast": broadcast.to_dict(),
                "ledger_seq_no": receipt_entry.seq_no,
                "ledger_entry_hash": receipt_entry.entry_hash,
            }

        return {
            "srm": srm_res.to_dict(),
            "welford": welford_res.to_dict(),
            "breaker": breaker_res.to_dict(),
            "rollback": rollback_info,
        }

    def publish_policy(
        self,
        expected_version: int,
        policy_payload: dict[str, Any],
        operator: str = "release_engineer",
        note: str = "policy update",
    ) -> dict[str, Any]:
        """Publish new revision via optimistic lock and broadcast cache invalidation."""
        rev, broadcast = self.registry.publish_revision(
            RolloutCommand(
                expected_version=expected_version,
                policy_payload=policy_payload,
                operator=operator,
                note=note,
            )
        )
        return {
            "revision": rev.to_dict(),
            "broadcast": broadcast.to_dict(),
        }

    def export_ledger_snapshot(self, target_path: str | Path | None = None) -> dict[str, Any]:
        """Export hash-chained ledger atomically using os.replace."""
        receipt = self.ledger.export_snapshot_atomic(target_path or self._export_path)
        return receipt.to_dict()

    def run_demo(self) -> dict[str, Any]:
        """Execute clean demonstration flow over sample_data files."""
        root = _default_project_root()
        orders_doc = self._load_json(root / "sample_data" / "press_orders_mixed.json")
        srm_doc = self._load_json(root / "sample_data" / "color_srm_dirty.json")
        uplift_doc = self._load_json(root / "sample_data" / "margin_uplift_dirty.json")

        eval_ts = orders_doc["eval_timestamp"]
        decisions = [self.route_and_decide(order, eval_timestamp=eval_ts) for order in orders_doc["orders"]]
        guard = self.inspect_guardrails(
            observed_counts=srm_doc["srm_healthy"]["observed_counts"],
            expected_ratios=srm_doc["srm_healthy"]["expected_ratios"],
            delta_e_series=[1.58, 1.62, 1.65, 1.59, 1.61],
            telemetry_snapshot=srm_doc["healthy_snapshot"],
        )
        uplift_res = self.uplift.evaluate_uplift(
            control=uplift_doc["normal_uplift"]["control"],
            treatment=uplift_doc["normal_uplift"]["treatment"],
            model_logits=uplift_doc["extreme_positive_logits"],
        )
        chain = self.ledger.verify_chain()
        return {
            "mode": "demo",
            "active_revision": self.registry.get_active_revision().to_dict(),
            "decisions": decisions,
            "guardrail": guard,
            "uplift": uplift_res.to_dict(),
            "ledger_chain": chain.to_dict(),
        }

    def run_degraded_demo(self) -> dict[str, Any]:
        """Execute degraded/dirty demonstration covering OOD, SRM, Welford, empty buckets, and rollback."""
        root = _default_project_root()
        orders_doc = self._load_json(root / "sample_data" / "press_orders_mixed.json")
        srm_doc = self._load_json(root / "sample_data" / "color_srm_dirty.json")
        uplift_doc = self._load_json(root / "sample_data" / "margin_uplift_dirty.json")

        ood_order = orders_doc["orders"][-1]
        ood_decision = self.route_and_decide(ood_order, eval_timestamp=orders_doc["eval_timestamp"])

        welford_large_offset = self.watchdog.monitor_delta_e_series(
            srm_doc["delta_e_large_offset_series"], baseline_mean=1_000_001.2
        )
        welford_zero_var = self.watchdog.monitor_delta_e_series(
            srm_doc["delta_e_zero_variance_series"], baseline_mean=1.85
        )
        overlaps = self.matrix.detect_window_overlaps(
            [ImposeRuleSpec.from_dict(r) for r in uplift_doc["overlapping_window_rules"]]
        )
        empty_uplift = self.uplift.evaluate_uplift(
            control=uplift_doc["empty_bucket_case"]["control"],
            treatment=uplift_doc["empty_bucket_case"]["treatment"],
        )
        zero_conv_uplift = self.uplift.evaluate_uplift(
            control=uplift_doc["zero_conversion_case"]["control"],
            treatment=uplift_doc["zero_conversion_case"]["treatment"],
            model_logits=uplift_doc["extreme_negative_logits"],
        )
        guard_trip = self.inspect_guardrails(
            observed_counts=srm_doc["srm_skewed_dirty"]["observed_counts"],
            expected_ratios=srm_doc["srm_skewed_dirty"]["expected_ratios"],
            delta_e_series=srm_doc["delta_e_large_offset_series"],
            telemetry_snapshot=srm_doc["breached_snapshot"],
        )
        post_trip_decision = self.route_and_decide(orders_doc["orders"][0], eval_timestamp=orders_doc["eval_timestamp"])
        chain = self.ledger.verify_chain()

        return {
            "mode": "degraded",
            "ood_decision": ood_decision,
            "welford_large_offset": welford_large_offset.to_dict(),
            "welford_zero_variance": welford_zero_var.to_dict(),
            "window_overlaps": [w.to_dict() for w in overlaps],
            "empty_uplift_guard": empty_uplift.to_dict(),
            "zero_conversion_guard": zero_conv_uplift.to_dict(),
            "guardrail_trip": guard_trip,
            "post_rollback_decision": post_trip_decision,
            "ledger_chain": chain.to_dict(),
        }
