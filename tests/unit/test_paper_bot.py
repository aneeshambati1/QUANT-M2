"""Operational paper-bot decision and order lifecycle tests."""
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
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
from quant_next.paper.trading_engine import PaperTradingEngine
from quant_next.market_state.axes import AxisEstimate, MarketStateAxes
from quant_next.paper.market_restrictions import MarketExecutionRestrictions
from quant_next.bot.paper_bot import (
    PaperBotConfig,
    PaperBotCycleRejected,
    PaperMarketQuote,
    PaperTradingBot,
)
from quant_next.portfolio.scenario_generation import (
    HistoricalReturnObservation,
    PITHistoricalReturnPanel,
)

IST = timezone(timedelta(hours=5, minutes=30))


def _panel(security_id, *, positive=True, cutoff_date=date(2025, 1, 3)):
    rows = []
    for index in range(252):
        day = cutoff_date - timedelta(days=251 - index)
        rows.append(HistoricalReturnObservation(
            session_date=day,
            cash_return=Decimal("0.00005"),
            instrument_returns={
                security_id: Decimal("0.001") if positive else Decimal("-0.002")
            },
            available_at=datetime.combine(day, datetime.min.time(), tzinfo=IST)
                + timedelta(hours=15),
        ))
    return PITHistoricalReturnPanel(
        snapshot_id=uuid4(),
        cutoff_at=datetime.combine(cutoff_date, datetime.min.time(), tzinfo=IST)
            + timedelta(hours=15),
        provenance_ref="test:pit-return-panel",
        instrument_ids=(security_id,),
        observations=tuple(rows),
    )


def _forecast(security_id, cutoff, *, calibrated=True, positive=True):
    if positive:
        expected_return = Decimal("0.06")
        median_return = Decimal("0.06")
        quantiles = (
            QuantileEstimate(Decimal("0.05"), Decimal("-0.08")),
            QuantileEstimate(Decimal("0.25"), Decimal("-0.02")),
            QuantileEstimate(Decimal("0.50"), Decimal("0.06")),
            QuantileEstimate(Decimal("0.75"), Decimal("0.10")),
            QuantileEstimate(Decimal("0.95"), Decimal("0.16")),
        )
        expected_shortfall = Decimal("-0.12")
        probability_positive = Decimal("0.65")
    else:
        expected_return = Decimal("-0.12")
        median_return = Decimal("-0.08")
        quantiles = (
            QuantileEstimate(Decimal("0.05"), Decimal("-0.20")),
            QuantileEstimate(Decimal("0.25"), Decimal("-0.14")),
            QuantileEstimate(Decimal("0.50"), Decimal("-0.08")),
            QuantileEstimate(Decimal("0.75"), Decimal("-0.02")),
            QuantileEstimate(Decimal("0.95"), Decimal("0.04")),
        )
        expected_shortfall = Decimal("-0.30")
        probability_positive = Decimal("0.15")
    horizon = HorizonForecast(
        horizon_sessions=63,
        expected_return=expected_return,
        median_return=median_return,
        quantiles=quantiles,
        expected_shortfall_05=expected_shortfall,
        probability_positive=probability_positive,
        duration=DurationDistribution(
            expected_sessions=Decimal("63"),
            q10_sessions=Decimal("21"),
            q50_sessions=Decimal("63"),
            q90_sessions=Decimal("126"),
        ),
        calibration=CalibrationMetrics(
            sample_count=250,
            calibrated=calibrated,
            method="chronological_oof_plus_conformal",
            training_cutoff=date(2023, 12, 31),
            evaluation_start=date(2024, 1, 1),
            evaluation_end=date(2024, 12, 31),
            horizon_sessions=63,
            model_version="test-calibrated-model-v1",
            conformal_interval_coverage=Decimal("0.90"),
            nominal_interval_coverage=Decimal("0.90"),
            mean_absolute_calibration_error=Decimal("0.02"),
        ),
    )
    return DistributionalForecast(
        instrument_id=security_id,
        cutoff_at=cutoff,
        model_version="test-calibrated-model-v1",
        feature_version="test-pit-features-v1",
        snapshot_id=uuid4(),
        data_grade=ForecastDataGrade.VERIFIED_PIT,
        out_of_distribution_score=Decimal("0.05"),
        estimated_round_trip_cost=Decimal("0.001"),
        horizons=(horizon,),
    )


