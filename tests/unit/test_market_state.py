"""Unit tests for hierarchical market-state intelligence."""

import pytest

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Dict, List, Tuple

from quant_next.market_state.aggregate import (
    AggregateMarketState, MarketRegime, compute_aggregate_state,
)
from quant_next.market_state.cross_sectional import (
    CrossSectionalState, compute_cross_sectional_state,
)
from quant_next.market_state.instrument import (
    InstrumentState, InstrumentRegime, compute_instrument_state,
)


def _make_series(n_days=300, drift=0.001, vol=0.02, seed=42):
    import random
    rng = random.Random(seed)
    prices = []
    p = 100.0
    start = date(2024, 1, 1)
    d = start
    count = 0
    while count < n_days:
        if d.weekday() < 5:
            r = rng.gauss(drift, vol)
            p *= (1 + r)
            prices.append((d, Decimal(str(round(p, 2)))))
            count += 1
        d += timedelta(days=1)
    return prices


def _make_universe(n_stocks=30, n_days=300, base_drift=0.001):
    universe = {}
    for i in range(n_stocks):
        drift = base_drift + (i % 5 - 2) * 0.0005
        vol = 0.015 + (i % 7) * 0.005
        universe[f"STOCK_{i:03d}"] = _make_series(n_days, drift, vol, seed=i*17+3)
    return universe


class TestAggregateMarketState:
    def test_trending_up_detected(self):
        prices = {}
        for i in range(30):
            prices[f"STOCK_{i:03d}"] = _make_series(300, drift=0.004, vol=0.01, seed=i*7+1)
        state = compute_aggregate_state(prices, date(2024, 12, 31))
        assert state.regime in (MarketRegime.TRENDING_UP, MarketRegime.TRANSITIONAL), \
            f"Expected trending/transitional, got {state.regime}, vol={state.median_realized_vol_20d}"
        assert state.advance_decline_ratio > 0.5
        assert state.n_securities >= 20
        assert state.data_quality_flag == "ok"

    def test_high_volatility_detected(self):
        prices = _make_universe(30, 300, base_drift=0.0)
        for sym in list(prices.keys())[:20]:
            prices[sym] = _make_series(300, drift=0.0, vol=0.06, seed=sum(ord(char) for char in sym) % 1000)
        state = compute_aggregate_state(prices, date(2024, 12, 31))
        assert state.median_realized_vol_20d > 0.20

    def test_insufficient_data_flagged(self):
        prices = {"A": _make_series(10), "B": _make_series(10)}
        state = compute_aggregate_state(prices, date(2024, 12, 31), min_securities=20)
        assert state.data_quality_flag == "insufficient"
        assert state.regime == MarketRegime.INSUFFICIENT_DATA
        assert state.n_securities <= 2
        assert state.vol_regime_percentile is None



    def test_volatility_percentile_uses_prior_cross_sectional_history(self):
        prices = _make_universe(30, 300)
        state = compute_aggregate_state(prices, date(2024, 12, 31))
        assert state.vol_regime_percentile is not None
        assert 0 <= state.vol_regime_percentile <= 1

    def test_volatility_percentile_is_missing_without_enough_reference_sessions(self):
        prices = _make_universe(30, 70)
        state = compute_aggregate_state(prices, date(2024, 3, 31))
        assert state.vol_regime_percentile is None

    def test_volatility_percentile_is_causal_to_as_of_and_ignores_future_prices(self):
        prices = _make_universe(30, 300)
        cutoff = date(2024, 9, 1)
        truncated = {
            symbol: [(day, price) for day, price in rows if day <= cutoff]
            for symbol, rows in prices.items()
        }
        full_state = compute_aggregate_state(prices, cutoff)
        truncated_state = compute_aggregate_state(truncated, cutoff)
        assert full_state.vol_regime_percentile == truncated_state.vol_regime_percentile
        assert full_state.median_realized_vol_20d == truncated_state.median_realized_vol_20d

    def test_no_lookahead(self):
        prices = _make_universe(25, 300)
        cutoff = date(2024, 6, 15)
        state = compute_aggregate_state(prices, cutoff)
        assert state.as_of == cutoff

    def test_frozen_dataclass(self):
        prices = _make_universe(25, 300)
        state = compute_aggregate_state(prices, date(2024, 12, 31))
        with pytest.raises(AttributeError):
            state.regime = MarketRegime.CALM


class TestCrossSectionalState:
    def test_concentration_metrics_valid(self):
        prices = _make_universe(30, 300)
        cs = compute_cross_sectional_state(prices, date(2024, 12, 31))
        assert 0 <= cs.top_decile_return_share <= 1
        assert 0 <= cs.herfindahl_index <= 1
        assert cs.return_dispersion_20d >= 0
        assert cs.n_securities >= 20

    def test_sector_rotation_with_map(self):
        prices = _make_universe(30, 300)
        sectors = {f"STOCK_{i:03d}": f"SECTOR_{i%5}" for i in range(30)}
        cs = compute_cross_sectional_state(prices, date(2024, 12, 31), sector_map=sectors)
        assert isinstance(cs.sector_relative_strength_shift, float)

    def test_empty_universe(self):
        cs = compute_cross_sectional_state({}, date(2024, 12, 31))
        assert cs.n_securities == 0
        assert cs.data_quality_flag == "insufficient"


