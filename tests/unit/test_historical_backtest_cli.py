import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

import pytest

from quant_next.bot.input_bundle import parse_paper_cycle_bundle
from quant_next.evaluation.backtest_cli import (
    HistoricalBacktestBundleError,
    load_historical_backtest_bundle,
    main,
)

IST = timezone(timedelta(hours=5, minutes=30))
SECURITY = UUID(int=1)


def _cycle(day: date) -> dict:
    cutoff = datetime.combine(day, datetime.min.time(), tzinfo=IST).replace(hour=15)
    decision = datetime.combine(day, datetime.min.time(), tzinfo=IST).replace(hour=15, minute=30)
    history_dates = []
    cursor = day - timedelta(days=1)
    while len(history_dates) < 8:
        if cursor.weekday() < 5:
            history_dates.append(cursor)
        cursor -= timedelta(days=1)
    history = []
    for d in sorted(history_dates):
        history.append({
            "session_date": d.isoformat(),
            "cash_return": "0",
            "instrument_returns": {str(SECURITY): "0.001"},
            "available_at": datetime.combine(d, datetime.min.time(), tzinfo=IST).replace(hour=18).isoformat(),
        })
    forecast = {
        "instrument_id": str(SECURITY),
        "cutoff_at": (cutoff - timedelta(minutes=5)).isoformat(),
        "model_version": "fixture-v1",
        "feature_version": "fixture-features-v1",
        "snapshot_id": str(UUID(int=2)),
        "data_grade": "verified_pit",
        "out_of_distribution_score": "0.01",
        "estimated_round_trip_cost": "0.002",
        "horizons": [{
            "horizon_sessions": 63,
            "expected_return": "0.08",
            "median_return": "0.06",
            "quantiles": [
                {"level": "0.05", "value": "-0.08"},
                {"level": "0.25", "value": "-0.02"},
                {"level": "0.50", "value": "0.06"},
                {"level": "0.75", "value": "0.10"},
                {"level": "0.95", "value": "0.16"},
            ],
            "expected_shortfall_05": "-0.12",
            "probability_positive": "0.65",
            "duration": {
                "expected_sessions": "63", "q10_sessions": "21",
                "q50_sessions": "63", "q90_sessions": "126",
            },
            "calibration": {
                "sample_count": 250, "calibrated": True,
                "method": "chronological_oof_plus_conformal",
                "training_cutoff": "2023-12-31",
                "evaluation_start": "2024-01-01",
                "evaluation_end": "2024-12-31",
                "horizon_sessions": 63, "model_version": "fixture-v1",
                "conformal_interval_coverage": "0.90",
                "nominal_interval_coverage": "0.90",
                "mean_absolute_calibration_error": "0.02",
            },
        }],
    }
    return {
        "schema_version": 1, "exchange": "NSE", "as_of": decision.isoformat(),
        "quotes": [{
            "security_id": str(SECURITY), "symbol": "TEST", "exchange": "NSE",
            "timestamp": decision.isoformat(), "last_price": "100.00",
            "bid": "99.95", "ask": "100.05", "volume": 100000,
            "average_daily_volume": "150000", "volatility": "0.02",
            "tick_size": "0.05",
            "market_restrictions": {
                "trade_date": day.isoformat(),
                "market_status": "OPEN",
                "buy_allowed": True,
                "sell_allowed": True,
                "source_ref": "fixture-market-restrictions",
                "source_sha256": "b" * 64,
                "public_available_at": cutoff.isoformat(),
                "system_ingested_at": (cutoff + timedelta(minutes=1)).isoformat(),
                "auction_only": False,
            },
        }],
        "forecasts": [forecast],
        "return_panel": {
            "snapshot_id": str(UUID(int=3)), "cutoff_at": cutoff.isoformat(),
            "provenance_ref": f"fixture-return-{day.isoformat()}",
            "instrument_ids": [str(SECURITY)], "observations": history,
        },
        "sectors": {str(SECURITY): "INDUSTRIALS"},
        "tax_cost_rate_on_sales": {str(SECURITY): "0.001"},
    }


