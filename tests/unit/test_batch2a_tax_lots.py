"""Batch 2A-1 acceptance tests for tax_lots.py (revised)."""
import pytest
from datetime import date
from decimal import Decimal
from uuid import uuid4

from quant_next.accounting.tax_lots import (
    TaxLotLedger, TaxLot, Disposal, is_long_term_holding, days_until_ltcg,
)
from quant_next.core.enums import HoldingPeriod
from quant_next.core.exceptions import TaxLotError


SEC = uuid4()


class TestCalendarMonthHoldingPeriod:
    """Per ITD: holding = acquisition through day-before-transfer.
    12 months exactly = STCG. First LTCG = 12mo + 1 day of holding = transfer on anniversary+2."""

    def test_exactly_12_months_is_short_term(self):
        # Acquired 15-Jan-2024, transfer 16-Jan-2025 → holding through 15-Jan-2025 = 12mo → STCG
        assert not is_long_term_holding(date(2024, 1, 15), date(2025, 1, 16))

    def test_12_months_plus_1_day_holding_is_long_term(self):
        # Transfer 17-Jan-2025 → holding through 16-Jan-2025 = 12mo+1d → LTCG
        assert is_long_term_holding(date(2024, 1, 15), date(2025, 1, 17))

    def test_leap_year_feb29_still_stcg_at_mar1(self):
        # 29-Feb-2024 + 12mo = 28-Feb-2025. Transfer 1-Mar-2025 → holding through 28-Feb = 12mo → STCG
        assert not is_long_term_holding(date(2024, 2, 29), date(2025, 3, 1))

    def test_leap_year_feb29_ltcg_at_mar2(self):
        # Transfer 2-Mar-2025 → holding through 1-Mar-2025 = 12mo+1d → LTCG
        assert is_long_term_holding(date(2024, 2, 29), date(2025, 3, 2))

    def test_month_end_jan31_stcg_at_feb1(self):
        # 31-Jan-2024 + 12mo = 31-Jan-2025. Transfer 1-Feb-2025 → holding through 31-Jan = 12mo → STCG
        assert not is_long_term_holding(date(2024, 1, 31), date(2025, 2, 1))

    def test_month_end_jan31_ltcg_at_feb2(self):
        assert is_long_term_holding(date(2024, 1, 31), date(2025, 2, 2))

    def test_days_to_ltcg_zero_on_first_ltcg_day(self):
        # First LTCG transfer for 15-Jan-2024 acquisition = 17-Jan-2025
        assert days_until_ltcg(date(2024, 1, 15), date(2025, 1, 17)) == 0

    def test_days_to_ltcg_one_on_day_before(self):
        assert days_until_ltcg(date(2024, 1, 15), date(2025, 1, 16)) == 1

    def test_days_to_ltcg_negative_when_well_past(self):
        assert days_until_ltcg(date(2024, 1, 15), date(2025, 6, 15)) < 0

    def test_ledger_classifies_correctly(self):
        ledger = TaxLotLedger()
        ledger.acquire(SEC, date(2024, 1, 15), Decimal("100"), Decimal("10"))
        # Transfer on 16-Jan-2025 = STCG
        d1 = ledger.dispose(SEC, date(2025, 1, 16), Decimal("5"), Decimal("150"))
        assert d1[0].holding_period == HoldingPeriod.SHORT_TERM


