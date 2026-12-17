"""Continuous market-state axis tests; synthetic inputs prove structure only."""
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal
import random
from uuid import uuid4

import pytest

from quant_next.market_state.axes import (
    AxisEstimate, MarketStateAxes, compute_market_state_axes,
)


def synthetic_market(n=30, days=320, seed=41):
    rng = random.Random(seed)
    end = date(2024, 12, 31)
    start = end - timedelta(days=days - 1)
    history = {}
    for i in range(n):
        instrument_id = uuid4()
        price = 100.0 + i
        values = []
        drift = 0.0008 if i % 2 == 0 else -0.0002
        for offset in range(days):
            day = start + timedelta(days=offset)
            price *= 1.0 + drift + rng.gauss(0, 0.012 + (i % 3) * 0.002)
            values.append((day, Decimal(str(round(max(price, 1.0), 4)))))
        history[instrument_id] = values
    return end, history


def test_all_price_axes_are_continuous_and_liquidity_remains_unknown_without_feeds():
    as_of, prices = synthetic_market()
    state = compute_market_state_axes(
        prices,
        as_of,
        datetime(2024, 12, 31, 16, tzinfo=timezone.utc),
        minimum_cross_section=20,
        input_snapshot_id="synthetic-snapshot",
    )
    assert state.version == "market-state-axes-v1"
    assert state.trend_breadth.value is not None
    assert state.vol_stress.value is not None
    assert state.dispersion_corr.value is not None
    assert state.liquidity_surveillance.value is None
    assert "turnover_history_missing" in state.liquidity_surveillance.quality_flags
    assert "delivery_history_missing" in state.liquidity_surveillance.quality_flags
    assert "surveillance_coverage_incomplete" in state.liquidity_surveillance.quality_flags
    for axis in (
        state.trend_breadth, state.vol_stress,
        state.dispersion_corr, state.liquidity_surveillance,
    ):
        assert Decimal("0") <= axis.uncertainty <= Decimal("1")
        if axis.value is not None:
            assert Decimal("0") <= axis.value <= Decimal("1")


def test_liquidity_axis_requires_each_historical_reference_and_complete_surveillance():
    as_of, prices = synthetic_market(n=25)
    ids = list(prices)
    turnover = {key: Decimal("10000000") * Decimal(1 + i) for i, key in enumerate(ids)}
    delivery = {key: Decimal(25 + (i % 50)) for i, key in enumerate(ids)}
    turnover_history = {
        key: tuple(Decimal("5000000") * Decimal(j + 1) for j in range(40))
        for key in ids
    }
    delivery_history = {
        key: tuple(Decimal(10 + (j % 18) * 5) for j in range(40))
        for key in ids
    }
    surveillance = {key: (i % 5 == 0) for i, key in enumerate(ids)}

    incomplete = compute_market_state_axes(
        prices, as_of, datetime(2024, 12, 31, 16, tzinfo=timezone.utc),
        turnover_by_instrument=turnover,
        delivery_pct_by_instrument=delivery,
        surveillance_restricted=surveillance,
        surveillance_coverage_complete=False,
        turnover_history_by_instrument=turnover_history,
        delivery_history_by_instrument=delivery_history,
    )
    assert incomplete.liquidity_surveillance.value is None
    assert "surveillance_coverage_incomplete" in incomplete.liquidity_surveillance.quality_flags

    complete = compute_market_state_axes(
        prices, as_of, datetime(2024, 12, 31, 16, tzinfo=timezone.utc),
        turnover_by_instrument=turnover,
        delivery_pct_by_instrument=delivery,
        surveillance_restricted=surveillance,
        surveillance_coverage_complete=True,
        turnover_history_by_instrument=turnover_history,
        delivery_history_by_instrument=delivery_history,
    )
    assert complete.liquidity_surveillance.value is not None
    assert complete.liquidity_surveillance.sample_count == 25
    assert complete.liquidity_surveillance.quality_flags == ()

    sparse = compute_market_state_axes(
        prices, as_of, datetime(2024, 12, 31, 16, tzinfo=timezone.utc),
        turnover_by_instrument={key: turnover[key] for key in ids[:5]},
        delivery_pct_by_instrument={key: delivery[key] for key in ids[:5]},
        surveillance_restricted={key: surveillance[key] for key in ids[:5]},
        surveillance_coverage_complete=True,
        turnover_history_by_instrument={key: turnover_history[key] for key in ids[:5]},
        delivery_history_by_instrument={key: delivery_history[key] for key in ids[:5]},
    )
    assert sparse.liquidity_surveillance.value is None
    assert sparse.liquidity_surveillance.sample_count == 5


def test_future_observations_cannot_change_an_as_of_state():
    as_of, prices = synthetic_market(n=25)
    cutoff = datetime(2024, 12, 31, 16, tzinfo=timezone.utc)
    baseline = compute_market_state_axes(prices, as_of, cutoff)

    extended = {
        instrument_id: list(values) + [
            (as_of + timedelta(days=1), Decimal("999999")),
            (as_of + timedelta(days=2), Decimal("1")),
        ]
        for instrument_id, values in prices.items()
    }
    changed = compute_market_state_axes(extended, as_of, cutoff)
    assert baseline.trend_breadth.value == changed.trend_breadth.value
    assert baseline.vol_stress.value == changed.vol_stress.value
    assert baseline.dispersion_corr.value == changed.dispersion_corr.value


