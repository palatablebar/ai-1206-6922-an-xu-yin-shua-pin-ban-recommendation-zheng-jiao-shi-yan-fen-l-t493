"""Data contracts for imposition quote targeting, spec clustering, and voucher receipts."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


ORDER_KIND_FORMAL = "FORMAL"
ORDER_KIND_PROBE = "PROBE"
VALID_ORDER_KINDS = (ORDER_KIND_FORMAL, ORDER_KIND_PROBE)

# Rule exclusion reason codes recorded on the quote receipt.
RULE_DISABLED = "RULE_DISABLED"
SUBSTRATE_MISMATCH = "SUBSTRATE_MISMATCH"
SHEET_FORMAT_MISMATCH = "SHEET_FORMAT_MISMATCH"
GROUP_NOT_TARGETED = "GROUP_NOT_TARGETED"

# Assignment scopes: coarse tenant-cluster sharing vs whale tenant spec sharding.
SCOPE_TENANT_CLUSTER = "TENANT_CLUSTER"
SCOPE_TENANT_SPEC_SHARD = "TENANT_SPEC_SHARD"

# Quote receipt decision statuses.
STATUS_QUOTED = "QUOTED"
STATUS_QUOTED_FALLBACK = "QUOTED_FALLBACK"
STATUS_PROBE_SIMULATED = "PROBE_SIMULATED"
STATUS_DUPLICATE_REPLAY = "DUPLICATE_REPLAY"
STATUS_INVALID_REJECTED = "INVALID_ORDER_REJECTED"
STATUS_OOD_REJECTED = "OOD_REJECTED_MANUAL_FALLBACK"


@dataclass(frozen=True)
class QuoteTargetingRule:
    """Single quote strategy rule targeted by substrate, sheet format, and experiment group."""

    rule_id: str
    strategy_code: str
    target_substrates: tuple[str, ...] = ()
    target_sheet_formats: tuple[str, ...] = ()
    target_group_ids: tuple[int, ...] = ()
    quote_params: dict[str, Any] = field(default_factory=dict)
    priority_boost: int = 0
    enabled: bool = True

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> QuoteTargetingRule:
        """Build QuoteTargetingRule from configuration dictionary."""
        return cls(
            rule_id=str(raw["rule_id"]),
            strategy_code=str(raw["strategy_code"]),
            target_substrates=tuple(str(x) for x in raw.get("target_substrates", ())),
            target_sheet_formats=tuple(str(x) for x in raw.get("target_sheet_formats", ())),
            target_group_ids=tuple(int(x) for x in raw.get("target_group_ids", ())),
            quote_params=dict(raw.get("quote_params", {})),
            priority_boost=int(raw.get("priority_boost", 0)),
            enabled=bool(raw.get("enabled", True)),
        )


@dataclass(frozen=True)
class QuoteRouterPolicy:
    """Spec-cluster grouping and whale-tenant sharding policy for the quote router."""

    salt: str = "quote-target-salt-2026"
    default_group_count: int = 8
    gsm_band_width: int = 50
    whale_tenants: tuple[str, ...] = ()
    fallback_strategy: str = "BASELINE_SAFE_IMPOSITION"

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> QuoteRouterPolicy:
        """Build quote router policy from configuration dictionary."""
        return cls(
            salt=str(raw.get("salt", "quote-target-salt-2026")),
            default_group_count=int(raw.get("default_group_count", 8)),
            gsm_band_width=int(raw.get("gsm_band_width", 50)),
            whale_tenants=tuple(str(x) for x in raw.get("whale_tenants", ())),
            fallback_strategy=str(raw.get("fallback_strategy", "BASELINE_SAFE_IMPOSITION")),
        )


@dataclass(frozen=True)
class SpecClusterAssignment:
    """Deterministic spec-cluster and experiment-group assignment for one order spec."""

    cluster_id: str
    substrate_type: str
    sheet_format: str
    gsm_band: str
    color_family: str
    assignment_scope: str
    assignment_key: str
    group_id: int
    group_count: int

    def to_dict(self) -> dict[str, Any]:
        """Serialize assignment to dictionary."""
        return {
            "cluster_id": self.cluster_id,
            "substrate_type": self.substrate_type,
            "sheet_format": self.sheet_format,
            "gsm_band": self.gsm_band,
            "color_family": self.color_family,
            "assignment_scope": self.assignment_scope,
            "assignment_key": self.assignment_key,
            "group_id": self.group_id,
            "group_count": self.group_count,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> SpecClusterAssignment:
        """Rebuild assignment from serialized dictionary."""
        return cls(
            cluster_id=str(raw["cluster_id"]),
            substrate_type=str(raw["substrate_type"]),
            sheet_format=str(raw["sheet_format"]),
            gsm_band=str(raw["gsm_band"]),
            color_family=str(raw["color_family"]),
            assignment_scope=str(raw["assignment_scope"]),
            assignment_key=str(raw["assignment_key"]),
            group_id=int(raw["group_id"]),
            group_count=int(raw["group_count"]),
        )


@dataclass(frozen=True)
class QuoteRuleExclusion:
    """Audit record of a rule excluded from quoting with its first failing reason."""

    rule_id: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize exclusion to dictionary."""
        return {"rule_id": self.rule_id, "reason": self.reason}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> QuoteRuleExclusion:
        """Rebuild exclusion from serialized dictionary."""
        return cls(rule_id=str(raw["rule_id"]), reason=str(raw["reason"]))


