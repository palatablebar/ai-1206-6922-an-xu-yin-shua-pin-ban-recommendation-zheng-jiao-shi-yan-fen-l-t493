"""Pearson chi-square SRM detector and single-pass Welford delta-E monitor."""

from .contracts import (
    ArmTrafficObservation,
    DeltaEWelfordReport,
    SrmCheckResult,
    WelfordAccumulatorState,
)
from .service import SrmRatioWatchdogService, WelfordSeriesTracker, chi_square_upper_tail_p

__all__ = [
    "ArmTrafficObservation",
    "DeltaEWelfordReport",
    "SrmCheckResult",
    "SrmRatioWatchdogService",
    "WelfordAccumulatorState",
    "WelfordSeriesTracker",
    "chi_square_upper_tail_p",
]
