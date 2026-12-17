"""Effective-dated execution fee schedule contract tests.

Fixtures use arbitrary test rates; they are not Indian statutory-rate assertions.
"""
from datetime import date
from decimal import Decimal

import pytest

from quant_next.accounting.fee_schedule import (
    FeeBasis,
    FeeRate,
    FeeSchedule,
    FeeScheduleError,
    FeeScheduleGrade,
    FeeSide,
)


def schedule(grade=FeeScheduleGrade.BROKER_RECONCILED):
    rates = (
        FeeRate("brokerage", FeeSide.BOTH, date(2020, 1, 1), Decimal("0.0003"),
                FeeBasis.NOTIONAL_PERCENT, "broker-tariff-v1", maximum=Decimal("20")),
        FeeRate("stt", FeeSide.BOTH, date(2020, 1, 1), Decimal("0.001"),
                FeeBasis.NOTIONAL_PERCENT, "tax-source-v1"),
        FeeRate("exchange", FeeSide.BOTH, date(2020, 1, 1), Decimal("0.00004"),
                FeeBasis.NOTIONAL_PERCENT, "exchange-circular-v1", taxable_for_gst=True),
        FeeRate("exchange", FeeSide.BOTH, date(2024, 1, 1), Decimal("0.00005"),
                FeeBasis.NOTIONAL_PERCENT, "exchange-circular-v2", taxable_for_gst=True),
        FeeRate("sebi", FeeSide.BOTH, date(2020, 1, 1), Decimal("0.000001"),
                FeeBasis.NOTIONAL_PERCENT, "sebi-schedule-v1"),
        FeeRate("stamp", FeeSide.BUY, date(2020, 1, 1), Decimal("0.00015"),
                FeeBasis.NOTIONAL_PERCENT, "stamp-act-test"),
        FeeRate("dp", FeeSide.SELL, date(2020, 1, 1), Decimal("15"),
                FeeBasis.PER_ORDER, "depository-tariff-test"),
        FeeRate("gst", FeeSide.BOTH, date(2020, 1, 1), Decimal("0.18"),
                FeeBasis.PERCENT_OF_CHARGES, "gst-act-test",
                taxable_base_codes=("brokerage", "exchange")),
    )
    return FeeSchedule(
        schedule_id="fixture-delivery-v1",
        exchange="NSE",
        product_type="cash_delivery",
        grade=grade,
        rates=rates,
        required_codes_buy=("brokerage", "stt", "exchange", "sebi", "stamp", "gst"),
        required_codes_sell=("brokerage", "stt", "exchange", "sebi", "dp", "gst"),
    )


def test_buy_fee_breakdown_is_effective_dated_and_source_attributed():
    result = schedule().calculate(
        FeeSide.BUY, date(2024, 6, 1),
        quantity=Decimal("100"), price=Decimal("100"),
        minimum_grade=FeeScheduleGrade.SOURCE_VERIFIED,
    )
    lines = {line.code: line for line in result.lines}
    assert lines["exchange"].amount == Decimal("0.50")
    assert lines["exchange"].source_ref == "exchange-circular-v2"
    assert "stamp" in lines
    assert "dp" not in lines
    assert lines["gst"].amount == (
        (lines["brokerage"].amount + lines["exchange"].amount) * Decimal("0.18")
    ).quantize(Decimal("0.01"))
    assert result.total == sum((line.amount for line in result.lines), Decimal("0.00"))
    metadata = result.as_metadata()
    assert metadata["schedule_grade"] == "broker_reconciled"
    assert metadata["lines"]


def test_sell_fee_schedule_uses_sell_side_lines_and_no_stamp():
    result = schedule().calculate(
        FeeSide.SELL, date(2023, 2, 1),
        quantity=Decimal("100"), price=Decimal("100"),
    )
    lines = {line.code: line for line in result.lines}
    assert "dp" in lines
    assert "stamp" not in lines
    assert lines["exchange"].amount == Decimal("0.40")
    assert lines["dp"].amount == Decimal("15.00")


def test_schedule_selection_is_by_transfer_date_and_does_not_future_leak():
    old = schedule().calculate(
        FeeSide.BUY, date(2023, 12, 31),
        quantity=Decimal("100"), price=Decimal("100"),
    )
    new = schedule().calculate(
        FeeSide.BUY, date(2024, 1, 1),
        quantity=Decimal("100"), price=Decimal("100"),
    )
    old_exchange = next(line.amount for line in old.lines if line.code == "exchange")
    new_exchange = next(line.amount for line in new.lines if line.code == "exchange")
    assert old_exchange == Decimal("0.40")
    assert new_exchange == Decimal("0.50")


def test_unverified_schedule_cannot_satisfy_verified_minimum():
    with pytest.raises(FeeScheduleError, match="below required"):
        schedule(FeeScheduleGrade.UNVERIFIED).calculate(
            FeeSide.BUY, date(2024, 6, 1),
            quantity=Decimal("100"), price=Decimal("100"),
            minimum_grade=FeeScheduleGrade.SOURCE_VERIFIED,
        )


