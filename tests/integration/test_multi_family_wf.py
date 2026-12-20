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


def test_walk_forward_uses_only_supplied_exchange_sessions():
    # Weekends are deliberately absent: the validator must not synthesize
    # calendar-day "sessions" between the supplied exchange sessions.
    sessions = []
    cursor = date(2026, 1, 1)
    while len(sessions) < 30:
        if cursor.weekday() < 5:
            sessions.append(cursor)
        cursor += timedelta(days=1)

    class CapturingValidator(MultiFamilyWalkForwardValidator):
        observed_windows = []

        def _run_split(
            self, families, adjusted_prices, universe, test_start, test_end,
            initial_cash, instrument_ids, volumes, volatilities, all_dates,
        ):
            selected = [day for day in all_dates if test_start <= day <= test_end]
            self.observed_windows.append(selected)
            return self._empty_result()

    validator = CapturingValidator(
        families=[MomentumFamily()], train_days=10, test_days=5, step_days=5,
    )
    report = validator.run(
        adjusted_prices={}, universe={"SYNTH"}, all_dates=sessions,
    )

    assert report.n_splits > 0
    assert validator.observed_windows
    for window in validator.observed_windows:
        assert all(day in sessions for day in window)
        assert all(day.weekday() < 5 for day in window)
        assert len(window) == 5


def test_walk_forward_does_not_convert_failed_split_into_zero_return(monkeypatch):
    from quant_next.evaluation import multi_family_wf

    validator = MultiFamilyWalkForwardValidator(
        families=[MomentumFamily()], train_days=10, test_days=5, step_days=5,
    )

    def fail_simulation(*args, **kwargs):
        raise ValueError("synthetic simulation failure")

    monkeypatch.setattr(multi_family_wf.SimulationHarness, "run", fail_simulation)

    start = date(2026, 2, 2)
    with pytest.raises(RuntimeError, match="walk-forward split simulation failed"):
        validator._run_split(
            [MomentumFamily()],
            {},
            set(),
            start,
            start,
            Decimal("1000000"),
            {},
            {},
            {},
            [start],
        )


@pytest.mark.parametrize(
    "bad_dates, error, message",
    [
        ([date(2026, 1, 2), date(2026, 1, 1)], ValueError, "strictly increasing"),
        ([date(2026, 1, 1), date(2026, 1, 1)], ValueError, "strictly increasing"),
        ([date(2026, 1, 1), "2026-01-02"], TypeError, "datetime.date"),
    ],
)
def test_walk_forward_rejects_invalid_exchange_session_calendar(bad_dates, error, message):
    validator = MultiFamilyWalkForwardValidator(
        families=[MomentumFamily()], train_days=1, test_days=1, step_days=1,
    )
    with pytest.raises(error, match=message):
        validator.run(adjusted_prices={}, universe={"SYNTH"}, all_dates=bad_dates)

def test_walk_forward_constructor_rejects_empty_or_duplicate_families():
    with pytest.raises(ValueError, match="non-empty sequence"):
        MultiFamilyWalkForwardValidator(families=[])
    with pytest.raises(ValueError, match="names must be unique"):
        MultiFamilyWalkForwardValidator(
            families=[MomentumFamily(), MomentumFamily()]
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("train_days", 0),
        ("train_days", True),
        ("test_days", -1),
        ("step_days", 0),
        ("step_days", 1.5),
    ],
)
def test_walk_forward_constructor_rejects_invalid_window_sizes(field, value):
    kwargs = {field: value}
    with pytest.raises(ValueError, match=f"{field} must be a positive integer"):
        MultiFamilyWalkForwardValidator(
            families=[MomentumFamily()],
            **kwargs,
        )


def test_walk_forward_constructor_rejects_non_family_values():
    with pytest.raises(TypeError, match="DiscoveryFamily"):
        MultiFamilyWalkForwardValidator(families=[object()])

def test_walk_forward_rejects_unknown_data_grade_and_malformed_universe():
    validator = MultiFamilyWalkForwardValidator(families=[MomentumFamily()])
    with pytest.raises(ValueError, match="data_type must be exactly"):
        validator.run(
            adjusted_prices={},
            universe={"A"},
            all_dates=[date(2026, 1, 1), date(2026, 1, 2)],
            data_type="synthtic",
        )
    with pytest.raises(ValueError, match="non-empty set"):
        validator.run(
            adjusted_prices={},
            universe=set(),
            all_dates=[date(2026, 1, 1), date(2026, 1, 2)],
        )
    with pytest.raises(TypeError, match="non-empty strings"):
        validator.run(
            adjusted_prices={},
            universe={""},
            all_dates=[date(2026, 1, 1), date(2026, 1, 2)],
        )
