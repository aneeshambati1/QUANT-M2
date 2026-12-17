"""NAV integration tests using a reconstructed point-in-time position map."""
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from quant_next.accounting.cash_ledger import CashLedger
from quant_next.accounting.nav import IncompleteValuationError, NAVCalculator
from quant_next.accounting.position_history import PositionHistoryIncompleteError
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
    assert historical.securities_value == Decimal("600")
    assert historical.nav == Decimal("10600")

    # The current tax-lot book contains future state relative to March. The
    # ordinary NAV entry point must reject that unsafe fallback.
    with pytest.raises(PositionHistoryIncompleteError, match="point-in-time position quantities"):
        calculator.calculate_nav(
            as_of=date(2024, 3, 1),
            security_prices={security: Decimal("20")},
        )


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


def test_nav_integrates_verified_position_history_and_excludes_later_fills():
    from quant_next.accounting.position_history import (
        PositionFill,
        PositionHistory,
        PositionSide,
    )

    security = uuid4()
    cash = CashLedger(initial_balance=Decimal("10000"), as_of=date(2024, 6, 1))
    lots = TaxLotLedger()
    # The mutable tax-lot book represents later state and must not be used for
    # the historical quantity at the March valuation date.
    lots.acquire(
        security_id=security,
        acquisition_date=date(2024, 1, 2),
        price=Decimal("10"),
        quantity=Decimal("26"),
        reference_id="current-lot-after-history",
    )
    history = PositionHistory(
        fills=(
            PositionFill(uuid4(), security, date(2024, 1, 2), PositionSide.BUY, Decimal("10"), 1),
            PositionFill(uuid4(), security, date(2024, 2, 1), PositionSide.SELL, Decimal("4"), 2),
            PositionFill(uuid4(), security, date(2024, 4, 1), PositionSide.BUY, Decimal("20"), 3),
        ),
        corporate_actions=(),
        coverage_start=date(2024, 1, 1),
        coverage_end=date(2024, 6, 1),
        coverage_verified=True,
    )
    calculator = NAVCalculator(cash, lots)

    snapshot = calculator.calculate_nav_from_position_history(
        as_of=date(2024, 3, 1),
        security_prices={security: Decimal("20")},
        position_history=history,
    )

    assert snapshot.securities_value == Decimal("120")
    assert snapshot.position_count == 1
    assert snapshot.nav == Decimal("10120")


def test_historical_nav_rejects_unverified_position_history():
    from quant_next.accounting.position_history import (
        PositionFill,
        PositionHistory,
        PositionHistoryIncompleteError,
        PositionSide,
    )

    security = uuid4()
    history = PositionHistory(
        fills=(
            PositionFill(uuid4(), security, date(2024, 1, 2), PositionSide.BUY, Decimal("10"), 1),
        ),
        corporate_actions=(),
        coverage_start=date(2024, 1, 1),
        coverage_end=date(2024, 6, 1),
        coverage_verified=False,
    )
    calculator = NAVCalculator(
        CashLedger(initial_balance=Decimal("1000"), as_of=date(2024, 6, 1)),
        TaxLotLedger(),
    )

    with pytest.raises(PositionHistoryIncompleteError, match="not been verified"):
        calculator.calculate_nav_from_position_history(
            as_of=date(2024, 3, 1),
            security_prices={security: Decimal("20")},
            position_history=history,
        )

def test_historical_nav_uses_only_fee_and_tax_accruals_effective_by_valuation_date():
    security = uuid4()
    calculator = NAVCalculator(
        CashLedger(initial_balance=Decimal("1000"), as_of=date(2024, 6, 1)),
        TaxLotLedger(),
    )
    calculator.update_accruals(
        Decimal("50"),
        Decimal("100"),
        effective_date=date(2024, 6, 1),
    )

    march = calculator.calculate_nav(
        as_of=date(2024, 3, 1),
        security_prices={},
        position_quantities={},
    )
    june = calculator.calculate_nav(
        as_of=date(2024, 6, 1),
        security_prices={},
        position_quantities={},
    )

    assert march.accrued_fees == Decimal("0")
    assert march.tax_accruals == Decimal("0")
    assert march.nav == Decimal("1000")
    assert june.accrued_fees == Decimal("50")
    assert june.tax_accruals == Decimal("100")
    assert june.nav == Decimal("850")


def test_nav_accrual_snapshots_validate_values_and_chronology():
    calculator = NAVCalculator(
        CashLedger(initial_balance=Decimal("1000"), as_of=date(2024, 6, 1)),
        TaxLotLedger(),
    )
    with pytest.raises(ValueError, match="finite non-negative Decimal"):
        calculator.update_accruals(
            Decimal("-1"), Decimal("0"), effective_date=date(2024, 1, 1)
        )
    calculator.update_accruals(
        Decimal("1"), Decimal("2"), effective_date=date(2024, 2, 1)
    )
    with pytest.raises(ValueError, match="chronologically"):
        calculator.update_accruals(
            Decimal("0"), Decimal("0"), effective_date=date(2024, 1, 31)
        )

def test_nav_requires_effective_date_for_accruals_without_ledger_clock():
    calculator = NAVCalculator(CashLedger(initial_balance=Decimal("1000")), TaxLotLedger())
    with pytest.raises(ValueError, match="effective_date is required"):
        calculator.update_accruals(Decimal("1"), Decimal("2"))

@pytest.mark.parametrize("offset", [-1, 1])
def test_unclocked_cash_ledger_requires_explicit_positions_for_noncurrent_nav(offset):
    security = uuid4()
    today = date.today()
    cash = CashLedger(initial_balance=Decimal("10000"))
    lots = TaxLotLedger()
    lots.acquire(
        security_id=security,
        acquisition_date=today,
        price=Decimal("10"),
        quantity=Decimal("100"),
        reference_id=f"unclocked-current-lot-{offset}",
    )
    calculator = NAVCalculator(cash, lots)

    with pytest.raises(PositionHistoryIncompleteError, match="differs from the ledger valuation date"):
        calculator.calculate_nav(
            as_of=today + timedelta(days=offset),
            security_prices={security: Decimal("20")},
        )



def test_empty_tax_lot_ledger_does_not_prove_historical_flat_position():
    calculator = NAVCalculator(
        CashLedger(initial_balance=Decimal("1000"), as_of=date(2024, 6, 1)),
        TaxLotLedger(),
    )

    with pytest.raises(
        PositionHistoryIncompleteError,
        match="point-in-time position quantities",
    ):
        calculator.calculate_nav(
            as_of=date(2024, 3, 1),
            security_prices={},
        )
