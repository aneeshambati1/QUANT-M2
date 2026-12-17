from decimal import Decimal

import pytest

from quant_next.execution.cost_model import ExecutionCostModel


def test_participation_cap_uses_explicit_volume_measure():
    model = ExecutionCostModel(max_participation_rate=Decimal("0.01"))
    assert model.max_order_quantity(100_000) == Decimal("1000")


def test_no_cap_is_explicitly_unbounded_not_invented():
    model = ExecutionCostModel()
    assert model.max_order_quantity(100_000) is None


def test_expected_impact_increases_with_order_participation():
    model = ExecutionCostModel(
        base_spread_bps=Decimal("0"),
        base_slippage_bps=Decimal("0"),
        impact_coefficient=Decimal("0.1"),
        impact_exponent=Decimal("0.5"),
    )
    small = model.estimate_cost(
        quantity=Decimal("100"), reference_price=Decimal("100"),
        volume=100_000, volatility=Decimal("0"), observed_spread_bps=Decimal("0"),
    )
    large = model.estimate_cost(
        quantity=Decimal("400"), reference_price=Decimal("100"),
        volume=100_000, volatility=Decimal("0"), observed_spread_bps=Decimal("0"),
    )
    assert large.impact_cost > small.impact_cost
    assert large.cost_rate > small.cost_rate


def test_execution_price_reuses_shared_impact_and_rounds_by_side():
    model = ExecutionCostModel(
        base_spread_bps=Decimal("0"),
        base_slippage_bps=Decimal("0"),
        impact_coefficient=Decimal("0"),
        max_participation_rate=Decimal("0.1"),
    )
    kwargs = dict(
        reference_price=Decimal("100.03"), quantity=Decimal("1"),
        daily_volume=1000, volatility=Decimal("0"), slippage_bps=Decimal("0"),
        executable_quote=True, tick_size=Decimal("0.05"),
    )
    assert model.execution_price(side="buy", **kwargs) == Decimal("100.05")
    assert model.execution_price(side="sell", **kwargs) == Decimal("100.00")


def test_invalid_volume_is_rejected():
    with pytest.raises(ValueError):
        ExecutionCostModel().max_order_quantity(0)