def test_cutoff_must_be_timezone_aware_and_not_after_as_of():
    _, prices = synthetic_market(n=25)
    with pytest.raises(ValueError, match="timezone-aware"):
        compute_market_state_axes(prices, date(2024, 12, 31), datetime(2024, 12, 31))
    with pytest.raises(ValueError, match="timezone-aware"):
        compute_market_state_axes(prices, date(2024, 12, 31), "2024-12-31T16:00:00Z")
    with pytest.raises(ValueError, match="cannot be after as_of"):
        compute_market_state_axes(
            prices, date(2024, 12, 31),
            datetime(2025, 1, 1, tzinfo=timezone.utc),
        )


def test_symbol_strings_are_not_accepted_as_instrument_identity_keys():
    with pytest.raises(TypeError, match="canonical UUIDs"):
        compute_market_state_axes(
            {"RELIANCE": [(date(2024, 12, 31), Decimal("100"))]},
            date(2024, 12, 31),
            datetime(2024, 12, 31, 16, tzinfo=timezone.utc),
        )


def test_axis_smoothing_and_hysteresis_keep_continuous_value_separate():
    from quant_next.market_state.axes import apply_hysteresis, smooth_axis, transition_for_axis

    smoothed = smooth_axis(Decimal("0.2"), Decimal("0.8"), Decimal("0.25"))
    assert smoothed == Decimal("0.350")

    transition = transition_for_axis(
        "vol_stress", Decimal("0.2"), Decimal("0.8"), Decimal("0.25")
    )
    assert transition.delta == Decimal("0.6")
    assert transition.smoothed_value == Decimal("0.350")

    first = apply_hysteresis(None, Decimal("0.82"), Decimal("0.8"), Decimal("0.65"))
    hold = apply_hysteresis(first.active, Decimal("0.70"), Decimal("0.8"), Decimal("0.65"))
    exit_state = apply_hysteresis(hold.active, Decimal("0.60"), Decimal("0.8"), Decimal("0.65"))
    unknown = apply_hysteresis(exit_state.active, None, Decimal("0.8"), Decimal("0.65"))
    assert first.active is True and first.changed
    assert hold.active is True and not hold.changed
    assert exit_state.active is False and exit_state.changed
    assert unknown.active is False and not unknown.changed


def test_novelty_is_empirical_diagnostic_not_a_probability():
    from quant_next.market_state.axes import compute_novelty_diagnostic

    reference = tuple(Decimal(i) / Decimal("100") for i in range(100))
    normal = compute_novelty_diagnostic(Decimal("0.50"), reference)
    extreme = compute_novelty_diagnostic(Decimal("3.00"), reference)
    missing = compute_novelty_diagnostic(None, reference)
    insufficient = compute_novelty_diagnostic(
        Decimal("0.50"), reference[:5], minimum_samples=30
    )
    assert normal.value == Decimal("0")
    assert extreme.value == Decimal("1")
    assert missing.value is None
    assert insufficient.value is None
    assert insufficient.quality_flag == "insufficient_reference_history"


def test_axis_inputs_reject_non_finite_values_and_malformed_price_series():
    from quant_next.market_state.axes import AxisEstimate

    with pytest.raises(ValueError, match="finite Decimal"):
        AxisEstimate(
            value=Decimal("0.5"),
            uncertainty=Decimal("NaN"),
            sample_count=10,
            quality_flags=(),
        )

    as_of = date(2024, 12, 31)
    cutoff = datetime(2024, 12, 31, 16, tzinfo=timezone.utc)
    instrument_id = uuid4()

    for invalid_price in (Decimal("NaN"), Decimal("Infinity"), Decimal("0")):
        with pytest.raises(ValueError, match="positive finite Decimals"):
            compute_market_state_axes(
                {instrument_id: [(as_of, invalid_price)]},
                as_of,
                cutoff,
            )

    with pytest.raises(ValueError, match="strictly increasing and unique"):
        compute_market_state_axes(
            {instrument_id: [
                (date(2024, 12, 30), Decimal("100")),
                (date(2024, 12, 30), Decimal("101")),
            ]},
            as_of,
            cutoff,
        )

    with pytest.raises(TypeError, match="datetime.date"):
        compute_market_state_axes(
            {instrument_id: [(datetime(2024, 12, 31), Decimal("100"))]},
            as_of,
            cutoff,
        )