def _setup(
    *,
    positive=True,
    calibrated=True,
    trade_date=date(2025, 1, 3),
    security_id=None,
):
    security_id = security_id or uuid4()
    as_of = datetime.combine(trade_date, datetime.min.time(), tzinfo=IST) + timedelta(hours=15, minutes=30)
    panel = _panel(security_id, positive=positive, cutoff_date=trade_date)
    quote = PaperMarketQuote(
        security_id=security_id,
        symbol="TEST",
        exchange="NSE",
        timestamp=as_of,
        last_price=Decimal("100"),
        bid=Decimal("99.95"),
        ask=Decimal("100.05"),
        volume=100000,
        volatility=Decimal("0.02"),
        tick_size=Decimal("0.05"),
    )
    forecast = _forecast(
        security_id, panel.cutoff_at - timedelta(minutes=1),
        calibrated=calibrated,
        positive=positive,
    )
    engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
    config = PaperBotConfig(
        scenario_count=32,
        minimum_history_sessions=252,
        max_quote_age=timedelta(minutes=2),
        max_forecast_age=timedelta(days=1),
        max_panel_age=timedelta(days=1),
        minimum_calibration_samples=100,
        minimum_order_value=Decimal("100"),
    )
    return security_id, as_of, panel, quote, forecast, engine, config


def test_paper_bot_optimizes_and_submits_risk_authorized_target_order():
    security_id, as_of, panel, quote, forecast, engine, config = _setup()
    bot = PaperTradingBot(engine, config)

    result = bot.run_cycle(
        as_of=as_of,
        quotes=(quote,),
        forecasts=(forecast,),
        return_panel=panel,
        sector_by_security={security_id: "TECH"},
    )

    assert result.trade_date == as_of.date()
    assert result.scenario_set_id == result.optimization.scenario_set_id
    assert result.nav == Decimal("1000000")
    assert result.cash_weight < Decimal("1")
    # Default RiskAuthority has a strict 5% single-name limit. The bot
    # buffers it and converts the target to whole shares below that boundary.
    assert result.optimization.allocations[0].target_weight < Decimal("0.05")
    assert result.submitted_order_count == 1
    decision = result.orders[0]
    assert decision.status.startswith("SUBMITTED")
    assert decision.action == "BUY"
    assert decision.order_id is not None
    active = engine.portfolio.order_manager.get_active_orders()
    assert len(active) == 1
    assert active[0].original_quantity == decision.quantity
    assert engine.portfolio._authorized_order_quantities[decision.order_id] == decision.quantity
    # Orders are submitted after today's settlement and cannot fill on the signal close.
    assert result.settlement.orders_filled == 0


def test_selected_strategy_instrument_remains_eligible_for_new_entry():
    security_id, as_of, panel, quote, forecast, engine, config = _setup()
    bot = PaperTradingBot(engine, config)

    result = bot.run_cycle(
        as_of=as_of,
        quotes=(quote,),
        forecasts=(forecast,),
        return_panel=panel,
        sector_by_security={security_id: "TECH"},
        entry_eligible_security_ids=(security_id,),
    )

    assert result.submitted_order_count == 1
    assert result.orders[0].action == "BUY"


def test_explicit_empty_strategy_entry_universe_keeps_bot_in_cash():
    security_id, as_of, panel, quote, forecast, engine, config = _setup()
    bot = PaperTradingBot(engine, config)

    result = bot.run_cycle(
        as_of=as_of,
        quotes=(quote,),
        forecasts=(forecast,),
        return_panel=panel,
        sector_by_security={security_id: "TECH"},
        entry_eligible_security_ids=(),
    )

    assert result.optimization.allocations == ()
    assert result.cash_weight == Decimal("1")
    assert result.submitted_order_count == 0
    assert engine.portfolio.order_manager.get_active_orders() == []


def test_strategy_entry_universe_rejects_unknown_instruments_before_engine_mutation():
    security_id, as_of, panel, quote, forecast, engine, config = _setup()
    bot = PaperTradingBot(engine, config)

    with pytest.raises(PaperBotCycleRejected, match="within the complete PIT quote/forecast universe"):
        bot.run_cycle(
            as_of=as_of,
            quotes=(quote,),
            forecasts=(forecast,),
            return_panel=panel,
            sector_by_security={security_id: "TECH"},
            entry_eligible_security_ids=(uuid4(),),
        )
    assert engine._current_date is None
    assert engine.portfolio.order_manager.get_active_orders() == []


