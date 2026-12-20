"""Tests for bounded, conservative market-state policy mapping."""
from datetime import date, datetime, timezone
from decimal import Decimal

from quant_next.market_state.axes import AxisEstimate, MarketStateAxes
from quant_next.market_state.policy import compute_market_state_policy_adjustment


def _axis(value, uncertainty=Decimal("0.10"), flags=()):
    return AxisEstimate(value, uncertainty, 50 if value is not None else 0, flags)


def _axes(*, trend, vol, dispersion, liquidity):
    return MarketStateAxes(
        as_of=date(2025, 1, 2),
        knowledge_cutoff=datetime(2025, 1, 2, 15, tzinfo=timezone.utc),
        version="market-state-axes-v1",
        trend_breadth=trend,
        vol_stress=vol,
        dispersion_corr=dispersion,
        liquidity_surveillance=liquidity,
        input_snapshot_id="pit-snapshot-1",
    )


def test_low_stress_state_does_not_increase_optimizer_risk_aversion():
    adjustment = compute_market_state_policy_adjustment(_axes(
        trend=_axis(Decimal("1")),
        vol=_axis(Decimal("0")),
        dispersion=_axis(Decimal("0")),
        liquidity=_axis(Decimal("0")),
    ))
    assert adjustment.stress_score == Decimal("0")
    assert adjustment.risk_aversion_multiplier > Decimal("1")
    assert adjustment.risk_aversion_multiplier < Decimal("1.02")
    assert adjustment.cash_reserve_addon < Decimal("0.001")


def test_high_stress_and_uncertainty_raise_risk_aversion_and_cash_buffer():
    adjustment = compute_market_state_policy_adjustment(_axes(
        trend=_axis(Decimal("0"), Decimal("1")),
        vol=_axis(Decimal("1"), Decimal("1")),
        dispersion=_axis(Decimal("1"), Decimal("1")),
        liquidity=_axis(Decimal("1"), Decimal("1")),
    ))
    assert adjustment.stress_score == Decimal("1")
    assert adjustment.uncertainty_score == Decimal("1")
    assert adjustment.risk_aversion_multiplier == Decimal("2")
    assert adjustment.cash_reserve_addon == Decimal("0.05")


def test_missing_axes_use_conservative_priors_not_zero_stress():
    missing = _axis(None, Decimal("1"), ("insufficient_data",))
    adjustment = compute_market_state_policy_adjustment(_axes(
        trend=missing, vol=missing, dispersion=missing, liquidity=missing,
    ))
    assert adjustment.stress_score > Decimal("0.5")
    assert adjustment.uncertainty_score == Decimal("1")
    assert adjustment.risk_aversion_multiplier > Decimal("1.6")
    assert len(adjustment.notes) == 8


def test_wrong_input_type_is_rejected():
    import pytest

    with pytest.raises(TypeError, match="MarketStateAxes"):
        compute_market_state_policy_adjustment(None)
