"""Unit tests for IndianTaxEngine."""
import pytest
from datetime import date
from decimal import Decimal

from quant_next.accounting.tax_engine import (
    IndianTaxEngine, TaxLot, TaxComputation, GainType,
    STCG_RATE, LTCG_RATE, LTCG_EXEMPTION_THRESHOLD, CESS_RATE,
)


class TestSTCG:
    def test_basic_stcg_tax(self):
        engine = IndianTaxEngine()
        result = engine.compute_stcg(Decimal("150000"), Decimal("100000"))
        assert result.gain_type == GainType.STCG
        assert result.gross_gain == Decimal("50000")
        assert result.taxable_gain == Decimal("50000")
        expected_tax = (Decimal("50000") * STCG_RATE).quantize(Decimal("0.01"))
        assert result.tax_before_surcharge == expected_tax
        assert result.cess == ((expected_tax) * CESS_RATE).quantize(Decimal("0.01"))
        assert result.total_tax == expected_tax + result.cess

    def test_stcg_loss_no_tax(self):
        engine = IndianTaxEngine()
        result = engine.compute_stcg(Decimal("80000"), Decimal("100000"))
        assert result.total_tax == Decimal("0")
        assert result.net_gain_after_tax == Decimal("-20000")

    def test_stcg_with_surcharge(self):
        # Total income > Rs 50L triggers 10% surcharge
        engine = IndianTaxEngine(total_income_excluding_cg=Decimal("5100000"))
        result = engine.compute_stcg(Decimal("200000"), Decimal("100000"))
        assert result.surcharge > Decimal("0")
        assert result.total_tax > result.tax_before_surcharge


class TestLTCG:
    def test_ltcg_below_threshold_no_tax(self):
        lot = TaxLot("RELIANCE", date(2022, 1, 1), 100, Decimal("1000"))
        engine = IndianTaxEngine()
        result = engine.compute_ltcg(Decimal("150000"), lot)
        assert result.gain_type == GainType.LTCG
        assert result.gross_gain == Decimal("50000")
        assert result.taxable_gain == Decimal("0")
        assert result.total_tax == Decimal("0")

    def test_ltcg_above_threshold_taxed(self):
        lot = TaxLot("RELIANCE", date(2022, 1, 1), 100, Decimal("1000"))
        engine = IndianTaxEngine()
        result = engine.compute_ltcg(Decimal("300000"), lot)
        assert result.gross_gain == Decimal("200000")
        assert result.taxable_gain == Decimal("100000")  # 200k - 100k exemption
        expected_tax = (Decimal("100000") * LTCG_RATE).quantize(Decimal("0.01"))
        assert result.tax_before_surcharge == expected_tax

    def test_ltcg_partial_exemption(self):
        lot = TaxLot("RELIANCE", date(2022, 1, 1), 100, Decimal("1000"))
        engine = IndianTaxEngine()
        # Already used Rs 80k of exemption this FY
        result = engine.compute_ltcg(Decimal("150000"), lot, fy_ltcg_gains_so_far=Decimal("80000"))
        assert result.gross_gain == Decimal("50000")
        assert result.taxable_gain == Decimal("30000")  # 80k+50k=130k, excess over 100k = 30k

    def test_ltcg_loss_no_tax(self):
        lot = TaxLot("RELIANCE", date(2022, 1, 1), 100, Decimal("2000"))
        engine = IndianTaxEngine()
        result = engine.compute_ltcg(Decimal("150000"), lot)
        assert result.total_tax == Decimal("0")
        assert result.net_gain_after_tax == Decimal("-50000")


class TestGrandfathering:
    def test_pre_2018_lot_uses_fmv_when_higher(self):
        lot = TaxLot("OLD", date(2017, 6, 1), 100, Decimal("500"),
                     fmv_on_grandfathering_date=Decimal("800"))
        engine = IndianTaxEngine()
        result = engine.compute_ltcg(Decimal("100000"), lot)
        # Effective cost = max(500*100, 800*100) = 80000
        assert result.gross_gain == Decimal("20000")  # 100000 - 80000

    def test_pre_2018_lot_uses_actual_cost_when_higher(self):
        lot = TaxLot("OLD", date(2017, 6, 1), 100, Decimal("900"),
                     fmv_on_grandfathering_date=Decimal("800"))
        engine = IndianTaxEngine()
        result = engine.compute_ltcg(Decimal("100000"), lot)
        # Effective cost = max(90000, 80000) = 90000
        assert result.gross_gain == Decimal("10000")


class TestGainClassification:
    def test_stcg_under_365_days(self):
        engine = IndianTaxEngine()
        # 2024 is a leap year: Jan 1 -> Dec 31 = 365 days (LTCG).
        # Use Dec 30 = 364 days to genuinely test the STCG boundary.
        assert engine.classify_gain(date(2024, 1, 1), date(2024, 12, 30)) == GainType.STCG

    def test_ltcg_at_365_days(self):
        engine = IndianTaxEngine()
        assert engine.classify_gain(date(2023, 1, 1), date(2024, 1, 1)) == GainType.LTCG

    def test_ltcg_over_365_days(self):
        engine = IndianTaxEngine()
        assert engine.classify_gain(date(2022, 1, 1), date(2024, 1, 1)) == GainType.LTCG


class TestTaxComputationStructure:
    def test_frozen_dataclass(self):
        engine = IndianTaxEngine()
        result = engine.compute_stcg(Decimal("150000"), Decimal("100000"))
        with pytest.raises(AttributeError):
            result.total_tax = Decimal("0")
