"""Point-in-time restricted cash behavior for cash and NAV accounting."""
from datetime import date
from decimal import Decimal

import pytest

from quant_next.accounting.cash_ledger import CashLedger
from quant_next.accounting.nav import NAVCalculator
from quant_next.accounting.tax_lots import TaxLotLedger


def test_restricted_cash_is_reconstructed_at_each_historical_date():
    ledger = CashLedger(
        initial_balance=Decimal("1000"),
        as_of=date(2024, 1, 2),
    )
    ledger.set_restricted_cash(Decimal("100"), date(2024, 1, 3), "margin-1")
    ledger.set_restricted_cash(Decimal("300"), date(2024, 1, 5), "margin-2")
    calculator = NAVCalculator(ledger, TaxLotLedger())

    before = calculator.calculate_nav(date(2024, 1, 2), {}, position_quantities={})
    first = calculator.calculate_nav(date(2024, 1, 3), {}, position_quantities={})
    between = calculator.calculate_nav(date(2024, 1, 4), {}, position_quantities={})
    later = calculator.calculate_nav(date(2024, 1, 5), {}, position_quantities={})

    assert before.restricted_cash == Decimal("0")
    assert first.restricted_cash == Decimal("100")
    assert between.restricted_cash == Decimal("100")
    assert later.restricted_cash == Decimal("300")
    # Restriction changes buying power, not ownership or NAV.
    assert before.nav == first.nav == between.nav == later.nav == Decimal("1000")


def test_restricted_cash_cannot_exceed_settled_cash_as_of_effective_date():
    ledger = CashLedger(
        initial_balance=Decimal("100"),
        as_of=date(2024, 1, 1),
    )
    with pytest.raises(ValueError, match="exceeds settled cash"):
        ledger.set_restricted_cash(Decimal("101"), date(2024, 1, 2))


def test_restriction_history_rejects_out_of_order_or_invalid_values():
    ledger = CashLedger(
        initial_balance=Decimal("1000"),
        as_of=date(2024, 1, 1),
    )
    ledger.set_restricted_cash(Decimal("100"), date(2024, 1, 3))
    with pytest.raises(ValueError, match="chronologically"):
        ledger.set_restricted_cash(Decimal("50"), date(2024, 1, 2))
    with pytest.raises(ValueError, match="finite non-negative Decimal"):
        ledger.set_restricted_cash(Decimal("-1"), date(2024, 1, 4))
    with pytest.raises(ValueError, match="finite non-negative Decimal"):
        ledger.set_restricted_cash(Decimal("NaN"), date(2024, 1, 4))
