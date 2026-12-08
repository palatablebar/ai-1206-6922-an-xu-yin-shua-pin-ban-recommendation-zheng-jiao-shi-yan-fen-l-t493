"""Order spec cleaning, full/half-width normalization, and SHA-256 salted bucketing."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Any, Sequence

from .contracts import (
    BucketAllocation,
    CANONICAL_COLOR_MODES,
    CANONICAL_SHEET_FORMATS,
    CANONICAL_SUBSTRATES,
    LayerSaltConfig,
    NormalizedPressOrder,
    PressOrderInput,
    VALID_URGENCY_TIERS,
)

_GSM_PATTERN = re.compile(r"([0-9]+(?:\.[0-9]+)?)")
_COPIES_STRIP = re.compile(r"[,，\s张份印册本]")


class PressReqRouterService:
    """Cleans messy press intake specs and assigns deterministic orthogonal layer buckets."""

    def __init__(self, min_gsm: int = 45, max_gsm: int = 500, max_copies: int = 200_000) -> None:
        self._min_gsm = min_gsm
        self._max_gsm = max_gsm
        self._max_copies = max_copies

    @staticmethod
    def _nfkc_clean(text: Any) -> str:
        raw = unicodedata.normalize("NFKC", str(text or ""))
        return re.sub(r"\s+", " ", raw).strip()

    def _parse_gsm(self, raw_gsm: Any, notes: dict[str, str], reasons: list[str]) -> int:
        if isinstance(raw_gsm, bool) or raw_gsm is None:
            reasons.append("INVALID_PAPER_GSM")
            return 0
        if isinstance(raw_gsm, (int, float)):
            gsm_val = int(round(float(raw_gsm)))
        else:
            cleaned = self._nfkc_clean(raw_gsm)
            notes["paper_gsm_raw"] = cleaned
            match = _GSM_PATTERN.search(cleaned)
            if not match:
                reasons.append("INVALID_PAPER_GSM")
                return 0
            gsm_val = int(round(float(match.group(1))))
        if gsm_val < self._min_gsm or gsm_val > self._max_gsm:
            reasons.append("OUT_OF_RANGE_GSM")
        return gsm_val

    def _parse_copies(self, raw_copies: Any, notes: dict[str, str], reasons: list[str]) -> int:
        if isinstance(raw_copies, bool) or raw_copies is None:
            reasons.append("INVALID_RUN_COPIES")
            return 0
        if isinstance(raw_copies, (int, float)):
            copies_val = int(round(float(raw_copies)))
        else:
            cleaned = self._nfkc_clean(raw_copies)
            stripped = _COPIES_STRIP.sub("", cleaned)
            notes["run_copies_raw"] = cleaned
            if not stripped or not re.fullmatch(r"-?\d+(?:\.\d+)?", stripped):
                reasons.append("INVALID_RUN_COPIES")
                return 0
            copies_val = int(round(float(stripped)))
        if copies_val <= 0 or copies_val > self._max_copies:
            reasons.append("OUT_OF_RANGE_COPIES")
        return copies_val

    def _canonicalize_color(self, raw_color: str, notes: dict[str, str], reasons: list[str]) -> str:
        cleaned = self._nfkc_clean(raw_color).upper().replace(" ", "")
        if cleaned in CANONICAL_COLOR_MODES:
            mapped = CANONICAL_COLOR_MODES[cleaned]
            if mapped != raw_color:
                notes["color_spec_mapped"] = f"{raw_color}->{mapped}"
            return mapped
        if "专色" in cleaned or "SPOT" in cleaned or "PANTONE" in cleaned:
            notes["color_spec_mapped"] = f"{raw_color}->CMYK_PLUS_SPOT"
            return "CMYK_PLUS_SPOT"
        if "四色" in cleaned or "CMYK" in cleaned:
            mapped = "CMYK_4_4" if "双" in cleaned else "CMYK_4_0"
            notes["color_spec_mapped"] = f"{raw_color}->{mapped}"
            return mapped
        reasons.append("UNSUPPORTED_COLOR_MODE")
        return cleaned or "UNKNOWN"

    def _canonicalize_sheet(self, raw_sheet: str, notes: dict[str, str], reasons: list[str]) -> str:
        cleaned = self._nfkc_clean(raw_sheet).upper().replace(" ", "")
        if cleaned in CANONICAL_SHEET_FORMATS:
            mapped = CANONICAL_SHEET_FORMATS[cleaned]
            if mapped != raw_sheet:
                notes["sheet_format_mapped"] = f"{raw_sheet}->{mapped}"
            return mapped
        reasons.append("UNSUPPORTED_SHEET_FORMAT")
        return cleaned or "UNKNOWN"

    def _canonicalize_substrate(self, raw_substrate: str, notes: dict[str, str], reasons: list[str]) -> str:
        cleaned = self._nfkc_clean(raw_substrate)
        upper_key = cleaned.upper().replace(" ", "_")
        if cleaned in CANONICAL_SUBSTRATES:
            mapped = CANONICAL_SUBSTRATES[cleaned]
        elif upper_key in CANONICAL_SUBSTRATES:
            mapped = CANONICAL_SUBSTRATES[upper_key]
        else:
            reasons.append("UNKNOWN_SUBSTRATE")
            mapped = cleaned.lower().replace(" ", "_") or "unknown"
        if mapped != raw_substrate:
            notes["substrate_mapped"] = f"{raw_substrate}->{mapped}"
        return mapped

    def normalize_order(self, raw: dict[str, Any] | PressOrderInput) -> NormalizedPressOrder:
        """Normalize raw printing quote request into canonical specs with diagnostics."""
        if isinstance(raw, PressOrderInput):
            order_id = self._nfkc_clean(raw.press_order_id)
            tenant_id = self._nfkc_clean(raw.shop_tenant_id)
            raw_gsm = raw.paper_gsm
            raw_color = raw.color_spec
            raw_copies = raw.run_copies
            raw_sheet = raw.sheet_format
            raw_sub = raw.substrate_type
            raw_urgency = raw.urgency_tier
        else:
            order_id = self._nfkc_clean(raw.get("press_order_id", ""))
            tenant_id = self._nfkc_clean(raw.get("shop_tenant_id", ""))
            raw_gsm = raw.get("paper_gsm")
            raw_color = str(raw.get("color_spec", ""))
            raw_copies = raw.get("run_copies")
            raw_sheet = str(raw.get("sheet_format", ""))
            raw_sub = str(raw.get("substrate_type", ""))
            raw_urgency = str(raw.get("urgency_tier", "STANDARD"))

        reasons: list[str] = []
        notes: dict[str, str] = {}
        if not order_id:
            reasons.append("MISSING_ORDER_ID")
        if not tenant_id:
            reasons.append("MISSING_SHOP_TENANT_ID")

        gsm = self._parse_gsm(raw_gsm, notes, reasons)
        copies = self._parse_copies(raw_copies, notes, reasons)
        color_mode = self._canonicalize_color(raw_color, notes, reasons)
        sheet_format = self._canonicalize_sheet(raw_sheet, notes, reasons)
        substrate = self._canonicalize_substrate(raw_sub, notes, reasons)
        urgency = self._nfkc_clean(raw_urgency).upper() or "STANDARD"
        if urgency not in VALID_URGENCY_TIERS:
            reasons.append("INVALID_URGENCY_TIER")
            urgency = "STANDARD"

        routing_key = f"{tenant_id}|{order_id}|{substrate}|{sheet_format}|{color_mode}|{gsm}"
        valid = len(reasons) == 0
        return NormalizedPressOrder(
            press_order_id=order_id,
            shop_tenant_id=tenant_id,
            paper_gsm=gsm,
            color_mode=color_mode,
            run_copies=copies,
            sheet_format=sheet_format,
            substrate_type=substrate,
            urgency_tier=urgency,
            routing_key=routing_key,
            valid=valid,
            reason_codes=tuple(sorted(set(reasons))),
            cleaning_notes=notes,
        )

    @staticmethod
    def compute_bucket(routing_key: str, layer_id: str, salt: str, total_slots: int = 1000) -> int:
        """Compute deterministic bucket index in [0, total_slots) via salted SHA-256."""
        if total_slots <= 0:
            raise ValueError("total_slots must be positive")
        material = f"{salt}:{layer_id}:{routing_key}".encode("utf-8")
        digest = hashlib.sha256(material).digest()
        return int.from_bytes(digest[:8], "big") % total_slots

    def route_order(
        self,
        raw: dict[str, Any] | PressOrderInput,
        layers: Sequence[LayerSaltConfig],
    ) -> list[BucketAllocation]:
        """Normalize order and assign independent deterministic buckets across all active layers."""
        if not layers:
            raise ValueError("at least one orthogonal layer config is required")
        normalized = self.normalize_order(raw)
        allocations: list[BucketAllocation] = []
        for layer in layers:
            bucket = self.compute_bucket(
                routing_key=normalized.routing_key,
                layer_id=layer.layer_id,
                salt=layer.salt,
                total_slots=layer.total_slots,
            )
            salt_digest = hashlib.sha256(f"{layer.layer_id}:{layer.salt}".encode("utf-8")).hexdigest()[:12]
            allocations.append(
                BucketAllocation(
                    layer_id=layer.layer_id,
                    bucket_id=bucket,
                    total_slots=layer.total_slots,
                    routing_key=normalized.routing_key,
                    salt_digest=salt_digest,
                    normalized_order=normalized,
                )
            )
        return allocations
