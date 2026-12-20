"""Regime-aware, long-only research allocator.

A point-in-time categorical market state first selects one discovery family
through strategy_regime_router. Only that family's signals are scored. The
allocator then applies regime-specific scale/cash/position-count settings,
the inherited per-name and sector caps, marked incumbent exposure, and the
actual settled-cash budget. The independent RiskAuthority remains the final
order veto in the operational paper stack.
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
    _deduplicate_instrument_candidates,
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

    def __post_init__(self) -> None:
        if not isinstance(self.family_weight_multiplier, dict) or any(
            not isinstance(name, str) or not name.strip()
            or isinstance(weight, bool)
            or not isinstance(weight, (int, float))
            or not math.isfinite(float(weight))
            or weight < 0
            for name, weight in self.family_weight_multiplier.items()
        ):
            raise ValueError(
                "family_weight_multiplier must map non-empty family names to finite non-negative weights"
            )
        if (
            isinstance(self.base_position_scale, bool)
            or not isinstance(self.base_position_scale, (int, float))
            or not math.isfinite(float(self.base_position_scale))
            or not 0 <= self.base_position_scale <= 2
        ):
            raise ValueError("base_position_scale must be finite and in [0, 2]")
        if self.cash_reserve_override is not None and (
            isinstance(self.cash_reserve_override, bool)
            or not isinstance(self.cash_reserve_override, (int, float))
            or not math.isfinite(float(self.cash_reserve_override))
            or not 0 <= self.cash_reserve_override < 1
        ):
            raise ValueError("cash_reserve_override must be finite and in [0, 1), or None")
        if self.max_positions_override is not None and (
            isinstance(self.max_positions_override, bool)
            or not isinstance(self.max_positions_override, int)
            or self.max_positions_override < 1
        ):
            raise ValueError("max_positions_override must be a positive integer or None")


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
        if not isinstance(self._regime_configs, dict) or any(
            not isinstance(regime, MarketRegime)
            or not isinstance(config, RegimeAllocationConfig)
            for regime, config in self._regime_configs.items()
        ):
            raise TypeError(
                "regime_configs must map MarketRegime values to RegimeAllocationConfig values"
            )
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
        prices = prices or {}
        if not isinstance(prices, dict):
            raise TypeError("prices must be a mapping from symbol to Decimal")
        if as_of is not None and type(as_of) is not date:
            raise TypeError("as_of must be datetime.date or None")

        decision_dates = [signal.signal_date for signal in signals]
        decision_dates.extend(exit_signal.as_of for exit_signal in exit_signals)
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
        selected_family_signals = (
            tuple(
                signal for signal in signals
                if route.family_name is not None
                and signal.family_name == route.family_name
            )
            if route.family_name is not None
            else ()
        )
        # Watch-only routes retain their observed signal count for audit, but
        # do not pass these signals into candidate scoring or allocation.
        routed_signals = selected_family_signals if route.allow_new_entries else ()
        regime_cfg = self._get_regime_config(market_state)
        max_positions = (
            regime_cfg.max_positions_override
            if regime_cfg.max_positions_override is not None
            else self.max_positions
        )
        cash_reserve = Decimal(str(self._compute_cash_reserve_regime(
            market_state, regime_cfg
        )))
        if not cash_reserve.is_finite() or not Decimal("0") <= cash_reserve < Decimal("1"):
            raise ValueError("regime cash reserve must be finite and in [0, 1)")

        # Mark incumbents before sizing. Missing prices must not be mistaken for
        # zero exposure, and a proposed exit is not treated as settled cash.
        existing_market_value = Decimal("0")
        sector_weights = {}
        n_positions = 0
        for security_id, position in self.existing_positions.items():
            quantity = position.get("quantity", Decimal("0"))
            if (
                not isinstance(quantity, Decimal)
                or not quantity.is_finite()
                or quantity < 0
            ):
                raise ValueError(
                    f"existing position {security_id} quantity must be a non-negative finite Decimal"
                )
            if quantity == 0:
                continue
            symbol = position.get("symbol")
            if not isinstance(symbol, str) or not symbol.strip():
                raise ValueError(
                    f"existing position {security_id} is missing a canonical symbol"
                )
            price = prices.get(symbol)
            if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
                raise ValueError(
                    f"missing or invalid current mark for existing position {symbol}"
                )
            market_value = quantity * price
            existing_market_value += market_value
            sector = self.sector_map.get(symbol, "UNKNOWN")
            sector_weights[sector] = (
                sector_weights.get(sector, Decimal("0")) + market_value / self.nav
            )
            n_positions += 1

        freed_capital = Decimal("0")
        processed_exits = []
        seen_exit_ids = set()
        for exit_signal in exit_signals:
            if not Decimal("0") < exit_signal.fraction_to_exit <= Decimal("1"):
                raise ValueError("exit fraction must be in (0, 1]")
            position = self.existing_positions.get(exit_signal.security_id)
            if not position or exit_signal.security_id in seen_exit_ids:
                continue
            quantity = position.get("quantity", Decimal("0"))
            price = prices.get(exit_signal.symbol)
            if (
                quantity > 0
                and isinstance(price, Decimal)
                and price.is_finite()
                and price > 0
            ):
                freed_capital += quantity * exit_signal.fraction_to_exit * price
                processed_exits.append(exit_signal)
                seen_exit_ids.add(exit_signal.security_id)

        raw_scored = self._score_candidates_regime(
            routed_signals, prices, market_state, regime_cfg
        )
        scored, duplicate_candidates = _deduplicate_instrument_candidates(raw_scored)
        cash_budget = max(
            Decimal("0"), self.available_cash - self.nav * cash_reserve
        )
        portfolio_capacity = max(
            Decimal("0"),
            self.nav * (Decimal("1") - cash_reserve) - existing_market_value,
        )
        buy_budget = min(cash_budget, portfolio_capacity)
        transaction_cost_rate = self.COST_BPS_BASELINE / Decimal("10000")
        allocated_notional = Decimal("0")
        allocated_cash_with_costs = Decimal("0")
        allocations = []

        sorted_cands = sorted(
            scored,
            key=lambda candidate: (
                -candidate["score"],
                candidate["signal"].security_id.hex,
                candidate["signal"].signal_id.hex,
            ),
        )
        top_score = sorted_cands[0]["score"] if sorted_cands else 1.0

        for candidate in sorted_cands:
            symbol = candidate["symbol"]
            signal = candidate["signal"]
            price = prices.get(symbol)

            def skip(reason):
                allocations.append(OptimizedAllocation(
                    signal_id=signal.signal_id,
                    security_id=signal.security_id,
                    symbol=symbol,
                    family_name=signal.family_name,
                    target_weight=Decimal("0"),
                    target_quantity=0,
                    action="SKIP",
                    marginal_score=candidate["score"],
                    expected_holding_days=candidate["holding_days"],
                    estimated_cost_bps=Decimal("0"),
                    reason=reason,
                ))

            if signal.security_id in self.existing_positions:
                skip("Incumbent requires a complete target-portfolio decision")
                continue
            if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
                skip("No valid current price available")
                continue
            if n_positions >= max_positions:
                skip(f"Max positions ({max_positions})")
                continue

            score_ratio = (
                max(candidate["score"] / top_score, 0.0)
                if top_score > 0 else 0.0
            )
            requested_weight = min(
                Decimal(str(round(
                    0.08 * score_ratio * regime_cfg.base_position_scale, 4
                ))),
                self.max_position_weight,
            )
            sector = self.sector_map.get(symbol, "UNKNOWN")
            sector_remaining = max(
                Decimal("0"),
                self.max_sector_weight - sector_weights.get(sector, Decimal("0")),
            )
            requested_weight = min(requested_weight, sector_remaining)
            remaining_cash = buy_budget - allocated_cash_with_costs
            affordable_notional = (
                max(Decimal("0"), remaining_cash)
                / (Decimal("1") + transaction_cost_rate)
            )
            notional = min(
                self.nav * requested_weight,
                affordable_notional,
            )
            quantity = int(notional / price)
            if quantity <= 0:
                skip("Insufficient settled cash, sector capacity or portfolio capacity")
                continue

            actual_notional = price * quantity
            actual_weight = actual_notional / self.nav
            estimated_cost = actual_notional * transaction_cost_rate
            allocations.append(OptimizedAllocation(
                signal_id=signal.signal_id,
                security_id=signal.security_id,
                symbol=symbol,
                family_name=signal.family_name,
                target_weight=actual_weight,
                target_quantity=quantity,
                action="BUY",
                marginal_score=candidate["score"],
                expected_holding_days=candidate["holding_days"],
                estimated_cost_bps=self.COST_BPS_BASELINE,
                reason=(
                    f"Regime-routed score={candidate['score']:.4f}, "
                    f"scale={regime_cfg.base_position_scale}"
                ),
            ))
            allocated_notional += actual_notional
            allocated_cash_with_costs += actual_notional + estimated_cost
            sector_weights[sector] = (
                sector_weights.get(sector, Decimal("0")) + actual_weight
            )
            n_positions += 1

        for duplicate in duplicate_candidates:
            duplicate_signal = duplicate["signal"]
            allocations.append(OptimizedAllocation(
                signal_id=duplicate_signal.signal_id,
                security_id=duplicate_signal.security_id,
                symbol=duplicate["symbol"],
                family_name=duplicate_signal.family_name,
                target_weight=Decimal("0"),
                target_quantity=0,
                action="SKIP",
                marginal_score=duplicate["score"],
                expected_holding_days=duplicate["holding_days"],
                estimated_cost_bps=Decimal("0"),
                reason="Duplicate mechanism signal suppressed for same instrument",
            ))
        allocations.sort(
            key=lambda allocation: (
                allocation.security_id.hex,
                allocation.family_name,
                allocation.signal_id.hex,
            )
        )
        total_deployed = (existing_market_value + allocated_notional) / self.nav
        cash_weight = (
            self.available_cash - allocated_cash_with_costs
        ) / self.nav
        diagnostics = {
            "n_candidates": len(raw_scored),
            "n_unique_candidates": len(scored),
            "n_duplicate_signals_suppressed": len(duplicate_candidates),
            "n_signals_before_route": len(signals),
            "n_selected_family_signals": len(selected_family_signals),
            "n_signals_observed_only": (
                len(selected_family_signals) if not route.allow_new_entries else 0
            ),
            "n_signals_after_route": len(routed_signals),
            "selected_strategy_family": route.family_name or "none",
            "strategy_route_action": (
                "allocate" if route.allow_new_entries
                else ("observe_only" if route.family_name is not None else "hold_only")
            ),
            "strategy_route_allow_new_entries": route.allow_new_entries,
            "strategy_route_version": STRATEGY_ROUTE_VERSION,
            "strategy_route_reason": route.reason,
            "regime": market_state.regime.value if market_state is not None else "none",
            "market_state_quality": (
                market_state.data_quality_flag if market_state is not None else "missing"
            ),
            "n_allocated": sum(1 for allocation in allocations if allocation.action == "BUY"),
            "n_exits_processed": len(processed_exits),
            "freed_capital_pct": float(freed_capital / self.nav * 100),
            "top_marginal_score": sorted_cands[0]["score"] if sorted_cands else 0.0,
            "median_marginal_score": _median([item["score"] for item in scored]),
            "sector_concentration_max": (
                float(max(sector_weights.values())) if sector_weights else 0.0
            ),
            "buy_budget_rupees": float(buy_budget),
            "allocated_notional_rupees": float(allocated_notional),
            "cash_reserve_applied": float(cash_reserve),
            "position_scale": regime_cfg.base_position_scale,
        }
        return PortfolioOptimizationResult(
            as_of=decision_date,
            allocations=allocations,
            exits=processed_exits,
            cash_weight=cash_weight,
            total_deployed_weight=total_deployed,
            n_positions_target=n_positions,
            optimization_diagnostics=diagnostics,
        )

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

            if not math.isfinite(edge):
                raise ValueError(f"non-finite estimated edge for signal {sig.signal_id}")
            if not math.isfinite(vol) or vol <= 0:
                raise ValueError(f"invalid volatility estimate for signal {sig.signal_id}")
            if isinstance(holding_days, bool) or not isinstance(holding_days, int) or holding_days <= 0:
                raise ValueError(f"invalid holding horizon for signal {sig.signal_id}")

            denom = vol * math.sqrt(holding_days / 252.0)
            raw_score = edge / denom
            cost_drag = float(self.COST_BPS_BASELINE) / 10000.0
            net_score = raw_score - cost_drag
            strength_bonus = 0.02 if sig.signal_strength == SignalStrength.STRONG else 0.0
            net_score += strength_bonus

            family_mult = regime_cfg.family_weight_multiplier.get(sig.family_name, 1.0)
            net_score *= family_mult
            if not math.isfinite(raw_score) or not math.isfinite(net_score):
                raise ValueError(f"non-finite regime score for signal {sig.signal_id}")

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
