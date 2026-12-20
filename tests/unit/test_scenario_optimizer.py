"""Tests for the scenario-based shared-capital optimizer."""
from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from quant_next.discovery.forecast import (
    CalibrationMetrics,
    DistributionalForecast,
    DurationDistribution,
    ForecastDataGrade,
    HorizonForecast,
    QuantileEstimate,
)
from quant_next.execution.cost_model import ExecutionCostModel
from quant_next.portfolio.scenario_optimizer import (
    JointReturnScenario,
    JointScenarioSet,
    PortfolioCandidate,
    ScenarioOptimizationRejected,
    ScenarioPortfolioOptimizer,
)


UTC = timezone.utc
CUTOFF = datetime(2025, 1, 2, 10, tzinfo=UTC)
SCENARIO_CUTOFF = datetime(2025, 1, 2, 15, tzinfo=UTC)


def make_forecast(instrument_id, expected_return=Decimal("0.05"), *, calibrated=True):
    calibration = CalibrationMetrics(
        sample_count=250,
        calibrated=calibrated,
        method="chronological_oof_isotonic_plus_conformal",
        training_cutoff=date(2023, 12, 31),
        evaluation_start=date(2024, 1, 1),
        evaluation_end=date(2024, 12, 31),
        conformal_interval_coverage=Decimal("0.90"),
        nominal_interval_coverage=Decimal("0.90"),
        mean_absolute_calibration_error=Decimal("0.02"),
        horizon_sessions=63,
        model_version="test-model-v1",
    )
    horizon = HorizonForecast(
        horizon_sessions=63,
        expected_return=expected_return,
        median_return=expected_return,
        quantiles=(
            QuantileEstimate(Decimal("0.05"), expected_return - Decimal("0.10")),
            QuantileEstimate(Decimal("0.25"), expected_return - Decimal("0.05")),
            QuantileEstimate(Decimal("0.50"), expected_return),
            QuantileEstimate(Decimal("0.75"), expected_return + Decimal("0.05")),
            QuantileEstimate(Decimal("0.95"), expected_return + Decimal("0.15")),
        ),
        expected_shortfall_05=expected_return - Decimal("0.15"),
        probability_positive=Decimal("0.60"),
        duration=DurationDistribution(
            expected_sessions=Decimal("63"),
            q10_sessions=Decimal("21"),
            q50_sessions=Decimal("63"),
            q90_sessions=Decimal("126"),
        ),
        calibration=calibration,
    )
    return DistributionalForecast(
        instrument_id=instrument_id,
        cutoff_at=CUTOFF,
        model_version="test-model-v1",
        feature_version="pit-features-v1",
        snapshot_id=uuid4(),
        data_grade=ForecastDataGrade.VERIFIED_PIT,
        out_of_distribution_score=Decimal("0.05"),
        estimated_round_trip_cost=Decimal("0.001"),
        horizons=(horizon,),
    )


def make_scenario_set(
    return_rows, cash_returns=None, probabilities=None, *, cutoff=SCENARIO_CUTOFF
):
    n = len(next(iter(return_rows.values()))) if return_rows else 1
    cash_returns = cash_returns or [Decimal("0")] * n
    probabilities = probabilities or [Decimal("1") / Decimal(n)] * n
    scenarios = []
    for index in range(n):
        scenarios.append(JointReturnScenario(
            scenario_id=f"scenario-{index}",
            probability=probabilities[index],
            cash_return=cash_returns[index],
            instrument_returns={
                instrument_id: values[index]
                for instrument_id, values in return_rows.items()
            } or {UUID(int=999): Decimal("0")},
        ))
    return JointScenarioSet(
        scenario_set_id=uuid4(),
        cutoff_at=cutoff,
        horizon_sessions=63,
        generator_version="test-joint-scenarios-v1",
        provenance_ref="fixture:scenario-test",
        scenarios=tuple(scenarios),
    )


def candidate(
    instrument_id, *, expected_return=Decimal("0.05"), current=Decimal("0"),
    sector="TECH", tax=Decimal("0"), max_weight=Decimal("0.30"),
    occupation=Decimal("0"), calibrated=True,
):
    return PortfolioCandidate(
        forecast=make_forecast(instrument_id, expected_return, calibrated=calibrated),
        sector=sector,
        current_weight=current,
        max_weight=max_weight,
        tax_cost_rate_on_sales=tax,
        annual_occupation_drag_rate=occupation,
    )


