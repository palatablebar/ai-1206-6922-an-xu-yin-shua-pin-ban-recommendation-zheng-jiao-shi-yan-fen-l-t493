"""Color difference delta-E, complaint rate, and cut-waste automatic circuit breaker."""

from .contracts import (
    BreakerEvaluationResult,
    BreakerState,
    BreakerThresholdPolicy,
    ColorTelemetrySnapshot,
)
from .service import ColorFaultBreakerService

__all__ = [
    "BreakerEvaluationResult",
    "BreakerState",
    "BreakerThresholdPolicy",
    "ColorFaultBreakerService",
    "ColorTelemetrySnapshot",
]