def test_strategy_route_cancels_pending_buy_before_next_session_settlement():
    security_id, as_of, panel, quote, forecast, engine, config = _setup()
    bot = PaperTradingBot(engine, config)

    first = bot.run_cycle(
        as_of=as_of,
        quotes=(quote,),
        forecasts=(forecast,),
        return_panel=panel,
        sector_by_security={security_id: "TECH"},
    )
    assert first.submitted_order_count == 1
    pending_order_id = first.orders[0].order_id
    assert pending_order_id is not None
    assert len(engine.portfolio.order_manager.get_active_orders()) == 1

    _, next_as_of, next_panel, next_quote, next_forecast, _, _ = _setup(
        trade_date=date(2025, 1, 6),
        security_id=security_id,
    )
    second = bot.run_cycle(
        as_of=next_as_of,
        quotes=(next_quote,),
        forecasts=(next_forecast,),
        return_panel=next_panel,
        sector_by_security={security_id: "TECH"},
        entry_eligible_security_ids=(),
    )

    assert second.cancelled_pending_buy_order_ids == (pending_order_id,)
    assert second.strategy_entry_filter_applied is True
    assert second.strategy_entry_eligible_count == 0
    assert second.submitted_order_count == 0
    assert second.settlement.orders_filled == 0
    assert engine.portfolio.order_manager.get_active_orders() == []


def test_paper_bot_stays_in_cash_when_joint_scenarios_underperform_cash():
    security_id, as_of, panel, quote, forecast, engine, config = _setup(positive=False)
    bot = PaperTradingBot(engine, config)

    result = bot.run_cycle(
        as_of=as_of,
        quotes=(quote,),
        forecasts=(forecast,),
        return_panel=panel,
        sector_by_security={security_id: "TECH"},
    )

    assert result.optimization.allocations[0].target_weight == Decimal("0")
    assert result.cash_weight == Decimal("1")
    assert result.submitted_order_count == 0


def test_stale_quote_rejects_cycle_before_engine_is_mutated():
    security_id, as_of, panel, quote, forecast, engine, config = _setup()
    bot = PaperTradingBot(engine, config)
    stale_quote = PaperMarketQuote(
        security_id=quote.security_id,
        symbol=quote.symbol,
        exchange=quote.exchange,
        timestamp=as_of - timedelta(minutes=10),
        last_price=quote.last_price,
        bid=quote.bid,
        ask=quote.ask,
        volume=quote.volume,
        volatility=quote.volatility,
        tick_size=quote.tick_size,
    )

    with pytest.raises(PaperBotCycleRejected, match="stale"):
        bot.run_cycle(
            as_of=as_of,
            quotes=(stale_quote,),
            forecasts=(forecast,),
            return_panel=panel,
        )
    assert engine._current_date is None
    assert engine.portfolio.order_manager.get_active_orders() == []


def test_uncalibrated_forecast_never_reaches_order_submission():
    security_id, as_of, panel, quote, forecast, engine, config = _setup(calibrated=False)
    bot = PaperTradingBot(engine, config)

    with pytest.raises(PaperBotCycleRejected, match="not allocation eligible"):
        bot.run_cycle(
            as_of=as_of,
            quotes=(quote,),
            forecasts=(forecast,),
            return_panel=panel,
            sector_by_security={security_id: "TECH"},
        )
    assert engine.portfolio.order_manager.get_active_orders() == []


def test_duplicate_same_session_cycle_is_rejected():
    security_id, as_of, panel, quote, forecast, engine, config = _setup()
    bot = PaperTradingBot(engine, config)
    bot.run_cycle(
        as_of=as_of,
        quotes=(quote,),
        forecasts=(forecast,),
        return_panel=panel,
        sector_by_security={security_id: "TECH"},
    )

    with pytest.raises(PaperBotCycleRejected, match="duplicate or out-of-order"):
        bot.run_cycle(
            as_of=as_of,
            quotes=(quote,),
            forecasts=(forecast,),
            return_panel=panel,
            sector_by_security={security_id: "TECH"},
        )