def _meta(day: date) -> dict:
    return {
        "tax_estimate_source_ref": "fixture-tax",
        "tax_policy_grade": "UNVERIFIED_TEST_FIXTURE",
        "data_snapshot_id": f"fixture-data-{day.isoformat()}",
        "market_snapshot_id": f"fixture-market-{day.isoformat()}",
        "market_provenance_ref": "fixture-market-source",
        "coverage_grade": "SYNTHETIC_FIXTURE",
        "delisted_security_count": 0,
        "cash_return_label": "ZERO_YIELD_IDLE_CASH",
        "nifty_500_tri_return": "0.005",
        "nifty_500_tri_source_ref": "fixture-nifty",
        "investable_universe_return": "0.004",
        "investable_universe_source_ref": "fixture-investable-universe",
    }


def _document() -> dict:
    days = (date(2025, 1, 10), date(2025, 1, 13))
    calendar_days = tuple(
        date.fromisoformat(value)
        for value in (
            "2024-12-31", "2025-01-01", "2025-01-02", "2025-01-03",
            "2025-01-06", "2025-01-07", "2025-01-08", "2025-01-09",
            "2025-01-10", "2025-01-13",
        )
    )
    return {
        "schema_version": 1,
        "experiment": {
            "experiment_name": "fixture-historical-run",
            "code_version": "a" * 40,
            "data_snapshot_id": "fixture-data-snapshot",
            "random_seeds": {"scenario": 0},
        },
        "pre_registration": {
            "minimum_net_excess_return": "0",
            "maximum_drawdown": "0.5",
            "trial_budget": 6,
            "kill_rule": "Stop when maximum drawdown exceeds fifty percent.",
        },
        "exchange_calendar": {
            "source_ref": "fixture-calendar",
            "grade": "SYNTHETIC_FIXTURE",
            "sha256": hashlib.sha256(
                json.dumps(
                    [d.isoformat() for d in calendar_days],
                    separators=(",", ":"),
                    ensure_ascii=True,
                ).encode("utf-8")
            ).hexdigest(),
            "sessions": [d.isoformat() for d in calendar_days],
        },
        "aum_levels": ["1000000", "2000000"],
        "cost_multipliers": ["1", "2", "3"],
        "sessions": [
            {"paper_cycle": _cycle(d), "backtest_metadata": _meta(d)} for d in days
        ],
    }


def test_paper_bundle_preserves_adv_as_decimal():
    parsed = parse_paper_cycle_bundle(_cycle(date(2025, 1, 10)))
    assert parsed.quotes[0].average_daily_volume == Decimal("150000")


def test_paper_bundle_keeps_absent_adv_missing():
    data = _cycle(date(2025, 1, 10))
    del data["quotes"][0]["average_daily_volume"]
    parsed = parse_paper_cycle_bundle(data)
    assert parsed.quotes[0].average_daily_volume is None


def _strategy_routing(day: date, regime: str, families: tuple[str, ...]) -> dict:
    return {
        "schema_version": 1,
        "aggregate_market_state": {
            "as_of": day.isoformat(),
            "regime": regime,
            "advance_decline_ratio": 0.65,
            "pct_above_50dma": 0.65,
            "pct_above_200dma": 0.55,
            "median_realized_vol_20d": 0.20,
            "vol_regime_percentile": 0.50,
            "cross_sectional_return_std_20d": 0.05,
            "universe_median_return_60d": 0.04,
            "n_securities": 30,
            "data_quality_flag": "ok",
        },
        "knowledge_cutoff": datetime.combine(
            day, datetime.min.time(), tzinfo=IST
        ).replace(hour=15).isoformat(),
        "source_ref": "fixture:pit-aggregate-market-state",
        "source_sha256": "e" * 64,
        "discovery_signals": [
            {
                "signal_id": str(UUID(int=100 + index)),
                "security_id": str(SECURITY),
                "family_name": family,
                "signal_date": day.isoformat(),
                "signal_strength": "moderate",
                "thesis": f"Fixture candidate for {family}",
                "supporting_evidence": ["source-backed fixture signal"],
                "contradicting_evidence": ["synthetic test input"],
                "bear_case": "No forecast edge is inferred from this signal.",
                "estimated_edge": None,
                "confidence_score": None,
                "expected_horizon": "short_term",
                "executability_notes": "",
                "circuit_risk": False,
                "liquidity_assessment": "",
                "causal_source_type": "price_pattern",
                "causal_entity_id": "TEST",
                "causal_event_date": None,
                "raw_features": {"test_fixture": True},
            }
            for index, family in enumerate(families)
        ],
    }


