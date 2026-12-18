from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from quant_next.bot.paper_bot import PaperBotConfig, PaperMarketQuote
from quant_next.discovery.base import DiscoverySignal, SignalStrength
from quant_next.discovery.forecast import (
    CalibrationMetrics,
    DistributionalForecast,
    DurationDistribution,
    ForecastDataGrade,
    HorizonForecast,
    QuantileEstimate,
)
from quant_next.evaluation.experiment_manifest import ExperimentManifest
from quant_next.evaluation.trial_ledger import SQLiteTrialLedger
from quant_next.paper.broker import PaperBrokerConfig
from quant_next.market_state.aggregate import AggregateMarketState, MarketRegime
from quant_next.research.mechanism_spec import MechanismHorizon
from quant_next.portfolio.scenario_generation import (
    HistoricalReturnObservation,
    PITHistoricalReturnPanel,
)
from quant_next.evaluation.canonical_backtest import (
    BacktestPreRegistration,
    CanonicalBacktestRejected,
    CanonicalBacktestResult,
    CanonicalBacktestSession,
    CanonicalEngineBacktester,
    build_pit_return_panel,
    pit_panel_decision_hash,
)
from quant_next.portfolio.scenario_generation import HistoricalReturnObservation


def _row(day, available_at, value):
    return HistoricalReturnObservation(
        session_date=day,
        cash_return=Decimal("0.0001"),
        instrument_returns={UUID(int=1): Decimal(value)},
        available_at=available_at,
    )


def test_future_files_and_late_corrections_do_not_change_pit_hash():
    cutoff = datetime.fromisoformat("2026-01-10T16:00:00+05:30")
    base = _row(date(2026, 1, 9), datetime.fromisoformat("2026-01-09T18:00:00+05:30"), "0.01")
    late_correction = _row(date(2026, 1, 9), datetime.fromisoformat("2026-01-11T09:00:00+05:30"), "-0.20")
    future_session = HistoricalReturnObservation(
        session_date=date(2026, 1, 12),
        cash_return=Decimal("0"),
        instrument_returns={UUID(int=1): Decimal("0.40")},
        available_at=None,
    )
    original = build_pit_return_panel(
        cutoff_at=cutoff, provenance_ref="fixture://prices/v1",
        instrument_ids=(UUID(int=1),), observations=(base,),
    )
    appended = build_pit_return_panel(
        cutoff_at=cutoff, provenance_ref="fixture://prices/v1",
        instrument_ids=(UUID(int=1),), observations=(base, late_correction, future_session),
    )
    assert pit_panel_decision_hash(original) == pit_panel_decision_hash(appended)


def test_correction_changes_pit_hash_only_after_it_becomes_available():
    cutoff_before = datetime.fromisoformat("2026-01-10T16:00:00+05:30")
    cutoff_after = datetime.fromisoformat("2026-01-12T16:00:00+05:30")
    base = _row(date(2026, 1, 9), datetime.fromisoformat("2026-01-09T18:00:00+05:30"), "0.01")
    correction = _row(date(2026, 1, 9), datetime.fromisoformat("2026-01-11T09:00:00+05:30"), "-0.02")
    before = build_pit_return_panel(
        cutoff_at=cutoff_before, provenance_ref="fixture://prices/v1",
        instrument_ids=(UUID(int=1),), observations=(base, correction),
    )
    after = build_pit_return_panel(
        cutoff_at=cutoff_after, provenance_ref="fixture://prices/v1",
        instrument_ids=(UUID(int=1),), observations=(base, correction),
    )
    assert pit_panel_decision_hash(before) != pit_panel_decision_hash(after)
    assert after.observations[0].instrument_returns[UUID(int=1)] == Decimal("-0.02")


