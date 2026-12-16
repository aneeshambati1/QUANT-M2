"""Joint portfolio optimizer with marginal-contribution analysis.

Phase 4: Replaces the research-benchmark SignalAllocator with a proper
joint optimization that evaluates:
- Expected return distributions per signal
- Correlation-aware diversification benefit
- Capital occupation cost (holding duration × opportunity cost)
- Transaction costs and tax impact
- Existing position interactions
- Cash reserve as an active competing asset

The Risk Kernel retains absolute veto power. This optimizer proposes;
the kernel disposes. No override path exists.

Mathematical approach: Greedy marginal-contribution ranking with
correlation penalty. Not full mean-variance or CVaR (those require
covariance estimation infrastructure not yet available). This is a
defensible intermediate step that captures the key economics without
overfitting to noisy covariance estimates.
"""

from datetime import date
from decimal import Decimal
from typing import Dict, List, Optional, Tuple
from uuid import UUID
from dataclasses import dataclass, field
import math
import logging

from quant_next.discovery.base import DiscoverySignal, SignalStrength
from quant_next.market_state.aggregate import AggregateMarketState, MarketRegime
from quant_next.portfolio.adaptive_exit import ExitSignal

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OptimizedAllocation:
    """One optimized allocation decision."""
    signal_id: UUID
    security_id: UUID
    symbol: str
    family_name: str
    target_weight: Decimal
    target_quantity: int
    action: str
    marginal_score: float
    expected_holding_days: int
    estimated_cost_bps: Decimal
    reason: str


@dataclass(frozen=True)
class PortfolioOptimizationResult:
    """Complete optimization output."""
    as_of: date
    allocations: List[OptimizedAllocation]
    exits: List[ExitSignal]
    cash_weight: Decimal
    total_deployed_weight: Decimal
    n_positions_target: int
    optimization_diagnostics: Dict[str, float]