def test_paper_bot_derives_exposure_limits_only_from_independent_risk_authority():
    security_id, _, _, _, _, engine, config = _setup()
    bot = PaperTradingBot(engine, config)
    optimizer = bot._build_optimizer_from_risk_limits()

    assert engine.broker.config.require_participation_limit is True
    assert engine.broker.config.max_participation_rate == Decimal("0.01")
    assert optimizer.max_positions is None
    assert optimizer.max_position_weight == Decimal("0.0495")
    assert optimizer.max_sector_weight == Decimal("0.2475")
    assert optimizer.min_cash_reserve >= Decimal("0.05")


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("horizon_sessions", True, "horizon_sessions must be an integer"),
        ("scenario_count", 10.5, "scenario_count must be an integer"),
        ("scenario_seed", False, "scenario_seed must be an integer"),
        ("minimum_calibration_samples", True, "minimum_calibration_samples must be an integer"),
        ("risk_aversion", Decimal("NaN"), "risk_aversion must be a finite Decimal"),
        ("cvar_level", Decimal("Infinity"), "cvar_level must be a finite Decimal"),
        ("maximum_ood_score", Decimal("NaN"), "maximum_ood_score must be a finite Decimal"),
        ("max_participation_rate", Decimal("NaN"), "max_participation_rate must be a finite Decimal"),
        ("minimum_order_value", Decimal("Infinity"), "minimum_order_value must be a finite Decimal"),
        ("max_quote_age", 90, "max_quote_age must be a positive timedelta"),
    ],
)
def test_paper_bot_config_rejects_untyped_or_non_finite_controls(field, value, message):
    with pytest.raises((TypeError, ValueError), match=message):
        PaperBotConfig(**{field: value})


def test_market_quote_rejects_untyped_symbol_exchange_and_timestamp():
    security = uuid4()
    base = dict(
        security_id=security,
        symbol="TEST",
        exchange="NSE",
        timestamp=datetime(2025, 1, 3, 15, 30, tzinfo=IST),
        last_price=Decimal("100"),
        bid=Decimal("99.95"),
        ask=Decimal("100.05"),
        volume=1000,
        volatility=Decimal("0.02"),
        tick_size=Decimal("0.05"),
    )
    with pytest.raises(ValueError, match="symbol is required"):
        PaperMarketQuote(**{**base, "symbol": 123})
    with pytest.raises(ValueError, match="exchange is required"):
        PaperMarketQuote(**{**base, "exchange": None})
    with pytest.raises(ValueError, match="timezone-aware datetime"):
        PaperMarketQuote(**{**base, "timestamp": "2025-01-03T15:30:00+05:30"})


def test_run_cycle_rejects_malformed_metadata_before_mutating_engine():
    security_id, as_of, panel, quote, forecast, engine, config = _setup()
    bot = PaperTradingBot(engine, config)

    with pytest.raises(ValueError, match="sector_by_security must map UUIDs"):
        bot.run_cycle(
            as_of=as_of,
            quotes=(quote,),
            forecasts=(forecast,),
            return_panel=panel,
            sector_by_security={security_id: False},
        )
    with pytest.raises(ValueError, match="tax_cost_rate_on_sales must map UUIDs"):
        bot.run_cycle(
            as_of=as_of,
            quotes=(quote,),
            forecasts=(forecast,),
            return_panel=panel,
            sector_by_security={security_id: "TECH"},
            tax_cost_rate_on_sales={security_id: Decimal("NaN")},
        )
    assert engine._current_date is None
    assert engine.portfolio.order_manager.get_active_orders() == []


def test_paper_bot_requires_complete_sector_classification_before_settlement():
    security_id, as_of, panel, quote, forecast, engine, config = _setup()
    bot = PaperTradingBot(engine, config)
    with pytest.raises(PaperBotCycleRejected, match="sector classifications must cover"):
        bot.run_cycle(
            as_of=as_of,
            quotes=(quote,),
            forecasts=(forecast,),
            return_panel=panel,
        )
    assert engine._current_date is None
    assert engine.portfolio.order_manager.get_active_orders() == []


def test_paper_bot_requires_tax_estimate_for_pending_buy_before_settlement():
    security_id, as_of, panel, quote, forecast, engine, config = _setup()
    bot = PaperTradingBot(engine, config)
    prior_session = as_of.date() - timedelta(days=1)
    engine.update_market_data(
        prior_session,
        {security_id: Decimal("100")},
        {security_id: 100000},
        {security_id: Decimal("0.02")},
        {security_id: "NSE"},
    )
    pending_id = engine.submit_order(
        security_id=security_id,
        side="buy",
        quantity=Decimal("1"),
        price=Decimal("100"),
        order_type="limit",
    )
    assert pending_id is not None
    current_session_before = engine._current_date

    with pytest.raises(PaperBotCycleRejected, match="incumbent/pending buy"):
        bot.run_cycle(
            as_of=as_of,
            quotes=(quote,),
            forecasts=(forecast,),
            return_panel=panel,
            sector_by_security={security_id: "TECH"},
        )
    # The bot must not settle a pending buy before discovering that its
    # newly acquired position has no tax-on-sale estimate.
    assert engine._current_date == current_session_before
    assert engine.portfolio.order_manager.get_order(pending_id).is_active

