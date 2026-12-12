"""Batch 2A-3 acceptance tests: canonical P&L path + shim compatibility."""
import pytest
import warnings
from datetime import date
from decimal import Decimal
from uuid import uuid5, NAMESPACE_URL

from quant_next.accounting.tax_aware_pnl import (
    TaxAwarePnLComputer, ClosedTradePnL, PortfolioTaxSummary,
    _symbol_to_uuid,
)
from quant_next.accounting.tax_engine import (
    IndianTaxEngine, TaxLot, TaxComputation, GainType,
    STCG_RATE, LTCG_RATE, LTCG_EXEMPTION_THRESHOLD,
)
from quant_next.accounting.tax_lots import is_long_term_holding
from quant_next.accounting.tax_calculator import (
    stcg_rate_for, ltcg_rate_for, grandfathered_cost_of_acquisition,
    GRANDFATHERING_CUTOFF,
)


class TestSymbolToUUID:
    def test_deterministic(self):
        assert _symbol_to_uuid("RELIANCE") == _symbol_to_uuid("RELIANCE")

    def test_different_symbols_different_ids(self):
        assert _symbol_to_uuid("RELIANCE") != _symbol_to_uuid("TCS")

    def test_uses_uuid5(self):
        expected = uuid5(NAMESPACE_URL, "quant-m2:security:RELIANCE")
        assert _symbol_to_uuid("RELIANCE") == expected


class TestCanonicalRates:
    def test_current_stcg_rate(self):
        assert STCG_RATE == Decimal("0.20")
        assert stcg_rate_for(date(2024, 7, 23)) == Decimal("0.20")

    def test_current_ltcg_rate(self):
        assert LTCG_RATE == Decimal("0.125")
        assert ltcg_rate_for(date(2024, 7, 23)) == Decimal("0.125")

    def test_current_threshold(self):
        assert LTCG_EXEMPTION_THRESHOLD == Decimal("125000")


class TestShimClassifyGain:
    def test_calendar_month_not_365_days(self):
        engine = IndianTaxEngine()
        # 2024-01-01 → 2025-01-01 = exactly 12 months = STCG under calendar rule
        assert engine.classify_gain(date(2024, 1, 1), date(2025, 1, 1)) == GainType.STCG
        # 2024-01-01 → 2025-01-03 = 12mo + 1d holding = LTCG
        assert engine.classify_gain(date(2024, 1, 1), date(2025, 1, 3)) == GainType.LTCG

    def test_leap_year_boundary(self):
        engine = IndianTaxEngine()
        assert engine.classify_gain(date(2024, 2, 29), date(2025, 3, 1)) == GainType.STCG
        assert engine.classify_gain(date(2024, 2, 29), date(2025, 3, 2)) == GainType.LTCG

    def test_deprecation_warning(self):
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            IndianTaxEngine()
            assert len(w) == 1
            assert issubclass(w[0].category, DeprecationWarning)


class TestShimComputations:
    def test_stcg_computation(self):
        engine = IndianTaxEngine()
        tc = engine.compute_stcg(Decimal("15000"), Decimal("10000"))
        assert tc.gain_type == GainType.STCG
        assert tc.gross_gain == Decimal("5000")
        assert tc.taxable_gain == Decimal("5000")
        assert tc.tax_before_surcharge == Decimal("1000")  # 5000 * 0.20

    def test_ltcg_below_threshold(self):
        engine = IndianTaxEngine()
        lot = TaxLot("TEST", date(2020, 1, 1), 100, Decimal("100"))
        tc = engine.compute_ltcg(Decimal("15000"), lot, Decimal("0"))
        assert tc.gain_type == GainType.LTCG
        assert tc.gross_gain == Decimal("5000")
        assert tc.taxable_gain == Decimal("0")  # Below 125000 threshold
        assert tc.total_tax == Decimal("0")

    def test_ltcg_above_threshold(self):
        engine = IndianTaxEngine()
        lot = TaxLot("TEST", date(2020, 1, 1), 100, Decimal("100"))
        tc = engine.compute_ltcg(Decimal("250000"), lot, Decimal("0"))
        assert tc.gross_gain == Decimal("240000")
        assert tc.taxable_gain == Decimal("115000")  # 240000 - 125000
        assert tc.tax_before_surcharge == Decimal("14375")  # 115000 * 0.125

    def test_grandfathering_in_shim(self):
        engine = IndianTaxEngine()
        lot = TaxLot("TEST", date(2017, 6, 1), 100, Decimal("50"),
                     fmv_on_grandfathering_date=Decimal("200"))
        tc = engine.compute_ltcg(Decimal("30000"), lot, Decimal("0"))
        # FMV 200 > actual 50, consideration 300 > FMV → cost = max(50, min(200,300)) = 200
        # gain = 30000 - 20000 = 10000; below threshold → tax 0
        assert tc.gross_gain == Decimal("10000")
        assert tc.total_tax == Decimal("0")