def test_historical_bundle_materializes_chronological_sessions(tmp_path):
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(_document()), encoding="utf-8")
    bundle, digest = load_historical_backtest_bundle(path)
    assert len(bundle["sessions"]) == 2
    assert bundle["sessions"][0].decision_at.date() == date(2025, 1, 10)
    assert bundle["sessions"][1].decision_at.date() == date(2025, 1, 13)
    assert len(digest) == 64
    assert bundle["sessions"][0].quotes[0].average_daily_volume == Decimal("150000")
    assert bundle["manifest"].parameters["input_bundle_sha256"] == digest
    assert bundle["manifest"].parameters["exchange_calendar_sha256"] == bundle["exchange_calendar"]["sha256"]


def test_historical_bundle_loads_strategy_route_and_entry_universe(tmp_path):
    data = _document()
    data["sessions"][0]["backtest_metadata"]["strategy_routing"] = _strategy_routing(
        date(2025, 1, 10),
        "trending_up",
        ("momentum_cross_sectional", "reversal_cross_sectional"),
    )
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    bundle, _ = load_historical_backtest_bundle(path)
    session = bundle["sessions"][0]
    assert session.strategy_route.family_name == "momentum_cross_sectional"
    assert session.strategy_entry_eligible_security_ids == (SECURITY,)
    assert session.strategy_route_manifest["selected_family_signal_count"] == 1
    assert session.strategy_route_manifest["market_state_source_ref"] == "fixture:pit-aggregate-market-state"


def test_historical_bundle_loads_volatility_observation_only_route(tmp_path):
    data = _document()
    data["sessions"][0]["backtest_metadata"]["strategy_routing"] = _strategy_routing(
        date(2025, 1, 10), "high_volatility", ("volatility_timing",)
    )
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    bundle, _ = load_historical_backtest_bundle(path)
    session = bundle["sessions"][0]
    assert session.strategy_route.family_name == "volatility_timing"
    assert session.strategy_route.allow_new_entries is False
    assert session.strategy_entry_eligible_security_ids == ()


def test_historical_bundle_rejects_bad_strategy_state_source_hash(tmp_path):
    data = _document()
    routing = _strategy_routing(
        date(2025, 1, 10), "trending_up", ("momentum_cross_sectional",)
    )
    routing["source_sha256"] = "not-a-hash"
    data["sessions"][0]["backtest_metadata"]["strategy_routing"] = routing
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(HistoricalBacktestBundleError, match="source_sha256"):
        load_historical_backtest_bundle(path)


def test_historical_bundle_rejects_strategy_signal_from_another_session(tmp_path):
    data = _document()
    routing = _strategy_routing(
        date(2025, 1, 10), "trending_up", ("momentum_cross_sectional",)
    )
    routing["discovery_signals"][0]["signal_date"] = "2025-01-09"
    data["sessions"][0]["backtest_metadata"]["strategy_routing"] = routing
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(HistoricalBacktestBundleError, match="exact decision session"):
        load_historical_backtest_bundle(path)


def test_historical_bundle_rejects_strategy_state_known_after_pit_cutoff(tmp_path):
    data = _document()
    routing = _strategy_routing(
        date(2025, 1, 10), "trending_up", ("momentum_cross_sectional",)
    )
    routing["knowledge_cutoff"] = "2025-01-10T15:01:00+05:30"
    data["sessions"][0]["backtest_metadata"]["strategy_routing"] = routing
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(HistoricalBacktestBundleError, match="newer than the PIT decision inputs"):
        load_historical_backtest_bundle(path)