def test_ambiguous_same_time_revision_fails_closed():
    cutoff = datetime.fromisoformat("2026-01-10T16:00:00+05:30")
    available = datetime.fromisoformat("2026-01-09T18:00:00+05:30")
    with pytest.raises(CanonicalBacktestRejected, match="ambiguous"):
        build_pit_return_panel(
            cutoff_at=cutoff, provenance_ref="fixture://prices/v1",
            instrument_ids=(UUID(int=1),),
            observations=(
                _row(date(2026, 1, 9), available, "0.01"),
                _row(date(2026, 1, 9), available, "0.02"),
            ),
        )


def test_unknown_availability_is_not_assumed_to_be_known():
    cutoff = datetime.fromisoformat("2026-01-10T16:00:00+05:30")
    row = HistoricalReturnObservation(
        session_date=date(2026, 1, 9), cash_return=Decimal("0"),
        instrument_returns={UUID(int=1): Decimal("0.01")}, available_at=None,
    )
    with pytest.raises(CanonicalBacktestRejected, match="availability timestamp"):
        build_pit_return_panel(
            cutoff_at=cutoff, provenance_ref="fixture://prices/v1",
            instrument_ids=(UUID(int=1),), observations=(row,),
        )


def test_preregistration_rejects_a_vague_kill_rule():
    with pytest.raises(ValueError):
        BacktestPreRegistration(
            minimum_net_excess_return=Decimal("0"),
            maximum_drawdown=Decimal("0.2"),
            trial_budget=10,
            kill_rule="stop",
        )
    policy = BacktestPreRegistration(
        minimum_net_excess_return=Decimal("0.02"),
        maximum_drawdown=Decimal("0.20"),
        trial_budget=30,
        kill_rule="Stop if net excess return falls below 2% or drawdown exceeds 20%.",
    )
    assert policy.benchmark_id == "NIFTY_500_TRI"


def test_decision_hash_ignores_archive_location_and_future_inventory_metadata():
    cutoff = datetime.fromisoformat("2026-01-10T16:00:00+05:30")
    row = _row(
        date(2026, 1, 9),
        datetime.fromisoformat("2026-01-09T18:00:00+05:30"),
        "0.01",
    )
    first = build_pit_return_panel(
        cutoff_at=cutoff,
        provenance_ref="archive://snapshot-v1",
        instrument_ids=(UUID(int=1),),
        observations=(row,),
    )
    later_archive = build_pit_return_panel(
        cutoff_at=cutoff,
        provenance_ref="archive://snapshot-v2-with-future-files",
        instrument_ids=(UUID(int=1),),
        observations=(row,),
    )
    assert pit_panel_decision_hash(first) == pit_panel_decision_hash(later_archive)


def test_cost_stress_scales_two_sided_quotes_without_changing_midpoint():
    quote = PaperMarketQuote(
        security_id=UUID(int=9),
        symbol="TEST",
        exchange="NSE",
        timestamp=datetime.fromisoformat("2026-01-10T15:30:00+05:30"),
        last_price=Decimal("100.00"),
        bid=Decimal("99.95"),
        ask=Decimal("100.05"),
        volume=100_000,
        volatility=Decimal("0.02"),
        tick_size=Decimal("0.05"),
        average_daily_volume=Decimal("150000"),
    )
    scaled = CanonicalEngineBacktester._scale_quote_spread(
        quote, Decimal("2")
    )
    assert scaled.bid == Decimal("99.90")
    assert scaled.ask == Decimal("100.10")
    assert (scaled.bid + scaled.ask) / Decimal("2") == Decimal("100.00")


IST = timezone(timedelta(hours=5, minutes=30))


