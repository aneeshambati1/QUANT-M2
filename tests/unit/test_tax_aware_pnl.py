"""Unit tests for TaxAwarePnLComputer."""
import pytest
from datetime import date
from decimal import Decimal

from quant_next.accounting.tax_aware_pnl import (
    TaxAwarePnLComputer, ClosedTradePnL, PortfolioTaxSummary,
)
from quant_next.accounting.tax_engine import GainType


class TestFIFOLotMatching:
    def test_single_lot_full_close(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("REL", date(2024, 1, 1), 100, Decimal("1000"))
        closed = pnl.record_sell("REL", date(2024, 7, 1), 100, Decimal("1200"))
        assert len(closed) == 1
        assert closed[0].gross_pnl == Decimal("20000")
        assert closed[0].gain_type == GainType.STCG

    def test_fifo_consumes_oldest_first(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("REL", date(2023, 1, 1), 50, Decimal("900"))
        pnl.record_buy("REL", date(2024, 6, 1), 50, Decimal("1100"))
        closed = pnl.record_sell("REL", date(2024, 7, 1), 50, Decimal("1200"))
        assert len(closed) == 1
        assert closed[0].entry_date == date(2023, 1, 1)
        assert closed[0].gain_type == GainType.LTCG

    def test_partial_lot_consumption(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("REL", date(2024, 1, 1), 100, Decimal("1000"))
        closed = pnl.record_sell("REL", date(2024, 7, 1), 40, Decimal("1200"))
        assert len(closed) == 1
        assert closed[0].quantity == 40
        assert closed[0].gross_pnl == Decimal("8000")
        closed2 = pnl.record_sell("REL", date(2024, 8, 1), 60, Decimal("1300"))
        assert len(closed2) == 1
        assert closed2[0].quantity == 60

    def test_sell_without_lots_returns_empty(self):
        pnl = TaxAwarePnLComputer()
        closed = pnl.record_sell("NOSYMBOL", date(2024, 7, 1), 100, Decimal("1000"))
        assert closed == []


class TestTaxComputation:
    def test_stcg_trade_tax_applied(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("REL", date(2024, 1, 1), 100, Decimal("1000"))
        closed = pnl.record_sell("REL", date(2024, 7, 1), 100, Decimal("1200"))
        assert closed[0].tax_computation.total_tax > Decimal("0")
        assert closed[0].net_pnl_after_tax < closed[0].gross_pnl

    def test_ltcg_below_threshold_no_tax(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("REL", date(2022, 1, 1), 10, Decimal("1000"))
        closed = pnl.record_sell("REL", date(2024, 1, 1), 10, Decimal("1500"))
        assert closed[0].gain_type == GainType.LTCG
        assert closed[0].gross_pnl == Decimal("5000")
        assert closed[0].tax_computation.total_tax == Decimal("0")

    def test_loss_trade_no_tax(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("REL", date(2024, 1, 1), 100, Decimal("1200"))
        closed = pnl.record_sell("REL", date(2024, 7, 1), 100, Decimal("1000"))
        assert closed[0].gross_pnl == Decimal("-20000")
        assert closed[0].tax_computation.total_tax == Decimal("0")
        assert closed[0].net_pnl_after_tax == Decimal("-20000")


class TestPortfolioSummary:
    def test_summary_aggregates_correctly(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("A", date(2024, 1, 1), 100, Decimal("100"))
        pnl.record_buy("B", date(2022, 1, 1), 100, Decimal("100"))
        pnl.record_sell("A", date(2024, 7, 1), 100, Decimal("150"))
        pnl.record_sell("B", date(2024, 7, 1), 100, Decimal("150"))
        summary = pnl.get_portfolio_summary()
        assert isinstance(summary, PortfolioTaxSummary)
        assert summary.n_stcg_trades == 1
        assert summary.n_ltcg_trades == 1
        assert summary.total_gross_pnl == Decimal("10000")
        assert summary.total_stcg_tax > Decimal("0")

    def test_empty_portfolio_summary(self):
        pnl = TaxAwarePnLComputer()
        summary = pnl.get_portfolio_summary()
        assert summary.total_gross_pnl == Decimal("0")
        assert summary.total_tax == Decimal("0")
        assert summary.n_stcg_trades == 0

    def test_fy_reset(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("A", date(2022, 1, 1), 100, Decimal("100"))
        pnl.record_sell("A", date(2024, 1, 1), 100, Decimal("200"))
        assert pnl._fy_ltcg_gains > Decimal("0")
        pnl.reset_fy()
        assert pnl._fy_ltcg_gains == Decimal("0")


class TestClosedTradeStructure:
    def test_frozen_dataclass(self):
        pnl = TaxAwarePnLComputer()
        pnl.record_buy("X", date(2024, 1, 1), 10, Decimal("100"))
        closed = pnl.record_sell("X", date(2024, 7, 1), 10, Decimal("150"))
        with pytest.raises(AttributeError):
            closed[0].gross_pnl = Decimal("0")
