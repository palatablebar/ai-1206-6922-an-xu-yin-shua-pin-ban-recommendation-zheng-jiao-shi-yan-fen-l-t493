"""Data contracts for printing imposition order normalization and salted routing."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


CANONICAL_COLOR_MODES: dict[str, str] = {
    "CMYK": "CMYK_4_0",
    "4+0": "CMYK_4_0",
    "4C": "CMYK_4_0",
    "四色单面": "CMYK_4_0",
    "单面四色": "CMYK_4_0",
    "4+4": "CMYK_4_4",
    "CMYK_4_4": "CMYK_4_4",
    "CMYK_4_0": "CMYK_4_0",
    "四色双面": "CMYK_4_4",
    "双面四色": "CMYK_4_4",
    "4+1": "CMYK_PLUS_SPOT",
    "CMYK+专色": "CMYK_PLUS_SPOT",
    "CMYK+SPOT": "CMYK_PLUS_SPOT",
    "CMYK_PLUS_SPOT": "CMYK_PLUS_SPOT",
    "专色": "CMYK_PLUS_SPOT",
    "PANTONE": "CMYK_PLUS_SPOT",
    "1+0": "MONO_1_0",
    "MONO": "MONO_1_0",
    "MONO_1_0": "MONO_1_0",
    "黑白单面": "MONO_1_0",
    "1+1": "MONO_1_1",
    "MONO_1_1": "MONO_1_1",
    "黑白双面": "MONO_1_1",
}

CANONICAL_SHEET_FORMATS: dict[str, str] = {
    "A4": "A4",
    "A3": "A3",
    "大度16开": "QUARTO_16K",
    "16K": "QUARTO_16K",
    "QUARTO_16K": "QUARTO_16K",
    "大度8开": "FOLIO_8K",
    "正度8开": "FOLIO_8K",
    "8K": "FOLIO_8K",
    "FOLIO_8K": "FOLIO_8K",
    "对开": "B2_HALF_SHEET",
    "B2": "B2_HALF_SHEET",
    "B2_HALF_SHEET": "B2_HALF_SHEET",
    "全开": "B1_FULL_SHEET",
    "B1": "B1_FULL_SHEET",
    "B1_FULL_SHEET": "B1_FULL_SHEET",
}

CANONICAL_SUBSTRATES: dict[str, str] = {
    "铜版纸": "coated_art",
    "COATED_ART": "coated_art",
    "双胶纸": "uncoated_offset",
    "书写纸": "uncoated_offset",
    "UNCOATED_OFFSET": "uncoated_offset",
    "白卡纸": "ivory_card",
    "IVORY_CARD": "ivory_card",
    "牛皮纸": "kraft_board",
    "KRAFT_BOARD": "kraft_board",
    "哑粉纸": "matte_art",
    "MATTE_ART": "matte_art",
}

VALID_URGENCY_TIERS = {"ECONOMY", "STANDARD", "RUSH"}


@dataclass(frozen=True)
class LayerSaltConfig:
    """Orthogonal experiment layer configuration used for salted hashing."""

    layer_id: str
    salt: str
    total_slots: int = 1000
    description: str = ""


@dataclass(frozen=True)
class PressOrderInput:
    """Raw order intake record submitted by print shop intake clerk."""

    press_order_id: str
    shop_tenant_id: str
    paper_gsm: Any
    color_spec: str
    run_copies: Any
    sheet_format: str
    substrate_type: str
    urgency_tier: str = "STANDARD"
    unit_price_yuan: float = 0.0
    estimated_margin_rate: float = 0.0


@dataclass(frozen=True)
class NormalizedPressOrder:
    """Cleaned and canonicalized printing imposition order."""

    press_order_id: str
    shop_tenant_id: str
    paper_gsm: int
    color_mode: str
    run_copies: int
    sheet_format: str
    substrate_type: str
    urgency_tier: str
    routing_key: str
    valid: bool
    reason_codes: tuple[str, ...] = ()
    cleaning_notes: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize normalized order to JSON-friendly dictionary."""
        return {
            "press_order_id": self.press_order_id,
            "shop_tenant_id": self.shop_tenant_id,
            "paper_gsm": self.paper_gsm,
            "color_mode": self.color_mode,
            "run_copies": self.run_copies,
            "sheet_format": self.sheet_format,
            "substrate_type": self.substrate_type,
            "urgency_tier": self.urgency_tier,
            "routing_key": self.routing_key,
            "valid": self.valid,
            "reason_codes": list(self.reason_codes),
            "cleaning_notes": dict(self.cleaning_notes),
        }


@dataclass(frozen=True)
class BucketAllocation:
    """Deterministic orthogonal bucket assignment for one experiment layer."""

    layer_id: str
    bucket_id: int
    total_slots: int
    routing_key: str
    salt_digest: str
    normalized_order: NormalizedPressOrder

    def to_dict(self) -> dict[str, Any]:
        """Serialize allocation to dictionary."""
        return {
            "layer_id": self.layer_id,
            "bucket_id": self.bucket_id,
            "total_slots": self.total_slots,
            "routing_key": self.routing_key,
            "salt_digest": self.salt_digest,
            "press_order_id": self.normalized_order.press_order_id,
            "paper_gsm": self.normalized_order.paper_gsm,
            "color_mode": self.normalized_order.color_mode,
            "run_copies": self.normalized_order.run_copies,
            "valid": self.normalized_order.valid,
            "reason_codes": list(self.normalized_order.reason_codes),
        }
