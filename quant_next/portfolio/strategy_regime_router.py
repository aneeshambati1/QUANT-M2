"""Explicit, conservative market-regime to strategy-family routing.

Routes are research hypotheses, not validated alpha. Unknown/sparse states,
bear regimes without a short strategy, and volatility-only signals that lack
directional confirmation do not authorize new entries. RiskAuthority remains
the independent order veto.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from types import MappingProxyType
from typing import Mapping

from quant_next.market_state.aggregate import AggregateMarketState, MarketRegime

STRATEGY_ROUTE_VERSION = "regime-strategy-router-v1"
MIN_ROUTE_CROSS_SECTION = 20


@dataclass(frozen=True)
class RegimeStrategyRoute:
    """One regime's selected family and whether that family may open positions."""

    family_name: str | None
    allow_new_entries: bool
    reason: str

    def __post_init__(self) -> None:
        if self.family_name is not None and (
            not isinstance(self.family_name, str) or not self.family_name.strip()
        ):
            raise ValueError("family_name must be a non-empty string or None")
        if not isinstance(self.allow_new_entries, bool):
            raise TypeError("allow_new_entries must be a boolean")
        if self.allow_new_entries and self.family_name is None:
            raise ValueError("an entry-enabled route must select one strategy family")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("reason must be a non-empty string")


HOLD_ONLY_ROUTE = RegimeStrategyRoute(
    family_name=None,
    allow_new_entries=False,
    reason="No new entries: market state is missing, sparse, stale, or not mapped.",
)

# These defaults deliberately activate only families whose current signal
# contract supplies a directional, scoreable edge. Volatility timing is
# selected for observation in volatility regimes, but cannot open positions
# alone: its own mechanism specification requires directional confirmation.
# Sector rotation remains an unassigned candidate until a regime-specific
# walk-forward comparison supports a dedicated route.
DEFAULT_REGIME_STRATEGY_ROUTES: Mapping[MarketRegime, RegimeStrategyRoute] = (
    MappingProxyType({
        MarketRegime.TRENDING_UP: RegimeStrategyRoute(
            "momentum_cross_sectional",
            True,
            "Use the long-only cross-sectional momentum family in a confirmed uptrend.",
        ),
        MarketRegime.TRENDING_DOWN: RegimeStrategyRoute(
            None,
            False,
            "Hold new entries: the active portfolio path is long-only and has no validated bear-market short/defensive family.",
        ),
        MarketRegime.HIGH_VOLATILITY: RegimeStrategyRoute(
            "volatility_timing",
            False,
            "Observe volatility timing only; expansion/compression is not directional edge without independent trend confirmation.",
        ),
        MarketRegime.MEAN_REVERTING: RegimeStrategyRoute(
            "reversal_cross_sectional",
            True,
            "Use the short-term cross-sectional reversal family in a mean-reverting market.",
        ),
        MarketRegime.LOW_VOLATILITY: RegimeStrategyRoute(
            "volatility_timing",
            False,
            "Observe volatility compression only; do not open long positions without an independent directional confirmation.",
        ),
        MarketRegime.TRANSITIONAL: RegimeStrategyRoute(
            None,
            False,
            "Hold new entries while aggregate conditions are transitional.",
        ),
        MarketRegime.INSUFFICIENT_DATA: HOLD_ONLY_ROUTE,
    })
)


def route_for_market_state(
    market_state: AggregateMarketState | None,
    *,
    decision_date: date | None = None,
    routes: Mapping[MarketRegime, RegimeStrategyRoute] = DEFAULT_REGIME_STRATEGY_ROUTES,
) -> RegimeStrategyRoute:
    """Return the sole selected family for a reliable, same-session market state.

    The function fails closed: missing/sparse state never falls through to a
    generic strategy, and a caller cannot apply yesterday's regime to today's
    decision. Partial custom maps are allowed; unmapped regimes hold cash.
    """
    if decision_date is not None and type(decision_date) is not date:
        raise TypeError("decision_date must be datetime.date or None")
    if not isinstance(routes, Mapping):
        raise TypeError("routes must be a mapping")
    if any(
        not isinstance(regime, MarketRegime) or not isinstance(route, RegimeStrategyRoute)
        for regime, route in routes.items()
    ):
        raise TypeError("routes must map MarketRegime values to RegimeStrategyRoute values")
    if market_state is None:
        return HOLD_ONLY_ROUTE
    if not isinstance(market_state, AggregateMarketState):
        raise TypeError("market_state must be AggregateMarketState or None")
    if decision_date is not None and market_state.as_of != decision_date:
        raise ValueError("market-state date must equal the optimizer decision date")
    if (
        market_state.regime is MarketRegime.INSUFFICIENT_DATA
        or market_state.data_quality_flag != "ok"
        or market_state.n_securities < MIN_ROUTE_CROSS_SECTION
    ):
        return HOLD_ONLY_ROUTE
    return routes.get(market_state.regime, HOLD_ONLY_ROUTE)


__all__ = [
    "DEFAULT_REGIME_STRATEGY_ROUTES",
    "HOLD_ONLY_ROUTE",
    "MIN_ROUTE_CROSS_SECTION",
    "RegimeStrategyRoute",
    "STRATEGY_ROUTE_VERSION",
    "route_for_market_state",
]
