"""Spec-cluster quote grouping, substrate/format targeting, and idempotent voucher booking."""

from __future__ import annotations

from dataclasses import replace
import hashlib
import json
from typing import Any, Sequence
import uuid

from print_quote_ab.impose_ab_ledger import ImposeAbLedgerService
from print_quote_ab.press_req_router import NormalizedPressOrder
from print_quote_ab.sqlite_ledger import SqliteLedgerStore, utc_now_iso

from .contracts import (
    GROUP_NOT_TARGETED,
    ORDER_KIND_FORMAL,
    ORDER_KIND_PROBE,
    QuoteReceipt,
    QuoteRuleExclusion,
    QuoteRouterPolicy,
    QuoteTargetingRule,
    RULE_DISABLED,
    SCOPE_TENANT_CLUSTER,
    SCOPE_TENANT_SPEC_SHARD,
    SHEET_FORMAT_MISMATCH,
    STATUS_DUPLICATE_REPLAY,
    STATUS_INVALID_REJECTED,
    STATUS_OOD_REJECTED,
    STATUS_PROBE_SIMULATED,
    STATUS_QUOTED,
    STATUS_QUOTED_FALLBACK,
    SUBSTRATE_MISMATCH,
    SpecClusterAssignment,
)


class ImposeQuoteRouterService:
    """Routes quote requests into reproducible spec-cluster groups and books formal vouchers."""

    def __init__(self, store: SqliteLedgerStore, ledger: ImposeAbLedgerService) -> None:
        self._store = store
        self._ledger = ledger

    @staticmethod
    def gsm_band_of(paper_gsm: int, band_width: int) -> str:
        """Map paper gsm to a coarse band label such as GSM_150_200."""
        width = max(1, int(band_width))
        lo = (int(paper_gsm) // width) * width
        return f"GSM_{lo}_{lo + width}"

    @staticmethod
    def color_family_of(color_mode: str) -> str:
        """Map canonical color mode to a coarse family used for whale sharding."""
        mode = str(color_mode or "").upper()
        if "SPOT" in mode:
            return "SPOT"
        if mode.startswith("MONO"):
            return "MONO"
        if mode.startswith("CMYK"):
            return "CMYK"
        return "OTHER"

    @staticmethod
    def compute_group(assignment_key: str, config_version: int, salt: str, group_count: int) -> int:
        """Compute deterministic experiment group in [0, group_count) via salted SHA-256.

        The hash material is ``salt:config_version:assignment_key`` and deliberately
        excludes the press order id, so re-checking the same tenant+spec under the
        same policy version always reproduces the same group.
        """
        if group_count <= 0:
            raise ValueError("group_count must be positive")
        material = f"{salt}:{int(config_version)}:{assignment_key}".encode("utf-8")
        digest = hashlib.sha256(material).digest()
        return int.from_bytes(digest[:8], "big") % group_count

    def compute_assignment(
        self,
        norm: NormalizedPressOrder,
        policy: QuoteRouterPolicy,
        config_version: int,
    ) -> SpecClusterAssignment:
        """Assign the order spec to a shared cluster group, sharding whale tenants finer.

        Specs sharing the same canonical (substrate_type, sheet_format) cluster share a
        group. Regular tenants use the coarse key ``tenant|cluster`` so similar orders
        stay together; whale tenants are refined to ``tenant|cluster|gsm_band|color_family``
        so one giant printer is spread across groups instead of dominating a single one.
        """
        cluster_id = f"{norm.substrate_type}|{norm.sheet_format}"
        gsm_band = self.gsm_band_of(norm.paper_gsm, policy.gsm_band_width)
        color_family = self.color_family_of(norm.color_mode)
        if norm.shop_tenant_id in policy.whale_tenants:
            scope = SCOPE_TENANT_SPEC_SHARD
            key = f"{norm.shop_tenant_id}|{cluster_id}|{gsm_band}|{color_family}"
        else:
            scope = SCOPE_TENANT_CLUSTER
            key = f"{norm.shop_tenant_id}|{cluster_id}"
        group_id = self.compute_group(
            assignment_key=key,
            config_version=config_version,
            salt=policy.salt,
            group_count=policy.default_group_count,
        )
        return SpecClusterAssignment(
            cluster_id=cluster_id,
            substrate_type=norm.substrate_type,
            sheet_format=norm.sheet_format,
            gsm_band=gsm_band,
            color_family=color_family,
            assignment_scope=scope,
            assignment_key=key,
            group_id=group_id,
            group_count=policy.default_group_count,
        )

    @staticmethod
    def select_rule(
        rules: Sequence[QuoteTargetingRule],
        norm: NormalizedPressOrder,
        group_id: int,
    ) -> tuple[QuoteTargetingRule | None, tuple[QuoteRuleExclusion, ...]]:
        """Hard-filter rules by substrate/format/group targeting, then rank deterministically.

        Rules whose substrate or sheet-format targeting does not match the order spec
        are excluded from quoting entirely and recorded with their failing reason.
        """
        candidates: list[QuoteTargetingRule] = []
        exclusions: list[QuoteRuleExclusion] = []
        for rule in rules:
            if not rule.enabled:
                exclusions.append(QuoteRuleExclusion(rule.rule_id, RULE_DISABLED))
                continue
            if rule.target_substrates and norm.substrate_type not in rule.target_substrates:
                exclusions.append(QuoteRuleExclusion(rule.rule_id, SUBSTRATE_MISMATCH))
                continue
            if rule.target_sheet_formats and norm.sheet_format not in rule.target_sheet_formats:
                exclusions.append(QuoteRuleExclusion(rule.rule_id, SHEET_FORMAT_MISMATCH))
                continue
            if rule.target_group_ids and group_id not in rule.target_group_ids:
                exclusions.append(QuoteRuleExclusion(rule.rule_id, GROUP_NOT_TARGETED))
                continue
            candidates.append(rule)
        candidates.sort(key=lambda r: (-r.priority_boost, r.rule_id))
        winner = candidates[0] if candidates else None
        return winner, tuple(sorted(exclusions, key=lambda e: (e.rule_id, e.reason)))

    def reject_invalid_order(
        self,
        norm: NormalizedPressOrder,
        config_version: int,
        config_hash: str,
        order_kind: str,
    ) -> QuoteReceipt:
        """Build a rejection receipt for an invalid order without booking anything."""
        diagnostics = tuple(sorted(set(norm.reason_codes))) + ("QUOTE_NOT_BOOKED_INVALID_ORDER",)
        return QuoteReceipt(
            receipt_id=f"QRC-{uuid.uuid4().hex[:12].upper()}",
            decision_status=STATUS_INVALID_REJECTED,
            order_kind=order_kind,
            press_order_id=norm.press_order_id,
            shop_tenant_id=norm.shop_tenant_id,
            config_version=config_version,
            config_hash=config_hash,
            spec_cluster=None,
            strategy_code="MANUAL_PREPRESS_QUOTE",
            targeting_hit=None,
            excluded_rules=(),
            voucher_id=None,
            ledger_seq_no=None,
            ledger_entry_hash=None,
            idempotent_replay=False,
            diagnostics=diagnostics,
        )

    def ood_rejected_receipt(
        self,
        norm: NormalizedPressOrder,
        config_version: int,
        config_hash: str,
        order_kind: str,
        probe_reason_codes: Sequence[str],
    ) -> QuoteReceipt:
        """Build an OOD rejection receipt; no voucher is consumed for OOD orders."""
        diagnostics = tuple(sorted(set(probe_reason_codes))) + ("QUOTE_NOT_BOOKED_OOD_REJECTED",)
        return QuoteReceipt(
            receipt_id=f"QRC-{uuid.uuid4().hex[:12].upper()}",
            decision_status=STATUS_OOD_REJECTED,
            order_kind=order_kind,
            press_order_id=norm.press_order_id,
            shop_tenant_id=norm.shop_tenant_id,
            config_version=config_version,
            config_hash=config_hash,
            spec_cluster=None,
            strategy_code="MANUAL_PREPRESS_QUOTE",
            targeting_hit=None,
            excluded_rules=(),
            voucher_id=None,
            ledger_seq_no=None,
            ledger_entry_hash=None,
            idempotent_replay=False,
            diagnostics=diagnostics,
        )

    def quote_order(
        self,
        norm: NormalizedPressOrder,
        rules: Sequence[QuoteTargetingRule],
        policy: QuoteRouterPolicy,
        config_version: int,
        config_hash: str,
        order_kind: str = ORDER_KIND_FORMAL,
        force_fallback: bool = False,
        fallback_reason: str = "",
    ) -> QuoteReceipt:
        """Compute targeted quote; formal orders are booked idempotently, probes are not."""
        if not norm.valid:
            return self.reject_invalid_order(norm, config_version, config_hash, order_kind)

        assignment = self.compute_assignment(norm, policy, config_version)
        winner, exclusions = self.select_rule(rules, norm, assignment.group_id)

        diagnostics: list[str] = []
        targeting_hit: dict[str, Any] | None = None
        if force_fallback:
            strategy_code = policy.fallback_strategy
            diagnostics.append("BREAKER_FALLBACK_ACTIVE")
            if fallback_reason:
                diagnostics.append(f"FALLBACK_REASON:{fallback_reason}")
            status = STATUS_QUOTED_FALLBACK
        elif winner is None:
            strategy_code = policy.fallback_strategy
            diagnostics.append("NO_TARGETED_RULE_FALLBACK")
            status = STATUS_QUOTED_FALLBACK
        else:
            strategy_code = winner.strategy_code
            targeting_hit = {
                "rule_id": winner.rule_id,
                "substrate_target_hit": True,
                "sheet_format_target_hit": True,
                "group_target_hit": True,
                "quote_params": dict(winner.quote_params),
            }
            status = STATUS_QUOTED

        if order_kind == ORDER_KIND_PROBE:
            diagnostics.append("PROBE_SIMULATION_NO_VOUCHER")
            return QuoteReceipt(
                receipt_id=f"QRC-{uuid.uuid4().hex[:12].upper()}",
                decision_status=STATUS_PROBE_SIMULATED,
                order_kind=ORDER_KIND_PROBE,
                press_order_id=norm.press_order_id,
                shop_tenant_id=norm.shop_tenant_id,
                config_version=config_version,
                config_hash=config_hash,
                spec_cluster=assignment,
                strategy_code=strategy_code,
                targeting_hit=targeting_hit,
                excluded_rules=exclusions,
                voucher_id=None,
                ledger_seq_no=None,
                ledger_entry_hash=None,
                idempotent_replay=False,
                diagnostics=tuple(diagnostics),
            )

        return self._book_formal_quote(
            norm=norm,
            assignment=assignment,
            strategy_code=strategy_code,
            targeting_hit=targeting_hit,
            exclusions=exclusions,
            diagnostics=tuple(diagnostics),
            status=status,
            config_version=config_version,
            config_hash=config_hash,
        )

    def _book_formal_quote(
        self,
        norm: NormalizedPressOrder,
        assignment: SpecClusterAssignment,
        strategy_code: str,
        targeting_hit: dict[str, Any] | None,
        exclusions: tuple[QuoteRuleExclusion, ...],
        diagnostics: tuple[str, ...],
        status: str,
        config_version: int,
        config_hash: str,
    ) -> QuoteReceipt:
        """Book a formal quote voucher and hash-chain entry atomically, deduping retries.

        The UNIQUE(tenant_id, press_order_id, config_version) constraint anchors
        idempotency: concurrent retries of the same formal order replay the stored
        receipt instead of booking a second voucher or ledger entry.
        """
        with self._store.begin_immediate() as conn:
            row = conn.execute(
                """
                SELECT receipt_json FROM quote_vouchers
                WHERE tenant_id = ? AND press_order_id = ? AND config_version = ?
                """,
                (norm.shop_tenant_id, norm.press_order_id, config_version),
            ).fetchone()
            if row is not None:
                stored = QuoteReceipt.from_dict(json.loads(row["receipt_json"]))
                return replace(
                    stored,
                    decision_status=STATUS_DUPLICATE_REPLAY,
                    original_decision_status=stored.decision_status,
                    idempotent_replay=True,
                )

            receipt_id = f"QRC-{uuid.uuid4().hex[:12].upper()}"
            created_at = utc_now_iso()
            cur = conn.execute(
                """
                INSERT INTO quote_vouchers (
                    voucher_id, tenant_id, press_order_id, config_version, config_hash,
                    cluster_id, assignment_scope, group_id, group_count,
                    strategy_code, rule_id, ledger_seq_no, receipt_json, created_at_utc
                ) VALUES ('PENDING', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, '', ?)
                """,
                (
                    norm.shop_tenant_id,
                    norm.press_order_id,
                    config_version,
                    config_hash,
                    assignment.cluster_id,
                    assignment.assignment_scope,
                    assignment.group_id,
                    assignment.group_count,
                    strategy_code,
                    (targeting_hit or {}).get("rule_id", "FALLBACK_DEFAULT"),
                    created_at,
                ),
            )
            voucher_seq = int(cur.lastrowid)
            voucher_id = f"QVH-{config_version:04d}-{voucher_seq:06d}"

            partial = QuoteReceipt(
                receipt_id=receipt_id,
                decision_status=status,
                order_kind=ORDER_KIND_FORMAL,
                press_order_id=norm.press_order_id,
                shop_tenant_id=norm.shop_tenant_id,
                config_version=config_version,
                config_hash=config_hash,
                spec_cluster=assignment,
                strategy_code=strategy_code,
                targeting_hit=targeting_hit,
                excluded_rules=exclusions,
                voucher_id=voucher_id,
                ledger_seq_no=None,
                ledger_entry_hash=None,
                idempotent_replay=False,
                diagnostics=diagnostics,
            )
            chain_entry = self._ledger.append_entry_in_tx(
                conn,
                entry_type="QUOTE_VOUCHER",
                press_order_id=norm.press_order_id,
                payload={"quote_receipt": partial.to_dict()},
                config_hash=config_hash,
            )
            final_receipt = replace(
                partial,
                ledger_seq_no=chain_entry.seq_no,
                ledger_entry_hash=chain_entry.entry_hash,
            )
            conn.execute(
                """
                UPDATE quote_vouchers
                SET voucher_id = ?, ledger_seq_no = ?, receipt_json = ?
                WHERE voucher_seq = ?
                """,
                (
                    voucher_id,
                    chain_entry.seq_no,
                    json.dumps(final_receipt.to_dict(), ensure_ascii=False, sort_keys=True),
                    voucher_seq,
                ),
            )
        return final_receipt