def test_operational_bot_requires_and_propagates_market_restriction_evidence():
    security_id, as_of, panel, quote, forecast, engine, config = _setup()
    strict_config = replace(config, require_market_restrictions=True)
    bot = PaperTradingBot(engine, strict_config)

    with pytest.raises(PaperBotCycleRejected, match="source-attributed market restrictions"):
        bot.run_cycle(
            as_of=as_of, quotes=(quote,), forecasts=(forecast,),
            return_panel=panel, sector_by_security={security_id: "TECH"},
        )
    assert engine._current_date is None
    assert engine.portfolio.order_manager.get_active_orders() == []

    restriction = MarketExecutionRestrictions(
        trade_date=as_of.date(), market_status="OPEN",
        buy_allowed=True, sell_allowed=True,
        source_ref="exchange-feed:restriction-snapshot",
        source_sha256="c" * 64,
        public_available_at=as_of - timedelta(minutes=5),
        system_ingested_at=as_of - timedelta(minutes=4),
        lower_price_band=Decimal("90"), upper_price_band=Decimal("110"),
    )
    late_restriction = replace(
        restriction,
        public_available_at=as_of + timedelta(minutes=1),
    )
    with pytest.raises(PaperBotCycleRejected, match="not knowable at the decision cutoff"):
        bot.run_cycle(
            as_of=as_of,
            quotes=(replace(quote, market_restrictions=late_restriction),),
            forecasts=(forecast,),
            return_panel=panel,
            sector_by_security={security_id: "TECH"},
        )
    assert engine._current_date is None
    assert engine.portfolio.order_manager.get_active_orders() == []

    late_ingestion = replace(
        restriction,
        system_ingested_at=as_of + timedelta(minutes=1),
    )
    with pytest.raises(PaperBotCycleRejected, match="not knowable at the decision cutoff"):
        bot.run_cycle(
            as_of=as_of,
            quotes=(replace(quote, market_restrictions=late_ingestion),),
            forecasts=(forecast,),
            return_panel=panel,
            sector_by_security={security_id: "TECH"},
        )
    assert engine._current_date is None

    quote_with_restrictions = replace(quote, market_restrictions=restriction)
    result = bot.run_cycle(
        as_of=as_of, quotes=(quote_with_restrictions,), forecasts=(forecast,),
        return_panel=panel, sector_by_security={security_id: "TECH"},
    )
    assert result.trade_date == as_of.date()
    assert result.submitted_order_count == 1
    assert engine.broker.config.require_market_restrictions is True
    assert engine._security_market_restrictions[security_id].source_sha256 == "c" * 64




def _market_axes(as_of, cutoff, snapshot_id):
    def axis(value):
        return AxisEstimate(
            value=value,
            uncertainty=Decimal("0.10"),
            sample_count=100,
            quality_flags=(),
        )

    return MarketStateAxes(
        as_of=as_of,
        knowledge_cutoff=cutoff,
        version="market-state-axes-v1",
        trend_breadth=axis(Decimal("0")),
        vol_stress=axis(Decimal("1")),
        dispersion_corr=axis(Decimal("1")),
        liquidity_surveillance=axis(Decimal("1")),
        input_snapshot_id=snapshot_id,
    )


def test_paper_bot_market_state_increases_optimizer_conservatism_without_relaxing_hard_limits():
    security_id, as_of, panel, quote, forecast, engine, config = _setup()
    bot = PaperTradingBot(engine, config)
    baseline = bot._build_optimizer_from_risk_limits()
    axes = _market_axes(as_of.date(), panel.cutoff_at, str(panel.snapshot_id))
    adjusted = bot._build_optimizer_from_risk_limits(axes)

    assert adjusted.risk_aversion == baseline.risk_aversion * Decimal("2")
    assert adjusted.min_cash_reserve == baseline.min_cash_reserve + Decimal("0.05")
    assert adjusted.max_position_weight == baseline.max_position_weight
    assert adjusted.max_sector_weight == baseline.max_sector_weight


def test_paper_bot_rejects_market_state_from_an_unmatched_pit_snapshot_before_mutation():
    security_id, as_of, panel, quote, forecast, engine, config = _setup()
    bot = PaperTradingBot(engine, config)
    axes = _market_axes(as_of.date(), panel.cutoff_at, "different-pit-snapshot")

    with pytest.raises(PaperBotCycleRejected, match="snapshot does not match"):
        bot.run_cycle(
            as_of=as_of,
            quotes=(quote,),
            forecasts=(forecast,),
            return_panel=panel,
            sector_by_security={security_id: "TECH"},
            market_state_axes=axes,
        )

    assert engine._current_date is None
    assert engine.portfolio.order_manager.get_active_orders() == []
