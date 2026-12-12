"""Batch 2A-1 acceptance tests for tax_lots.py repairs."""
import pytest
from datetime import date
from decimal import Decimal
from uuid import uuid4

from quant_next.accounting.tax_lots import (
    TaxLotLedger, TaxLot, Disposal, is_long_term_holding, days_until_ltcg,
)
from quant_next.core.enums import HoldingPeriod


SEC = uuid4()


class TestCalendarMonthHoldingPeriod:
    def test_exactly_12_months_is_short_term(self):
        assert not is_long_term_holding(date(2024, 1, 15), date(2025, 1, 15))

    def test_12_months_plus_1_day_is_long_term(self):
        assert is_long_term_holding(date(2024, 1, 15), date(2025, 1, 16))

    def test_leap_year_feb29_boundary(self):
        # 29-Feb-2024 + 12 months = 28-Feb-2025 (clamped)
        # First LTCG day = 1-Mar-2025
        assert not is_long_term_holding(date(2024, 2, 29), date(2025, 2, 28))
        assert is_long_term_holding(date(2024, 2, 29), date(2025, 3, 1))

    def test_month_end_clamping(self):
        # 31-Jan-2024 + 1 month = 29-Feb-2024 (leap year clamp)
        assert is_long_term_holding(date(2024, 1, 31), date(2025, 2, 1))
        assert not is_long_term_holding(date(2024, 1, 31), date(2025, 1, 31))

    def test_days_to_ltcg_positive_when_st(self):
        assert days_until_ltcg(date(2024, 6, 15), date(2024, 12, 15)) > 0

    def test_days_to_ltcg_negative_when_lt(self):
        assert days_until_ltcg(date(2024, 1, 15), date(2025, 6, 15)) < 0

    def test_ledger_uses_calendar_month_not_365(self):
        ledger = TaxLotLedger()
        # Acquired 15-Jan-2024. Under old 365-day rule, 15-Jan-2025 = 366 days (leap) = LT.
        # Under calendar-month rule, 15-Jan-2025 = exactly 12 months = ST.
        ledger.acquire(SEC, date(2024, 1, 15), Decimal("100"), Decimal("10"))
        d = ledger.dispose(SEC, date(2025, 1, 15), Decimal("5"), Decimal("150"))
        assert d[0].holding_period == HoldingPeriod.SHORT_TERM


class TestCorporateActionAdjustment:
    def test_split_preserves_monetary_cost_and_date(self):
        ledger = TaxLotLedger()
        lot = ledger.acquire(SEC, date(2024, 1, 15), Decimal("1000"), Decimal("10"),
                              acquisition_costs=Decimal("50"))
        original_tac = lot.total_acquisition_cost
        ledger.adjust_for_corporate_action(SEC, 2, 1)
        adj = ledger.get_lots_for_security(SEC, include_disposed=True)[0]
        assert adj.quantity == Decimal("20")
        assert adj.remaining_quantity == Decimal("10")
        assert adj.acquisition_date == date(2024, 1, 15)
        assert adj.total_acquisition_cost == original_tac
        assert adj.acquisition_costs == Decimal("50")

    def test_partial_disposal_then_split_preserves_disposed_cost(self):
        """The worked example from the audit."""
        ledger = TaxLotLedger()
        ledger.acquire(SEC, date(2024, 1, 1), Decimal("100"), Decimal("10"),
                        acquisition_costs=Decimal("50"))
        # Dispose 5 shares
        ledger.dispose(SEC, date(2024, 6, 1), Decimal("5"), Decimal("150"))
        lot_before = ledger.get_lots_for_security(SEC, include_disposed=True)[0]
        disposed_before = lot_before.disposed_cost_basis
        tac_before = lot_before.total_acquisition_cost
        tcb_before = lot_before.total_cost_basis
        assert tac_before == disposed_before + tcb_before

        # 2:1 split
        ledger.adjust_for_corporate_action(SEC, 2, 1)
        lot_after = ledger.get_lots_for_security(SEC, include_disposed=True)[0]

        # Monetary amounts unchanged
        assert lot_after.total_acquisition_cost == tac_before
        assert lot_after.disposed_cost_basis == disposed_before
        assert lot_after.total_cost_basis == tcb_before
        assert lot_after.total_acquisition_cost == lot_after.disposed_cost_basis + lot_after.total_cost_basis

        # Quantities doubled
        assert lot_after.quantity == Decimal("20")
        assert lot_after.remaining_quantity == Decimal("10")

        # Historical disposal records unchanged
        disposals = ledger.get_disposals_for_security(SEC)
        assert len(disposals) == 1
        assert disposals[0].quantity == Decimal("5")  # pre-split quantity preserved

    def test_fractional_entitlements_preserved(self):
        """3:2 bonus on 7 shares = 10.5 shares. No rounding."""
        ledger = TaxLotLedger()
        ledger.acquire(SEC, date(2024, 1, 1), Decimal("100"), Decimal("7"))
        ledger.adjust_for_corporate_action(SEC, 3, 2)
        lot = ledger.get_lots_for_security(SEC, include_disposed=True)[0]
        assert lot.quantity == Decimal("10.5")
        assert lot.remaining_quantity == Decimal("10.5")

    def test_ca_invalid_ratio_raises(self):
        ledger = TaxLotLedger()
        ledger.acquire(SEC, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        from quant_next.core.exceptions import TaxLotError
        with pytest.raises(TaxLotError):
            ledger.adjust_for_corporate_action(SEC, 2, 0)
        with pytest.raises(TaxLotError):
            ledger.adjust_for_corporate_action(SEC, 0, 1)

    def test_ca_only_affects_target_security(self):
        ledger = TaxLotLedger()
        sec2 = uuid4()
        ledger.acquire(SEC, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.acquire(sec2, date(2024, 1, 1), Decimal("200"), Decimal("5"))
        ledger.adjust_for_corporate_action(SEC, 2, 1)
        lot2 = ledger.get_lots_for_security(sec2, include_disposed=True)[0]
        assert lot2.quantity == Decimal("5")  # unchanged
