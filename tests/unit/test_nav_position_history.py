"""NAV integration tests using a reconstructed point-in-time position map."""
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from quant_next.accounting.cash_ledger import CashLedger
from quant_next.accounting.nav import IncompleteValuationError, NAVCalculator
from quant_next.accounting.tax_lots import TaxLotLedger


def test_nav_uses_supplied_as_of_quantities_not_current_mutable_lots():
    security = uuid4()
    cash = CashLedger(initial_balance=Decimal("10000"), as_of=date(2024, 6, 1))
    lots = TaxLotLedger()
    lots.acquire(
        security_id=security,
        acquisition_date=date(2024, 1, 2),
        price=Decimal("10"),
        quantity=Decimal("100"),
        reference_id="current-lot",
    )
    calculator = NAVCalculator(cash, lots)

    historical = calculator.calculate_nav(
        as_of=date(2024, 3, 1),
        security_prices={security: Decimal("20")},
        position_quantities={security: Decimal("30")},
    )
    current_view = calculator.calculate_nav(
        as_of=date(2024, 3, 1),
        security_prices={security: Decimal("20")},
    )

    assert historical.securities_value == Decimal("600")
    assert historical.nav == Decimal("10600")
    # This demonstrates why omitting the historical position map is not a valid
    # point-in-time NAV calculation when the tax-lot ledger contains later state.
    assert current_view.securities_value == Decimal("2000")
    assert current_view.nav == Decimal("12000")


def test_historical_position_map_respects_missing_price_policy():
    security = uuid4()
    calculator = NAVCalculator(
        CashLedger(initial_balance=Decimal("1000"), as_of=date(2024, 6, 1)),
        TaxLotLedger(),
    )
    with pytest.raises(IncompleteValuationError):
        calculator.calculate_nav(
            as_of=date(2024, 3, 1),
            security_prices={},
            position_quantities={security: Decimal("10")},
        )

    incomplete = calculator.calculate_nav(
        as_of=date(2024, 3, 1),
        security_prices={},
        allow_incomplete=True,
        position_quantities={security: Decimal("10")},
    )
    assert not incomplete.valuation_complete
    assert incomplete.missing_price_securities == [security]
