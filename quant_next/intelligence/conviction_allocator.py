"""Conviction allocator: fractional Kelly with evidence gates.

Replaces fixed equal-weight caps with evidence-scaled concentration.
Normal signals get small positions. Rare, high-conviction, news-confirmed
opportunities can earn up to 70% of NAV — but ONLY when every gate passes
and the survival floor holds. The Risk Kernel still vetoes every order.

Gate tiers:
- BASE:     any positive-edge prediction -> cap 15%
- ELEVATED: prob>=0.62, edge>=2x cost, n_train>=150, calibrated -> cap 35%
- EXTREME:  prob>=0.72, edge>=5x cost, n_train>=300, news confirms,
            calibrated -> cap min(70%, survival_floor / gap_assumption)

Survival floor: even a worst-case overnight gap on the concentrated
position must not breach the portfolio max-drawdown budget. This is the
math that makes 70% allocation survivable rather than suicidal.

HONEST SCOPE: gates encode WHEN concentration is permitted, not whether
it will profit. Walk-forward validation is mandatory.
"""

from datetime import date
from decimal import Decimal
from typing import Dict, List, Optional
from dataclasses import dataclass
import math
import logging

from quant_next.intelligence.predictive_engine import Prediction

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ConvictionDecision:
    symbol: str
    target_weight: float
    gate_tier: str
    kelly_fraction: float
    reason: str
    survival_gap_assumption: float
    as_of: date


class ConvictionAllocator:
    COST_BPS = 30.0
    BASE_CAP = 0.15
    ELEVATED_CAP = 0.35
    EXTREME_CAP = 0.70
    KELLY_SCALE = 0.35
    MAX_PORTFOLIO_DD = 0.25
    CASH_FLOOR = 0.02
    MAX_POSITIONS = 12

    def __init__(self, nav: float, max_portfolio_dd: Optional[float] = None,
                 kelly_scale: Optional[float] = None):
        self.nav = nav
        self.max_dd = max_portfolio_dd if max_portfolio_dd is not None else self.MAX_PORTFOLIO_DD
        self.kelly_scale = kelly_scale if kelly_scale is not None else self.KELLY_SCALE

    def allocate(self, predictions: List[Prediction],
                 news_impacts: Dict[str, float],
                 daily_vols: Dict[str, float],
                 as_of: date,
                 existing_weights: Optional[Dict[str, float]] = None,
                 ) -> List[ConvictionDecision]:
        existing = existing_weights or {}
        cost = self.COST_BPS / 10000.0
        decisions: List[ConvictionDecision] = []
        deployed = sum(existing.values())
        n_positions = len(existing)

        ranked = sorted(predictions, key=lambda p: self._score(p, news_impacts), reverse=True)

        for pred in ranked:
            sym = pred.symbol
            if sym in existing:
                continue
            vol = daily_vols.get(sym, 0.025)
            gap = self._gap_assumption(vol)
            tier, cap, reason = self._gate(pred, news_impacts.get(sym, 0.0), cost)

            if tier == "rejected":
                decisions.append(ConvictionDecision(
                    symbol=sym, target_weight=0.0, gate_tier="rejected",
                    kelly_fraction=0.0, reason=reason,
                    survival_gap_assumption=gap, as_of=as_of))
                continue

            if n_positions >= self.MAX_POSITIONS:
                decisions.append(ConvictionDecision(
                    symbol=sym, target_weight=0.0, gate_tier="rejected",
                    kelly_fraction=0.0, reason="max positions reached",
                    survival_gap_assumption=gap, as_of=as_of))
                continue

            kelly = self._kelly(pred)
            weight = self.kelly_scale * kelly * pred.confidence
            weight = min(weight, cap)
            survival_cap = self.max_dd / gap if gap > 0 else 0.0
            weight = min(weight, survival_cap)
            room = (1.0 - self.CASH_FLOOR) - deployed
            weight = min(weight, max(0.0, room))

            if weight <= 0.005:
                decisions.append(ConvictionDecision(
                    symbol=sym, target_weight=0.0, gate_tier="rejected",
                    kelly_fraction=kelly, reason="no deployable room",
                    survival_gap_assumption=gap, as_of=as_of))
                continue

            weight = math.floor(weight * 10000) / 10000.0
            decisions.append(ConvictionDecision(
                symbol=sym, target_weight=weight, gate_tier=tier,
                kelly_fraction=round(kelly, 4), reason=reason,
                survival_gap_assumption=round(gap, 4), as_of=as_of))
            deployed += weight
            n_positions += 1

        return decisions

    def _score(self, pred, news):
        edge = pred.expected_return - self.COST_BPS / 10000.0
        return edge * pred.prob_up * pred.confidence + 0.05 * news.get(pred.symbol, 0.0)

    def _gate(self, pred, news_impact, cost):
        edge = pred.expected_return - cost
        if edge <= 0 or pred.prob_up < 0.52:
            return "rejected", 0.0, f"no edge after costs (edge={edge:.4f}, p={pred.prob_up:.2f})"
        if (pred.prob_up >= 0.72 and edge >= 5 * cost and pred.n_train >= 300
                and pred.confidence >= 0.6 and news_impact >= 0.25):
            return "extreme", self.EXTREME_CAP, (
                f"EXTREME conviction: p={pred.prob_up:.2f}, edge={edge:.4f}, "
                f"news={news_impact:.2f}, n={pred.n_train}")
        if (pred.prob_up >= 0.62 and edge >= 2 * cost and pred.n_train >= 150
                and pred.confidence >= 0.4):
            return "elevated", self.ELEVATED_CAP, (
                f"ELEVATED conviction: p={pred.prob_up:.2f}, edge={edge:.4f}, n={pred.n_train}")
        return "base", self.BASE_CAP, f"BASE: p={pred.prob_up:.2f}, edge={edge:.4f}"

    def _kelly(self, pred) -> float:
        win = max(pred.interval_high, 1e-6)
        loss = max(abs(min(pred.interval_low, 0.0)), 1e-6)
        b = win / loss
        p = pred.prob_up
        f = p - (1.0 - p) / b
        return max(0.0, min(f, 1.0))

    @staticmethod
    def _gap_assumption(daily_vol: float) -> float:
        return max(0.25, 4.0 * daily_vol)