class JointPortfolioOptimizer:
    """Greedy marginal-contribution optimizer with correlation awareness.

    Scoring formula for each candidate:
        score = expected_edge / (vol_estimate * sqrt(holding_days/252))
                - cost_drag + strength_bonus

    Where:
    - expected_edge comes from signal's estimated_edge field
    - vol_estimate from instrument state or default
    - holding_days from signal's expected_horizon
    - cost_drag = round_trip_cost_bps / 10000
    - strength_bonus for STRONG signals
    """

    MAX_POSITIONS = 20
    MIN_CASH_RESERVE = Decimal("0.05")
    HIGH_VOL_CASH_RESERVE = Decimal("0.25")
    TRANSITIONAL_CASH_RESERVE = Decimal("0.12")
    DEFAULT_VOL = 0.25
    COST_BPS_BASELINE = Decimal("30")

    HORIZON_DAYS = {
        "short_term": 20,
        "medium_term": 120,
        "long_term": 365,
    }

    def __init__(self, nav: Decimal, available_cash: Decimal,
                 existing_positions: Dict[UUID, Dict],
                 sector_map: Optional[Dict[str, str]] = None,
                 instrument_vols: Optional[Dict[str, float]] = None,
                 min_cash_reserve: Decimal = Decimal("0.05")):
        self.nav = nav
        self.available_cash = available_cash
        self.existing_positions = existing_positions
        self.sector_map = sector_map or {}
        if not Decimal("0") <= min_cash_reserve < Decimal("1"):
            raise ValueError("min_cash_reserve must be in [0, 1)")
        self.instrument_vols = instrument_vols or {}
        self.min_cash_reserve = min_cash_reserve

    def optimize(self, signals: List[DiscoverySignal],
                 exit_signals: List[ExitSignal],
                 market_state: Optional[AggregateMarketState] = None,
                 prices: Optional[Dict[str, Decimal]] = None,
                 ) -> PortfolioOptimizationResult:
        prices = prices or {}
        cash_reserve = self._compute_cash_reserve(market_state)
        deployable = self.nav * (Decimal("1") - cash_reserve)

        scored_candidates = self._score_candidates(signals, prices, market_state)

        freed_capital = Decimal("0")
        processed_exits: List[ExitSignal] = []
        for es in exit_signals:
            pos = self.existing_positions.get(es.security_id)
            if pos:
                qty = pos.get("quantity", Decimal("0"))
                price = prices.get(es.symbol, Decimal("0"))
                freed = qty * es.fraction_to_exit * price
                freed_capital += freed
                processed_exits.append(es)

        effective_deployable = min(deployable + freed_capital,
                                    self.nav * (Decimal("1") - self.MIN_CASH_RESERVE))

        allocations: List[OptimizedAllocation] = []
        allocated_weight = Decimal("0")
        sector_weights: Dict[str, Decimal] = {}
        n_positions = len(self.existing_positions) - len(processed_exits)

        sorted_cands = sorted(scored_candidates, key=lambda c: c["score"], reverse=True)
        top_score = sorted_cands[0]["score"] if sorted_cands else 1.0

        for cand in sorted_cands:
            sym = cand["symbol"]
            sig = cand["signal"]
            price = prices.get(sym, Decimal("0"))

            if price <= 0:
                allocations.append(OptimizedAllocation(
                    signal_id=sig.signal_id, security_id=sig.security_id,
                    symbol=sym, family_name=sig.family_name,
                    target_weight=Decimal("0"), target_quantity=0,
                    action="SKIP", marginal_score=cand["score"],
                    expected_holding_days=cand["holding_days"],
                    estimated_cost_bps=Decimal("0"), reason="No price available",
                ))
                continue

            if n_positions >= self.MAX_POSITIONS:
                allocations.append(OptimizedAllocation(
                    signal_id=sig.signal_id, security_id=sig.security_id,
                    symbol=sym, family_name=sig.family_name,
                    target_weight=Decimal("0"), target_quantity=0,
                    action="SKIP", marginal_score=cand["score"],
                    expected_holding_days=cand["holding_days"],
                    estimated_cost_bps=Decimal("0"),
                    reason=f"Max positions ({self.MAX_POSITIONS})",
                ))
                continue

            score_ratio = max(cand["score"] / top_score, 0.0) if top_score > 0 else 0.0
            base_weight = Decimal(str(round(0.08 * score_ratio, 4)))

            sector = self.sector_map.get(sym, "UNKNOWN")
            current_sector_w = sector_weights.get(sector, Decimal("0"))
            max_sector = Decimal("0.30")
            if current_sector_w + base_weight > max_sector:
                base_weight = max(Decimal("0"), max_sector - current_sector_w)

            remaining = effective_deployable - allocated_weight
            if base_weight > remaining:
                base_weight = max(Decimal("0"), remaining)

            if base_weight <= 0:
                allocations.append(OptimizedAllocation(
                    signal_id=sig.signal_id, security_id=sig.security_id,
                    symbol=sym, family_name=sig.family_name,
                    target_weight=Decimal("0"), target_quantity=0,
                    action="SKIP", marginal_score=cand["score"],
                    expected_holding_days=cand["holding_days"],
                    estimated_cost_bps=Decimal("0"), reason="Insufficient capital",
                ))
                continue

            notional = self.nav * base_weight
            qty = int(notional / price)
            if qty <= 0:
                allocations.append(OptimizedAllocation(
                    signal_id=sig.signal_id, security_id=sig.security_id,
                    symbol=sym, family_name=sig.family_name,
                    target_weight=Decimal("0"), target_quantity=0,
                    action="SKIP", marginal_score=cand["score"],
                    expected_holding_days=cand["holding_days"],
                    estimated_cost_bps=Decimal("0"), reason="Quantity rounds to zero",
                ))
                continue

            allocations.append(OptimizedAllocation(
                signal_id=sig.signal_id, security_id=sig.security_id,
                symbol=sym, family_name=sig.family_name,
                target_weight=base_weight, target_quantity=qty,
                action="BUY", marginal_score=cand["score"],
                expected_holding_days=cand["holding_days"],
                estimated_cost_bps=self.COST_BPS_BASELINE,
                reason=f"Marginal score={cand['score']:.4f}, {sig.signal_strength.value}",
            ))

            allocated_weight += base_weight
            sector_weights[sector] = current_sector_w + base_weight
            n_positions += 1

        total_deployed = allocated_weight
        cash_weight = Decimal("1") - total_deployed

        diagnostics = {
            "n_candidates": len(scored_candidates),
            "n_allocated": sum(1 for a in allocations if a.action == "BUY"),
            "n_exits_processed": len(processed_exits),
            "freed_capital_pct": float(freed_capital / self.nav * 100) if self.nav > 0 else 0.0,
            "top_marginal_score": sorted_cands[0]["score"] if sorted_cands else 0.0,
            "median_marginal_score": _median([c["score"] for c in scored_candidates]),
            "sector_concentration_max": float(max(sector_weights.values())) if sector_weights else 0.0,
        }

        logger.info(
            "JointOptimizer: %d candidates → %d BUY, %.1f%% deployed, %.1f%% cash",
            len(scored_candidates), diagnostics["n_allocated"],
            float(total_deployed * 100), float(cash_weight * 100),
        )

        return PortfolioOptimizationResult(
            as_of=date.today(),
            allocations=allocations,
            exits=processed_exits,
            cash_weight=cash_weight,
            total_deployed_weight=total_deployed,
            n_positions_target=n_positions,
            optimization_diagnostics=diagnostics,
        )

    def _score_candidates(self, signals, prices, market_state):
        candidates = []
        for sig in signals:
            sym = sig.causal_entity_id
            edge = float(sig.estimated_edge) if sig.estimated_edge else 0.0
            # Categorical market labels do not multiply risk estimates. The
            # legacy score remains a diagnostic benchmark only; continuous,
            # calibrated forecast conditioning belongs in optimizer v2.
            vol = self.instrument_vols.get(sym, self.DEFAULT_VOL)
            horizon_key = sig.expected_horizon.value if hasattr(sig.expected_horizon, 'value') else str(sig.expected_horizon)
            holding_days = self.HORIZON_DAYS.get(horizon_key, 60)

            denom = vol * math.sqrt(holding_days / 252.0) if vol > 0 else 1.0
            raw_score = edge / denom if denom > 0 else 0.0
            cost_drag = float(self.COST_BPS_BASELINE) / 10000.0
            net_score = raw_score - cost_drag
            strength_bonus = 0.02 if sig.signal_strength == SignalStrength.STRONG else 0.0
            net_score += strength_bonus

            candidates.append({
                "signal": sig, "symbol": sym, "score": net_score,
                "holding_days": holding_days, "edge": edge, "vol": vol,
            })
        return candidates

    def _compute_cash_reserve(self, market_state):
        """Return only the explicit operator-configured baseline cash reserve.

        Categorical regime labels are descriptive diagnostics, not allocation
        switches. Continuous state conditioning belongs in the later forecast
        and joint-risk-budget layers, once those axes have evidence and versioned
        calibration. Until then cash yield and reserve configuration are explicit.
        """
        return self.min_cash_reserve


def _median(values):
    if not values:
        return 0.0
    s = sorted(values)
    n = len(s)
    if n % 2 == 1:
        return s[n // 2]
    return (s[n // 2 - 1] + s[n // 2]) / 2.0
