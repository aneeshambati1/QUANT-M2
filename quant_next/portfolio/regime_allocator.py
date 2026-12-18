"""Regime-aware portfolio allocator.

Extends JointPortfolioOptimizer with market-state-driven allocation rules:

- TRENDING_UP → favor momentum/rotation families; increase deployment
- TRENDING_DOWN → favor reversal/vol-timing; raise cash reserve
- HIGH_VOLATILITY → reduce position sizes; widen stop-losses
- MEAN_REVERTING → favor reversal; reduce momentum weight
- LOW_VOLATILITY → favor vol-timing compression signals
- TRANSITIONAL → balanced allocation; higher cash buffer

Family weights are MULTIPLIERS on marginal scores, not hard overrides.
The Risk Kernel retains absolute veto authority over every order.
All regime transitions are transparent and pre-registered.
"""

from datetime import date
from decimal import Decimal
from typing import Dict, List, Optional
from uuid import UUID
from dataclasses import dataclass
import math
import logging

from quant_next.discovery.base import DiscoverySignal, SignalStrength
from quant_next.market_state.aggregate import AggregateMarketState, MarketRegime
from quant_next.portfolio.joint_optimizer import (
    JointPortfolioOptimizer, OptimizedAllocation, PortfolioOptimizationResult,
)
from quant_next.portfolio.adaptive_exit import ExitSignal
from quant_next.portfolio.strategy_regime_router import (
    DEFAULT_REGIME_STRATEGY_ROUTES,
    STRATEGY_ROUTE_VERSION,
    RegimeStrategyRoute,
    route_for_market_state,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RegimeAllocationConfig:
    """Pre-registered per-regime allocation parameters."""
    family_weight_multiplier: Dict[str, float]
    base_position_scale: float
    cash_reserve_override: Optional[float]
    max_positions_override: Optional[int]


DEFAULT_REGIME_CONFIGS: Dict[MarketRegime, RegimeAllocationConfig] = {
    MarketRegime.TRENDING_UP: RegimeAllocationConfig(
        family_weight_multiplier={
            "momentum_cross_sectional": 1.3,
            "sector_rotation": 1.2,
            "reversal_cross_sectional": 0.7,
            "volatility_timing": 0.8,
        },
        base_position_scale=1.2,
        cash_reserve_override=None,
        max_positions_override=None,
    ),
    MarketRegime.TRENDING_DOWN: RegimeAllocationConfig(
        family_weight_multiplier={
            "momentum_cross_sectional": 0.6,
            "sector_rotation": 0.7,
            "reversal_cross_sectional": 1.4,
            "volatility_timing": 1.1,
        },
        base_position_scale=0.8,
        cash_reserve_override=0.15,
        max_positions_override=None,
    ),
    MarketRegime.HIGH_VOLATILITY: RegimeAllocationConfig(
        family_weight_multiplier={
            "momentum_cross_sectional": 0.7,
            "sector_rotation": 0.6,
            "reversal_cross_sectional": 1.0,
            "volatility_timing": 1.3,
        },
        base_position_scale=0.6,
        cash_reserve_override=0.25,
        max_positions_override=12,
    ),
    MarketRegime.MEAN_REVERTING: RegimeAllocationConfig(
        family_weight_multiplier={
            "momentum_cross_sectional": 0.8,
            "sector_rotation": 0.9,
            "reversal_cross_sectional": 1.3,
            "volatility_timing": 1.0,
        },
        base_position_scale=0.9,
        cash_reserve_override=None,
        max_positions_override=None,
    ),
    MarketRegime.LOW_VOLATILITY: RegimeAllocationConfig(
        family_weight_multiplier={
            "momentum_cross_sectional": 1.0,
            "sector_rotation": 1.0,
            "reversal_cross_sectional": 0.9,
            "volatility_timing": 1.4,
        },
        base_position_scale=1.1,
        cash_reserve_override=0.05,
        max_positions_override=None,
    ),
    MarketRegime.TRANSITIONAL: RegimeAllocationConfig(
        family_weight_multiplier={
            "momentum_cross_sectional": 0.9,
            "sector_rotation": 0.9,
            "reversal_cross_sectional": 1.0,
            "volatility_timing": 1.0,
        },
        base_position_scale=0.85,
        cash_reserve_override=0.12,
        max_positions_override=15,
    ),
}


class RegimeAwareAllocator(JointPortfolioOptimizer):
    """Joint optimizer extended with regime-driven allocation rules.

    Inherits all scoring, sector caps, and capital constraints from
    JointPortfolioOptimizer. Adds regime-specific family weighting,
    position scaling, and cash reserve overrides.
    """

    def __init__(self, nav, available_cash, existing_positions,
                 sector_map=None, instrument_vols=None,
                 regime_configs=None, strategy_routes=None):
        super().__init__(nav, available_cash, existing_positions,
                         sector_map, instrument_vols)
        self._regime_configs = regime_configs or DEFAULT_REGIME_CONFIGS
        self._strategy_routes = (
            strategy_routes if strategy_routes is not None
            else DEFAULT_REGIME_STRATEGY_ROUTES
        )
        if not isinstance(self._strategy_routes, dict) and not hasattr(
            self._strategy_routes, "items"
        ):
            raise TypeError("strategy_routes must be a mapping")
        if any(
            not isinstance(regime, MarketRegime)
            or not isinstance(route, RegimeStrategyRoute)
            for regime, route in self._strategy_routes.items()
        ):
            raise TypeError(
                "strategy_routes must map MarketRegime to RegimeStrategyRoute"
            )

    def optimize(self, signals, exit_signals,
                 market_state=None, prices=None, as_of=None):
        signals = tuple(signals)
        exit_signals = tuple(exit_signals)
        if as_of is not None and type(as_of) is not date:
            raise TypeError("as_of must be datetime.date or None")
        decision_dates = [signal.signal_date for signal in signals]
        decision_dates.extend(signal.as_of for signal in exit_signals)
        if market_state is not None:
            if not isinstance(market_state, AggregateMarketState):
                raise TypeError("market_state must be AggregateMarketState or None")
            decision_dates.append(market_state.as_of)
        decision_date = as_of or (max(decision_dates) if decision_dates else date.min)
        if any(item > decision_date for item in decision_dates):
            raise ValueError("optimizer input is dated after the decision cutoff")

        route = route_for_market_state(
            market_state,
            decision_date=decision_date if market_state is not None else None,
            routes=self._strategy_routes,
        )
        routed_signals = (
            tuple(
                signal for signal in signals
                if signal.family_name == route.family_name
            )
            if route.allow_new_entries and route.family_name is not None
            else ()
        )
        regime_cfg = self._get_regime_config(market_state)

        original_max = self.MAX_POSITIONS
        if regime_cfg.max_positions_override is not None:
            self.MAX_POSITIONS = regime_cfg.max_positions_override

        scored = self._score_candidates_regime(
            routed_signals, prices, market_state, regime_cfg
        )

        prices = prices or {}
        cash_reserve = self._compute_cash_reserve_regime(market_state, regime_cfg)
        deployable = self.nav * (Decimal("1") - Decimal(str(cash_reserve)))

        freed_capital = Decimal("0")
        processed_exits = []
        for es in exit_signals:
            pos = self.existing_positions.get(es.security_id)
            if pos:
                qty = pos.get("quantity", Decimal("0"))
                price = prices.get(es.symbol, Decimal("0"))
                freed = qty * es.fraction_to_exit * price
                freed_capital += freed
                processed_exits.append(es)

        effective_deployable = min(
            deployable + freed_capital,
            self.nav * (Decimal("1") - Decimal(str(self.MIN_CASH_RESERVE))))

        allocations = []
        allocated_weight = Decimal("0")
        sector_weights = {}
        n_positions = len(self.existing_positions) - len(processed_exits)

        sorted_cands = sorted(scored, key=lambda c: c["score"], reverse=True)
        top_score = sorted_cands[0]["score"] if sorted_cands else 1.0

        for cand in sorted_cands:
            sym = cand["symbol"]
            sig = cand["signal"]
            price = prices.get(sym, Decimal("0"))

            if price <= 0 or n_positions >= self.MAX_POSITIONS:
                action = "SKIP"
                reason = "No price" if price <= 0 else f"Max positions ({self.MAX_POSITIONS})"
                allocations.append(OptimizedAllocation(
                    signal_id=sig.signal_id, security_id=sig.security_id,
                    symbol=sym, family_name=sig.family_name,
                    target_weight=Decimal("0"), target_quantity=0,
                    action=action, marginal_score=cand["score"],
                    expected_holding_days=cand["holding_days"],
                    estimated_cost_bps=Decimal("0"), reason=reason))
                continue

            score_ratio = max(cand["score"] / top_score, 0.0) if top_score > 0 else 0.0
            raw_weight = 0.08 * score_ratio * regime_cfg.base_position_scale
            base_weight = Decimal(str(round(min(raw_weight, 0.15), 4)))

            sector = self.sector_map.get(sym, "UNKNOWN")
            current_sw = sector_weights.get(sector, Decimal("0"))
            if current_sw + base_weight > Decimal("0.30"):
                base_weight = max(Decimal("0"), Decimal("0.30") - current_sw)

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
                    estimated_cost_bps=Decimal("0"), reason="Insufficient capital"))
                continue

            qty = int(self.nav * base_weight / price)
            if qty <= 0:
                allocations.append(OptimizedAllocation(
                    signal_id=sig.signal_id, security_id=sig.security_id,
                    symbol=sym, family_name=sig.family_name,
                    target_weight=Decimal("0"), target_quantity=0,
                    action="SKIP", marginal_score=cand["score"],
                    expected_holding_days=cand["holding_days"],
                    estimated_cost_bps=Decimal("0"), reason="Quantity rounds to zero"))
                continue

            allocations.append(OptimizedAllocation(
                signal_id=sig.signal_id, security_id=sig.security_id,
                symbol=sym, family_name=sig.family_name,
                target_weight=base_weight, target_quantity=qty,
                action="BUY", marginal_score=cand["score"],
                expected_holding_days=cand["holding_days"],
                estimated_cost_bps=self.COST_BPS_BASELINE,
                reason=f"Regime-weighted score={cand['score']:.4f}, scale={regime_cfg.base_position_scale}"))

            allocated_weight += base_weight
            sector_weights[sector] = current_sw + base_weight
            n_positions += 1

        total_deployed = allocated_weight
        cash_weight = Decimal("1") - total_deployed

        diagnostics = {
            "n_candidates": len(scored),
            "n_signals_before_route": len(signals),
            "n_signals_after_route": len(routed_signals),
            "selected_strategy_family": route.family_name or "none",
            "strategy_route_action": "allocate" if route.allow_new_entries else "hold_only",
            "strategy_route_version": STRATEGY_ROUTE_VERSION,
            "strategy_route_reason": route.reason,
            "market_state_quality": (
                market_state.data_quality_flag if market_state is not None else "missing"
            ),
            "n_allocated": sum(1 for a in allocations if a.action == "BUY"),
            "n_exits_processed": len(processed_exits),
            "freed_capital_pct": float(freed_capital / self.nav * 100) if self.nav > 0 else 0.0,
            "top_marginal_score": sorted_cands[0]["score"] if sorted_cands else 0.0,
            "median_marginal_score": _median([c["score"] for c in scored]),
            "sector_concentration_max": float(max(sector_weights.values())) if sector_weights else 0.0,
            "regime": market_state.regime.value if market_state else "none",
            "position_scale": regime_cfg.base_position_scale,
            "cash_reserve_applied": cash_reserve,
        }

        self.MAX_POSITIONS = original_max

        self.MAX_POSITIONS = original_max

        return PortfolioOptimizationResult(
            as_of=decision_date, allocations=allocations, exits=processed_exits,
            cash_weight=cash_weight, total_deployed_weight=total_deployed,
            n_positions_target=n_positions, optimization_diagnostics=diagnostics)

    def _get_regime_config(self, market_state):
        if market_state is None:
            return DEFAULT_REGIME_CONFIGS[MarketRegime.TRANSITIONAL]
        return self._regime_configs.get(
            market_state.regime, DEFAULT_REGIME_CONFIGS[MarketRegime.TRANSITIONAL])

    def _compute_cash_reserve_regime(self, market_state, regime_cfg):
        if regime_cfg.cash_reserve_override is not None:
            return regime_cfg.cash_reserve_override
        return float(super()._compute_cash_reserve(market_state))

    def _score_candidates_regime(self, signals, prices, market_state, regime_cfg):
        candidates = []
        vol_regime_mult = 1.5 if (market_state and
                                   market_state.regime == MarketRegime.HIGH_VOLATILITY) else 1.0

        for sig in signals:
            sym = sig.causal_entity_id
            edge = float(sig.estimated_edge) if sig.estimated_edge else 0.0
            vol = self.instrument_vols.get(sym, self.DEFAULT_VOL) * vol_regime_mult
            horizon_key = (sig.expected_horizon.value
                           if hasattr(sig.expected_horizon, 'value')
                           else str(sig.expected_horizon))
            holding_days = self.HORIZON_DAYS.get(horizon_key, 60)

            denom = vol * math.sqrt(holding_days / 252.0) if vol > 0 else 1.0
            raw_score = edge / denom if denom > 0 else 0.0
            cost_drag = float(self.COST_BPS_BASELINE) / 10000.0
            net_score = raw_score - cost_drag

            strength_bonus = 0.02 if sig.signal_strength == SignalStrength.STRONG else 0.0
            net_score += strength_bonus

            family_mult = regime_cfg.family_weight_multiplier.get(sig.family_name, 1.0)
            net_score *= family_mult

            candidates.append({
                "signal": sig, "symbol": sym, "score": net_score,
                "holding_days": holding_days, "edge": edge, "vol": vol,
            })
        return candidates


def _median(values):
    if not values:
        return 0.0
    s = sorted(values)
    n = len(s)
    return s[n // 2] if n % 2 == 1 else (s[n // 2 - 1] + s[n // 2]) / 2.0
