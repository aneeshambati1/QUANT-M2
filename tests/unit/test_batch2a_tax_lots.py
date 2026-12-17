"""Batch 2A-1 acceptance tests (final) for tax_lots.py."""
import pytest
from datetime import date
from decimal import Decimal
from uuid import uuid4

from quant_next.accounting.tax_lots import (
    TaxLotLedger, TaxLot, Disposal, is_long_term_holding, days_until_ltcg,
)
from quant_next.core.enums import HoldingPeriod
from quant_next.core.exceptions import TaxLotError


class TestCalendarMonthHoldingPeriod:
    def test_exactly_12_months_is_short_term(self):
        assert not is_long_term_holding(date(2024, 1, 15), date(2025, 1, 16))

    def test_12_months_plus_1_day_holding_is_long_term(self):
        assert is_long_term_holding(date(2024, 1, 15), date(2025, 1, 17))

    def test_leap_year_feb29_still_stcg_at_mar1(self):
        assert not is_long_term_holding(date(2024, 2, 29), date(2025, 3, 1))

    def test_leap_year_feb29_ltcg_at_mar2(self):
        assert is_long_term_holding(date(2024, 2, 29), date(2025, 3, 2))

    def test_month_end_jan31_stcg_at_feb1(self):
        assert not is_long_term_holding(date(2024, 1, 31), date(2025, 2, 1))

    def test_month_end_jan31_ltcg_at_feb2(self):
        assert is_long_term_holding(date(2024, 1, 31), date(2025, 2, 2))

    def test_days_to_ltcg_zero_on_first_ltcg_day(self):
        assert days_until_ltcg(date(2024, 1, 15), date(2025, 1, 17)) == 0

    def test_days_to_ltcg_one_on_day_before(self):
        assert days_until_ltcg(date(2024, 1, 15), date(2025, 1, 16)) == 1

    def test_days_to_ltcg_negative_when_well_past(self):
        assert days_until_ltcg(date(2024, 1, 15), date(2025, 6, 15)) < 0

    def test_ledger_classifies_correctly(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 15), Decimal("100"), Decimal("10"))
        d1 = ledger.dispose(sec, date(2025, 1, 16), Decimal("5"), Decimal("150"))
        assert d1[0].holding_period == HoldingPeriod.SHORT_TERM


