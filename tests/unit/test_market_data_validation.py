"""Cash-equity market-data invariants and parser rejection tests."""

from datetime import date
from decimal import Decimal

import pytest

from quant_next.truth.providers.validation import validate_cash_equity_ohlcv
from quant_next.truth.providers.nse_bhav import NSEBhavcopyFormat, NSEBhavcopyProvider
from quant_next.truth.providers.bse_bhav import BSEBhavcopyProvider


def _valid(**overrides):
    values = {
        "open_price": Decimal("100"),
        "high_price": Decimal("110"),
        "low_price": Decimal("90"),
        "close_price": Decimal("105"),
        "volume": 1_000,
        "turnover": Decimal("100000"),
        "last_price": Decimal("104"),
        "previous_close": Decimal("99"),
        "trades": 10,
        "delivery_qty": 500,
        "delivery_pct": Decimal("50"),
    }
    values.update(overrides)
    return values


def test_valid_ohlcv_and_zero_volume_zero_turnover_are_accepted():
    validate_cash_equity_ohlcv(**_valid())
    validate_cash_equity_ohlcv(**_valid(volume=0, turnover=Decimal("0"), trades=0,
                                         delivery_qty=0, delivery_pct=Decimal("0")))


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("open_price", Decimal("0"), "greater than zero"),
        ("close_price", Decimal("-1"), "greater than zero"),
        ("high_price", Decimal("NaN"), "finite Decimal"),
        ("turnover", Decimal("Infinity"), "finite Decimal"),
        ("turnover", Decimal("-1"), "cannot be negative"),
        ("volume", -1, "non-negative integer"),
        ("volume", True, "non-negative integer"),
        ("trades", -1, "non-negative integer"),
        ("delivery_qty", 1_001, "cannot exceed traded volume"),
        ("delivery_pct", Decimal("100.01"), "cannot exceed 100"),
        ("delivery_pct", Decimal("NaN"), "finite Decimal"),
    ],
)
def test_invalid_numeric_or_quantity_invariants_are_rejected(field, value, message):
    with pytest.raises(ValueError, match=message):
        validate_cash_equity_ohlcv(**_valid(**{field: value}))


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"high_price": Decimal("89")}, "high cannot be below low"),
        ({"high_price": Decimal("104")}, "high must be at least"),
        ({"low_price": Decimal("101")}, "low must be at most"),
        ({"volume": 0}, "zero volume and zero turnover"),
        ({"turnover": Decimal("0")}, "zero volume and zero turnover"),
        ({"trades": 0}, "zero volume and zero trade count"),
        ({"volume": 0, "turnover": Decimal("0"), "trades": 10},
         "zero volume and zero trade count"),
    ],
)
def test_cross_field_market_invariants_are_rejected(overrides, message):
    with pytest.raises(ValueError, match=message):
        validate_cash_equity_ohlcv(**_valid(**overrides))


def test_nse_legacy_parser_quarantines_impossible_ohlcv_row():
    provider = NSEBhavcopyProvider()
    header = (
        "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,"
        "TIMESTAMP,TOTALTRADES,ISIN\n"
    )
    bad = "BAD,EQ,100,99,90,105,104,98,1000,100000,01-JAN-2024,10,\n"
    result = provider.parse_with_errors(header + bad, date(2024, 1, 1),
                                        fmt=NSEBhavcopyFormat.LEGACY_CSV)
    assert result.observations == []
    assert any(
        issue.category == "invalid_market_data" and "high must be at least" in issue.detail
        for issue in result.parse_errors
    )


def test_nse_udiff_parser_quarantines_non_finite_numeric_row():
    provider = NSEBhavcopyProvider()
    header = (
        "SEGMENT,SECURITY,ISIN,OPEN_PRICE,HIGH_PRICE,LOW_PRICE,CLOSE_PRICE,"
        "LAST_PRICE,PREV_CLOSE,TOTAL_TRADED_QTY,TOTAL_TRADED_VAL,NO_OF_TRADES\n"
    )
    bad = "EQ,BAD,,100,110,90,NaN,105,99,1000,100000,10\n"
    result = provider.parse_with_errors(header + bad, date(2024, 1, 1),
                                        fmt=NSEBhavcopyFormat.UDIFF)
    assert result.observations == []
    assert any(issue.category == "invalid_market_data" for issue in result.parse_errors)


def test_bse_parser_quarantines_impossible_ohlcv_row():
    provider = BSEBhavcopyProvider()
    header = (
        "SC_CODE,SC_NAME,SC_GROUP,DATE,OPEN,HIGH,LOW,CLOSE,NO_SH_SHD,NET_TRDVAL\n"
    )
    bad = "123456,BAD,EQ,01-Jan-2024,100,99,90,105,1000,100000\n"
    result = provider.parse_with_errors(header + bad, date(2024, 1, 1))
    assert result.observations == []
    assert len(result.parse_errors) == 1
    assert "high must be at least" in result.parse_errors[0].detail


def test_nse_required_volume_must_be_an_integral_quantity():
    provider = NSEBhavcopyProvider()
    header = (
        "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,"
        "TIMESTAMP,TOTALTRADES,ISIN\n"
    )
    bad = "BAD,EQ,100,110,90,105,104,98,1000.5,100000,01-JAN-2024,10,\n"
    result = provider.parse_with_errors(header + bad, date(2024, 1, 1),
                                        fmt=NSEBhavcopyFormat.LEGACY_CSV)
    assert result.observations == []
    assert any(issue.category == "invalid_numeric" for issue in result.parse_errors)