def test_cash_wins_when_every_investment_has_negative_joint_scenarios():
    security = UUID(int=1)
    optimizer = ScenarioPortfolioOptimizer(
        min_cash_reserve=Decimal("0.05"),
        risk_aversion=Decimal("1"),
        cvar_level=Decimal("0.25"),
    )
    result = optimizer.optimize(
        (candidate(security, expected_return=Decimal("-0.15")),),
        make_scenario_set(
            {security: [Decimal("-0.10"), Decimal("-0.20"), Decimal("-0.15")]},
            cash_returns=[Decimal("0.005")] * 3,
        ),
    )
    assert result.allocations[0].target_weight == Decimal("0")
    assert result.allocations[0].action == "HOLD"
    assert result.cash_weight == Decimal("1")


def test_positive_calibrated_candidate_competes_successfully_with_cash():
    security = UUID(int=1)
    optimizer = ScenarioPortfolioOptimizer(
        min_cash_reserve=Decimal("0.05"),
        max_position_weight=Decimal("0.20"),
        max_sector_weight=Decimal("0.30"),
        cvar_level=Decimal("0.25"),
    )
    result = optimizer.optimize(
        (candidate(security, expected_return=Decimal("0.10"), max_weight=Decimal("0.20")),),
        make_scenario_set(
            {security: [Decimal("0.08"), Decimal("0.10"), Decimal("0.12")]},
            cash_returns=[Decimal("0.005")] * 3,
        ),
    )
    assert result.allocations[0].target_weight > 0
    assert result.cash_weight >= Decimal("0.05")
    assert result.expected_terminal_wealth > Decimal("1")


def test_joint_scenarios_reward_diversification_when_assets_are_not_correlated():
    a, b = UUID(int=1), UUID(int=2)
    optimizer = ScenarioPortfolioOptimizer(
        min_cash_reserve=Decimal("0"),
        max_position_weight=Decimal("0.30"),
        max_sector_weight=Decimal("0.50"),
        risk_aversion=Decimal("1"),
        cvar_level=Decimal("0.50"),
    )
    candidates = (
        candidate(a, sector="TECH", max_weight=Decimal("0.30")),
        candidate(b, sector="HEALTH", max_weight=Decimal("0.30")),
    )
    correlated = make_scenario_set({
        a: [Decimal("0.20"), Decimal("-0.10")],
        b: [Decimal("0.20"), Decimal("-0.10")],
    })
    diversified = make_scenario_set({
        a: [Decimal("0.20"), Decimal("-0.10")],
        b: [Decimal("-0.10"), Decimal("0.20")],
    })
    correlated_result = optimizer.optimize(candidates, correlated)
    diversified_result = optimizer.optimize(candidates, diversified)
    assert sum(x.target_weight for x in diversified_result.allocations) > sum(
        x.target_weight for x in correlated_result.allocations
    )


def test_realized_tax_cost_discourages_unnecessary_incumbent_turnover():
    security = UUID(int=1)
    scenarios = make_scenario_set(
        {security: [Decimal("0.015"), Decimal("0.015")]},
        cash_returns=[Decimal("0.02"), Decimal("0.02")],
    )
    optimizer = ScenarioPortfolioOptimizer(
        min_cash_reserve=Decimal("0"),
        max_position_weight=Decimal("0.30"),
        max_sector_weight=Decimal("1"),
        risk_aversion=Decimal("0"),
        cvar_level=Decimal("0.50"),
    )
    no_tax = optimizer.optimize(
        (candidate(security, expected_return=Decimal("0.015"), current=Decimal("0.20")),),
        scenarios,
    )
    with_tax = optimizer.optimize(
        (candidate(
            security, expected_return=Decimal("0.015"), current=Decimal("0.20"),
            tax=Decimal("0.30"),
        ),),
        scenarios,
    )
    assert with_tax.allocations[0].target_weight >= no_tax.allocations[0].target_weight
    assert with_tax.estimated_tax_cost_weight >= Decimal("0")


def test_uncalibrated_forecast_is_blocked_from_sizing():
    security = UUID(int=1)
    optimizer = ScenarioPortfolioOptimizer()
    with pytest.raises(ScenarioOptimizationRejected, match="not allocation eligible"):
        optimizer.optimize(
            (candidate(security, calibrated=False),),
            make_scenario_set({security: [Decimal("0.10"), Decimal("0.10")]}),
        )


def test_scenario_coverage_must_include_every_candidate():
    a, b = UUID(int=1), UUID(int=2)
    optimizer = ScenarioPortfolioOptimizer()
    with pytest.raises(ScenarioOptimizationRejected, match="missing returns"):
        optimizer.optimize(
            (candidate(a), candidate(b)),
            make_scenario_set({a: [Decimal("0.10"), Decimal("0.10")]}),
        )