def _forecast_for_runner(security_id, cutoff):
    horizon = HorizonForecast(
        horizon_sessions=63,
        expected_return=Decimal("0.08"),
        median_return=Decimal("0.06"),
        quantiles=(
            QuantileEstimate(Decimal("0.05"), Decimal("-0.08")),
            QuantileEstimate(Decimal("0.25"), Decimal("-0.02")),
            QuantileEstimate(Decimal("0.50"), Decimal("0.06")),
            QuantileEstimate(Decimal("0.75"), Decimal("0.10")),
            QuantileEstimate(Decimal("0.95"), Decimal("0.16")),
        ),
        expected_shortfall_05=Decimal("-0.12"),
        probability_positive=Decimal("0.65"),
        duration=DurationDistribution(
            expected_sessions=Decimal("63"),
            q10_sessions=Decimal("21"),
            q50_sessions=Decimal("63"),
            q90_sessions=Decimal("126"),
        ),
        calibration=CalibrationMetrics(
            sample_count=250,
            calibrated=True,
            method="chronological_oof_plus_conformal",
            training_cutoff=date(2023, 12, 31),
            evaluation_start=date(2024, 1, 1),
            evaluation_end=date(2024, 12, 31),
            horizon_sessions=63,
            model_version="canonical-backtest-test-v1",
            conformal_interval_coverage=Decimal("0.90"),
            nominal_interval_coverage=Decimal("0.90"),
            mean_absolute_calibration_error=Decimal("0.02"),
        ),
    )
    return DistributionalForecast(
        instrument_id=security_id,
        cutoff_at=cutoff,
        model_version="canonical-backtest-test-v1",
        feature_version="canonical-backtest-fixtures-v1",
        snapshot_id=uuid4(),
        data_grade=ForecastDataGrade.VERIFIED_PIT,
        out_of_distribution_score=Decimal("0.05"),
        estimated_round_trip_cost=Decimal("0.002"),
        horizons=(horizon,),
    )


def _runner_session(trade_day, security_id, *, has_prior_holding=False):
    cutoff = datetime.combine(trade_day, time(15, 0), tzinfo=IST)
    decision = datetime.combine(trade_day, time(15, 30), tzinfo=IST)
    rows = []
    for index in range(8):
        session_day = trade_day - timedelta(days=7 - index)
        rows.append(HistoricalReturnObservation(
            session_date=session_day,
            cash_return=Decimal("0"),
            instrument_returns={security_id: Decimal("0.001")},
            available_at=datetime.combine(session_day, time(15, 0), tzinfo=IST),
        ))
    panel = PITHistoricalReturnPanel(
        snapshot_id=uuid4(),
        cutoff_at=cutoff,
        provenance_ref=f"fixture:returns:{trade_day.isoformat()}",
        instrument_ids=(security_id,),
        observations=tuple(rows),
    )
    quote = PaperMarketQuote(
        security_id=security_id,
        symbol="TEST",
        exchange="NSE",
        timestamp=decision,
        last_price=Decimal("100.00"),
        bid=Decimal("99.95"),
        ask=Decimal("100.05"),
        volume=100_000,
        volatility=Decimal("0.02"),
        tick_size=Decimal("0.05"),
        average_daily_volume=Decimal("100000"),
    )
    return CanonicalBacktestSession(
        decision_at=decision,
        quotes=(quote,),
        forecasts=(_forecast_for_runner(security_id, cutoff - timedelta(minutes=5)),),
        return_panel=panel,
        sector_by_security={security_id: "INDUSTRIALS"},
        tax_cost_rate_on_sales=(
            {security_id: Decimal("0.001")} if has_prior_holding else {}
        ),
        tax_estimate_source_ref="fixture:tax-estimate-v1",
        tax_policy_grade="UNVERIFIED_TEST_FIXTURE",
        data_snapshot_id=f"fixture-data-{trade_day.isoformat()}",
        market_snapshot_id=f"fixture-market-{trade_day.isoformat()}",
        market_provenance_ref=f"fixture-market-source-{trade_day.isoformat()}",
        coverage_grade="SYNTHETIC_FIXTURE",
        delisted_security_count=0,
        cash_return_label="ZERO_YIELD_IDLE_CASH",
        nifty_500_tri_return=Decimal("0.005"),
        nifty_500_tri_source_ref="fixture:nifty-500-tri",
        investable_universe_return=Decimal("0.004"),
        investable_universe_source_ref="fixture:investable-universe",
    )


