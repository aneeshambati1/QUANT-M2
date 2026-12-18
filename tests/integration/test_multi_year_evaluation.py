"""Integration test: MultiYearEvaluator over a synthetic evaluation window.

SYNTHETIC DATA. Structural validation of metric computation only.
"""
import pytest
import math
import random
from datetime import date, timedelta
from decimal import Decimal

from quant_next.evaluation.multi_year import MultiYearEvaluator, EvaluationReport
from quant_next.integration.orchestrator import OrchestratorConfig
from quant_next.discovery.momentum_family import MomentumFamily
from quant_next.discovery.reversal_family import ReversalFamily

AS_OF = date(2024, 12, 31)
TOTAL_DAYS = 380
SIM_DAYS = 100


def _calendar_dates(end, n):
    return [end - timedelta(days=n - 1 - i) for i in range(n)]


def _synth_universe():
    rng = random.Random(2024)
    dates = _calendar_dates(AS_OF, TOTAL_DAYS)
    prices = {}

    def walk(start, drift, vol):
        p = start
        out = []
        for d in dates:
            p *= (1 + rng.gauss(drift, vol))
            out.append((d, Decimal(str(round(max(p, 1.0), 2)))))
        return out

    for i in range(4):
        prices[f"UP_{i}"] = walk(100.0, 0.0020, 0.008)
    for i in range(4):
        prices[f"DOWN_{i}"] = walk(200.0, -0.0020, 0.008)
    for i in range(4):
        prices[f"FLAT_{i}"] = walk(150.0, 0.0001, 0.003)

    return prices, set(prices.keys())


@pytest.fixture(scope="module")
def eval_report():
    prices, universe = _synth_universe()
    trading_dates = _calendar_dates(AS_OF, TOTAL_DAYS)[-SIM_DAYS:]
    evaluator = MultiYearEvaluator(
        families=[MomentumFamily(), ReversalFamily()],
        config=OrchestratorConfig(allow_legacy_heuristic_execution=True),
    )
    return evaluator.evaluate(prices, universe, trading_dates)


class TestEvaluationReport:
    def test_structure_complete(self, eval_report):
        r = eval_report
        assert isinstance(r, EvaluationReport)
        assert r.n_days == SIM_DAYS
        assert r.initial_nav == 1000000.0
        assert r.final_nav > 0
        assert math.isfinite(r.total_return_pct)
        assert math.isfinite(r.cagr_pct)
        assert math.isfinite(r.sharpe_ratio)
        assert r.max_drawdown_pct >= 0

    def test_signals_and_orders_generated(self, eval_report):
        assert eval_report.total_signals > 0
        assert eval_report.total_orders_submitted > 0

    def test_benchmark_and_excess_consistent(self, eval_report):
        r = eval_report
        assert math.isfinite(r.buy_and_hold_return_pct)
        assert r.excess_return_pct == pytest.approx(
            r.total_return_pct - r.buy_and_hold_return_pct, abs=0.01)

    def test_cagr_sign_matches_return_sign(self, eval_report):
        r = eval_report
        if abs(r.total_return_pct) > 0.01:
            assert (r.cagr_pct > 0) == (r.total_return_pct > 0)

    def test_verdict_and_disclaimer(self, eval_report):
        assert "no_profitability_conclusion" in eval_report.verdict or \
               "investigate" in eval_report.verdict
        assert "synthetic" in eval_report.disclaimer

    def test_empty_dates_raises(self):
        prices, universe = _synth_universe()
        evaluator = MultiYearEvaluator(families=[MomentumFamily()])
        with pytest.raises(ValueError):
            evaluator.evaluate(prices, universe, [])