def test_missing_required_effective_rate_fails_closed():
    incomplete = FeeSchedule(
        schedule_id="incomplete",
        exchange="NSE",
        product_type="cash_delivery",
        grade=FeeScheduleGrade.BROKER_RECONCILED,
        rates=(
            FeeRate("brokerage", FeeSide.BOTH, date(2024, 1, 1), Decimal("0.001"),
                    FeeBasis.NOTIONAL_PERCENT, "broker"),
        ),
        required_codes_buy=("brokerage", "stt"),
    )
    with pytest.raises(FeeScheduleError, match="no effective rate"):
        incomplete.calculate(
            FeeSide.BUY, date(2024, 1, 2),
            quantity=Decimal("1"), price=Decimal("100"),
        )


def test_required_charge_rate_not_yet_effective_fails_closed():
    incomplete = FeeSchedule(
        schedule_id="future-only",
        exchange="NSE",
        product_type="cash_delivery",
        grade=FeeScheduleGrade.SOURCE_VERIFIED,
        rates=(
            FeeRate("stt", FeeSide.BOTH, date(2025, 1, 1), Decimal("0.001"),
                    FeeBasis.NOTIONAL_PERCENT, "future-source"),
        ),
        required_codes_buy=("stt",),
    )
    with pytest.raises(FeeScheduleError, match="no effective rate"):
        incomplete.calculate(
            FeeSide.BUY, date(2024, 12, 31),
            quantity=Decimal("1"), price=Decimal("100"),
        )


def test_schedule_rejects_ambiguous_or_invalid_rate_definitions():
    with pytest.raises(ValueError, match="taxable_base_codes"):
        FeeRate(
            "brokerage", FeeSide.BOTH, date(2020, 1, 1), Decimal("0.1"),
            FeeBasis.PERCENT_OF_CHARGES, "test",
        )

    dup_rates = (
        FeeRate("brokerage", FeeSide.BOTH, date(2020, 1, 1), Decimal("0.001"),
                FeeBasis.NOTIONAL_PERCENT, "s1"),
        FeeRate("brokerage", FeeSide.BOTH, date(2020, 1, 1), Decimal("0.002"),
                FeeBasis.NOTIONAL_PERCENT, "s2"),
    )
    with pytest.raises(ValueError, match="duplicate"):
        FeeSchedule(
            schedule_id="duplicate",
            exchange="NSE",
            product_type="cash_delivery",
            grade=FeeScheduleGrade.UNVERIFIED,
            rates=dup_rates,
        )


def test_fee_rate_rejects_non_finite_or_untyped_values():
    with pytest.raises(ValueError, match="finite non-negative Decimal"):
        FeeRate(
            "brokerage", FeeSide.BOTH, date(2020, 1, 1), Decimal("NaN"),
            FeeBasis.NOTIONAL_PERCENT, "source",
        )
    with pytest.raises(ValueError, match="fee minimum"):
        FeeRate(
            "brokerage", FeeSide.BOTH, date(2020, 1, 1), Decimal("0.001"),
            FeeBasis.NOTIONAL_PERCENT, "source", minimum=Decimal("Infinity"),
        )
    with pytest.raises(TypeError, match="taxable_for_gst"):
        FeeRate(
            "brokerage", FeeSide.BOTH, date(2020, 1, 1), Decimal("0.001"),
            FeeBasis.NOTIONAL_PERCENT, "source", taxable_for_gst="false",
        )


def test_fee_schedule_rejects_non_finite_currency_quantum_and_wrong_rates_type():
    rates = schedule().rates
    with pytest.raises(ValueError, match="currency_quantum"):
        FeeSchedule(
            schedule_id="bad-quantum", exchange="NSE", product_type="cash",
            grade=FeeScheduleGrade.SOURCE_VERIFIED, rates=rates,
            currency_quantum=Decimal("NaN"),
        )
    with pytest.raises(TypeError, match="tuple of FeeRate"):
        FeeSchedule(
            schedule_id="bad-rates", exchange="NSE", product_type="cash",
            grade=FeeScheduleGrade.SOURCE_VERIFIED, rates=list(rates),
        )


@pytest.mark.parametrize(
    ("quantity", "price", "message"),
    [
        (Decimal("NaN"), Decimal("100"), "quantity must be a positive finite Decimal"),
        (Decimal("1"), Decimal("Infinity"), "price must be a positive finite Decimal"),
        (Decimal("Infinity"), Decimal("100"), "quantity must be a positive finite Decimal"),
    ],
)
def test_fee_calculation_rejects_non_finite_notional_inputs(quantity, price, message):
    with pytest.raises(ValueError, match=message):
        schedule().calculate(FeeSide.BUY, date(2024, 6, 1), quantity, price)