def test_canonical_engine_backtester_runs_same_paper_stack_across_aum_and_cost_bands(tmp_path):
    security_id = UUID(int=101)
    sessions = (
        _runner_session(date(2025, 1, 10), security_id),
        _runner_session(date(2025, 1, 13), security_id, has_prior_holding=True),
    )
    ledger = SQLiteTrialLedger(":memory:")
    manifest = ExperimentManifest(
        experiment_name="canonical-paper-stack-smoke",
        code_version="test-commit-123",
        data_snapshot_id="synthetic-fixture-v1",
        hypothesis="The paper decision stack replays deterministically on a synthetic PIT fixture.",
    )
    manifest.config_hash = manifest.compute_hash()
    broker_config = PaperBrokerConfig(
        market_fill_probability=Decimal("1"),
        limit_fill_probability=Decimal("1"),
        partial_fill_probability=Decimal("0"),
        circuit_lock_probability=Decimal("0"),
        random_seed=13,
    )
    bot_config = PaperBotConfig(
        scenario_count=4,
        block_length=2,
        minimum_history_sessions=8,
        max_quote_age=timedelta(minutes=2),
        max_forecast_age=timedelta(days=1),
        max_panel_age=timedelta(days=1),
        minimum_order_value=Decimal("0"),
        max_participation_rate=Decimal("0.01"),
        scenario_seed=17,
    )
    pre_registration = BacktestPreRegistration(
        minimum_net_excess_return=Decimal("-0.99"),
        maximum_drawdown=Decimal("1"),
        trial_budget=6,
        kill_rule="Stop when net excess return falls below the preregistered floor or drawdown exceeds the preregistered maximum.",
    )
    try:
        report = CanonicalEngineBacktester(
            trial_ledger=ledger,
            broker_config=broker_config,
            bot_config=bot_config,
            execution_journal_dir=tmp_path / "journals",
        ).run_grid(
            sessions,
            aum_levels=(Decimal("1000000"), Decimal("2000000")),
            cost_multipliers=(Decimal("1"), Decimal("2"), Decimal("3")),
            manifest=manifest,
            pre_registration=pre_registration,
        )
        assert report.trial_count == 6
        assert len(report.results) == 6
        assert report.failures == ()
        assert all(not result.promotion_eligible for result in report.results)
        assert all(__import__("pathlib").Path(result.execution_journal_ref).exists() for result in report.results)
        assert all(result.sessions == 2 for result in report.results)
        assert all(result.coverage_grades == ("SYNTHETIC_FIXTURE", "SYNTHETIC_FIXTURE") for result in report.results)
        assert all(result.delisted_security_counts == (0, 0) for result in report.results)
        assert all(result.fee_schedule_grade == "unverified_legacy_estimate" for result in report.results)
        assert ledger.total_trials() == 6
    finally:
        ledger.close()


def _strategy_signal(security_id, family, signal_day):
    return DiscoverySignal(
        signal_id=uuid4(),
        security_id=security_id,
        family_name=family,
        signal_date=signal_day,
        signal_strength=SignalStrength.MODERATE,
        thesis=f"Research candidate from {family}",
        supporting_evidence=["PIT signal fixture"],
        contradicting_evidence=["Synthetic integration fixture"],
        bear_case="Signal does not guarantee a positive return.",
        expected_horizon=MechanismHorizon.SHORT_TERM,
        causal_entity_id="TEST",
        raw_features={"fixture": True},
    )


def _aggregate_state(day, regime):
    return AggregateMarketState(
        as_of=day,
        regime=regime,
        advance_decline_ratio=0.65,
        pct_above_50dma=0.65,
        pct_above_200dma=0.55,
        median_realized_vol_20d=0.20,
        vol_regime_percentile=0.50,
        cross_sectional_return_std_20d=0.05,
        universe_median_return_60d=0.04,
        n_securities=30,
        data_quality_flag="ok",
    )


