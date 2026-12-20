"""Fail-closed input validation for NAV marks and position quantities."""
from datetime import date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from quant_next.accounting.cash_ledger import CashLedger
from quant_next.accounting.nav import NAVCalculator
from quant_next.accounting.tax_lots import TaxLotLedger


def calculator():
    return NAVCalculator(
        CashLedger(initial_balance=Decimal("1000"), as_of=date(2024, 1, 1)),
        TaxLotLedger(),
    )


def test_nav_rejects_non_finite_or_non_positive_marks():
    security = uuid4()
    for price in (Decimal("NaN"), Decimal("Infinity"), Decimal("0"), Decimal("-1")):
        with pytest.raises(ValueError, match="positive finite Decimals"):
            calculator().calculate_nav(
                date(2024, 1, 1),
                {security: price},
                position_quantities={security: Decimal("1")},
            )


def test_nav_rejects_non_finite_or_negative_position_quantities():
    security = uuid4()
    for quantity in (Decimal("NaN"), Decimal("Infinity"), Decimal("-1")):
        with pytest.raises(ValueError, match="finite non-negative Decimals"):
            calculator().calculate_nav(
                date(2024, 1, 1),
                {security: Decimal("10")},
                position_quantities={security: quantity},
            )


def test_nav_rejects_naive_datetime_as_valuation_date():
    with pytest.raises(TypeError, match="datetime.date"):
        calculator().calculate_nav(datetime(2024, 1, 1), {})