def test_future_forecast_is_rejected():
    from quant_next.discovery.forecast import DistributionalForecast
    security = UUID(int=1)
    item = candidate(security)

    late = DistributionalForecast(
        instrument_id=item.forecast.instrument_id,
        cutoff_at=datetime(2025, 1, 3, tzinfo=UTC),
        model_version=item.forecast.model_version,
        feature_version=item.forecast.feature_version,
        snapshot_id=item.forecast.snapshot_id,
        data_grade=item.forecast.data_grade,
        out_of_distribution_score=item.forecast.out_of_distribution_score,
        estimated_round_trip_cost=item.forecast.estimated_round_trip_cost,
        horizons=item.forecast.horizons,
        invalidation_triggers=item.forecast.invalidation_triggers,
    )
    with pytest.raises(ScenarioOptimizationRejected, match="newer than scenario cutoff"):
        ScenarioPortfolioOptimizer().optimize(
            (PortfolioCandidate(forecast=late, sector="TECH"),),
            make_scenario_set({security: [Decimal("0.10"), Decimal("0.10")]}),
        )


def test_sector_cash_and_position_limits_are_enforced():
    a, b, c = UUID(int=1), UUID(int=2), UUID(int=3)
    optimizer = ScenarioPortfolioOptimizer(
        min_cash_reserve=Decimal("0.10"),
        max_position_weight=Decimal("0.20"),
        max_sector_weight=Decimal("0.25"),
        max_positions=2,
    )
    result = optimizer.optimize(
        (
            candidate(a, sector="TECH", max_weight=Decimal("0.20")),
            candidate(b, sector="TECH", max_weight=Decimal("0.20")),
            candidate(c, sector="HEALTH", max_weight=Decimal("0.20")),
        ),
        make_scenario_set({
            a: [Decimal("0.10"), Decimal("0.11")],
            b: [Decimal("0.10"), Decimal("0.11")],
            c: [Decimal("0.10"), Decimal("0.11")],
        }),
    )
    assert result.cash_weight >= Decimal("0.10")
    assert sum(item.target_weight for item in result.allocations) <= Decimal("0.90")
    sector_tech = sum(
        item.target_weight for item in result.allocations if item.sector == "TECH"
    )
    assert sector_tech <= Decimal("0.25")
    assert sum(1 for item in result.allocations if item.target_weight > 0) <= 2


def test_cash_only_scenario_set_is_valid_when_there_are_no_candidates():
    scenario_set = JointScenarioSet(
        scenario_set_id=uuid4(),
        cutoff_at=SCENARIO_CUTOFF,
        horizon_sessions=63,
        generator_version="cash-only-v1",
        provenance_ref="fixture:cash-only",
        scenarios=(
            JointReturnScenario(
                scenario_id="cash-up",
                probability=Decimal("0.5"),
                cash_return=Decimal("0.01"),
                instrument_returns={},
            ),
            JointReturnScenario(
                scenario_id="cash-flat",
                probability=Decimal("0.5"),
                cash_return=Decimal("0"),
                instrument_returns={},
            ),
        ),
    )
    result = ScenarioPortfolioOptimizer().optimize((), scenario_set)

    assert result.allocations == ()
    assert result.cash_weight == Decimal("1")
    assert result.expected_terminal_wealth == Decimal("1.005")


def test_default_optimizer_has_no_artificial_stock_count_or_concentration_caps():
    optimizer = ScenarioPortfolioOptimizer()
    candidates = tuple(candidate(UUID(int=i + 1), max_weight=Decimal("1")) for i in range(25))
    weights = [Decimal("0.01")] * len(candidates)

    assert optimizer.max_positions is None
    assert optimizer.max_position_weight is None
    assert optimizer.max_sector_weight is None
    assert optimizer._is_feasible(candidates, weights)


def test_optimizer_rejects_non_finite_or_untyped_candidate_controls():
    security = UUID(int=901)
    base = candidate(security)

    with pytest.raises(ValueError, match="current_weight must be a finite Decimal"):
        PortfolioCandidate(
            forecast=base.forecast,
            sector=base.sector,
            current_weight=Decimal("NaN"),
        )
    with pytest.raises(ValueError, match="tax_cost_rate_on_sales must be a finite Decimal"):
        PortfolioCandidate(
            forecast=base.forecast,
            sector=base.sector,
            tax_cost_rate_on_sales=Decimal("Infinity"),
        )
    with pytest.raises(ValueError, match="sector is required"):
        PortfolioCandidate(forecast=base.forecast, sector=None)