def _routed_session(security_id, day, regime, signals):
    session = _runner_session(day, security_id)
    return replace(
        session,
        aggregate_market_state=_aggregate_state(day, regime),
        discovery_signals=tuple(signals),
        aggregate_market_state_knowledge_cutoff=session.return_panel.cutoff_at,
        aggregate_market_state_source_ref="fixture:aggregate-market-state",
        aggregate_market_state_source_sha256="a" * 64,
    )


def test_canonical_session_routes_uptrend_to_momentum_signal_ids():
    day = date(2025, 1, 10)
    security_id = UUID(int=1201)
    session = _routed_session(
        security_id,
        day,
        MarketRegime.TRENDING_UP,
        (
            _strategy_signal(security_id, "momentum_cross_sectional", day),
            _strategy_signal(security_id, "reversal_cross_sectional", day),
        ),
    )
    assert session.strategy_route.family_name == "momentum_cross_sectional"
    assert session.strategy_entry_eligible_security_ids == (security_id,)
    assert session.strategy_route_manifest["route_action"] == "allocate"
    assert session.strategy_route_manifest["selected_family_signal_count"] == 1
    assert session.strategy_route_manifest["router_version"] == "regime-strategy-router-v1"


def test_canonical_session_observe_only_regime_produces_an_empty_entry_universe():
    day = date(2025, 1, 10)
    security_id = UUID(int=1202)
    session = _routed_session(
        security_id,
        day,
        MarketRegime.HIGH_VOLATILITY,
        (_strategy_signal(security_id, "volatility_timing", day),),
    )
    assert session.strategy_route.family_name == "volatility_timing"
    assert session.strategy_route.allow_new_entries is False
    assert session.strategy_entry_eligible_security_ids == ()
    assert session.strategy_route_manifest["route_action"] == "observe_only"
    assert session.strategy_route_manifest["selected_family_signal_count"] == 1


def test_canonical_session_decision_hash_includes_regime_and_discovery_signals():
    day = date(2025, 1, 10)
    security_id = UUID(int=1203)
    signal = _strategy_signal(security_id, "momentum_cross_sectional", day)
    original = _routed_session(
        security_id, day, MarketRegime.TRENDING_UP, (signal,)
    )
    changed = replace(
        original,
        discovery_signals=(
            _strategy_signal(security_id, "reversal_cross_sectional", day),
        ),
    )
    assert original.decision_input_hash() != changed.decision_input_hash()


def test_canonical_session_rejects_stale_strategy_signal():
    day = date(2025, 1, 10)
    security_id = UUID(int=1204)
    session = _runner_session(day, security_id)
    with pytest.raises(CanonicalBacktestRejected, match="exact decision session"):
        replace(
            session,
            aggregate_market_state=_aggregate_state(day, MarketRegime.TRENDING_UP),
            discovery_signals=(
                _strategy_signal(
                    security_id, "momentum_cross_sectional", day - timedelta(days=1)
                ),
            ),
            aggregate_market_state_knowledge_cutoff=session.return_panel.cutoff_at,
            aggregate_market_state_source_ref="fixture:aggregate-market-state",
            aggregate_market_state_source_sha256="a" * 64,
        )


def test_canonical_session_rejects_market_state_with_previous_day_knowledge_cutoff():
    day = date(2025, 1, 10)
    security_id = UUID(int=1207)
    session = _runner_session(day, security_id)
    with pytest.raises(CanonicalBacktestRejected, match="exact as_of session"):
        replace(
            session,
            aggregate_market_state=_aggregate_state(day, MarketRegime.TRENDING_UP),
            aggregate_market_state_knowledge_cutoff=session.return_panel.cutoff_at - timedelta(days=1),
            aggregate_market_state_source_ref="fixture:aggregate-market-state",
            aggregate_market_state_source_sha256="a" * 64,
        )