def test_historical_bundle_rejects_missing_adv(tmp_path):
    data = _document()
    del data["sessions"][0]["paper_cycle"]["quotes"][0]["average_daily_volume"]
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(HistoricalBacktestBundleError, match="average_daily_volume"):
        load_historical_backtest_bundle(path)


def test_historical_bundle_rejects_non_chronological_sessions(tmp_path):
    data = _document()
    data["sessions"].reverse()
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(HistoricalBacktestBundleError, match="chronological"):
        load_historical_backtest_bundle(path)


def test_historical_bundle_rejects_calendar_gaps(tmp_path):
    data = _document()
    data["exchange_calendar"]["sessions"].insert(
        data["exchange_calendar"]["sessions"].index("2025-01-13"),
        "2025-01-11",
    )
    data["exchange_calendar"]["sha256"] = hashlib.sha256(
        json.dumps(
            data["exchange_calendar"]["sessions"],
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("utf-8")
    ).hexdigest()
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(HistoricalBacktestBundleError, match="gaps"):
        load_historical_backtest_bundle(path)


def test_historical_bundle_rejects_missing_benchmark_reference(tmp_path):
    data = _document()
    del data["sessions"][0]["backtest_metadata"]["nifty_500_tri_source_ref"]
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(HistoricalBacktestBundleError, match="nifty_500_tri_source_ref"):
        load_historical_backtest_bundle(path)



def test_historical_bundle_rejects_calendar_hash_mismatch(tmp_path):
    data = _document()
    data["exchange_calendar"]["sha256"] = "0" * 64
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(HistoricalBacktestBundleError, match="does not match"):
        load_historical_backtest_bundle(path)


def test_historical_bundle_rejects_non_commit_code_version(tmp_path):
    data = _document()
    data["experiment"]["code_version"] = "floating-main"
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(HistoricalBacktestBundleError, match="exact 40-character"):
        load_historical_backtest_bundle(path)



@dataclass(frozen=True)
class _FakeGridReport:
    results: tuple
    failures: tuple
    trial_count: int


def test_backtest_cli_wires_bundle_grid_and_atomic_report(tmp_path, monkeypatch):
    from quant_next.evaluation import backtest_cli

    bundle_path = tmp_path / "bundle.json"
    bundle_path.write_text(json.dumps(_document()), encoding="utf-8")
    output_path = tmp_path / "reports" / "result.json"
    captured = {}

    class FakeBacktester:
        def __init__(self, *, trial_ledger, **kwargs):
            captured["ledger_path"] = trial_ledger.path
            captured["journal_dir"] = str(kwargs["execution_journal_dir"])

        def run_grid(self, sessions, **kwargs):
            captured["session_count"] = len(sessions)
            captured["aum_levels"] = kwargs["aum_levels"]
            captured["cost_multipliers"] = kwargs["cost_multipliers"]
            captured["input_hash_in_manifest"] = kwargs["manifest"].parameters["input_bundle_sha256"]
            return _FakeGridReport(results=(), failures=(), trial_count=6)

    monkeypatch.setattr(backtest_cli, "CanonicalEngineBacktester", FakeBacktester)
    from quant_next.bot.paper_bot import PaperBotConfig
    monkeypatch.setattr(
        backtest_cli, "load_paper_bot_config",
        lambda _path: PaperBotConfig(minimum_history_sessions=8),
    )

    code = main([
        "--bundle", str(bundle_path),
        "--trial-ledger", str(tmp_path / "trials.sqlite"),
        "--journal-dir", str(tmp_path / "journals"),
        "--output", str(output_path),
    ])
    assert code == 0
    result = json.loads(output_path.read_text(encoding="utf-8"))
    assert result["operation"] == "canonical_historical_backtest"
    assert result["execution_mode"] == "PAPER_SIMULATION"
    assert result["evidence_classification"] == {
        "simulation_status": "PAPER_SIMULATION_ONLY",
        "input_provenance": "DECLARED_BY_CALLER_NOT_INDEPENDENTLY_AUTHENTICATED",
        "historical_validation": "NOT_ESTABLISHED_BY_THIS_RUNNER",
        "profitability": "NOT_VALIDATED",
        "strategy_promotion": "NOT_AUTHORIZED",
        "real_money_execution": "NOT_PERFORMED",
    }
    assert result["session_count"] == 2
    assert result["input_bundle_sha256"] == hashlib.sha256(bundle_path.read_bytes()).hexdigest()
    assert captured["session_count"] == 2
    assert captured["aum_levels"] == (Decimal("1000000"), Decimal("2000000"))
    assert captured["cost_multipliers"] == (Decimal("1"), Decimal("2"), Decimal("3"))
    assert captured["input_hash_in_manifest"] == result["input_bundle_sha256"]
    assert captured["ledger_path"] == str(tmp_path / "trials.sqlite")



def test_historical_bundle_rejects_missing_market_restrictions(tmp_path):
    data = _document()
    del data["sessions"][0]["paper_cycle"]["quotes"][0]["market_restrictions"]
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(HistoricalBacktestBundleError, match="market restrictions"):
        load_historical_backtest_bundle(path)


def test_historical_bundle_rejects_late_market_restrictions(tmp_path):
    data = _document()
    data["sessions"][0]["paper_cycle"]["quotes"][0]["market_restrictions"]["system_ingested_at"] = (
        "2025-01-10T15:31:00+05:30"
    )
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(HistoricalBacktestBundleError, match="unavailable at the decision cutoff"):
        load_historical_backtest_bundle(path)


def test_historical_bundle_rejects_missing_tax_estimates(tmp_path):
    data = _document()
    data["sessions"][0]["paper_cycle"]["tax_cost_rate_on_sales"] = {}
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(HistoricalBacktestBundleError, match="tax-on-sale estimates"):
        load_historical_backtest_bundle(path)



def test_historical_bundle_rejects_unknown_return_availability(tmp_path):
    data = _document()
    data["sessions"][0]["paper_cycle"]["return_panel"]["observations"][0]["available_at"] = None
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(HistoricalBacktestBundleError, match="unknown availability"):
        load_historical_backtest_bundle(path)


def test_historical_bundle_rejects_return_observation_outside_calendar(tmp_path):
    data = _document()
    data["sessions"][0]["paper_cycle"]["return_panel"]["observations"][0]["session_date"] = "2024-12-30"
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(HistoricalBacktestBundleError, match="absent from exchange_calendar"):
        load_historical_backtest_bundle(path)


def test_paper_config_preflight_rejects_insufficient_history(tmp_path):
    from quant_next.bot.paper_bot import PaperBotConfig
    from quant_next.evaluation.backtest_cli import _validate_sessions_for_bot_config

    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(_document()), encoding="utf-8")
    bundle, _ = load_historical_backtest_bundle(path)
    config = PaperBotConfig(minimum_history_sessions=9)
    with pytest.raises(HistoricalBacktestBundleError, match="required by the paper scenario engine"):
        _validate_sessions_for_bot_config(bundle["sessions"], config)


