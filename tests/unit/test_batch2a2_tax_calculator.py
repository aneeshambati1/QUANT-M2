"""Batch 2A-2 acceptance tests: surcharge base/cap, grandfathering, exact cost."""
import pytest
from datetime import date
from decimal import Decimal
from uuid import uuid4

from quant_next.accounting.tax_calculator import (
    TaxCalculator, grandfathered_cost_of_acquisition,
    SURCHARGE_CAP_RATE, GRANDFATHERING_CUTOFF,
)
from quant_next.accounting.tax_lots import TaxLotLedger, Disposal
from quant_next.accounting.loss_pools import LossPoolManager
from quant_next.core.enums import HoldingPeriod
from quant_next.core.exceptions import ExecutionError


def _stcg_setup():
    ledger = TaxLotLedger()
    sec = uuid4()
    ledger.acquire(sec, date(2020, 1, 1), Decimal("100"), Decimal("100"))
    ledger.dispose(sec, date(2020, 6, 1), Decimal("100"), Decimal("150"))
    return ledger, sec


class TestSurchargeBaseAndCap:
    def test_default_surcharge_zero_preserves_prior_results(self):
        ledger, _ = _stcg_setup()
        calc = TaxCalculator(ledger, LossPoolManager())
        r = calc.calculate_tax_for_period(date(2020,1,1), date(2020,12,31), 2021)
        assert r.stcg_tax == Decimal("750")
        assert r.surcharge == Decimal("0")
        assert r.cess == Decimal("30")
        assert r.total_tax == Decimal("780")

    def test_surcharge_computed_on_tax_not_gains(self):
        ledger, _ = _stcg_setup()
        calc = TaxCalculator(ledger, LossPoolManager(), surcharge_rate=Decimal("0.10"))
        r = calc.calculate_tax_for_period(date(2020,1,1), date(2020,12,31), 2021)
        assert r.surcharge == Decimal("75.0")
        assert r.cess == (Decimal("750") + Decimal("75.0")) * Decimal("0.04")
        assert r.total_tax == Decimal("750") + r.surcharge + r.cess

    def test_surcharge_capped_at_15_percent(self):
        ledger, _ = _stcg_setup()
        calc = TaxCalculator(ledger, LossPoolManager(), surcharge_rate=Decimal("0.37"))
        assert calc.surcharge_rate == SURCHARGE_CAP_RATE
        r = calc.calculate_tax_for_period(date(2020,1,1), date(2020,12,31), 2021)
        assert r.surcharge == Decimal("750") * Decimal("0.15")

    def test_negative_surcharge_rate_rejected(self):
        ledger, _ = _stcg_setup()
        with pytest.raises(ExecutionError):
            TaxCalculator(ledger, LossPoolManager(), surcharge_rate=Decimal("-0.1"))

    def test_surcharge_applies_in_scenario_path(self):
        ledger, _ = _stcg_setup()
        calc = TaxCalculator(ledger, LossPoolManager(), surcharge_rate=Decimal("0.10"))
        d = ledger._disposals[0]
        r = calc.calculate_scenario_tax([d], 2021)
        assert r.surcharge == Decimal("75.0")


class TestGrandfatheringFormula:
    def test_no_fmv_returns_actual_cost(self):
        assert grandfathered_cost_of_acquisition(
            Decimal("100"), None, Decimal("500")) == Decimal("100")

    def test_higher_of_actual_and_lower_of_fmv_and_consideration(self):
        assert grandfathered_cost_of_acquisition(
            Decimal("100"), Decimal("300"), Decimal("500")) == Decimal("300")

    def test_fmv_above_consideration_clamped(self):
        assert grandfathered_cost_of_acquisition(
            Decimal("100"), Decimal("900"), Decimal("500")) == Decimal("500")

    def test_actual_cost_above_fmv_keeps_actual(self):
        assert grandfathered_cost_of_acquisition(
            Decimal("400"), Decimal("300"), Decimal("500")) == Decimal("400")

    def test_cutoff_date_is_31jan2018(self):
        assert GRANDFATHERING_CUTOFF == date(2018, 1, 31)