def test_canonical_session_rejects_market_state_known_after_pit_panel_cutoff():
    day = date(2025, 1, 10)
    security_id = UUID(int=1205)
    session = _runner_session(day, security_id)
    with pytest.raises(CanonicalBacktestRejected, match="newer than the PIT decision inputs"):
        replace(
            session,
            aggregate_market_state=_aggregate_state(day, MarketRegime.TRENDING_UP),
            aggregate_market_state_knowledge_cutoff=session.return_panel.cutoff_at + timedelta(minutes=1),
            aggregate_market_state_source_ref="fixture:aggregate-market-state",
            aggregate_market_state_source_sha256="a" * 64,
        )


def test_legacy_canonical_session_keeps_existing_unfiltered_forecast_path():
    session = _runner_session(date(2025, 1, 10), UUID(int=1206))
    assert session.strategy_route is None
    assert session.strategy_entry_eligible_security_ids is None
    assert session.strategy_route_manifest is None


def test_canonical_backtest_keeps_cash_in_watch_only_volatility_regime(tmp_path):
    from pathlib import Path

    day = date(2025, 1, 10)
    security_id = UUID(int=1301)
    session = _routed_session(
        security_id,
        day,
        MarketRegime.HIGH_VOLATILITY,
        (_strategy_signal(security_id, "volatility_timing", day),),
    )
    ledger = SQLiteTrialLedger(":memory:")
    manifest = ExperimentManifest(
        experiment_name="canonical-watch-only-regime-route",
        code_version="test-commit-123",
        data_snapshot_id="synthetic-fixture-v1",
        hypothesis="Watch-only volatility timing must not open a directional position.",
    )
    manifest.config_hash = manifest.compute_hash()
    config = PaperBotConfig(
        scenario_count=4,
        block_length=2,
        minimum_history_sessions=8,
        max_quote_age=timedelta(minutes=2),
        max_forecast_age=timedelta(days=1),
        max_panel_age=timedelta(days=1),
        minimum_order_value=Decimal("0"),
        max_participation_rate=Decimal("0.01"),
        scenario_seed=17,
    )
    pre_registration = BacktestPreRegistration(
        minimum_net_excess_return=Decimal("-0.99"),
        maximum_drawdown=Decimal("1"),
        trial_budget=6,
        kill_rule="Stop on the preregistered excess-return or drawdown boundary.",
    )
    try:
        report = CanonicalEngineBacktester(
            trial_ledger=ledger,
            bot_config=config,
            execution_journal_dir=tmp_path / "journals",
        ).run_grid(
            (session,),
            aum_levels=(Decimal("1000000"), Decimal("2000000")),
            cost_multipliers=(Decimal("1"), Decimal("2"), Decimal("3")),
            manifest=manifest,
            pre_registration=pre_registration,
        )
        assert report.failures == ()
        assert report.trial_count == 6
        assert all(result.orders_submitted == 0 for result in report.results)
        assert all(result.fills == 0 for result in report.results)
        assert all(Path(result.execution_journal_ref).exists() for result in report.results)
    finally:
        ledger.close()


def test_session_decision_hash_ignores_post_decision_archive_metadata():
    session = _runner_session(date(2025, 1, 10), UUID(int=202))
    later_archive_metadata = replace(
        session,
        data_snapshot_id="later-archive-release",
        coverage_grade="EXPANDED_COVERAGE",
        delisted_security_count=125,
        tax_estimate_source_ref="later-tax-evidence-index",
        tax_policy_grade="SOURCE_VERIFIED",
        market_provenance_ref="later-archive-location",
        market_snapshot_id="later-market-snapshot-label",
    )
    assert session.decision_input_hash() == later_archive_metadata.decision_input_hash()


def test_session_decision_hash_changes_when_an_actual_quote_input_changes():
    session = _runner_session(date(2025, 1, 10), UUID(int=203))
    changed_quote = replace(
        session.quotes[0],
        ask=Decimal("100.10"),
    )
    changed = replace(session, quotes=(changed_quote,))
    assert session.decision_input_hash() != changed.decision_input_hash()