def _write_assembly_inputs(root, *, eligible=True, feature_day_offset=0):
    from copy import deepcopy

    from quant_next.evaluation.backtest_bundle_assembler import (
        assemble_prepared_backtest_bundle,
    )

    data = _document()
    entries = []
    for index, session in enumerate(data["sessions"]):
        day = datetime.fromisoformat(session["paper_cycle"]["as_of"]).date()
        market = {
            "schema_version": 1,
            "operation": "paper_session_market_inputs",
            "paper_cycle": deepcopy(session["paper_cycle"]),
            "backtest_metadata": deepcopy(session["backtest_metadata"]),
        }
        forecast = market["paper_cycle"]["forecasts"][0]
        # Market-input documents intentionally contain no forecast payload;
        # the assembler joins the separate PIT forecast result below.
        market["paper_cycle"].pop("forecasts")
        feature_day = day + timedelta(days=feature_day_offset)
        forecast_cutoff = forecast["cutoff_at"]
        forecast_result = {
            "schema_version": 1,
            "operation": "pit_forecast_session",
            "temporal_mode": "historical_public",
            "feature_as_of": feature_day.isoformat(),
            "cutoff_at": forecast_cutoff,
            "model_id": "fixture-model",
            "model_version": "fixture-v1",
            "model_artifact_sha256": "a" * 64,
            "request_sha256": "b" * 64,
            "approval_required": True,
            "approval_supplied": True,
            "promotion": "NOT_PERFORMED",
            "real_money_execution": "NOT_PERFORMED",
            "forecasts": [{
                "forecast": forecast,
                "provenance": {
                    "input_snapshot_id": "c" * 64,
                    "feature_revision_ids": [f"revision-{index}"],
                    "source_ids": ["reviewed-feature-source"],
                    "source_hashes": ["d" * 64],
                    "allocation_eligible": eligible,
                    "allocation_eligibility_reason": "fixture-approved",
                },
            }],
        }
        market_path = root / f"market-{index}.json"
        forecast_path = root / f"forecast-{index}.json"
        market_path.write_text(json.dumps(market), encoding="utf-8")
        forecast_path.write_text(json.dumps(forecast_result), encoding="utf-8")
        entries.append({
            "market_input": market_path.name,
            "forecast_result": forecast_path.name,
        })
    manifest = {
        "schema_version": 1,
        "operation": "historical_backtest_assembly",
        "experiment": deepcopy(data["experiment"]),
        "pre_registration": deepcopy(data["pre_registration"]),
        "exchange_calendar": deepcopy(data["exchange_calendar"]),
        "aum_levels": deepcopy(data["aum_levels"]),
        "cost_multipliers": deepcopy(data["cost_multipliers"]),
        "sessions": entries,
    }
    manifest_path = root / "assembly.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest_path, assemble_prepared_backtest_bundle


