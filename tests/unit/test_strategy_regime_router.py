from datetime import date
import pytest

from quant_next.market_state.aggregate import AggregateMarketState, MarketRegime
from quant_next.portfolio.strategy_regime_router import (
    DEFAULT_REGIME_STRATEGY_ROUTES,
    HOLD_ONLY_ROUTE,
    RegimeStrategyRoute,
    STRATEGY_ROUTE_VERSION,
    route_for_market_state,
)


AS_OF = date(2026, 12, 17)


def _state(regime, *, quality="ok", n=30, as_of=AS_OF):
    return AggregateMarketState(
        as_of=as_of,
        regime=regime,
        advance_decline_ratio=0.60,
        pct_above_50dma=0.60,
        pct_above_200dma=0.55,
        median_realized_vol_20d=0.20,
        vol_regime_percentile=0.50,
        cross_sectional_return_std_20d=0.05,
        universe_median_return_60d=0.04,
        n_securities=n,
        data_quality_flag=quality,
    )


@pytest.mark.parametrize(
    ("regime", "family"),
    [
        (MarketRegime.TRENDING_UP, "momentum_cross_sectional"),
        (MarketRegime.MEAN_REVERTING, "reversal_cross_sectional"),
    ],
)
def test_directional_regimes_select_one_strategy_family(regime, family):
    route = route_for_market_state(_state(regime), decision_date=AS_OF)
    assert route.family_name == family
    assert route.allow_new_entries is True
    assert STRATEGY_ROUTE_VERSION == "regime-strategy-router-v1"


@pytest.mark.parametrize(
    "regime",
    [MarketRegime.HIGH_VOLATILITY, MarketRegime.LOW_VOLATILITY],
)
def test_volatility_regimes_are_observation_only_until_direction_is_confirmed(regime):
    route = route_for_market_state(_state(regime), decision_date=AS_OF)
    assert route.family_name == "volatility_timing"
    assert route.allow_new_entries is False
    assert "directional" in route.reason.lower() or "direction" in route.reason.lower()


@pytest.mark.parametrize(
    "regime",
    [
        MarketRegime.TRENDING_DOWN,
        MarketRegime.TRANSITIONAL,
        MarketRegime.INSUFFICIENT_DATA,
    ],
)
def test_unsupported_or_defensive_regimes_hold_new_entries(regime):
    route = route_for_market_state(_state(regime), decision_date=AS_OF)
    assert route.family_name is None
    assert route.allow_new_entries is False


def test_missing_or_sparse_market_state_fails_closed():
    assert route_for_market_state(None, decision_date=AS_OF) == HOLD_ONLY_ROUTE
    sparse = _state(MarketRegime.TRENDING_UP, quality="sparse", n=8)
    assert route_for_market_state(sparse, decision_date=AS_OF) == HOLD_ONLY_ROUTE


def test_small_cross_section_fails_closed_even_if_quality_flag_is_ok():
    small = _state(MarketRegime.TRENDING_UP, quality="ok", n=19)
    assert route_for_market_state(small, decision_date=AS_OF) == HOLD_ONLY_ROUTE


def test_market_state_must_be_for_the_exact_decision_date():
    with pytest.raises(ValueError, match="equal the optimizer decision date"):
        route_for_market_state(
            _state(MarketRegime.TRENDING_UP),
            decision_date=date(2026, 12, 18),
        )


def test_unmapped_regime_fails_closed_with_partial_custom_route_map():
    custom = {
        MarketRegime.TRENDING_UP: RegimeStrategyRoute(
            "momentum_cross_sectional", True, "test route"
        )
    }
    route = route_for_market_state(
        _state(MarketRegime.MEAN_REVERTING),
        decision_date=AS_OF,
        routes=custom,
    )
    assert route == HOLD_ONLY_ROUTE


def test_invalid_custom_route_mapping_is_rejected():
    with pytest.raises(TypeError, match="MarketRegime"):
        route_for_market_state(
            _state(MarketRegime.TRENDING_UP),
            decision_date=AS_OF,
            routes={"trending_up": "momentum_cross_sectional"},
        )


def test_default_routes_are_explicit_and_immutable():
    assert set(DEFAULT_REGIME_STRATEGY_ROUTES) == set(MarketRegime)
    with pytest.raises(TypeError):
        DEFAULT_REGIME_STRATEGY_ROUTES[MarketRegime.TRENDING_UP] = HOLD_ONLY_ROUTE
