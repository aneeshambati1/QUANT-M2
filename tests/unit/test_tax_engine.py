"""Unit tests for IndianTaxEngine (deprecated shim, Stage 2A-3)."""
import pytest
import warnings
from datetime import date
from decimal import Decimal

from quant_next.accounting.tax_engine import (
    IndianTaxEngine, TaxLot, TaxComputation, GainType,
    STCG_RATE, LTCG_RATE, LTCG_EXEMPTION_THRESHOLD, CESS_RATE,
)


def _engine(**kwargs):
    """Construct IndianTaxEngine suppressing DeprecationWarning."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        return IndianTaxEngine(**kwargs)


class TestSTCG:
    def test_basic_stcg_tax(self):
        engine = _engine()
        result = engine.compute_stcg(Decimal("150000"), Decimal("100000"))
        assert result.gain_type == GainType.STCG
        assert result.gross_gain == Decimal("50000")
        assert result.taxable_gain == Decimal("50000")
        expected_tax = (Decimal("50000") * STCG_RATE).quantize(Decimal("0.01"))
        assert result.tax_before_surcharge == expected_tax
        assert result.cess == ((expected_tax) * CESS_RATE).quantize(Decimal("0.01"))
        assert result.total_tax == expected_tax + result.cess

    def test_stcg_loss_no_tax(self):
        engine = _engine()
        result = engine.compute_stcg(Decimal("80000"), Decimal("100000"))
        assert result.total_tax == Decimal("0")
        assert result.net_gain_after_tax == Decimal("-20000")

    def test_stcg_with_surcharge(self):
        engine = _engine(total_income_excluding_cg=Decimal("5100000"))
        result = engine.compute_stcg(Decimal("200000"), Decimal("100000"))
        assert result.surcharge > Decimal("0")
        assert result.total_tax > result.tax_before_surcharge


class TestLTCG:
    def test_ltcg_below_threshold_no_tax(self):
        lot = TaxLot("RELIANCE", date(2022, 1, 1), 100, Decimal("1000"))
        engine = _engine()
        result = engine.compute_ltcg(Decimal("150000"), lot)
        assert result.gain_type == GainType.LTCG
        assert result.gross_gain == Decimal("50000")
        assert result.taxable_gain == Decimal("0")
        assert result.total_tax == Decimal("0")

    def test_ltcg_above_threshold_taxed(self):
        lot = TaxLot("RELIANCE", date(2022, 1, 1), 100, Decimal("1000"))
        engine = _engine()
        result = engine.compute_ltcg(Decimal("300000"), lot)
        assert result.gross_gain == Decimal("200000")
        # Threshold is now 125000 (post-Budget-2024)
        assert result.taxable_gain == Decimal("75000")  # 200k - 125k
        expected_tax = (Decimal("75000") * LTCG_RATE).quantize(Decimal("0.01"))
        assert result.tax_before_surcharge == expected_tax

    def test_ltcg_partial_exemption(self):
        lot = TaxLot("RELIANCE", date(2022, 1, 1), 100, Decimal("1000"))
        engine = _engine()
        # Already used Rs 80k of exemption this FY; threshold now 125k
        result = engine.compute_ltcg(Decimal("150000"), lot, fy_ltcg_gains_so_far=Decimal("80000"))
        assert result.gross_gain == Decimal("50000")
        # 80k+50k=130k, excess over 125k = 5k
        assert result.taxable_gain == Decimal("5000")

    def test_ltcg_loss_no_tax(self):
        lot = TaxLot("RELIANCE", date(2022, 1, 1), 100, Decimal("2000"))
        engine = _engine()
        result = engine.compute_ltcg(Decimal("150000"), lot)
        assert result.total_tax == Decimal("0")
        assert result.net_gain_after_tax == Decimal("-50000")


class TestGrandfathering:
    def test_pre_2018_lot_uses_fmv_when_higher(self):
        lot = TaxLot("OLD", date(2017, 6, 1), 100, Decimal("500"),
                     fmv_on_grandfathering_date=Decimal("800"))
        engine = _engine()
        result = engine.compute_ltcg(Decimal("100000"), lot)
        assert result.gross_gain == Decimal("20000")

    def test_pre_2018_lot_uses_actual_cost_when_higher(self):
        lot = TaxLot("OLD", date(2017, 6, 1), 100, Decimal("900"),
                     fmv_on_grandfathering_date=Decimal("800"))
        engine = _engine()
        result = engine.compute_ltcg(Decimal("100000"), lot)
        assert result.gross_gain == Decimal("10000")


class TestGainClassification:
    def test_stcg_under_12_months(self):
        engine = _engine()
        # Calendar-month rule: < 12 months = STCG
        assert engine.classify_gain(date(2024, 1, 1), date(2024, 12, 30)) == GainType.STCG

    def test_exactly_12_months_is_stcg(self):
        """Calendar-month rule: exactly 12 months = STCG (not LTCG)."""
        engine = _engine()
        assert engine.classify_gain(date(2023, 1, 1), date(2024, 1, 1)) == GainType.STCG

    def test_ltcg_over_12_months(self):
        engine = _engine()
        assert engine.classify_gain(date(2022, 1, 1), date(2024, 1, 1)) == GainType.LTCG


class TestTaxComputationStructure:
    def test_frozen_dataclass(self):
        engine = _engine()
        result = engine.compute_stcg(Decimal("150000"), Decimal("100000"))
        with pytest.raises(AttributeError):
            result.total_tax = Decimal("0")
