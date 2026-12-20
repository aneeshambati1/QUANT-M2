"""Tests for forecast-conditioned empirical joint scenarios."""
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest

from quant_next.discovery.forecast import (
    CalibrationMetrics,
    DistributionalForecast,
    DurationDistribution,
    ForecastDataGrade,
    HorizonForecast,
    QuantileEstimate,
)
from quant_next.portfolio.forecast_conditioning import (
    ScenarioConditioningRejected,
    condition_joint_scenarios,
)
from quant_next.portfolio.scenario_optimizer import (
    JointReturnScenario,
    JointScenarioSet,
)

A = uuid4()
B = uuid4()
CUTOFF = datetime(2025, 1, 2, 15, 30, tzinfo=timezone.utc)


def _forecast(instrument_id, *, reverse=False, sample_count=250, q00_es="-0.15"):
    q = (
        ("-0.10", "-0.04", "0.02", "0.08", "0.16")
        if not reverse
        else ("-0.20", "-0.08", "0.01", "0.07", "0.12")
    )
    expected_shortfall = Decimal(q00_es) if not reverse else Decimal("-0.25")
    return DistributionalForecast(
        instrument_id=instrument_id,
        cutoff_at=datetime(2025, 1, 2, 10, tzinfo=timezone.utc),
        model_version="calibrated-v1",
        feature_version="pit-feature-v1",
        snapshot_id=uuid4(),
        data_grade=ForecastDataGrade.VERIFIED_PIT,
        out_of_distribution_score=Decimal("0.05"),
        estimated_round_trip_cost=Decimal("0.001"),
        horizons=(HorizonForecast(
            horizon_sessions=63,
            expected_return=Decimal("0.03"),
            median_return=Decimal(q[2]),
            quantiles=tuple(
                QuantileEstimate(Decimal(level), Decimal(value))
                for level, value in zip(
                    ("0.05", "0.25", "0.50", "0.75", "0.95"), q
                )
            ),
            expected_shortfall_05=expected_shortfall,
            probability_positive=Decimal("0.55"),
            duration=DurationDistribution(
                expected_sessions=Decimal("63"),
                q10_sessions=Decimal("21"),
                q50_sessions=Decimal("63"),
                q90_sessions=Decimal("126"),
            ),
            calibration=CalibrationMetrics(
                sample_count=sample_count,
                calibrated=True,
                method="chronological-oof",
                training_cutoff=date(2023, 12, 31),
                evaluation_start=date(2024, 1, 1),
                evaluation_end=date(2024, 12, 31),
                horizon_sessions=63,
                model_version="calibrated-v1",
                conformal_interval_coverage=Decimal("0.90"),
                nominal_interval_coverage=Decimal("0.90"),
                mean_absolute_calibration_error=Decimal("0.02"),
            ),
        ),),
    )


def _scenarios():
    rows = []
    # A and B have opposite ranks. Conditioning must preserve that copula.
    for index, (a, b) in enumerate(zip(
        ("-0.10", "-0.02", "0.01", "0.03", "0.08"),
        ("0.08", "0.03", "0.01", "-0.02", "-0.10"),
    )):
        rows.append(JointReturnScenario(
            scenario_id=f"base-{index}",
            probability=Decimal("0.20"),
            cash_return=Decimal("0.0001"),
            instrument_returns={A: Decimal(a), B: Decimal(b)},
        ))
    return JointScenarioSet(
        scenario_set_id=uuid4(),
        cutoff_at=CUTOFF,
        horizon_sessions=63,
        generator_version="historical-bootstrap-v1",
        provenance_ref="fixture:pit-panel",
        scenarios=tuple(rows),
    )