class TestInstrumentState:
    def test_trending_up_instrument(self):
        series = _make_series(300, drift=0.005, vol=0.015, seed=1)
        state = compute_instrument_state("TRENDER", series, date(2024, 12, 31))
        assert state.regime in (InstrumentRegime.TRENDING_UP, InstrumentRegime.CALM)
        assert state.realized_vol_20d > 0
        assert state.n_observations >= 60

    def test_mean_reverting_instrument(self):
        prices = []
        p = 100.0
        d = date(2024, 1, 1)
        count = 0
        while count < 300:
            if d.weekday() < 5:
                import math
                r = 0.03 * math.sin(count * 0.3)
                p *= (1 + r)
                prices.append((d, Decimal(str(round(p, 2)))))
                count += 1
            d += timedelta(days=1)
        state = compute_instrument_state("OSCILLATOR", prices, date(2024, 12, 31))
        assert state.autocorrelation_5d != 0.0 or state.regime == InstrumentRegime.CALM

    def test_insufficient_data(self):
        series = _make_series(10)
        state = compute_instrument_state("SHORT", series, date(2024, 12, 31))
        assert state.regime == InstrumentRegime.INSUFFICIENT_DATA
        assert state.data_quality_flag == "insufficient"

    def test_frozen_dataclass(self):
        series = _make_series(300)
        state = compute_instrument_state("X", series, date(2024, 12, 31))
        with pytest.raises(AttributeError):
            state.symbol = "Y"


    def test_aggregate_rejects_unsorted_duplicate_and_invalid_pit_prices(self):
        as_of = date(2024, 12, 31)
        base = _make_series(70)
        with pytest.raises(ValueError, match="strictly increasing and unique"):
            compute_aggregate_state({"A": list(reversed(base))}, as_of)
        with pytest.raises(ValueError, match="strictly increasing and unique"):
            compute_aggregate_state({"A": base + [base[-1]]}, as_of)
        invalid = list(base)
        invalid[-1] = (invalid[-1][0], Decimal("NaN"))
        with pytest.raises(ValueError, match="positive finite Decimals"):
            compute_aggregate_state({"A": invalid}, as_of)
        wrong_type = list(base)
        wrong_type[-1] = (wrong_type[-1][0], 100.0)
        with pytest.raises(ValueError, match="positive finite Decimals"):
            compute_aggregate_state({"A": wrong_type}, as_of)

    def test_aggregate_rejects_non_date_and_invalid_minimum_universe(self):
        with pytest.raises(TypeError, match="as_of must be a datetime.date"):
            compute_aggregate_state({}, "2024-12-31")
        with pytest.raises(ValueError, match="at least 2"):
            compute_aggregate_state({}, date(2024, 12, 31), min_securities=True)
        with pytest.raises(ValueError, match="volatility_lookback_sessions"):
            compute_aggregate_state({}, date(2024, 12, 31), volatility_lookback_sessions=True)
        with pytest.raises(ValueError, match="minimum_volatility_reference_sessions"):
            compute_aggregate_state(
                {}, date(2024, 12, 31), minimum_volatility_reference_sessions=1
            )

    def test_aggregate_state_record_validates_metric_bounds(self):
        valid = compute_aggregate_state(
            _make_universe(30, 300),
            date(2024, 12, 31),
        )
        with pytest.raises(ValueError, match="advance_decline_ratio must be finite and in"):
            replace(valid, advance_decline_ratio=1.5)
        with pytest.raises(ValueError, match="median_realized_vol_20d must be a finite non-negative"):
            replace(valid, median_realized_vol_20d=float("nan"))


    def test_cross_sectional_percentile_is_not_fabricated_without_reference_history(self):
        state = compute_cross_sectional_state(
            _make_universe(30, 300),
            date(2024, 12, 31),
        )
        assert state.dispersion_percentile is None
        assert state.sector_relative_strength_shift is None


    def test_cross_sectional_state_rejects_malformed_price_history_and_sector_coverage(self):
        as_of = date(2024, 12, 31)
        series = _make_series(80)
        with pytest.raises(ValueError, match="strictly increasing and unique"):
            compute_cross_sectional_state({"A": list(reversed(series))}, as_of)
        with pytest.raises(ValueError, match="sector_map must classify every"):
            compute_cross_sectional_state(
                {"A": series, "B": series},
                as_of,
                sector_map={"A": "TECH"},
            )


    def test_instrument_insufficient_state_uses_missing_metrics_not_zeroes(self):
        state = compute_instrument_state(
            "SHORT",
            _make_series(20),
            date(2024, 12, 31),
        )
        assert state.regime == InstrumentRegime.INSUFFICIENT_DATA
        assert state.realized_vol_20d is None
        assert state.trend_strength_60d is None
        assert state.autocorrelation_5d is None
        assert state.distance_from_50dma is None


    def test_instrument_state_rejects_non_chronological_or_non_finite_prices(self):
        as_of = date(2024, 12, 31)
        series = _make_series(80)
        with pytest.raises(ValueError, match="strictly increasing and unique"):
            compute_instrument_state("BAD", list(reversed(series)), as_of)
        invalid = list(series)
        invalid[-1] = (invalid[-1][0], Decimal("Infinity"))
        with pytest.raises(ValueError, match="positive finite Decimals"):
            compute_instrument_state("BAD", invalid, as_of)