class TestSplitIdempotency:
    def test_same_action_id_applied_once(self):
        ledger = TaxLotLedger()
        ledger.acquire(SEC, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        n1 = ledger.adjust_for_split(SEC, 2, 1, action_id="split-001")
        n2 = ledger.adjust_for_split(SEC, 2, 1, action_id="split-001")
        assert n1 == n2 == 1
        lot = ledger.get_lots_for_security(SEC, include_disposed=True)[0]
        assert lot.quantity == Decimal("20")  # Applied once, not twice

    def test_same_action_id_different_ratio_raises(self):
        ledger = TaxLotLedger()
        ledger.acquire(SEC, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.adjust_for_split(SEC, 2, 1, action_id="split-001")
        with pytest.raises(TaxLotError, match="already applied"):
            ledger.adjust_for_split(SEC, 3, 1, action_id="split-001")

    def test_no_action_id_allows_repeated_application(self):
        """Without action_id, splits apply each time (caller responsibility)."""
        ledger = TaxLotLedger()
        ledger.acquire(SEC, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.adjust_for_split(SEC, 2, 1)
        ledger.adjust_for_split(SEC, 2, 1)
        lot = ledger.get_lots_for_security(SEC, include_disposed=True)[0]
        assert lot.quantity == Decimal("40")  # Applied twice intentionally

    def test_invalid_ratio_raises(self):
        ledger = TaxLotLedger()
        ledger.acquire(SEC, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        with pytest.raises(TaxLotError):
            ledger.adjust_for_split(SEC, 2, 0)
        with pytest.raises(TaxLotError):
            ledger.adjust_for_split(SEC, 0, 1)


class TestSplitPreservesMonetaryInvariants:
    def test_split_preserves_cost_and_date(self):
        ledger = TaxLotLedger()
        lot = ledger.acquire(SEC, date(2024, 1, 15), Decimal("1000"), Decimal("10"),
                              acquisition_costs=Decimal("50"))
        original_tac = lot.total_acquisition_cost
        ledger.adjust_for_split(SEC, 2, 1, action_id="s1")
        adj = ledger.get_lots_for_security(SEC, include_disposed=True)[0]
        assert adj.quantity == Decimal("20")
        assert adj.remaining_quantity == Decimal("20")
        assert adj.acquisition_date == date(2024, 1, 15)
        assert adj.total_acquisition_cost == original_tac
        assert adj.acquisition_costs == Decimal("50")
        assert adj.split_factor == Decimal("2")

    def test_partial_disposal_then_split(self):
        """Worked example: acquire 10@100+50, dispose 5, then 2:1 split."""
        ledger = TaxLotLedger()
        ledger.acquire(SEC, date(2024, 1, 1), Decimal("100"), Decimal("10"),
                        acquisition_costs=Decimal("50"))
        ledger.dispose(SEC, date(2024, 6, 1), Decimal("5"), Decimal("150"))
        lot_before = ledger.get_lots_for_security(SEC, include_disposed=True)[0]
        tac = lot_before.total_acquisition_cost
        dcb = lot_before.disposed_cost_basis
        tcb = lot_before.total_cost_basis
        assert tac == dcb + tcb

        ledger.adjust_for_split(SEC, 2, 1, action_id="s1")
        lot_after = ledger.get_lots_for_security(SEC, include_disposed=True)[0]

        # Monetary amounts unchanged
        assert lot_after.total_acquisition_cost == tac
        assert lot_after.disposed_cost_basis == dcb
        assert lot_after.total_cost_basis == tcb
        assert lot_after.total_acquisition_cost == lot_after.disposed_cost_basis + lot_after.total_cost_basis

        # Quantities doubled
        assert lot_after.quantity == Decimal("20")
        assert lot_after.remaining_quantity == Decimal("10")
        assert lot_after.split_factor == Decimal("2")

        # Historical disposal record unchanged (pre-split units)
        disposals = ledger.get_disposals_for_security(SEC)
        assert len(disposals) == 1
        assert disposals[0].quantity == Decimal("5")

    def test_fractional_entitlements_preserved(self):
        ledger = TaxLotLedger()
        ledger.acquire(SEC, date(2024, 1, 1), Decimal("100"), Decimal("7"))
        ledger.adjust_for_split(SEC, 3, 2, action_id="s1")
        lot = ledger.get_lots_for_security(SEC, include_disposed=True)[0]
        assert lot.quantity == Decimal("10.5")
        assert lot.split_factor == Decimal("1.5")

    def test_original_quantity_recoverable(self):
        ledger = TaxLotLedger()
        ledger.acquire(SEC, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.adjust_for_split(SEC, 2, 1, action_id="s1")
        lot = ledger.get_lots_for_security(SEC, include_disposed=True)[0]
        assert lot.original_quantity == Decimal("10")


class TestBonusShares:
    def test_bonus_creates_separate_lots(self):
        ledger = TaxLotLedger()
        ledger.acquire(SEC, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        bonus = ledger.create_bonus_lots(SEC, date(2024, 6, 15), 1, 1)
        assert len(bonus) == 1
        assert bonus[0].quantity == Decimal("10")
        assert bonus[0].acquisition_date == date(2024, 6, 15)
        assert bonus[0].acquisition_price == Decimal("0")
        assert bonus[0].is_bonus is True

    def test_bonus_has_own_holding_period(self):
        ledger = TaxLotLedger()
        ledger.acquire(SEC, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.create_bonus_lots(SEC, date(2024, 6, 15), 1, 1)
        lots = ledger.get_lots_for_security(SEC)
        original = [l for l in lots if not l.is_bonus][0]
        bonus = [l for l in lots if l.is_bonus][0]
        # On 2025-01-16: original is STCG (12mo exactly), bonus is LT (7mo... wait no)
        # Original acquired 2024-01-01, transfer 2025-01-16 → holding through 2025-01-15 = 12mo → STCG
        # Bonus allotted 2024-06-15, transfer 2025-01-16 → holding through 2025-01-15 = ~7mo → STCG
        assert original.holding_period_classification(date(2025, 1, 16)) == HoldingPeriod.SHORT_TERM
        assert bonus.holding_period_classification(date(2025, 1, 16)) == HoldingPeriod.SHORT_TERM
        # Bonus becomes LT later than original
        assert bonus.holding_period_classification(date(2025, 6, 17)) == HoldingPeriod.LONG_TERM

    def test_bonus_not_affected_by_split(self):
        ledger = TaxLotLedger()
        ledger.acquire(SEC, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.create_bonus_lots(SEC, date(2024, 6, 15), 1, 1)
        ledger.adjust_for_split(SEC, 2, 1, action_id="s1")
        lots = ledger.get_lots_for_security(SEC, include_disposed=True)
        bonus = [l for l in lots if l.is_bonus][0]
        original = [l for l in lots if not l.is_bonus][0]
        assert original.quantity == Decimal("20")  # Split-adjusted
        assert bonus.quantity == Decimal("10")     # NOT split-adjusted

    def test_bonus_idempotent_with_reference(self):
        ledger = TaxLotLedger()
        ledger.acquire(SEC, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        b1 = ledger.create_bonus_lots(SEC, date(2024, 6, 15), 1, 1, reference_id="bon-001")
        with pytest.raises(TaxLotError):
            ledger.create_bonus_lots(SEC, date(2024, 6, 15), 1, 1, reference_id="bon-001")

    def test_bonus_proportional_to_remaining(self):
        ledger = TaxLotLedger()
        ledger.acquire(SEC, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.dispose(SEC, date(2024, 3, 1), Decimal("4"), Decimal("120"))
        bonus = ledger.create_bonus_lots(SEC, date(2024, 6, 15), 1, 2)
        assert len(bonus) == 1
        assert bonus[0].quantity == Decimal("3")  # 6 remaining * 1/2 = 3

    def test_bonus_invalid_ratio_raises(self):
        ledger = TaxLotLedger()
        ledger.acquire(SEC, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        with pytest.raises(TaxLotError):
            ledger.create_bonus_lots(SEC, date(2024, 6, 15), 0, 1)
        with pytest.raises(TaxLotError):
            ledger.create_bonus_lots(SEC, date(2024, 6, 15), 1, 0)