def test_conditioning_replaces_marginals_and_preserves_rank_dependence():
    base = _scenarios()
    conditioned = condition_joint_scenarios(
        base, {A: _forecast(A), B: _forecast(B, reverse=True)}
    )

    assert conditioned.generator_version == "rank-copula-forecast-conditioned-v1"
    assert conditioned.scenario_set_id != base.scenario_set_id
    assert conditioned.cutoff_at == base.cutoff_at
    assert conditioned.horizon_sessions == base.horizon_sessions
    assert "forecast-marginals-sha256=" in conditioned.provenance_ref
    assert all(not scenario.path_cash_returns for scenario in conditioned.scenarios)
    assert sum(
        (scenario.probability for scenario in conditioned.scenarios), Decimal("0")
    ) == Decimal("1")

    ordered_a = sorted(
        conditioned.scenarios,
        key=lambda row: row.instrument_returns[A],
    )
    ordered_b = sorted(
        conditioned.scenarios,
        key=lambda row: row.instrument_returns[B],
    )
    assert [row.scenario_id for row in ordered_a] == [
        row.scenario_id for row in reversed(ordered_b)
    ]
    assert [row.cash_return for row in conditioned.scenarios] == [
        row.cash_return for row in base.scenarios
    ]


def test_lower_five_percent_tail_uses_expected_shortfall_endpoint():
    base = _scenarios()
    forecast = _forecast(A)
    conditioned = condition_joint_scenarios(
        base,
        {A: forecast, B: _forecast(B)},
    )
    # Five equiprobable scenarios have weighted mid-ranks .1/.3/.5/.7/.9.
    # The low end of the quantile curve is anchored by 2*ES05 - q05.
    low = min(row.instrument_returns[A] for row in conditioned.scenarios)
    expected_nodes_low = Decimal("-0.10") + (
        (Decimal("0.10") - Decimal("0.05")) / Decimal("0.20")
    ) * (Decimal("-0.04") - Decimal("-0.10"))
    assert low == expected_nodes_low


def test_conditioning_requires_exact_forecast_coverage():
    with pytest.raises(ScenarioConditioningRejected, match="coverage must match"):
        condition_joint_scenarios(_scenarios(), {A: _forecast(A)})


def test_conditioning_rejects_uncalibrated_or_under_sampled_forecasts():
    with pytest.raises(ScenarioConditioningRejected, match="not allocation eligible"):
        condition_joint_scenarios(
            _scenarios(), {A: _forecast(A, sample_count=10), B: _forecast(B)}
        )


def test_conditioning_rejects_forecasts_newer_than_scenario_cutoff():
    forecast = _forecast(A)
    from dataclasses import replace

    too_new = replace(
        forecast, cutoff_at=datetime(2025, 1, 3, 10, tzinfo=timezone.utc)
    )
    with pytest.raises(ScenarioConditioningRejected, match="newer than"):
        condition_joint_scenarios(
            _scenarios(), {A: too_new, B: _forecast(B)}
        )


def test_conditioning_rejects_impossible_expected_shortfall_support():
    with pytest.raises(ScenarioConditioningRejected, match="invalid lower-tail support"):
        condition_joint_scenarios(
            _scenarios(),
            {A: _forecast(A, q00_es="-0.60"), B: _forecast(B)},
        )



def test_conditioning_keeps_equal_historical_returns_tied():
    base = _scenarios()
    tied = JointScenarioSet(
        scenario_set_id=uuid4(),
        cutoff_at=base.cutoff_at,
        horizon_sessions=base.horizon_sessions,
        generator_version=base.generator_version,
        provenance_ref=base.provenance_ref,
        scenarios=tuple(
            JointReturnScenario(
                scenario_id=row.scenario_id,
                probability=row.probability,
                cash_return=row.cash_return,
                instrument_returns={
                    A: Decimal("0.01"),
                    B: row.instrument_returns[B],
                },
            )
            for row in base.scenarios
        ),
    )
    conditioned = condition_joint_scenarios(
        tied, {A: _forecast(A), B: _forecast(B)}
    )
    assert len({row.instrument_returns[A] for row in conditioned.scenarios}) == 1