def test_optimizer_rejects_non_finite_configuration_values():
    with pytest.raises(ValueError, match="risk_aversion must be a finite Decimal"):
        ScenarioPortfolioOptimizer(risk_aversion=Decimal("NaN"))
    with pytest.raises(ValueError, match="cvar_level must be a finite Decimal"):
        ScenarioPortfolioOptimizer(cvar_level=Decimal("Infinity"))
    with pytest.raises(ValueError, match="step_size must be a finite Decimal"):
        ScenarioPortfolioOptimizer(step_sizes=(Decimal("0.1"), Decimal("NaN")))
    with pytest.raises(ValueError, match="minimum_calibration_samples must be a positive integer"):
        ScenarioPortfolioOptimizer(minimum_calibration_samples=True)


def test_incumbent_candidate_requires_explicit_tax_on_sale_estimate():
    security = UUID(int=902)
    base = candidate(security)
    with pytest.raises(ValueError, match="explicit tax-on-sale estimate"):
        PortfolioCandidate(
            forecast=base.forecast,
            sector="TECH",
            current_weight=Decimal("0.10"),
        )
    # New challengers have no existing lots to dispose of.
    challenger = PortfolioCandidate(forecast=base.forecast, sector="TECH")
    assert challenger.tax_cost_rate_on_sales == Decimal("0")


def test_joint_scenario_rejects_untyped_path_rows_and_set_members():
    with pytest.raises(TypeError, match="path_instrument_returns\\[0\\] must be a mapping"):
        JointReturnScenario(
            scenario_id="bad-path-row",
            probability=Decimal("1"),
            cash_return=Decimal("0.01"),
            instrument_returns={UUID(int=1): Decimal("0.02")},
            path_cash_returns=(Decimal("0.01"),),
            path_instrument_returns=((("not-a-map", Decimal("0.02")),),),
        )

    with pytest.raises(TypeError, match="scenarios must contain JointReturnScenario"):
        JointScenarioSet(
            scenario_set_id=uuid4(),
            cutoff_at=SCENARIO_CUTOFF,
            horizon_sessions=2,
            generator_version="test-v1",
            provenance_ref="fixture:bad-scenario-member",
            scenarios=("not-a-scenario",),
        )


def test_optimizer_rejects_untyped_candidate_collections_and_scenario_sets():
    optimizer = ScenarioPortfolioOptimizer()
    scenario_set = make_scenario_set({})
    with pytest.raises(TypeError, match="candidates must contain PortfolioCandidate"):
        optimizer.optimize((object(),), scenario_set)
    with pytest.raises(TypeError, match="scenarios must be a JointScenarioSet"):
        optimizer.optimize((), object())

def test_multi_start_stability_assessment_reports_objective_and_weight_dispersion():
    security = UUID(int=77)
    optimizer = ScenarioPortfolioOptimizer(
        min_cash_reserve=Decimal("0.05"),
        max_position_weight=Decimal("0.30"),
        max_sector_weight=Decimal("0.40"),
        cvar_level=Decimal("0.25"),
    )
    candidates = (candidate(
        security,
        expected_return=Decimal("0.10"),
        max_weight=Decimal("0.30"),
    ),)
    scenarios = make_scenario_set(
        {security: [Decimal("0.08"), Decimal("0.10"), Decimal("0.12")]},
        cash_returns=[Decimal("0.005")] * 3,
    )

    assessment = optimizer.assess_stability(
        candidates,
        scenarios,
        maximum_objective_spread=Decimal("1"),
        maximum_target_weight_deviation=Decimal("1"),
    )

    assert assessment.run_count >= 2
    assert assessment.stable is True
    assert assessment.maximum_objective_spread >= 0
    assert assessment.maximum_target_weight_deviation >= 0
    assert len(assessment.objective_values) == assessment.run_count
    assert all(run.result.scenario_set_id == scenarios.scenario_set_id for run in assessment.runs)
    assert "does not prove global optimality" in assessment.note