def test_canonical_session_rejects_nonzero_cash_yield_until_accounting_supports_it():
    session = _runner_session(date(2025, 1, 10), UUID(int=204))
    nonzero_rows = tuple(
        replace(row, cash_return=Decimal("0.001"))
        for row in session.return_panel.observations
    )
    nonzero_panel = replace(
        session.return_panel,
        snapshot_id=uuid4(),
        observations=nonzero_rows,
    )
    with pytest.raises(CanonicalBacktestRejected, match="zero-yield idle cash"):
        replace(session, return_panel=nonzero_panel)


def test_session_decision_hash_ignores_random_forecast_identity_fields():
    session = _runner_session(date(2025, 1, 10), UUID(int=205))
    regenerated_forecast = replace(
        session.forecasts[0],
        forecast_id=uuid4(),
        snapshot_id=uuid4(),
    )
    regenerated = replace(session, forecasts=(regenerated_forecast,))
    regenerated_panel = replace(session.return_panel, snapshot_id=uuid4())
    regenerated_with_new_panel_id = replace(
        session, return_panel=regenerated_panel
    )
    assert session.decision_input_hash() == regenerated.decision_input_hash()
    assert session.decision_input_hash() == regenerated_with_new_panel_id.decision_input_hash()


def test_backtest_report_discloses_pre_capital_gains_tax_return_basis():
    result = CanonicalBacktestResult(
        initial_aum=Decimal("100000"),
        final_nav=Decimal("101000"),
        strategy_return=Decimal("0.01"),
        nifty_500_tri_return=Decimal("0.005"),
        investable_universe_return=Decimal("0.004"),
        net_excess_return=Decimal("0.005"),
        maximum_drawdown=Decimal("0.01"),
        sessions=2,
        orders_submitted=1,
        fills=1,
        partial_fills=0,
        pending_orders_at_end=0,
        cost_multiplier=Decimal("1"),
        execution_journal_ref="fixture://execution-journal",
        decision_hashes=("abc",),
        data_snapshot_sha256="a" * 64,
        coverage_grades=("SYNTHETIC_FIXTURE",),
        delisted_security_count=0,
        delisted_security_counts=(0,),
        benchmark_source_refs=("fixture:benchmark",),
        cash_return_labels=("ZERO_YIELD_IDLE_CASH",),
        fee_schedule_grade="unverified_legacy_estimate",
        tax_policy_grade="UNVERIFIED",
        tax_estimate_source_refs=("fixture:tax",),
        tax_disclosure="Tax excluded.",
        pre_registration_survived=True,
    )
    assert "excludes final statutory capital-gains-tax settlement" in result.return_basis



def test_evaluation_metadata_hash_is_separate_from_strategy_decision_hash():
    original = _runner_session(date(2025, 1, 10), UUID(int=901))
    changed_benchmark = replace(
        original,
        nifty_500_tri_return=Decimal("0.006"),
        nifty_500_tri_source_ref="fixture:revised-benchmark-source",
    )
    assert original.decision_input_hash() == changed_benchmark.decision_input_hash()
    assert original.evaluation_metadata_hash() != changed_benchmark.evaluation_metadata_hash()


def test_evaluation_metadata_hash_includes_coverage_and_tax_evidence():
    original = _runner_session(date(2025, 1, 10), UUID(int=902))
    changed_evidence = replace(
        original,
        coverage_grade="REVIEWED_DIFFERENT_COVERAGE",
        tax_policy_grade="REVIEWED_POLICY",
        tax_estimate_source_ref="fixture:reconciled-tax-source",
    )
    assert original.decision_input_hash() == changed_evidence.decision_input_hash()
    assert original.evaluation_metadata_hash() != changed_evidence.evaluation_metadata_hash()


