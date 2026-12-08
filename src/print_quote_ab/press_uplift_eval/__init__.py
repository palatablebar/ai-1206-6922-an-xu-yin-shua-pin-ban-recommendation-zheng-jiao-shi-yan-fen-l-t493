"""Shifted LogSumExp margin uplift evaluation with empty and zero-conversion guards."""

from .contracts import ArmMarginBucket, LogSumExpOutput, UpliftEvaluationReport
from .service import PressUpliftEvalService, shifted_logsumexp, shifted_softmax, wilson_interval

__all__ = [
    "ArmMarginBucket",
    "LogSumExpOutput",
    "PressUpliftEvalService",
    "UpliftEvaluationReport",
    "shifted_logsumexp",
    "shifted_softmax",
    "wilson_interval",
]