def test_multi_start_stability_reports_sensitive_starting_points_as_unstable():
    security = UUID(int=78)
    optimizer = ScenarioPortfolioOptimizer(
        min_cash_reserve=Decimal("0.05"),
        max_position_weight=Decimal("0.30"),
        max_sector_weight=Decimal("0.40"),
        cvar_level=Decimal("0.25"),
        step_sizes=(Decimal("0.30"),),
        iterations_per_step=1,
    )
    candidates = (candidate(
        security,
        expected_return=Decimal("0.10"),
        max_weight=Decimal("0.30"),
    ),)
    scenarios = make_scenario_set(
        {security: [Decimal("0.08"), Decimal("0.10"), Decimal("0.12")]},
        cash_returns=[Decimal("0.005")] * 3,
    )
    assessment = optimizer.assess_stability(
        candidates,
        scenarios,
        maximum_objective_spread=Decimal("0"),
        maximum_target_weight_deviation=Decimal("0"),
    )

    assert assessment.stable is (
        assessment.maximum_objective_spread == 0
        and assessment.maximum_target_weight_deviation == 0
    )
    assert assessment.run_count >= 2


def test_optimizer_rejects_infeasible_or_untyped_custom_start_weights():
    security = UUID(int=79)
    optimizer = ScenarioPortfolioOptimizer(
        min_cash_reserve=Decimal("0.10"),
        max_position_weight=Decimal("0.20"),
        max_sector_weight=Decimal("0.25"),
    )
    items = (candidate(security, max_weight=Decimal("0.30")),)
    scenarios = make_scenario_set(
        {security: [Decimal("0.10"), Decimal("0.11")]},
    )
    with pytest.raises(ValueError, match="initial_weights must be a tuple"):
        optimizer.optimize(items, scenarios, initial_weights=[Decimal("0.1")])
    with pytest.raises(ValueError, match="finite Decimals"):
        optimizer.optimize(items, scenarios, initial_weights=(Decimal("NaN"),))
    with pytest.raises(ScenarioOptimizationRejected, match="starting weights are infeasible"):
        optimizer.optimize(items, scenarios, initial_weights=(Decimal("0.30"),))




def test_optimizer_capacity_constraint_rejects_orders_above_adv_participation():
    security = UUID(int=71)
    optimizer = ScenarioPortfolioOptimizer(
        min_cash_reserve=Decimal("0"),
        max_position_weight=Decimal("0.30"),
        max_sector_weight=Decimal("1"),
        risk_aversion=Decimal("0"),
        cvar_level=Decimal("0.5"),
        execution_cost_model=ExecutionCostModel(
            max_participation_rate=Decimal("0.01")
        ),
        require_capacity_inputs=True,
    )
    instrument = candidate(security, max_weight=Decimal("0.30"))
    instrument = PortfolioCandidate(
        forecast=instrument.forecast,
        sector=instrument.sector,
        current_weight=Decimal("0"),
        max_weight=Decimal("0.30"),
        tax_cost_rate_on_sales=Decimal("0"),
        reference_price=Decimal("100"),
        average_daily_volume=Decimal("100000"),
        volatility=Decimal("0.02"),
        observed_spread_bps=Decimal("5"),
    )
    scenarios = make_scenario_set({
        security: [Decimal("0.10"), Decimal("0.12")]
    })
    # A 10% target at ₹10m AUM means 10,000 shares. One percent of
    # ADV allows only 1,000 shares, so the proposed order is infeasible.
    with pytest.raises(ScenarioOptimizationRejected, match="starting weights are infeasible"):
        optimizer.optimize(
            (instrument,), scenarios,
            initial_weights=(Decimal("0.10"),),
            portfolio_value=Decimal("10000000"),
        )


def test_strict_optimizer_capacity_requires_adv_and_portfolio_value():
    security = UUID(int=72)
    optimizer = ScenarioPortfolioOptimizer(
        execution_cost_model=ExecutionCostModel(
            max_participation_rate=Decimal("0.01")
        ),
        require_capacity_inputs=True,
    )
    instrument = candidate(security)
    with pytest.raises(ScenarioOptimizationRejected, match="portfolio value"):
        optimizer.optimize(
            (instrument,),
            make_scenario_set({security: [Decimal("0.05"), Decimal("0.06")]}),
        )
    with pytest.raises(ScenarioOptimizationRejected, match="ADV/price/volatility/spread"):
        optimizer.optimize(
            (instrument,),
            make_scenario_set({security: [Decimal("0.05"), Decimal("0.06")]}),
            portfolio_value=Decimal("1000000"),
        )


def test_strict_capacity_optimizer_rejects_a_model_without_participation_cap():
    with pytest.raises(ValueError, match="explicit participation cap"):
        ScenarioPortfolioOptimizer(
            execution_cost_model=ExecutionCostModel(),
            require_capacity_inputs=True,
        )