def test_canonical_backtest_binds_pit_discovery_snapshot_to_decision_hash():
    day = date(2025, 1, 10)
    security_id = UUID(int=1401)
    session = _routed_session(
        security_id,
        day,
        MarketRegime.TRENDING_UP,
        (_strategy_signal(security_id, "momentum_cross_sectional", day),),
    )
    source_ref = "pit-discovery-scan://sha256/" + "b" * 64
    routed = replace(
        session,
        discovery_source_ref=source_ref,
        discovery_source_sha256="b" * 64,
    )
    changed_source = replace(routed, discovery_source_sha256="c" * 64)

    assert routed.strategy_route_manifest["discovery_source_ref"] == source_ref
    assert routed.strategy_route_manifest["discovery_source_sha256"] == "b" * 64
    assert routed.decision_input_hash() != changed_source.decision_input_hash()


def test_canonical_session_rejects_partial_discovery_source_provenance():
    day = date(2025, 1, 10)
    security_id = UUID(int=1402)
    session = _routed_session(
        security_id,
        day,
        MarketRegime.TRENDING_UP,
        (_strategy_signal(security_id, "momentum_cross_sectional", day),),
    )
    with pytest.raises(CanonicalBacktestRejected, match="discovery source SHA-256"):
        replace(
            session,
            discovery_source_ref="pit-discovery-scan://incomplete",
        )



def test_canonical_backtest_active_uptrend_route_opens_momentum_candidate(tmp_path):
    from pathlib import Path

    day = date(2025, 1, 10)
    security_id = UUID(int=1501)
    session = _routed_session(
        security_id,
        day,
        MarketRegime.TRENDING_UP,
        (_strategy_signal(security_id, "momentum_cross_sectional", day),),
    )
    next_day = date(2025, 1, 13)
    next_session = _routed_session(
        security_id,
        next_day,
        MarketRegime.TRENDING_UP,
        (_strategy_signal(security_id, "momentum_cross_sectional", next_day),),
    )
    next_session = replace(
        next_session,
        tax_cost_rate_on_sales={security_id: Decimal("0.001")},
    )
    ledger = SQLiteTrialLedger(":memory:")
    manifest = ExperimentManifest(
        experiment_name="canonical-active-momentum-route",
        code_version="test-commit-123",
        data_snapshot_id="synthetic-fixture-v1",
        hypothesis="The active uptrend route admits its selected momentum candidate to the paper decision stack.",
    )
    manifest.config_hash = manifest.compute_hash()
    broker_config = PaperBrokerConfig(
        market_fill_probability=Decimal("1"),
        limit_fill_probability=Decimal("1"),
        partial_fill_probability=Decimal("0"),
        circuit_lock_probability=Decimal("0"),
        random_seed=23,
    )
    bot_config = PaperBotConfig(
        scenario_count=4,
        block_length=2,
        minimum_history_sessions=8,
        max_quote_age=timedelta(minutes=2),
        max_forecast_age=timedelta(days=1),
        max_panel_age=timedelta(days=1),
        minimum_order_value=Decimal("0"),
        max_participation_rate=Decimal("0.01"),
        scenario_seed=29,
    )
    pre_registration = BacktestPreRegistration(
        minimum_net_excess_return=Decimal("-0.99"),
        maximum_drawdown=Decimal("1"),
        trial_budget=6,
        kill_rule="Stop if a preregistered paper trial violates the excess-return floor or drawdown maximum.",
    )
    try:
        report = CanonicalEngineBacktester(
            trial_ledger=ledger,
            broker_config=broker_config,
            bot_config=bot_config,
            execution_journal_dir=tmp_path / "journals",
        ).run_grid(
            (session, next_session),
            aum_levels=(Decimal("1000000"), Decimal("2000000")),
            cost_multipliers=(Decimal("1"), Decimal("2"), Decimal("3")),
            manifest=manifest,
            pre_registration=pre_registration,
        )
        assert report.failures == ()
        assert report.trial_count == 6
        assert all(result.orders_submitted >= 1 for result in report.results)
        assert sum(result.fills for result in report.results) >= 1
        assert all(Path(result.execution_journal_ref).exists() for result in report.results)
        assert session.strategy_entry_eligible_security_ids == (security_id,)
        assert next_session.strategy_entry_eligible_security_ids == (security_id,)
        assert ledger.total_trials() == 6
    finally:
        ledger.close()