class TestPnLComputerCanonical:
    def test_record_buy_creates_lot(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("TEST", date(2024, 1, 1), 100, Decimal("100"))
        lots = pnl.ledger.get_lots_for_security(_symbol_to_uuid("TEST"))
        assert len(lots) == 1
        assert lots[0].quantity == Decimal("100")

    def test_record_sell_returns_closed_trades(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("TEST", date(2024, 1, 1), 100, Decimal("100"))
        trades = pnl.record_sell("TEST", date(2024, 6, 1), 100, Decimal("150"))
        assert len(trades) == 1
        assert trades[0].gain_type == GainType.STCG
        assert trades[0].gross_pnl == Decimal("5000")

    def test_stcg_uses_canonical_rate(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("TEST", date(2024, 8, 1), 100, Decimal("100"))
        trades = pnl.record_sell("TEST", date(2024, 12, 1), 100, Decimal("150"))
        # Post-Budget-2024: 20% rate
        assert trades[0].tax_computation.tax_before_surcharge == Decimal("1000")

    def test_ltcg_threshold_applied(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("TEST", date(2020, 1, 1), 100, Decimal("100"))
        trades = pnl.record_sell("TEST", date(2024, 8, 1), 100, Decimal("200"))
        assert trades[0].gain_type == GainType.LTCG
        # Gross gain 10000 < 125000 threshold → tax 0
        assert trades[0].tax_computation.total_tax == Decimal("0")

    def test_fy_ltcg_tracking(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("A", date(2020, 1, 1), 100, Decimal("100"))
        pnl.record_buy("B", date(2020, 1, 1), 100, Decimal("100"))
        pnl.record_sell("A", date(2024, 8, 1), 100, Decimal("1000"))
        assert pnl._fy_ltcg_gains == Decimal("90000")
        pnl.record_sell("B", date(2024, 9, 1), 100, Decimal("1000"))
        assert pnl._fy_ltcg_gains == Decimal("180000")

    def test_reset_fy(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("TEST", date(2020, 1, 1), 100, Decimal("100"))
        pnl.record_sell("TEST", date(2024, 8, 1), 100, Decimal("1000"))
        assert pnl._fy_ltcg_gains > 0
        pnl.reset_fy()
        assert pnl._fy_ltcg_gains == Decimal("0")

    def test_portfolio_summary_structure(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("TEST", date(2024, 1, 1), 100, Decimal("100"))
        pnl.record_sell("TEST", date(2024, 6, 1), 100, Decimal("150"))
        summary = pnl.get_portfolio_summary()
        assert isinstance(summary, PortfolioTaxSummary)
        assert summary.n_stcg_trades == 1
        assert summary.n_ltcg_trades == 0
        assert summary.total_gross_pnl == Decimal("5000")

    def test_get_closed_trades_returns_copy(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("TEST", date(2024, 1, 1), 100, Decimal("100"))
        pnl.record_sell("TEST", date(2024, 6, 1), 100, Decimal("150"))
        trades = pnl.get_closed_trades()
        trades.clear()
        assert len(pnl.get_closed_trades()) == 1

    def test_grandfathering_bridge(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("TEST", date(2017, 6, 1), 100, Decimal("50"),
                       fmv_on_grandfathering_date=Decimal("200"))
        trades = pnl.record_sell("TEST", date(2024, 8, 1), 100, Decimal("300"))
        assert trades[0].gain_type == GainType.LTCG
        # Grandfathered cost = max(5000, min(20000, 30000)) = 20000
        # Gain = 30000 - 20000 = 10000; below threshold → tax 0
        assert trades[0].tax_computation.total_tax == Decimal("0")

    def test_duplicate_buy_idempotent(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("TEST", date(2024, 1, 1), 100, Decimal("100"))
        pnl.record_buy("TEST", date(2024, 1, 1), 100, Decimal("100"))
        lots = pnl.ledger.get_lots_for_security(_symbol_to_uuid("TEST"))
        assert len(lots) == 1
