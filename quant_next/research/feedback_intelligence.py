"""Outcome attribution and controlled strategy learning.

Phase 6: Closes the feedback loop by analysing recorded opportunities
against realized outcomes. Produces per-family performance scorecards
that inform (but never autonomously modify) production decisions.

All promotion/retirement recommendations require explicit human approval.
The system records evidence; humans decide policy.
"""

from datetime import date, timedelta
from decimal import Decimal
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass, field
from enum import Enum
import math
import logging

from quant_next.research.opportunity_registry import (
    OpportunityRegistry, OpportunityRecord, OpportunityOutcome,
)

logger = logging.getLogger(__name__)


class RecommendationType(Enum):
    PROMOTE = "promote"
    MAINTAIN = "maintain"
    REDUCE_SIZE = "reduce_size"
    SUSPEND = "suspend"
    RETIRE = "retire"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


@dataclass(frozen=True)
class FamilyScorecard:
    family_name: str
    as_of: date
    n_opportunities: int
    n_resolved: int
    n_profitable: int
    n_unprofitable: int
    n_missed: int
    hit_rate: float
    avg_realized_edge: float
    median_holding_days: float
    sharpe_estimate: float
    max_drawdown_contribution: float
    recommendation: RecommendationType
    evidence_summary: str


@dataclass(frozen=True)
class FeedbackReport:
    as_of: date
    scorecards: List[FamilyScorecard]
    cross_family_correlation: Dict[str, float]
    overall_hit_rate: float
    total_opportunities: int
    actionable_recommendations: List[str]


class FeedbackIntelligence:
    MIN_SAMPLE_FOR_RECOMMENDATION = 30
    PROMOTE_HIT_RATE_THRESHOLD = 0.55
    SUSPEND_HIT_RATE_THRESHOLD = 0.40

    def __init__(self, registry: OpportunityRegistry):
        self._registry = registry

    def generate_report(self, as_of: date, lookback_days: int = 365) -> FeedbackReport:
        cutoff = as_of - timedelta(days=lookback_days)
        all_records = []
        for fam in self._get_all_families():
            recs = self._registry.get_by_family(fam)
            all_records.extend([r for r in recs if r.discovery_date >= cutoff])

        families = sorted(set(r.family for r in all_records))
        scorecards = [self._compute_scorecard(fam, all_records, as_of) for fam in families]
        corr = self._compute_cross_family_correlation(all_records)

        resolved = [r for r in all_records if r.outcome != OpportunityOutcome.PENDING]
        profitable = [r for r in resolved if r.outcome == OpportunityOutcome.TRADED
                      and r.actual_return is not None and r.actual_return > 0]
        overall_hr = len(profitable) / max(len(resolved), 1)

        actionable = []
        for sc in scorecards:
            if sc.recommendation in (RecommendationType.PROMOTE, RecommendationType.SUSPEND,
                                      RecommendationType.RETIRE):
                actionable.append(
                    f"{sc.family_name}: {sc.recommendation.value} "
                    f"(hit_rate={sc.hit_rate:.2f}, n={sc.n_resolved})"
                )

        return FeedbackReport(
            as_of=as_of, scorecards=scorecards, cross_family_correlation=corr,
            overall_hit_rate=round(overall_hr, 4), total_opportunities=len(all_records),
            actionable_recommendations=actionable,
        )

    def _get_all_families(self) -> List[str]:
        stats = self._registry.get_statistics()
        return list(stats.get("by_family", {}).keys())

    def _compute_scorecard(self, family, records, as_of):
        fam_recs = [r for r in records if r.family == family]
        resolved = [r for r in fam_recs if r.outcome != OpportunityOutcome.PENDING]
        profitable = [r for r in resolved if r.outcome == OpportunityOutcome.TRADED
                      and r.actual_return is not None and r.actual_return > 0]
        unprofitable = [r for r in resolved if r.outcome == OpportunityOutcome.TRADED
                        and r.actual_return is not None and r.actual_return <= 0]
        missed = [r for r in fam_recs if r.outcome == OpportunityOutcome.MISSED_NO_SIGNAL]

        hr = len(profitable) / max(len(resolved), 1)
        edges = [float(r.actual_return) for r in resolved if r.actual_return is not None]
        avg_edge = sum(edges) / max(len(edges), 1)
        med_hold = _median([r.actual_hold_days for r in resolved if r.actual_hold_days is not None])
        sharpe = _sharpe_from_returns(edges) if len(edges) >= 10 else 0.0
        mdd = _max_dd_from_returns(edges) if edges else 0.0

        rec = self._make_recommendation(hr, len(resolved))
        evidence = f"n={len(resolved)}, HR={hr:.2f}, avg_edge={avg_edge:.4f}, Sharpe≈{sharpe:.2f}, MDD≈{mdd:.2f}"

        return FamilyScorecard(
            family_name=family, as_of=as_of,
            n_opportunities=len(fam_recs), n_resolved=len(resolved),
            n_profitable=len(profitable), n_unprofitable=len(unprofitable),
            n_missed=len(missed), hit_rate=round(hr, 4),
            avg_realized_edge=round(avg_edge, 6), median_holding_days=med_hold,
            sharpe_estimate=round(sharpe, 4), max_drawdown_contribution=round(mdd, 4),
            recommendation=rec, evidence_summary=evidence,
        )

    def _make_recommendation(self, hit_rate, n_resolved):
        if n_resolved < self.MIN_SAMPLE_FOR_RECOMMENDATION:
            return RecommendationType.INSUFFICIENT_EVIDENCE
        if hit_rate < 0.25 and n_resolved >= 50:
            return RecommendationType.RETIRE
        if hit_rate >= self.PROMOTE_HIT_RATE_THRESHOLD:
            return RecommendationType.PROMOTE
        if hit_rate < self.SUSPEND_HIT_RATE_THRESHOLD:
            return RecommendationType.SUSPEND
        return RecommendationType.MAINTAIN

    def _compute_cross_family_correlation(self, records):
        from collections import defaultdict
        sec_date_fams = defaultdict(set)
        for r in records:
            key = (str(r.security_id), r.discovery_date.isoformat())
            sec_date_fams[key].add(r.family)
        pair_counts = defaultdict(int)
        fam_counts = defaultdict(int)
        for fams in sec_date_fams.values():
            fl = sorted(fams)
            for f in fl:
                fam_counts[f] += 1
            for i in range(len(fl)):
                for j in range(i+1, len(fl)):
                    pair_counts[(fl[i], fl[j])] += 1
        result = {}
        for (f1, f2), count in pair_counts.items():
            denom = min(fam_counts[f1], fam_counts[f2])
            result[f"{f1}|{f2}"] = round(count / max(denom, 1), 4)
        return result


def _median(values):
    if not values:
        return 0.0
    s = sorted(values)
    n = len(s)
    return s[n//2] if n % 2 == 1 else (s[n//2-1] + s[n//2]) / 2.0


def _sharpe_from_returns(returns):
    if len(returns) < 2:
        return 0.0
    mean = sum(returns) / len(returns)
    var = sum((r - mean)**2 for r in returns) / (len(returns) - 1)
    std = math.sqrt(var) if var > 0 else 1e-9
    return mean / std * math.sqrt(252)


def _max_dd_from_returns(returns):
    if not returns:
        return 0.0
    cum = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in returns:
        cum *= (1 + r)
        peak = max(peak, cum)
        dd = (peak - cum) / peak
        max_dd = max(max_dd, dd)
    return max_dd