class TestSplitIdempotencyContract:
    def test_action_id_required(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        with pytest.raises(TypeError):
            ledger.adjust_for_split(sec, 2, 1)

    def test_blank_action_id_rejected(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        with pytest.raises(TaxLotError):
            ledger.adjust_for_split(sec, 2, 1, action_id="   ")

    def test_same_action_id_applied_once(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        n1 = ledger.adjust_for_split(sec, 2, 1, action_id="split-001")
        n2 = ledger.adjust_for_split(sec, 2, 1, action_id="split-001")
        assert n1 == n2 == 1
        lot = ledger.get_lots_for_security(sec, include_disposed=True)[0]
        assert lot.quantity == Decimal("20")

    def test_same_action_id_different_ratio_raises(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.adjust_for_split(sec, 2, 1, action_id="split-001")
        with pytest.raises(TaxLotError, match="already applied"):
            ledger.adjust_for_split(sec, 3, 1, action_id="split-001")

    def test_distinct_action_ids_both_apply(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.adjust_for_split(sec, 2, 1, action_id="s1")
        ledger.adjust_for_split(sec, 3, 1, action_id="s2")
        lot = ledger.get_lots_for_security(sec, include_disposed=True)[0]
        assert lot.quantity == Decimal("60")
        assert lot.split_factor == Decimal("6")

    def test_unchecked_path_applies_repeatedly(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.adjust_for_split_unchecked(sec, 2, 1)
        ledger.adjust_for_split_unchecked(sec, 2, 1)
        lot = ledger.get_lots_for_security(sec, include_disposed=True)[0]
        assert lot.quantity == Decimal("40")

    def test_invalid_ratio_raises(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        with pytest.raises(TaxLotError):
            ledger.adjust_for_split(sec, 2, 0, action_id="a")
        with pytest.raises(TaxLotError):
            ledger.adjust_for_split(sec, 0, 1, action_id="b")


class TestCompatibilityWrapper:
    def test_wrapper_exists_and_delegates(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        n = ledger.adjust_for_corporate_action(sec, 2, 1, action_id="w1")
        assert n == 1
        lot = ledger.get_lots_for_security(sec, include_disposed=True)[0]
        assert lot.quantity == Decimal("20")

    def test_wrapper_with_action_id_is_idempotent(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.adjust_for_corporate_action(sec, 2, 1, action_id="w1")
        ledger.adjust_for_corporate_action(sec, 2, 1, action_id="w1")
        lot = ledger.get_lots_for_security(sec, include_disposed=True)[0]
        assert lot.quantity == Decimal("20")

    def test_wrapper_without_action_id_is_not_idempotent(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.adjust_for_corporate_action(sec, 2, 1)
        ledger.adjust_for_corporate_action(sec, 2, 1)
        lot = ledger.get_lots_for_security(sec, include_disposed=True)[0]
        assert lot.quantity == Decimal("40")


class TestMixedBasisFIFOValidation:
    def test_split_then_disposal(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.adjust_for_split(sec, 2, 1, action_id="s1")
        d = ledger.dispose(sec, date(2024, 6, 1), Decimal("5"), Decimal("60"))
        assert d[0].split_factor_at_disposal == Decimal("2")
        lot = ledger.get_lots_for_security(sec, include_disposed=True)[0]
        assert lot.remaining_quantity == Decimal("15")
        assert ledger.validate_fifo_integrity() == []

    def test_disposal_then_split_then_disposal(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        d1 = ledger.dispose(sec, date(2024, 2, 1), Decimal("4"), Decimal("120"))
        ledger.adjust_for_split(sec, 2, 1, action_id="s1")
        d2 = ledger.dispose(sec, date(2024, 7, 1), Decimal("5"), Decimal("70"))
        assert d1[0].split_factor_at_disposal == Decimal("1")
        assert d2[0].split_factor_at_disposal == Decimal("2")
        lot = ledger.get_lots_for_security(sec, include_disposed=True)[0]
        assert lot.remaining_quantity == Decimal("7")
        assert ledger.validate_fifo_integrity() == []

    def test_split_disposal_second_split(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.adjust_for_split(sec, 2, 1, action_id="s1")
        ledger.dispose(sec, date(2024, 3, 1), Decimal("6"), Decimal("60"))
        ledger.adjust_for_split(sec, 3, 1, action_id="s2")
        lot = ledger.get_lots_for_security(sec, include_disposed=True)[0]
        assert lot.quantity == Decimal("60")
        assert lot.remaining_quantity == Decimal("42")
        assert ledger.validate_fifo_integrity() == []

    def test_disposal_records_never_mutated(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        d = ledger.dispose(sec, date(2024, 2, 1), Decimal("4"), Decimal("120"))
        original_qty = d[0].quantity
        original_proceeds = d[0].proceeds_per_unit
        ledger.adjust_for_split(sec, 2, 1, action_id="s1")
        after = ledger.get_disposals_for_security(sec)[0]
        assert after.quantity == original_qty
        assert after.proceeds_per_unit == original_proceeds

    def test_current_basis_audit_view(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.dispose(sec, date(2024, 2, 1), Decimal("4"), Decimal("120"))
        ledger.adjust_for_split(sec, 2, 1, action_id="s1")
        view = ledger.disposals_in_current_basis(sec)
        assert len(view) == 1
        assert view[0]["quantity_as_recorded"] == Decimal("4")
        assert view[0]["quantity_in_current_basis"] == Decimal("8")

    def test_monetary_invariant_checked_by_validation(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"),
                       acquisition_costs=Decimal("50"))
        ledger.dispose(sec, date(2024, 2, 1), Decimal("5"), Decimal("150"))
        ledger.adjust_for_split(sec, 2, 1, action_id="s1")
        lot = ledger.get_lots_for_security(sec, include_disposed=True)[0]
        assert lot.total_acquisition_cost == lot.disposed_cost_basis + lot.total_cost_basis
        assert ledger.validate_fifo_integrity() == []


class TestDisposalSplitFactorSafety:
    def test_disposal_factor_set_from_lot(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.adjust_for_split(sec, 2, 1, action_id="s1")
        d = ledger.dispose(sec, date(2024, 6, 1), Decimal("5"), Decimal("60"))
        assert d[0].split_factor_at_disposal == Decimal("2")

    def test_invalid_split_factor_rejected(self):
        from uuid import uuid4 as u4
        with pytest.raises(ValueError, match="positive"):
            Disposal(u4(), u4(), date(2024,1,1), Decimal("5"),
                     Decimal("100"), Decimal("0"), Decimal("0"),
                     HoldingPeriod.SHORT_TERM, split_factor_at_disposal=Decimal("0"))
        with pytest.raises(ValueError, match="positive"):
            Disposal(u4(), u4(), date(2024,1,1), Decimal("5"),
                     Decimal("100"), Decimal("0"), Decimal("0"),
                     HoldingPeriod.SHORT_TERM, split_factor_at_disposal=Decimal("-1"))

    def test_default_factor_valid_for_pre_split_disposal(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        d = ledger.dispose(sec, date(2024, 2, 1), Decimal("5"), Decimal("120"))
        assert d[0].split_factor_at_disposal == Decimal("1")
        assert ledger.validate_fifo_integrity() == []


class TestSplitPreservesMonetaryInvariants:
    def test_split_preserves_cost_and_date(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        lot = ledger.acquire(sec, date(2024, 1, 15), Decimal("1000"), Decimal("10"),
                             acquisition_costs=Decimal("50"))
        tac = lot.total_acquisition_cost
        ledger.adjust_for_split(sec, 2, 1, action_id="s1")
        adj = ledger.get_lots_for_security(sec, include_disposed=True)[0]
        assert adj.quantity == Decimal("20")
        assert adj.remaining_quantity == Decimal("20")
        assert adj.acquisition_date == date(2024, 1, 15)
        assert adj.total_acquisition_cost == tac
        assert adj.split_factor == Decimal("2")

    def test_partial_disposal_then_split(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"),
                       acquisition_costs=Decimal("50"))
        ledger.dispose(sec, date(2024, 6, 1), Decimal("5"), Decimal("150"))
        before = ledger.get_lots_for_security(sec, include_disposed=True)[0]
        tac, dcb, tcb = (before.total_acquisition_cost,
                         before.disposed_cost_basis, before.total_cost_basis)
        ledger.adjust_for_split(sec, 2, 1, action_id="s1")
        after = ledger.get_lots_for_security(sec, include_disposed=True)[0]
        assert after.total_acquisition_cost == tac
        assert after.disposed_cost_basis == dcb
        assert after.total_cost_basis == tcb
        assert after.quantity == Decimal("20")
        assert after.remaining_quantity == Decimal("10")

    def test_fractional_entitlements_preserved(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("7"))
        ledger.adjust_for_split(sec, 3, 2, action_id="s1")
        lot = ledger.get_lots_for_security(sec, include_disposed=True)[0]
        assert lot.quantity == Decimal("10.5")
        assert lot.split_factor == Decimal("1.5")

    def test_original_quantity_recoverable(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.adjust_for_split(sec, 2, 1, action_id="s1")
        lot = ledger.get_lots_for_security(sec, include_disposed=True)[0]
        assert lot.original_quantity == Decimal("10")


class TestBonusLotsParticipateInSplits:
    def test_split_after_bonus_applies_to_bonus_lots(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.create_bonus_lots(sec, date(2024, 6, 15), 1, 1)
        ledger.adjust_for_split(sec, 2, 1, action_id="s1")

        lots = ledger.get_lots_for_security(sec, include_disposed=True)
        bonus = [l for l in lots if l.is_bonus][0]
        original = [l for l in lots if not l.is_bonus][0]

        assert original.quantity == Decimal("20")
        assert bonus.quantity == Decimal("20")
        assert bonus.acquisition_date == date(2024, 6, 15)
        assert bonus.acquisition_price == Decimal("0")
        assert bonus.split_factor == Decimal("2")
        assert ledger.validate_fifo_integrity() == []

    def test_fifo_disposal_then_split(self):
        """FIFO disposes from oldest lot first. Original (rank 1) consumed before bonus (rank 2)."""
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.create_bonus_lots(sec, date(2024, 6, 15), 1, 1)
        d = ledger.dispose(sec, date(2024, 8, 1), Decimal("3"), Decimal("50"))
        assert d[0].lot_id != [l for l in ledger.get_lots_for_security(sec, include_disposed=True) if l.is_bonus][0].lot_id
        ledger.adjust_for_split(sec, 2, 1, action_id="s1")

        lots = ledger.get_lots_for_security(sec, include_disposed=True)
        original = [l for l in lots if not l.is_bonus][0]
        bonus = [l for l in lots if l.is_bonus][0]
        assert original.remaining_quantity == Decimal("14")
        assert bonus.remaining_quantity == Decimal("20")
        assert bonus.acquisition_date == date(2024, 6, 15)
        assert ledger.validate_fifo_integrity() == []

    def test_bonus_disposal_then_split(self):
        """Dispose enough to reach bonus lot, then split."""
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.create_bonus_lots(sec, date(2024, 6, 15), 1, 1)
        d = ledger.dispose(sec, date(2024, 8, 1), Decimal("13"), Decimal("50"))
        assert len(d) == 2
        ledger.adjust_for_split(sec, 2, 1, action_id="s1")

        lots = ledger.get_lots_for_security(sec, include_disposed=True)
        bonus = [l for l in lots if l.is_bonus][0]
        assert bonus.quantity == Decimal("20")
        assert bonus.remaining_quantity == Decimal("14")
        assert bonus.acquisition_date == date(2024, 6, 15)
        assert ledger.validate_fifo_integrity() == []

    def test_bonus_then_multiple_splits(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.create_bonus_lots(sec, date(2024, 6, 15), 1, 2)
        ledger.adjust_for_split(sec, 2, 1, action_id="s1")
        ledger.adjust_for_split(sec, 3, 1, action_id="s2")

        lots = ledger.get_lots_for_security(sec, include_disposed=True)
        bonus = [l for l in lots if l.is_bonus][0]
        original = [l for l in lots if not l.is_bonus][0]
        assert original.quantity == Decimal("60")
        assert bonus.quantity == Decimal("30")
        assert bonus.split_factor == Decimal("6")
        assert original.split_factor == Decimal("6")
        assert ledger.validate_fifo_integrity() == []

    def test_bonus_cost_unchanged_by_split(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.create_bonus_lots(sec, date(2024, 6, 15), 1, 1, face_value=Decimal("10"))
        ledger.adjust_for_split(sec, 2, 1, action_id="s1")
        bonus = [l for l in ledger.get_lots_for_security(sec, include_disposed=True) if l.is_bonus][0]
        assert bonus.total_acquisition_cost == Decimal("100")
        assert bonus.acquisition_price == Decimal("5")


class TestBonusSourceValidation:
    def test_foreign_source_lot_rejected(self):
        ledger = TaxLotLedger()
        sec_a, sec_b = uuid4(), uuid4()
        ledger.acquire(sec_a, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        lot_b = ledger.acquire(sec_b, date(2024, 1, 1), Decimal("200"), Decimal("5"))
        with pytest.raises(TaxLotError, match="belongs to security"):
            ledger.create_bonus_lots(sec_a, date(2024, 6, 15), 1, 1,
                                     source_lot_ids=[lot_b.lot_id])

    def test_missing_source_lot_rejected(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        with pytest.raises(TaxLotError, match="does not exist"):
            ledger.create_bonus_lots(sec, date(2024, 6, 15), 1, 1,
                                     source_lot_ids=[uuid4()])

    def test_duplicate_source_ids_rejected(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        lot = ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        with pytest.raises(TaxLotError, match="Duplicate source lot"):
            ledger.create_bonus_lots(sec, date(2024, 6, 15), 1, 1,
                                     source_lot_ids=[lot.lot_id, lot.lot_id])

    def test_no_state_mutation_on_validation_failure(self):
        ledger = TaxLotLedger()
        sec_a, sec_b = uuid4(), uuid4()
        ledger.acquire(sec_a, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        lot_b = ledger.acquire(sec_b, date(2024, 1, 1), Decimal("200"), Decimal("5"))
        before_count = len(ledger.get_lots_for_security(sec_a, include_disposed=True))
        with pytest.raises(TaxLotError):
            ledger.create_bonus_lots(sec_a, date(2024, 6, 15), 1, 1,
                                     source_lot_ids=[lot_b.lot_id],
                                     reference_id="bon-x")
        after_count = len(ledger.get_lots_for_security(sec_a, include_disposed=True))
        assert before_count == after_count
        assert not ledger.has_acquisition_reference("bon-x")


class TestBonusReferenceBehaviour:
    def test_identical_reference_returns_same_lots(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        b1 = ledger.create_bonus_lots(sec, date(2024, 6, 15), 1, 1, reference_id="bon-1")
        b2 = ledger.create_bonus_lots(sec, date(2024, 6, 15), 1, 1, reference_id="bon-1")
        assert [l.lot_id for l in b1] == [l.lot_id for l in b2]
        assert len(ledger.get_lots_for_security(sec, include_disposed=True)) == 2

    def test_same_reference_different_payload_raises(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.create_bonus_lots(sec, date(2024, 6, 15), 1, 1, reference_id="bon-1")
        with pytest.raises(TaxLotError, match="different payload"):
            ledger.create_bonus_lots(sec, date(2024, 6, 15), 2, 1, reference_id="bon-1")

    def test_zero_lot_reference_recorded(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        lot = ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.dispose(sec, date(2024, 3, 1), Decimal("10"), Decimal("120"))
        b1 = ledger.create_bonus_lots(sec, date(2024, 6, 15), 1, 1,
                                      source_lot_ids=[lot.lot_id], reference_id="bon-0")
        assert b1 == []
        assert ledger.has_acquisition_reference("bon-0")
        ledger.acquire(sec, date(2024, 7, 1), Decimal("100"), Decimal("5"))
        b2 = ledger.create_bonus_lots(sec, date(2024, 6, 15), 1, 1,
                                      source_lot_ids=[lot.lot_id], reference_id="bon-0")
        assert b2 == []


class TestBonusShares:
    def test_bonus_creates_separate_lots(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        bonus = ledger.create_bonus_lots(sec, date(2024, 6, 15), 1, 1)
        assert len(bonus) == 1
        assert bonus[0].quantity == Decimal("10")
        assert bonus[0].acquisition_date == date(2024, 6, 15)
        assert bonus[0].acquisition_price == Decimal("0")
        assert bonus[0].is_bonus is True

    def test_bonus_has_own_holding_period(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.create_bonus_lots(sec, date(2024, 6, 15), 1, 1)
        lots = ledger.get_lots_for_security(sec)
        original = [l for l in lots if not l.is_bonus][0]
        bonus = [l for l in lots if l.is_bonus][0]
        assert original.holding_period_classification(date(2025, 1, 2)) == HoldingPeriod.SHORT_TERM
        assert original.holding_period_classification(date(2025, 1, 3)) == HoldingPeriod.LONG_TERM
        assert bonus.holding_period_classification(date(2025, 6, 16)) == HoldingPeriod.SHORT_TERM
        assert bonus.holding_period_classification(date(2025, 6, 17)) == HoldingPeriod.LONG_TERM

    def test_bonus_proportional_to_remaining(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.dispose(sec, date(2024, 3, 1), Decimal("4"), Decimal("120"))
        bonus = ledger.create_bonus_lots(sec, date(2024, 6, 15), 1, 2)
        assert bonus[0].quantity == Decimal("3")

    def test_bonus_invalid_ratio_raises(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        with pytest.raises(TaxLotError):
            ledger.create_bonus_lots(sec, date(2024, 6, 15), 0, 1)
        with pytest.raises(TaxLotError):
            ledger.create_bonus_lots(sec, date(2024, 6, 15), 1, 0)


class TestPersistenceBoundary:
    def test_export_restore_roundtrip(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.adjust_for_split(sec, 2, 1, action_id="s1")
        snap = ledger.applied_corporate_actions()
        assert "s1" in snap
        assert snap["s1"]["ratio_numerator"] == 2

        fresh = TaxLotLedger()
        fresh.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        n = fresh.restore_applied_corporate_actions(snap)
        assert n == 1
        assert fresh.has_corporate_action("s1")

    def test_restore_prevents_reapplication(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.adjust_for_split(sec, 2, 1, action_id="s1")
        snap = ledger.applied_corporate_actions()

        fresh = TaxLotLedger()
        fresh.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        fresh.restore_applied_corporate_actions(snap)
        fresh.adjust_for_split(sec, 2, 1, action_id="s1")
        lot = fresh.get_lots_for_security(sec, include_disposed=True)[0]
        assert lot.quantity == Decimal("10")

    def test_bonus_reference_snapshot_and_restore(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.create_bonus_lots(sec, date(2024, 6, 15), 1, 1, reference_id="b1")
        snap = ledger.bonus_action_references()
        assert "b1" in snap
        assert len(snap["b1"]["lot_ids"]) == 1

        fresh = TaxLotLedger()
        fresh.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        with pytest.raises(TaxLotError, match="unique existing tax lots"):
            fresh.restore_bonus_action_references(snap)
        assert not fresh.has_acquisition_reference("b1")

        # Restore the complete tax-lot state before restoring its dedup references.
        fresh._lots = dict(ledger._lots)
        fresh._acquisition_history = list(ledger._acquisition_history)
        fresh._fifo_counters = dict(ledger._fifo_counters)
        n = fresh.restore_bonus_action_references(snap)
        assert n == 1
        assert fresh.has_acquisition_reference("b1")
        b2 = fresh.create_bonus_lots(sec, date(2024, 6, 15), 1, 1, reference_id="b1")
        assert len(b2) == 1
        assert len(fresh.get_lots_for_security(sec, include_disposed=True)) == 2

    def test_in_process_only_documented(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
        ledger.adjust_for_split(sec, 2, 1, action_id="s1")
        assert ledger.applied_corporate_actions() is not None
        assert ledger.bonus_action_references() is not None


def test_restore_split_snapshot_rejects_boolean_integer_coercion():
    fresh = TaxLotLedger()
    with pytest.raises(TaxLotError, match="ratios and lots_adjusted must be integers"):
        fresh.restore_applied_corporate_actions({
            "bad-split": {
                "security_id": str(uuid4()),
                "ratio_numerator": True,
                "ratio_denominator": 2,
                "lots_adjusted": 1,
            }
        })
    assert fresh.applied_corporate_actions() == {}


def test_restore_demerger_snapshot_rejects_truthy_string_boolean():
    fresh = TaxLotLedger()
    source, child, lot_id = uuid4(), uuid4(), uuid4()
    with pytest.raises(TaxLotError, match="child_stt_paid must be a boolean"):
        fresh.restore_demerger_action_references({
            "bad-demerger": {
                "source_security_id": str(source),
                "target_security_id": str(child),
                "effective_date": "2024-06-01",
                "ratio_numerator": 1,
                "ratio_denominator": 1,
                "child_cost_allocation_pct": "0.25",
                "child_acquisition_date": "2024-06-01",
                "child_stt_paid": "false",
                "eligible_lot_ids": [str(lot_id)],
                "source_id": "official-circular",
                "source_sha256": "a" * 64,
                "child_lot_ids": [],
            }
        })
    assert fresh.demerger_action_references() == {}


def test_split_reference_restore_is_atomic_across_multiple_records():
    ledger = TaxLotLedger()
    valid = {
        "valid-split": {
            "security_id": str(uuid4()),
            "ratio_numerator": 2,
            "ratio_denominator": 1,
            "lots_adjusted": 3,
        },
        "invalid-split": {
            "security_id": str(uuid4()),
            "ratio_numerator": True,
            "ratio_denominator": 1,
            "lots_adjusted": 1,
        },
    }
    with pytest.raises(TaxLotError, match="must be integers"):
        ledger.restore_applied_corporate_actions(valid)
    assert ledger.applied_corporate_actions() == {}
    assert ledger._durable_dedup_acknowledged is False


def test_bonus_reference_restore_is_atomic_across_multiple_records():
    original = TaxLotLedger()
    sec = uuid4()
    original.acquire(sec, date(2024, 1, 1), Decimal("100"), Decimal("10"))
    original.create_bonus_lots(sec, date(2024, 6, 1), 1, 1, reference_id="bonus-good")
    good_record = original.bonus_action_references()["bonus-good"]
    invalid_record = dict(good_record)
    invalid_record["ratio_numerator"] = True

    fresh = TaxLotLedger()
    fresh._lots = dict(original._lots)
    fresh._acquisition_history = list(original._acquisition_history)
    fresh._fifo_counters = dict(original._fifo_counters)
    with pytest.raises(TaxLotError, match="ratios must be positive integers"):
        fresh.restore_bonus_action_references({
            "bonus-good": good_record,
            "bonus-bad": invalid_record,
        })
    assert fresh.bonus_action_references() == {}


def test_demerger_reference_restore_is_atomic_across_multiple_records():
    fresh = TaxLotLedger()
    source, child = uuid4(), uuid4()
    lot = fresh.acquire(source, date(2020, 1, 1), Decimal("100"), Decimal("10"))
    valid_record = {
        "source_security_id": str(source),
        "target_security_id": str(child),
        "effective_date": "2024-06-01",
        "ratio_numerator": 1,
        "ratio_denominator": 1,
        "child_cost_allocation_pct": "0.25",
        "child_acquisition_date": "2024-06-01",
        "child_stt_paid": True,
        "eligible_lot_ids": [str(lot.lot_id)],
        "source_id": "official-circular",
        "source_sha256": "b" * 64,
        "child_lot_ids": [],
    }
    invalid_record = dict(valid_record)
    invalid_record["child_stt_paid"] = "false"
    with pytest.raises(TaxLotError, match="child_stt_paid must be a boolean"):
        fresh.restore_demerger_action_references({
            "demerger-good": valid_record,
            "demerger-bad": invalid_record,
        })
    assert fresh.demerger_action_references() == {}
    assert fresh._durable_dedup_acknowledged is False


def test_split_api_rejects_boolean_ratios_and_non_string_action_ids():
    ledger = TaxLotLedger()
    security_id = uuid4()
    ledger.acquire(security_id, date(2024, 1, 1), Decimal("100"), Decimal("10"))
    with pytest.raises(TaxLotError, match="positive integers"):
        ledger.adjust_for_split(security_id, True, 1, "split-bool")
    with pytest.raises(TaxLotError, match="action_id must be a non-empty string"):
        ledger.adjust_for_split(security_id, 2, 1, 123)
    assert ledger.get_total_position(security_id) == Decimal("10")
    assert ledger.applied_corporate_actions() == {}


def test_split_transformation_is_atomic_when_any_lot_cannot_be_represented(monkeypatch):
    import quant_next.accounting.tax_lots as tax_lots_module

    ledger = TaxLotLedger()
    security_id = uuid4()
    first = ledger.acquire(
        security_id, date(2024, 1, 1), Decimal("100"), Decimal("10")
    )
    second = ledger.acquire(
        security_id, date(2024, 1, 2), Decimal("200"), Decimal("5")
    )
    original_replace = tax_lots_module.replace
    calls = {"count": 0}

    def fail_on_second_lot(*args, **kwargs):
        calls["count"] += 1
        if calls["count"] == 2:
            raise ArithmeticError("synthetic precision failure")
        return original_replace(*args, **kwargs)

    monkeypatch.setattr(tax_lots_module, "replace", fail_on_second_lot)
    with pytest.raises(TaxLotError, match="invalid financial state"):
        ledger.adjust_for_split(security_id, 2, 1, "split-atomic")

    monkeypatch.setattr(tax_lots_module, "replace", original_replace)
    assert ledger._lots[first.lot_id].quantity == Decimal("10")
    assert ledger._lots[second.lot_id].quantity == Decimal("5")
    assert ledger.applied_corporate_actions() == {}


def test_bonus_lot_creation_is_atomic_when_a_later_generated_lot_fails(monkeypatch):
    import quant_next.accounting.tax_lots as tax_lots_module

    ledger = TaxLotLedger()
    security_id = uuid4()
    first = ledger.acquire(
        security_id, date(2020, 1, 1), Decimal("100"), Decimal("10")
    )
    second = ledger.acquire(
        security_id, date(2020, 1, 2), Decimal("120"), Decimal("20")
    )
    before_lots = dict(ledger._lots)
    before_history = list(ledger._acquisition_history)
    before_fifo = dict(ledger._fifo_counters)
    original_tax_lot = tax_lots_module.TaxLot
    calls = {"count": 0}

    def fail_on_second_bonus(**kwargs):
        calls["count"] += 1
        if calls["count"] == 2:
            raise ValueError("synthetic second-lot construction failure")
        return original_tax_lot(**kwargs)

    monkeypatch.setattr(tax_lots_module, "TaxLot", fail_on_second_bonus)
    with pytest.raises(TaxLotError, match="bonus lot construction failed"):
        ledger.create_bonus_lots(
            security_id, date(2024, 6, 1), 1, 1, reference_id="bonus-atomic"
        )

    assert ledger._lots == before_lots
    assert ledger._acquisition_history == before_history
    assert ledger._fifo_counters == before_fifo
    assert ledger.bonus_action_references() == {}
