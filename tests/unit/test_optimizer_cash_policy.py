"""Tests that descriptive categorical regimes cannot switch cash policy."""
from datetime import date
from decimal import Decimal

from quant_next.market_state.aggregate import AggregateMarketState, MarketRegime
from quant_next.portfolio.joint_optimizer import JointPortfolioOptimizer


def state(regime):
    return AggregateMarketState(
        as_of=date(2024, 12, 31),
        regime=regime,
        advance_decline_ratio=0.5,
        pct_above_50dma=0.5,
        pct_above_200dma=0.5,
        median_realized_vol_20d=0.2,
        vol_regime_percentile=0.5,
        cross_sectional_return_std_20d=0.1,
        universe_median_return_60d=0.01,
        n_securities=250,
        data_quality_flag="ok",
    )


def test_cash_reserve_is_explicit_and_not_selected_by_regime_label():
    optimizer = JointPortfolioOptimizer(
        nav=Decimal("1000000"),
        available_cash=Decimal("1000000"),
        existing_positions={},
        min_cash_reserve=Decimal("0.08"),
    )
    observed = {
        optimizer._compute_cash_reserve(state(regime))
        for regime in (
            MarketRegime.HIGH_VOLATILITY,
            MarketRegime.TRANSITIONAL,
            MarketRegime.TRENDING_UP,
            MarketRegime.TRENDING_DOWN,
            MarketRegime.MEAN_REVERTING,
        )
    }
    assert observed == {Decimal("0.08")}


def test_cash_reserve_configuration_is_validated():
    import pytest

    with pytest.raises(ValueError, match="min_cash_reserve"):
        JointPortfolioOptimizer(
            nav=Decimal("1000"),
            available_cash=Decimal("1000"),
            existing_positions={},
            min_cash_reserve=Decimal("1"),
        )
