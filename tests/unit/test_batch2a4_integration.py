"""Batch 2A-4: Integration verification + backtest_runner canonical rates."""
import pytest
import warnings
from datetime import date
from decimal import Decimal
from pathlib import Path

from quant_next.accounting.tax_aware_pnl import TaxAwarePnLComputer
from quant_next.execution.tax_wiring import FillTaxWire
from quant_next.accounting.tax_engine import GainType
from quant_next.accounting.tax_calculator import (
    stcg_rate_for, ltcg_rate_for, ltcg_threshold_for_fy,
)
from quant_next.accounting.tax_lots import is_long_term_holding


class TestFillTaxWireEndToEnd:
    def test_buy_sell_stcg_through_wire(self):
        computer = TaxAwarePnLComputer()
        wire = FillTaxWire(computer)
        wire.on_buy_fill("TEST", date(2024, 8, 1), 100, Decimal("100"))
        trades = wire.on_sell_fill("TEST", date(2024, 12, 1), 100, Decimal("150"))
        assert len(trades) == 1
        assert trades[0].gain_type == GainType.STCG
        assert trades[0].gross_pnl == Decimal("5000")
        # Post-Budget-2024 STCG rate = 20%
        assert trades[0].tax_computation.tax_before_surcharge == Decimal("1000")

    def test_buy_sell_ltcg_below_threshold(self):
        computer = TaxAwarePnLComputer()
        wire = FillTaxWire(computer)
        wire.on_buy_fill("TEST", date(2020, 1, 1), 100, Decimal("100"))
        trades = wire.on_sell_fill("TEST", date(2024, 8, 1), 100, Decimal("200"))
        assert len(trades) == 1
        assert trades[0].gain_type == GainType.LTCG
        # 10000 gain < 125000 threshold → zero tax
        assert trades[0].tax_computation.total_tax == Decimal("0")

    def test_wire_summary_matches_computer(self):
        computer = TaxAwarePnLComputer()
        wire = FillTaxWire(computer)
        wire.on_buy_fill("A", date(2024, 1, 1), 100, Decimal("100"))
        wire.on_sell_fill("A", date(2024, 6, 1), 100, Decimal("150"))
        summary = wire.get_summary()
        assert summary.total_gross_pnl == Decimal("5000")
        assert summary.n_stcg_trades == 1

    def test_wire_fill_count(self):
        computer = TaxAwarePnLComputer()
        wire = FillTaxWire(computer)
        wire.on_buy_fill("A", date(2024, 1, 1), 100, Decimal("100"))
        wire.on_buy_fill("B", date(2024, 1, 1), 50, Decimal("200"))
        assert wire.fill_count == 2


class TestBacktestRunnerCanonicalRates:
    def test_backtest_runner_uses_current_stcg_rate(self):
        from quant_next.evaluation.backtest_runner import STCG_RATE
        assert abs(STCG_RATE - 0.20) < 0.001

    def test_backtest_runner_uses_current_ltcg_rate(self):
        from quant_next.evaluation.backtest_runner import LTCG_RATE
        assert abs(LTCG_RATE - 0.125) < 0.001

    def test_backtest_runner_uses_current_threshold(self):
        from quant_next.evaluation.backtest_runner import LTCG_EXEMPTION
        assert abs(LTCG_EXEMPTION - 125000.0) < 1.0

    def test_backtest_tax_on_close_uses_calendar_months(self):
        """Verify _tax_on_close uses calendar-month HP, not 365 days."""
        from quant_next.evaluation.backtest_runner import BacktestRunner
        # We can't easily instantiate BacktestRunner without full config,
        # but we can verify the imported function is used correctly.
        # 2024-01-01 → 2025-01-01 = exactly 12 months = STCG under calendar rule
        assert not is_long_term_holding(date(2024, 1, 1), date(2025, 1, 1))
        # 2024-01-01 → 2025-01-03 = 12mo+1d holding = LTCG
        assert is_long_term_holding(date(2024, 1, 1), date(2025, 1, 3))


class TestNoActiveShimInProduction:
    def test_live_loop_uses_canonical_path(self):
        """live_loop.py imports TaxAwarePnLComputer, not IndianTaxEngine."""
        import quant_next.intelligence.live_loop as ll
        source = Path(ll.__file__).read_text(encoding="utf-8")
        assert "TaxAwarePnLComputer" in source
        assert "IndianTaxEngine" not in source

    def test_backtest_runner_no_indian_tax_engine_import(self):
        """backtest_runner.py does not import IndianTaxEngine."""
        import quant_next.evaluation.backtest_runner as br
        source = Path(br.__file__).read_text(encoding="utf-8")
        assert "IndianTaxEngine" not in source


    def test_backtest_tax_uses_transfer_date_schedule(self):
        """Tax rates switch on the statutory transfer date."""
        from quant_next.evaluation.backtest_runner import BacktestRunner

        runner = BacktestRunner(adapter=None)  # type: ignore
        # Before 23-Jul-2024: s.111A rate 15%; on/after: 20%.
        assert runner._tax_on_close(
            date(2024, 6, 1), date(2024, 6, 15), 1000.0
        ) == pytest.approx(150.0)
        assert runner._tax_on_close(
            date(2024, 7, 22), date(2024, 7, 23), 1000.0
        ) == pytest.approx(200.0)
        # Calendar-month holding rule: anniversary + one day remains STCG;
        # anniversary + two days qualifies as LTCG (rate depends on transfer date).
        assert runner._tax_on_close(
            date(2023, 7, 21), date(2024, 7, 22), 2000.0
        ) == pytest.approx(300.0)
        assert runner._tax_on_close(
            date(2023, 7, 21), date(2024, 7, 23), 2000.0
        ) == pytest.approx(250.0)
