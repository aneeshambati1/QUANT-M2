"""Integration test: MultiFamilyWalkForwardValidator on synthetic data.

SYNTHETIC DATA ONLY. Structural validation of the walk-forward framework.
"""
import pytest
import random
from datetime import date, timedelta
from decimal import Decimal

from quant_next.evaluation.multi_family_wf import (
    MultiFamilyWalkForwardValidator, MultiFamilyWFReport, WFSplitResult,
)
from quant_next.discovery.momentum_family import MomentumFamily
from quant_next.discovery.reversal_family import ReversalFamily

AS_OF = date(2024, 12, 31)
TOTAL_DAYS = 500


def _calendar_dates(end, n):
    return [end - timedelta(days=n - 1 - i) for i in range(n)]


def _synth_universe():
    rng = random.Random(42)
    dates = _calendar_dates(AS_OF, TOTAL_DAYS)
    prices = {}
    for i in range(8):
        drift = 0.002 if i < 4 else -0.002
        p = 100.0
        series = []
        for d in dates:
            p *= (1 + rng.gauss(drift, 0.008))
            series.append((d, Decimal(str(round(max(p, 1.0), 2)))))
        prices[f"S{i}"] = series
    return prices, set(prices.keys())


@pytest.fixture(scope="module")
def wf_report():
    prices, universe = _synth_universe()
    all_dates = _calendar_dates(AS_OF, TOTAL_DAYS)
    validator = MultiFamilyWalkForwardValidator(
        families=[MomentumFamily(), ReversalFamily()],
        train_days=252, test_days=63, step_days=63,
    )
    return validator.run(prices, universe, all_dates)


class TestWFReportStructure:
    def test_report_fields_complete(self, wf_report):
        r = wf_report
        assert isinstance(r, MultiFamilyWFReport)
        assert r.n_splits >= 2
        assert r.train_days == 252
        assert r.test_days == 63
        assert len(r.families_tested) == 2
        assert "momentum_cross_sectional" in r.per_family_results
        assert "reversal_cross_sectional" in r.per_family_results

    def test_split_results_valid(self, wf_report):
        for fname, results in wf_report.per_family_results.items():
            assert len(results) == wf_report.n_splits
            for sr in results:
                assert isinstance(sr, WFSplitResult)
                assert sr.test_start > sr.train_end

    def test_combined_results_present(self, wf_report):
        assert len(wf_report.combined_results) == wf_report.n_splits

    def test_summary_aggregates(self, wf_report):
        s = wf_report.summary
        assert len(s) == 3
        for key, agg in s.items():
            assert "mean_return" in agg
            assert "mean_sharpe" in agg
            assert "positive_splits" in agg
            assert agg["total_splits"] == wf_report.n_splits

    def test_disclaimer_present(self, wf_report):
        assert "synthetic" in wf_report.disclaimer
        assert "no_profitability_conclusion" in wf_report.disclaimer

    def test_insufficient_dates_raises(self):
        prices, universe = _synth_universe()
        short_dates = _calendar_dates(AS_OF, 100)
        validator = MultiFamilyWalkForwardValidator(
            families=[MomentumFamily()], train_days=252, test_days=63)
        with pytest.raises(ValueError, match="Insufficient"):
            validator.run(prices, universe, short_dates)