def test_liquidity_inputs_reject_non_finite_and_untyped_metrics():
    as_of, prices = synthetic_market(n=3)
    cutoff = datetime(2024, 12, 31, 16, tzinfo=timezone.utc)
    ids = list(prices)

    with pytest.raises(ValueError, match="positive finite Decimals"):
        compute_market_state_axes(
            prices,
            as_of,
            cutoff,
            turnover_by_instrument={ids[0]: Decimal("Infinity")},
        )

    with pytest.raises(ValueError, match="delivery percentages"):
        compute_market_state_axes(
            prices,
            as_of,
            cutoff,
            delivery_pct_by_instrument={ids[0]: Decimal("NaN")},
        )

    with pytest.raises(TypeError, match="must be booleans"):
        compute_market_state_axes(
            prices,
            as_of,
            cutoff,
            surveillance_restricted={ids[0]: 1},
        )


def test_axis_diagnostics_reject_non_finite_and_untyped_values():
    from quant_next.market_state.axes import (
        apply_hysteresis,
        compute_novelty_diagnostic,
        smooth_axis,
        transition_for_axis,
    )

    with pytest.raises(ValueError, match="alpha must be a finite Decimal"):
        smooth_axis(Decimal("0.2"), Decimal("0.3"), Decimal("NaN"))
    with pytest.raises(ValueError, match="current_value must be a finite Decimal"):
        smooth_axis(None, Decimal("Infinity"))
    with pytest.raises(ValueError, match="thresholds must be finite Decimals"):
        apply_hysteresis(None, Decimal("0.5"), Decimal("NaN"), Decimal("0.2"))
    with pytest.raises(TypeError, match="previous_active"):
        apply_hysteresis("false", Decimal("0.5"), Decimal("0.8"), Decimal("0.2"))
    with pytest.raises(ValueError, match="current novelty value must be a finite Decimal"):
        compute_novelty_diagnostic(
            Decimal("NaN"), tuple(Decimal(i) for i in range(40))
        )
    with pytest.raises(ValueError, match="reference values must be finite Decimals"):
        compute_novelty_diagnostic(
            Decimal("0.5"),
            tuple(Decimal(i) for i in range(39)) + (Decimal("Infinity"),),
        )
    with pytest.raises(ValueError, match="integer of at least 5"):
        compute_novelty_diagnostic(
            Decimal("0.5"), tuple(Decimal(i) for i in range(40)),
            minimum_samples=True,
        )
    with pytest.raises(ValueError, match="axis_name"):
        transition_for_axis("", Decimal("0.2"), Decimal("0.3"))


def test_axis_estimate_bounds_uncertainty_and_validates_metadata_shape():
    from quant_next.market_state.axes import AxisEstimate

    with pytest.raises(ValueError, match="uncertainty must be in"):
        AxisEstimate(Decimal("0.5"), Decimal("1.01"), 10, ())
    with pytest.raises(ValueError, match="quality_flags must be a tuple"):
        AxisEstimate(Decimal("0.5"), Decimal("0.2"), 10, ["missing"])
    with pytest.raises(ValueError, match="component name must be non-empty"):
        AxisEstimate(
            Decimal("0.5"), Decimal("0.2"), 10, (),
            components=(("", Decimal("0.5")),),
        )
    with pytest.raises(ValueError, match="component names must be unique"):
        AxisEstimate(
            Decimal("0.5"), Decimal("0.2"), 10, (),
            components=(
                ("breadth", Decimal("0.5")),
                ("breadth", Decimal("0.6")),
            ),
        )

def test_market_state_axes_direct_construction_validates_cutoff_and_axis_contracts():
    axis = AxisEstimate(
        value=None,
        uncertainty=Decimal("1"),
        sample_count=0,
        quality_flags=("insufficient_data",),
    )
    valid = dict(
        as_of=date(2024, 1, 2),
        knowledge_cutoff=datetime(2024, 1, 2, 15, 30, tzinfo=timezone.utc),
        version="market-state-axes-v1",
        trend_breadth=axis,
        vol_stress=axis,
        dispersion_corr=axis,
        liquidity_surveillance=axis,
        input_snapshot_id="snapshot-001",
    )
    assert MarketStateAxes(**valid).input_snapshot_id == "snapshot-001"

    with pytest.raises(ValueError, match="timezone-aware"):
        MarketStateAxes(**{**valid, "knowledge_cutoff": datetime(2024, 1, 2, 15, 30)})
    with pytest.raises(ValueError, match="cannot be after as_of"):
        MarketStateAxes(**{
            **valid,
            "knowledge_cutoff": datetime(2024, 1, 3, tzinfo=timezone.utc),
        })
    with pytest.raises(TypeError, match="vol_stress must be an AxisEstimate"):
        MarketStateAxes(**{**valid, "vol_stress": None})
    with pytest.raises(ValueError, match="version must be non-empty"):
        MarketStateAxes(**{**valid, "version": " "})
    with pytest.raises(ValueError, match="input_snapshot_id"):
        MarketStateAxes(**{**valid, "input_snapshot_id": " "})


def test_market_state_percentiles_require_at_least_thirty_prior_reference_observations():
    as_of, prices = synthetic_market(n=25, days=100)
    state = compute_market_state_axes(
        prices, as_of, datetime(2024, 12, 31, 16, tzinfo=timezone.utc)
    )
    assert state.vol_stress.value is None
    assert state.dispersion_corr.value is None