@dataclass(frozen=True)
class QuoteReceipt:
    """Quote receipt stating targeting hit, experiment group, and voucher credential."""

    receipt_id: str
    decision_status: str
    order_kind: str
    press_order_id: str
    shop_tenant_id: str
    config_version: int
    config_hash: str
    spec_cluster: SpecClusterAssignment | None
    strategy_code: str
    targeting_hit: dict[str, Any] | None
    excluded_rules: tuple[QuoteRuleExclusion, ...]
    voucher_id: str | None
    ledger_seq_no: int | None
    ledger_entry_hash: str | None
    idempotent_replay: bool
    diagnostics: tuple[str, ...] = ()
    original_decision_status: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize receipt to JSON-friendly dictionary."""
        return {
            "receipt_id": self.receipt_id,
            "decision_status": self.decision_status,
            "order_kind": self.order_kind,
            "press_order_id": self.press_order_id,
            "shop_tenant_id": self.shop_tenant_id,
            "config_version": self.config_version,
            "config_hash": self.config_hash,
            "spec_cluster": self.spec_cluster.to_dict() if self.spec_cluster else None,
            "strategy_code": self.strategy_code,
            "targeting_hit": dict(self.targeting_hit) if self.targeting_hit else None,
            "excluded_rules": [e.to_dict() for e in self.excluded_rules],
            "voucher_id": self.voucher_id,
            "ledger_seq_no": self.ledger_seq_no,
            "ledger_entry_hash": self.ledger_entry_hash,
            "idempotent_replay": self.idempotent_replay,
            "diagnostics": list(self.diagnostics),
            "original_decision_status": self.original_decision_status,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> QuoteReceipt:
        """Rebuild receipt from its serialized dictionary (used for idempotent replay)."""
        cluster_raw = raw.get("spec_cluster")
        return cls(
            receipt_id=str(raw["receipt_id"]),
            decision_status=str(raw["decision_status"]),
            order_kind=str(raw["order_kind"]),
            press_order_id=str(raw["press_order_id"]),
            shop_tenant_id=str(raw["shop_tenant_id"]),
            config_version=int(raw["config_version"]),
            config_hash=str(raw["config_hash"]),
            spec_cluster=SpecClusterAssignment.from_dict(cluster_raw) if cluster_raw else None,
            strategy_code=str(raw["strategy_code"]),
            targeting_hit=dict(raw["targeting_hit"]) if raw.get("targeting_hit") else None,
            excluded_rules=tuple(QuoteRuleExclusion.from_dict(e) for e in raw.get("excluded_rules", ())),
            voucher_id=raw.get("voucher_id"),
            ledger_seq_no=int(raw["ledger_seq_no"]) if raw.get("ledger_seq_no") is not None else None,
            ledger_entry_hash=raw.get("ledger_entry_hash"),
            idempotent_replay=bool(raw.get("idempotent_replay", False)),
            diagnostics=tuple(str(x) for x in raw.get("diagnostics", ())),
            original_decision_status=raw.get("original_decision_status"),
        )