def test_bundle_assembler_joins_forecasts_and_revalidates_canonical_input(tmp_path):
    from quant_next.evaluation.backtest_cli import load_historical_backtest_bundle

    manifest, assemble = _write_assembly_inputs(tmp_path)
    output = tmp_path / "assembled" / "historical.json"
    result = assemble(manifest, output)
    bundle, digest = load_historical_backtest_bundle(output)
    assert result["status"] == "assembled"
    assert result["session_count"] == 2
    assert result["forecast_count"] == 2
    assert len(result["output_sha256"]) == 64
    assert len(digest) == 64
    assert len(bundle["sessions"]) == 2
    assert bundle["manifest"].parameters["assembly_manifest_sha256"] == result["manifest_sha256"]
    assert len(bundle["sessions"][0].forecasts) == 1


def test_bundle_assembler_preserves_strategy_routing_inputs(tmp_path):
    from quant_next.evaluation.backtest_cli import load_historical_backtest_bundle

    manifest, assemble = _write_assembly_inputs(tmp_path)
    manifest_doc = json.loads(manifest.read_text(encoding="utf-8"))
    for index, entry in enumerate(manifest_doc["sessions"]):
        market_path = tmp_path / entry["market_input"]
        market = json.loads(market_path.read_text(encoding="utf-8"))
        day = datetime.fromisoformat(market["paper_cycle"]["as_of"]).date()
        market["backtest_metadata"]["strategy_routing"] = _strategy_routing(
            day, "trending_up", ("momentum_cross_sectional",)
        )
        market_path.write_text(json.dumps(market), encoding="utf-8")

    output = tmp_path / "assembled" / "routed-historical.json"
    result = assemble(manifest, output)
    bundle, _ = load_historical_backtest_bundle(output)

    assert result["status"] == "assembled"
    assert len(bundle["sessions"]) == 2
    assert all(
        session.strategy_route.family_name == "momentum_cross_sectional"
        for session in bundle["sessions"]
    )
    assert all(
        session.strategy_entry_eligible_security_ids == (SECURITY,)
        for session in bundle["sessions"]
    )
    assert all(
        session.strategy_route_manifest["router_version"] == "regime-strategy-router-v1"
        for session in bundle["sessions"]
    )