class TestStatutoryCostOverride:
    def _ltcg_ledger(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2017, 1, 1), Decimal("100"), Decimal("1000"))
        ledger.dispose(sec, date(2020, 6, 1), Decimal("1000"), Decimal("300"))
        return ledger, sec

    def test_override_reduces_ltcg_gain(self):
        ledger, sec = self._ltcg_ledger()
        d = ledger.get_disposals_for_security(sec)[0]
        assert d.holding_period == HoldingPeriod.LONG_TERM
        calc_plain = TaxCalculator(ledger, LossPoolManager())
        r0 = calc_plain.calculate_tax_for_period(date(2020,1,1), date(2020,12,31), 2021)
        assert r0.ltcg_before_setoff == Decimal("200000")

        calc = TaxCalculator(ledger, LossPoolManager())
        calc.set_statutory_cost_override(d.disposal_id, Decimal("250000"))
        r1 = calc.calculate_tax_for_period(date(2020,1,1), date(2020,12,31), 2021)
        assert r1.ltcg_before_setoff == Decimal("50000")
        assert r1.ltcg_tax == Decimal("0")

    def test_override_ignored_for_short_term(self):
        ledger, sec = _stcg_setup()
        d = ledger.get_disposals_for_security(sec)[0]
        assert d.holding_period == HoldingPeriod.SHORT_TERM
        calc = TaxCalculator(ledger, LossPoolManager())
        calc.set_statutory_cost_override(d.disposal_id, Decimal("14000"))
        r = calc.calculate_tax_for_period(date(2020,1,1), date(2020,12,31), 2021)
        assert r.stcg_before_setoff == Decimal("5000")

    def test_negative_statutory_cost_rejected(self):
        ledger, sec = self._ltcg_ledger()
        d = ledger.get_disposals_for_security(sec)[0]
        calc = TaxCalculator(ledger, LossPoolManager())
        with pytest.raises(ExecutionError):
            calc.set_statutory_cost_override(d.disposal_id, Decimal("-1"))

    def test_override_via_constructor(self):
        ledger, sec = self._ltcg_ledger()
        d = ledger.get_disposals_for_security(sec)[0]
        calc = TaxCalculator(ledger, LossPoolManager(),
                             statutory_cost_overrides={d.disposal_id: Decimal("250000")})
        r = calc.calculate_tax_for_period(date(2020,1,1), date(2020,12,31), 2021)
        assert r.ltcg_before_setoff == Decimal("50000")

    def test_override_does_not_mutate_disposal_record(self):
        ledger, sec = self._ltcg_ledger()
        d = ledger.get_disposals_for_security(sec)[0]
        original = d.realized_gain_loss
        calc = TaxCalculator(ledger, LossPoolManager())
        calc.set_statutory_cost_override(d.disposal_id, Decimal("250000"))
        calc.calculate_tax_for_period(date(2020,1,1), date(2020,12,31), 2021)
        after = ledger.get_disposals_for_security(sec)[0]
        assert after.realized_gain_loss == original


class TestEstimateExactCost:
    def test_estimate_uses_exact_proportional_cost(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2020, 1, 1), Decimal("100"), Decimal("3"),
                       acquisition_costs=Decimal("1"))
        calc = TaxCalculator(ledger, LossPoolManager())
        est = calc.estimate_tax_impact_of_disposal(
            sec, Decimal("3"), Decimal("150"), date(2020, 6, 1), 2021)
        assert est["estimated_stcg"] == Decimal("149")

    def test_estimate_partial_full_lot_uses_remaining_basis(self):
        ledger = TaxLotLedger()
        sec = uuid4()
        ledger.acquire(sec, date(2020, 1, 1), Decimal("100"), Decimal("3"),
                       acquisition_costs=Decimal("1"))
        calc = TaxCalculator(ledger, LossPoolManager())
        est = calc.estimate_tax_impact_of_disposal(
            sec, Decimal("3"), Decimal("150"), date(2020, 6, 1), 2021)
        assert est["estimated_stcg"] == Decimal("149")

    def test_estimate_no_lots_returns_error(self):
        calc = TaxCalculator(TaxLotLedger(), LossPoolManager())
        est = calc.estimate_tax_impact_of_disposal(
            uuid4(), Decimal("1"), Decimal("100"), date(2020, 6, 1), 2021)
        assert "error" in est


class TestPurityAndDeterminism:
    def test_repeated_calculation_identical(self):
        ledger, _ = _stcg_setup()
        calc = TaxCalculator(ledger, LossPoolManager(), surcharge_rate=Decimal("0.10"))
        r1 = calc.calculate_tax_for_period(date(2020,1,1), date(2020,12,31), 2021)
        r2 = calc.calculate_tax_for_period(date(2020,1,1), date(2020,12,31), 2021)
        assert r1 == r2

    def test_calculate_does_not_mutate_pools(self):
        ledger, _ = _stcg_setup()
        pools = LossPoolManager()
        calc = TaxCalculator(ledger, pools)
        before = len(pools._pools)
        calc.calculate_tax_for_period(date(2020,1,1), date(2020,12,31), 2021)
        assert len(pools._pools) == before

    def test_duplicate_finalization_rejected(self):
        ledger, _ = _stcg_setup()
        calc = TaxCalculator(ledger, LossPoolManager())
        calc.finalize_tax_year(date(2020,1,1), date(2020,12,31), 2021)
        with pytest.raises(ExecutionError):
            calc.finalize_tax_year(date(2020,1,1), date(2020,12,31), 2021)
