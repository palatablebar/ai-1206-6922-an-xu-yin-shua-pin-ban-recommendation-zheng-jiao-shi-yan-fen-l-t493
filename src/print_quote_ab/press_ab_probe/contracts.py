"""Data contracts for temperature-scaled calibration and Helmholtz free-energy OOD probe."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


DEFAULT_ALLOWED_SUBSTRATES = (
    "coated_art",
    "uncoated_offset",
    "ivory_card",
    "kraft_board",
    "matte_art",
)

DEFAULT_ALLOWED_COLOR_MODES = (
    "CMYK_4_0",
    "CMYK_4_4",
    "CMYK_PLUS_SPOT",
    "MONO_1_0",
    "MONO_1_1",
)

DEFAULT_ALLOWED_SHEET_FORMATS = (
    "A4",
    "A3",
    "FOLIO_8K",
    "QUARTO_16K",
    "B2_HALF_SHEET",
    "B1_FULL_SHEET",
)

CONTAMINATION_PREFIXES = ("qa_", "synthetic_", "replay_probe", "bot_", "shadow_test")


@dataclass(frozen=True)
class ProbePolicyConfig:
    """Domain whitelist and Helmholtz energy OOD thresholds for quote probe."""

    temperature: float = 1.4
    free_energy_threshold: float = -2.0
    min_gsm: int = 45
    max_gsm: int = 500
    max_copies: int = 200_000
    allowed_substrates: tuple[str, ...] = DEFAULT_ALLOWED_SUBSTRATES
    allowed_color_modes: tuple[str, ...] = DEFAULT_ALLOWED_COLOR_MODES
    allowed_sheet_formats: tuple[str, ...] = DEFAULT_ALLOWED_SHEET_FORMATS

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ProbePolicyConfig:
        """Build probe policy from configuration dictionary."""
        return cls(
            temperature=float(raw.get("temperature", 1.4)),
            free_energy_threshold=float(raw.get("free_energy_threshold", -2.0)),
            min_gsm=int(raw.get("min_gsm", 45)),
            max_gsm=int(raw.get("max_gsm", 500)),
            max_copies=int(raw.get("max_copies", 200_000)),
            allowed_substrates=tuple(raw.get("allowed_substrates", DEFAULT_ALLOWED_SUBSTRATES)),
            allowed_color_modes=tuple(raw.get("allowed_color_modes", DEFAULT_ALLOWED_COLOR_MODES)),
            allowed_sheet_formats=tuple(raw.get("allowed_sheet_formats", DEFAULT_ALLOWED_SHEET_FORMATS)),
        )


@dataclass(frozen=True)
class PressProbeInput:
    """Normalized printing order attributes and raw scorer logits for OOD probing."""

    press_order_id: str
    shop_tenant_id: str
    substrate_type: str
    color_mode: str
    sheet_format: str
    paper_gsm: int
    run_copies: int
    quote_logits: tuple[float, ...]
    contamination_tag: str = ""


@dataclass(frozen=True)
class CalibrationBinStats:
    """Single bin metrics for Expected Calibration Error computation."""

    bin_index: int
    lower_bound: float
    upper_bound: float
    sample_count: int
    avg_confidence: float
    empirical_accuracy: float
    abs_gap: float


@dataclass(frozen=True)
class EceCalibrationReport:
    """Temperature-scaled ECE calibration report across probability bins."""

    temperature: float
    sample_count: int
    ece_score: float
    bins: tuple[CalibrationBinStats, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize ECE calibration report."""
        return {
            "temperature": self.temperature,
            "sample_count": self.sample_count,
            "ece_score": round(self.ece_score, 6),
            "non_empty_bins": sum(1 for b in self.bins if b.sample_count > 0),
        }


@dataclass(frozen=True)
class OodProbeResult:
    """OOD rejection and traffic contamination verdict for one printing quote order."""

    press_order_id: str
    ood_rejected: bool
    contaminated: bool
    helmholtz_free_energy: float
    free_energy_threshold: float
    calibrated_probabilities: tuple[float, ...]
    max_calibrated_confidence: float
    fallback_action: str
    reason_codes: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize OOD probe result."""
        return {
            "press_order_id": self.press_order_id,
            "ood_rejected": self.ood_rejected,
            "contaminated": self.contaminated,
            "helmholtz_free_energy": round(self.helmholtz_free_energy, 6),
            "free_energy_threshold": self.free_energy_threshold,
            "calibrated_probabilities": [round(p, 6) for p in self.calibrated_probabilities],
            "max_calibrated_confidence": round(self.max_calibrated_confidence, 6),
            "fallback_action": self.fallback_action,
            "reason_codes": list(self.reason_codes),
        }
