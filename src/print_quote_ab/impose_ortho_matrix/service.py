"""Deterministic imposition matrix arbitration with half-open UTC window validation."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Sequence

from .contracts import (
    ArbitrationConflict,
    ArbitrationDecision,
    ImposeRuleSpec,
    PRIORITY_TIER_RANK,
    PriorityTier,
    WindowOverlapWarning,
)


def parse_utc_epoch(ts: str | float | int) -> float:
    """Parse ISO-8601 timestamp with explicit Z/offset or epoch seconds into UTC epoch."""
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        return float(ts)
    text = str(ts).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).timestamp()


class ImposeOrthoMatrixService:
    """Arbitrates overlapping orthogonal/mutex imposition rules deterministically."""

    def __init__(self, initial_config_hash: str = "bootstrap-v1") -> None:
        self._config_hash = initial_config_hash
        self._compiled_cache: dict[str, tuple[ImposeRuleSpec, ...]] = {}
        self._invalidation_count = 0

    @property
    def active_config_hash(self) -> str:
        """Current config_hash tracked by matrix service."""
        return self._config_hash

    @property
    def invalidation_count(self) -> int:
        """Number of cache invalidation broadcasts processed."""
        return self._invalidation_count

    @property
    def cache_size(self) -> int:
        """Number of compiled rule sets currently cached."""
        return len(self._compiled_cache)

    def invalidate_cache(self, new_config_hash: str) -> None:
        """Invalidate cached matrix rules when policy version or breaker state changes."""
        self._compiled_cache.clear()
        self._config_hash = new_config_hash
        self._invalidation_count += 1

    @staticmethod
    def is_in_half_open_window(eval_epoch: float, start_utc: str, end_utc: str) -> tuple[bool, str | None]:
        """Check strict half-open membership: start_epoch <= eval_epoch < end_epoch."""
        start_ep = parse_utc_epoch(start_utc)
        end_ep = parse_utc_epoch(end_utc)
        if end_ep <= start_ep:
            return False, "INVALID_EMPTY_TIME_WINDOW"
        return (start_ep <= eval_epoch < end_ep), None

    @staticmethod
    def detect_window_overlaps(rules: Sequence[ImposeRuleSpec]) -> list[WindowOverlapWarning]:
        """Scan active rules for overlapping [start, end) windows in the same layer and domain."""
        enabled_rules = sorted(
            (r for r in rules if r.enabled),
            key=lambda r: (r.layer_id, r.mutex_domain, r.rule_id),
        )
        warnings: list[WindowOverlapWarning] = []
        for idx in range(len(enabled_rules)):
            ra = enabled_rules[idx]
            sa, ea = parse_utc_epoch(ra.start_utc), parse_utc_epoch(ra.end_utc)
            if ea <= sa or ra.bucket_end <= ra.bucket_start:
                continue
            for jdx in range(idx + 1, len(enabled_rules)):
                rb = enabled_rules[jdx]
                if ra.layer_id != rb.layer_id or ra.mutex_domain != rb.mutex_domain:
                    continue
                sb, eb = parse_utc_epoch(rb.start_utc), parse_utc_epoch(rb.end_utc)
                if eb <= sb or rb.bucket_end <= rb.bucket_start:
                    continue
                ov_start = max(sa, sb)
                ov_end = min(ea, eb)
                b_start = max(ra.bucket_start, rb.bucket_start)
                b_end = min(ra.bucket_end, rb.bucket_end)
                # Strict inequality preserves half-open abutting intervals [t0, t1) and [t1, t2)
                if ov_start < ov_end and b_start < b_end:
                    warnings.append(
                        WindowOverlapWarning(
                            layer_id=ra.layer_id,
                            mutex_domain=ra.mutex_domain,
                            rule_a=ra.rule_id,
                            rule_b=rb.rule_id,
                            overlap_start_epoch=ov_start,
                            overlap_end_epoch=ov_end,
                            bucket_overlap_start=b_start,
                            bucket_overlap_end=b_end,
                        )
                    )
        return warnings

    @staticmethod
    def _matches_order_predicates(
        rule: ImposeRuleSpec,
        layer_buckets: dict[str, int],
        paper_gsm: int,
        color_mode: str,
    ) -> bool:
        if not rule.enabled:
            return False
        if rule.layer_id not in layer_buckets:
            return False
        bucket = layer_buckets[rule.layer_id]
        if not (rule.bucket_start <= bucket < rule.bucket_end):
            return False
        if rule.required_color_modes and color_mode not in rule.required_color_modes:
            return False
        if rule.min_gsm is not None and paper_gsm < rule.min_gsm:
            return False
        if rule.max_gsm is not None and paper_gsm > rule.max_gsm:
            return False
        return True

    def _get_or_compile_rules(
        self,
        rules: Sequence[ImposeRuleSpec | dict[str, Any]],
        cache_key: str,
    ) -> tuple[ImposeRuleSpec, ...]:
        full_key = f"{self._config_hash}:{cache_key}"
        if full_key in self._compiled_cache:
            return self._compiled_cache[full_key]
        parsed = tuple(
            r if isinstance(r, ImposeRuleSpec) else ImposeRuleSpec.from_dict(r)
            for r in rules
        )
        ordered = tuple(
            sorted(
                parsed,
                key=lambda r: (
                    PRIORITY_TIER_RANK.get(r.tier, 99),
                    -r.priority_boost,
                    r.layer_id,
                    r.rule_id,
                ),
            )
        )
        self._compiled_cache[full_key] = ordered
        return ordered

    def arbitrate(
        self,
        rules: Sequence[ImposeRuleSpec | dict[str, Any]],
        layer_buckets: dict[str, int],
        eval_timestamp: str | float | int,
        paper_gsm: int = 157,
        color_mode: str = "CMYK_4_0",
        cache_key: str = "default",
        fallback_strategy: str = "BASELINE_SAFE_IMPOSITION",
    ) -> ArbitrationDecision:
        """Select winning rule deterministically regardless of rule input order."""
        eval_epoch = parse_utc_epoch(eval_timestamp)
        sorted_rules = self._get_or_compile_rules(rules, cache_key=cache_key)
        overlaps = self.detect_window_overlaps(sorted_rules)

        diagnostics: list[str] = []
        if overlaps:
            diagnostics.append("TIME_WINDOW_OVERLAP")

        matched: list[ImposeRuleSpec] = []
        for rule in sorted_rules:
            in_win, win_err = self.is_in_half_open_window(eval_epoch, rule.start_utc, rule.end_utc)
            if win_err:
                diagnostics.append(f"{rule.rule_id}:{win_err}")
                continue
            if not in_win:
                continue
            if self._matches_order_predicates(rule, layer_buckets, paper_gsm, color_mode):
                matched.append(rule)

        if not matched:
            diagnostics.append("NO_RULE_MATCHED_FALLBACK")
            return ArbitrationDecision(
                winner_rule_id="FALLBACK_DEFAULT",
                winner_tier=PriorityTier.BASELINE_FALLBACK,
                winner_layer_id="ALL",
                strategy_code=fallback_strategy,
                eval_epoch=eval_epoch,
                matched_rule_ids=(),
                conflicts=(),
                overlap_warnings=tuple(overlaps),
                config_hash=self._config_hash,
                fallback_used=True,
                diagnostics=tuple(sorted(set(diagnostics))),
            )

        # matched is already strictly sorted by (PRIORITY_TIER_RANK, -priority_boost, layer_id, rule_id)
        winner = matched[0]
        winner_rank = PRIORITY_TIER_RANK.get(winner.tier, 99)
        conflicts: list[ArbitrationConflict] = []
        for loser in matched[1:]:
            loser_rank = PRIORITY_TIER_RANK.get(loser.tier, 99)
            if loser_rank > winner_rank:
                reason = f"OVERRIDDEN_BY_HIGHER_TIER:{winner.tier}"
            elif loser.priority_boost < winner.priority_boost:
                reason = "OVERRIDDEN_BY_PRIORITY_BOOST"
            else:
                reason = "OVERRIDDEN_BY_DETERMINISTIC_TIE_BREAK"
            conflicts.append(
                ArbitrationConflict(
                    suppressed_rule_id=loser.rule_id,
                    suppressed_tier=loser.tier,
                    suppressed_strategy=loser.strategy_code,
                    winner_rule_id=winner.rule_id,
                    reason=reason,
                )
            )

        return ArbitrationDecision(
            winner_rule_id=winner.rule_id,
            winner_tier=winner.tier,
            winner_layer_id=winner.layer_id,
            strategy_code=winner.strategy_code,
            eval_epoch=eval_epoch,
            matched_rule_ids=tuple(r.rule_id for r in matched),
            conflicts=tuple(conflicts),
            overlap_warnings=tuple(overlaps),
            config_hash=self._config_hash,
            fallback_used=False,
            diagnostics=tuple(sorted(set(diagnostics))),
        )