def test_bundle_assembler_rejects_unapproved_or_ineligible_forecast(tmp_path):
    from quant_next.evaluation.backtest_bundle_assembler import (
        BacktestAssemblyError,
        assemble_prepared_backtest_bundle,
    )

    manifest, _ = _write_assembly_inputs(tmp_path, eligible=False)
    with pytest.raises(BacktestAssemblyError, match="not allocation eligible"):
        assemble_prepared_backtest_bundle(manifest, tmp_path / "out.json")
    assert not (tmp_path / "out.json").exists()


def test_bundle_assembler_rejects_forecast_for_different_session(tmp_path):
    from quant_next.evaluation.backtest_bundle_assembler import (
        BacktestAssemblyError,
        assemble_prepared_backtest_bundle,
    )

    manifest, _ = _write_assembly_inputs(tmp_path, feature_day_offset=1)
    with pytest.raises(BacktestAssemblyError, match="does not match market-input decision session"):
        assemble_prepared_backtest_bundle(manifest, tmp_path / "out.json")
    assert not (tmp_path / "out.json").exists()


def test_bundle_assembler_rejects_source_path_escape(tmp_path):
    from quant_next.evaluation.backtest_bundle_assembler import (
        BacktestAssemblyError,
        assemble_prepared_backtest_bundle,
    )

    manifest, _ = _write_assembly_inputs(tmp_path)
    payload = json.loads(manifest.read_text(encoding="utf-8"))
    payload["sessions"][0]["market_input"] = "../outside.json"
    manifest.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(BacktestAssemblyError, match="escapes"):
        assemble_prepared_backtest_bundle(manifest, tmp_path / "out.json")


def test_historical_bundle_loads_discovery_snapshot_provenance(tmp_path):
    data = _document()
    routing = _strategy_routing(
        date(2025, 1, 10), "trending_up", ("momentum_cross_sectional",)
    )
    routing["discovery_source_ref"] = "pit-discovery-scan://sha256/" + "f" * 64
    routing["discovery_source_sha256"] = "f" * 64
    data["sessions"][0]["backtest_metadata"]["strategy_routing"] = routing
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")

    bundle, _ = load_historical_backtest_bundle(path)
    session = bundle["sessions"][0]
    assert session.discovery_source_ref == routing["discovery_source_ref"]
    assert session.discovery_source_sha256 == "f" * 64
    assert session.strategy_route_manifest["discovery_source_sha256"] == "f" * 64


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("discovery_source_ref", "pit-discovery-scan://incomplete", "discovery_source_sha256"),
        ("discovery_source_sha256", "bad-digest", "lowercase SHA-256"),
    ],
)
def test_historical_bundle_rejects_invalid_discovery_source_provenance(
    tmp_path, field, value, message
):
    data = _document()
    routing = _strategy_routing(
        date(2025, 1, 10), "trending_up", ("momentum_cross_sectional",)
    )
    routing[field] = value
    if field == "discovery_source_sha256":
        routing["discovery_source_ref"] = "pit-discovery-scan://sha256/" + "f" * 64
    data["sessions"][0]["backtest_metadata"]["strategy_routing"] = routing
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(HistoricalBacktestBundleError, match=message):
        load_historical_backtest_bundle(path)



def test_historical_bundle_rejects_boolean_strategy_schema_version(tmp_path):
    data = _document()
    routing = _strategy_routing(
        date(2025, 1, 10), "trending_up", ("momentum_cross_sectional",)
    )
    routing["schema_version"] = True
    data["sessions"][0]["backtest_metadata"]["strategy_routing"] = routing
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(HistoricalBacktestBundleError, match="schema_version must be integer 1"):
        load_historical_backtest_bundle(path)


def test_historical_bundle_rejects_boolean_discovery_confidence(tmp_path):
    data = _document()
    routing = _strategy_routing(
        date(2025, 1, 10), "trending_up", ("momentum_cross_sectional",)
    )
    routing["discovery_signals"][0]["confidence_score"] = True
    data["sessions"][0]["backtest_metadata"]["strategy_routing"] = routing
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(HistoricalBacktestBundleError, match="confidence_score must be a JSON number"):
        load_historical_backtest_bundle(path)
