"""Input-bundle and operator CLI contract tests."""
import json
from dataclasses import replace
from datetime import date, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest

from quant_next.bot.cli import _load_config, _validate_calendar, build_parser
from quant_next.bot.input_bundle import (
    PaperBundleError, load_paper_cycle_bundle, parse_paper_cycle_bundle,
)
from quant_next.portfolio.scenario_generation import (
    HistoricalReturnObservation,
    PITHistoricalReturnPanel,
)

IST = timezone(timedelta(hours=5, minutes=30))


def _bundle_payload():
    instrument_id = str(uuid4())
    snapshot_id = str(uuid4())
    return {
        "schema_version": 1,
        "exchange": "NSE",
        "as_of": "2025-01-03T15:30:00+05:30",
        "quotes": [{
            "security_id": instrument_id,
            "symbol": "TEST",
            "exchange": "NSE",
            "timestamp": "2025-01-03T15:29:30+05:30",
            "last_price": "100.00",
            "bid": "99.95",
            "ask": "100.05",
            "volume": 100000,
            "volatility": "0.02",
            "tick_size": "0.05",
        }],
        "forecasts": [{
            "instrument_id": instrument_id,
            "cutoff_at": "2025-01-03T15:00:00+05:30",
            "model_version": "calibrated-v1",
            "feature_version": "pit-features-v1",
            "snapshot_id": snapshot_id,
            "data_grade": "verified_pit",
            "out_of_distribution_score": "0.05",
            "estimated_round_trip_cost": "0.001",
            "horizons": [{
                "horizon_sessions": 63,
                "expected_return": "0.06",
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
                    "expected_sessions": "63",
                    "q10_sessions": "21",
                    "q50_sessions": "63",
                    "q90_sessions": "126",
                },
                "calibration": {
                    "sample_count": 250,
                    "calibrated": True,
                    "method": "chronological_oof_plus_conformal",
                    "training_cutoff": "2023-12-31",
                    "evaluation_start": "2024-01-01",
                    "evaluation_end": "2024-12-31",
                    "horizon_sessions": 63,
                    "model_version": "calibrated-v1",
                    "conformal_interval_coverage": "0.90",
                    "nominal_interval_coverage": "0.90",
                    "brier_score": "0.19",
                },
            }],
        }],
        "return_panel": {
            "snapshot_id": snapshot_id,
            "cutoff_at": "2025-01-03T15:00:00+05:30",
            "provenance_ref": "licensed-provider:snapshot-123",
            "instrument_ids": [instrument_id],
            "observations": [{
                "session_date": "2025-01-02",
                "cash_return": "0.0001",
                "instrument_returns": {instrument_id: "0.01"},
            }],
        },
        "sectors": {instrument_id: "TECH"},
        "tax_cost_rate_on_sales": {},
    }


def test_bundle_loader_builds_typed_paper_cycle_inputs(tmp_path):
    bundle_path = tmp_path / "paper-cycle.json"
    bundle_path.write_text(json.dumps(_bundle_payload()), encoding="utf-8")

    bundle = load_paper_cycle_bundle(bundle_path)

    assert bundle.exchange == "NSE"
    assert bundle.as_of.isoformat() == "2025-01-03T15:30:00+05:30"
    assert len(bundle.quotes) == 1
    assert bundle.quotes[0].symbol == "TEST"
    assert len(bundle.forecasts) == 1
    assert bundle.forecasts[0].horizon(63).calibration.sample_count == 250
    assert len(bundle.return_panel.observations) == 1
    assert bundle.return_panel.observations[0].instrument_returns
    assert list(bundle.sector_by_security.values()) == ["TECH"]


def test_bundle_loader_parses_source_attributed_market_restrictions():
    payload = _bundle_payload()
    payload["quotes"][0]["market_restrictions"] = {
        "trade_date": "2025-01-03",
        "market_status": "OPEN",
        "buy_allowed": True,
        "sell_allowed": True,
        "source_ref": "exchange-circular:fixture",
        "source_sha256": "a" * 64,
        "public_available_at": "2025-01-03T09:00:00+05:30",
        "system_ingested_at": "2025-01-03T09:01:00+05:30",
        "lower_price_band": "90",
        "upper_price_band": "110",
        "auction_only": False,
        "surveillance_code": "NONE",
    }
    bundle = parse_paper_cycle_bundle(payload)
    restriction = bundle.quotes[0].market_restrictions
    assert restriction is not None
    assert restriction.trade_date == date(2025, 1, 3)
    assert restriction.market_status == "OPEN"
    assert restriction.upper_price_band == Decimal("110")
    assert restriction.source_sha256 == "a" * 64
    assert restriction.public_available_at.isoformat() == "2025-01-03T09:00:00+05:30"
    assert restriction.system_ingested_at.isoformat() == "2025-01-03T09:01:00+05:30"


def test_operational_paper_profile_requires_market_restriction_snapshots():
    from pathlib import Path
    config = _load_config(Path("configs/paper_bot.yaml"))
    assert config.require_market_restrictions is True

def test_bundle_loader_rejects_timezone_naive_decision_time(tmp_path):
    payload = _bundle_payload()
    payload["as_of"] = "2025-01-03T15:30:00"
    bundle_path = tmp_path / "paper-cycle.json"
    bundle_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(PaperBundleError, match="timezone"):
        load_paper_cycle_bundle(bundle_path)


def test_bundle_loader_rejects_unknown_schema_version(tmp_path):
    payload = _bundle_payload()
    payload["schema_version"] = 2
    bundle_path = tmp_path / "paper-cycle.json"
    bundle_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(PaperBundleError, match="schema_version"):
        load_paper_cycle_bundle(bundle_path)


def test_calendar_validation_checks_weekends_and_records_hash(tmp_path):
    bundle_path = tmp_path / "paper-cycle.json"
    bundle_path.write_text(json.dumps(_bundle_payload()), encoding="utf-8")
    bundle = load_paper_cycle_bundle(bundle_path)
    calendar_path = tmp_path / "nse-holidays.csv"
    calendar_path.write_text("date\n2025-01-01\n", encoding="utf-8")

    digest = _validate_calendar(bundle, calendar_path, "date", attest_official=True)
    assert len(digest) == 64

    weekend_panel = PITHistoricalReturnPanel(
        snapshot_id=bundle.return_panel.snapshot_id,
        cutoff_at=bundle.return_panel.cutoff_at,
        provenance_ref="test:weekend",
        instrument_ids=bundle.return_panel.instrument_ids,
        observations=(
            HistoricalReturnObservation(
                session_date=date(2024, 12, 28),
                cash_return=Decimal("0"),
                instrument_returns={
                    bundle.return_panel.instrument_ids[0]: Decimal("0")
                },
            ),
        ),
    )
    weekend_bundle = replace(bundle, return_panel=weekend_panel)
    with pytest.raises(ValueError, match="not recognized"):
        _validate_calendar(weekend_bundle, calendar_path, "date", attest_official=True)


def test_paper_runtime_pins_exact_configuration_bytes_and_blocks_drift(tmp_path):
    from quant_next.bot.cli import _pin_paper_configuration

    config = tmp_path / "paper.yaml"
    config.write_text("risk_aversion: '2.0'\nmax_participation_rate: '0.01'\n", encoding="utf-8")
    manifest = {}
    first_hash = _pin_paper_configuration(manifest, config)

    assert len(first_hash) == 64
    assert manifest["paper_config_sha256"] == first_hash
    assert len(manifest["risk_policy_sha256"]) == 64
    assert manifest["paper_config_path"] == str(config)
    assert _pin_paper_configuration(manifest, config) == first_hash

    config.write_text("risk_aversion: '1.0'\nmax_participation_rate: '0.01'\n", encoding="utf-8")
    with pytest.raises(ValueError, match="differs from the version pinned"):
        _pin_paper_configuration(manifest, config)


def test_paper_runtime_blocks_configuration_path_change(tmp_path):
    from quant_next.bot.cli import _pin_paper_configuration

    original = tmp_path / "paper.yaml"
    alternate = tmp_path / "paper-copy.yaml"
    original.write_text("risk_aversion: '2.0'\n", encoding="utf-8")
    alternate.write_text("risk_aversion: '2.0'\n", encoding="utf-8")
    manifest = {}
    _pin_paper_configuration(manifest, original)
    with pytest.raises(ValueError, match="path differs"):
        _pin_paper_configuration(manifest, alternate)


def test_operator_cli_exposes_run_and_status_commands():
    parser = build_parser()
    run_args = parser.parse_args([
        "run",
        "--bundle", "cycle.json",
        "--calendar-csv", "nse-holidays.csv",
    ])
    status_args = parser.parse_args(["status"])
    remote_args = parser.parse_args([
        "run", "--bundle-url", "https://data.example/bundle",
        "--calendar-csv", "nse-holidays.csv",
    ])
    init_args = parser.parse_args(["init", "--state-dir", "state/paper"])
    assert run_args.command == "run"
    assert run_args.initial_cash == Decimal("1000000")
    assert remote_args.api_key_env == "QUANT_MARKET_DATA_API_KEY"
    assert init_args.command == "init"
    assert status_args.command == "status"
    assert run_args.attest_official_calendar is False


def test_bundle_loader_rejects_missing_sector_classification(tmp_path):
    payload = _bundle_payload()
    payload["sectors"] = {}
    bundle_path = tmp_path / "paper-cycle.json"
    bundle_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(PaperBundleError, match="sector classification"):
        load_paper_cycle_bundle(bundle_path)


def test_calendar_requires_explicit_operator_attestation(tmp_path):
    bundle_path = tmp_path / "paper-cycle.json"
    bundle_path.write_text(json.dumps(_bundle_payload()), encoding="utf-8")
    bundle = load_paper_cycle_bundle(bundle_path)
    calendar_path = tmp_path / "nse-holidays.csv"
    calendar_path.write_text("date\n2025-01-01\n", encoding="utf-8")

    with pytest.raises(ValueError, match="provenance is not verified"):
        _validate_calendar(bundle, calendar_path, "date")


def test_calendar_grade_is_operator_attested():
    from quant_next.truth.exchange_calendar import CalendarGrade

    assert CalendarGrade.OPERATOR_ATTESTED.value == "operator_attested"


def test_paper_account_init_creates_manifest_and_journal(tmp_path, capsys):
    from argparse import Namespace
    from quant_next.bot.cli import init_paper_account

    args = Namespace(state_dir=tmp_path, initial_cash=Decimal("250000"))
    assert init_paper_account(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["execution_mode"] == "PAPER"
    assert (tmp_path / "paper-execution.sqlite").exists()
    manifest = json.loads((tmp_path / "runtime-manifest.json").read_text())
    assert manifest["initial_cash"] == "250000"
    with pytest.raises(ValueError, match="already initialized"):
        init_paper_account(args)


def test_status_reports_account_health_and_missing_mark_boundary(tmp_path, capsys):
    from argparse import Namespace

    from quant_next.bot.cli import _manifest_paths, _write_json_atomic, show_status
    from quant_next.paper.trading_engine import PaperTradingEngine

    initial_cash = Decimal("1000000")
    journal_path, manifest_path = _manifest_paths(tmp_path)
    engine = PaperTradingEngine(
        initial_cash=initial_cash,
        execution_journal_path=str(journal_path),
    )
    engine.close()
    _write_json_atomic(
        manifest_path,
        {
            "schema_version": 1,
            "initial_cash": str(initial_cash),
            "last_completed_session": "2025-01-03",
            "last_report": "reports/paper-session-2025-01-03.json",
        },
    )

    rc = show_status(Namespace(state_dir=tmp_path, initial_cash=initial_cash))
    payload = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert payload["execution_mode"] == "PAPER"
    assert payload["account_health"]["status"] == "HEALTHY"
    assert payload["account_health"]["accounting_reconciliation"] == "passed"
    assert payload["cash_inr"]["settled"] == "1000000"
    assert payload["valuation"]["status"] == "NOT_RECONSTRUCTED"
    assert "do not treat cash-only valuation" in payload["valuation"]["reason"]
    assert payload["last_report"] == "reports/paper-session-2025-01-03.json"

def test_operator_attestation_does_not_claim_verified_official_calendar(tmp_path, monkeypatch):
    from quant_next.bot import cli
    from quant_next.truth.exchange_calendar import CalendarGrade

    bundle_path = tmp_path / "paper-cycle.json"
    bundle_path.write_text(json.dumps(_bundle_payload()), encoding="utf-8")
    bundle = load_paper_cycle_bundle(bundle_path)
    calendar_path = tmp_path / "operator-calendar.csv"
    calendar_path.write_text(chr(10).join(["date", "2025-01-01", ""]), encoding="utf-8")

    observed = {}
    original = cli.ExchangeCalendar.load_holiday_csv

    def capture_grade(self, *args, **kwargs):
        observed["grade"] = kwargs["grade"]
        return original(self, *args, **kwargs)

    monkeypatch.setattr(cli.ExchangeCalendar, "load_holiday_csv", capture_grade)
    cli._validate_calendar(bundle, calendar_path, "date", attest_official=True)

    assert observed["grade"] is CalendarGrade.OPERATOR_ATTESTED


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda p: p["quotes"][0].update(volume=1000.9), "volume must be an integer"),
        (lambda p: p["quotes"][0].update(volume=True), "volume must be an integer"),
        (lambda p: p["forecasts"][0]["horizons"][0].update(horizon_sessions=63.8), "horizon_sessions must be an integer"),
        (lambda p: p["forecasts"][0]["horizons"][0]["calibration"].update(calibrated="false"), "calibrated must be a boolean"),
        (lambda p: p["forecasts"][0].update(invalidation_triggers="bad"), "invalidation_triggers must be a JSON array"),
        (lambda p: p.update(schema_version=True), "schema_version must be an integer"),
        (lambda p: p["quotes"][0].update(symbol=123), "symbol must be a string"),
        (lambda p: p["quotes"][0].pop("tick_size"), "quotes\\[0\\].tick_size is required"),
        (lambda p: p["quotes"][0].update(last_price="100.03"), "last_price is not aligned to the instrument tick size"),
    ],
)
def test_bundle_rejects_coercive_json_fields(tmp_path, mutate, message):
    payload = _bundle_payload()
    mutate(payload)
    bundle_path = tmp_path / "invalid-paper-cycle.json"
    bundle_path.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(PaperBundleError, match=message):
        load_paper_cycle_bundle(bundle_path)


def test_unresolved_session_attempt_blocks_replay():
    from quant_next.bot.cli import _assert_session_attempt_reconciled

    with pytest.raises(ValueError, match="unresolved prior attempt"):
        _assert_session_attempt_reconciled({
            "session_attempt": {"session_date": "2025-01-03", "state": "failed"}
        })
    with pytest.raises(ValueError, match="unresolved prior attempt"):
        _assert_session_attempt_reconciled({
            "session_attempt": {"session_date": "2025-01-03", "state": "running"}
        })


def test_completed_session_attempt_allows_next_session():
    from quant_next.bot.cli import _assert_session_attempt_reconciled

    _assert_session_attempt_reconciled({
        "session_attempt": {"session_date": "2025-01-03", "state": "completed"}
    })


def test_resolve_failed_session_attempt_requires_reconciliation_and_skips_replay(tmp_path, capsys):
    from argparse import Namespace
    from quant_next.bot.cli import _manifest_paths, _write_json_atomic, init_paper_account, resolve_session_attempt

    init_paper_account(Namespace(state_dir=tmp_path, initial_cash=Decimal("250000")))
    capsys.readouterr()  # discard initialization JSON before parsing resolution JSON
    journal_path, manifest_path = _manifest_paths(tmp_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["session_attempt"] = {
        "session_date": "2025-01-03",
        "state": "failed",
        "started_at": "2025-01-03T10:00:00+00:00",
    }
    manifest["risk_halted"] = True
    manifest["risk_halt_reason"] = "operator risk stop"
    _write_json_atomic(manifest_path, manifest)
    args = Namespace(
        state_dir=tmp_path, initial_cash=Decimal("250000"),
        session_date=date(2025, 1, 3), reason="Reviewed journal; no duplicate replay",
        confirm_journal_reconciled=True, cancel_active_orders=False,
    )

    assert resolve_session_attempt(args) == 0
    payload = json.loads(capsys.readouterr().out)
    updated = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert payload["session_attempt"] == "acknowledged"
    assert updated["last_completed_session"] == "2025-01-03"
    assert updated["session_attempt"]["state"] == "acknowledged"
    assert updated["risk_halted"] is True


def test_session_attempt_acknowledgement_allows_progression_without_unhalting_risk():
    from quant_next.bot.cli import _assert_session_attempt_reconciled

    _assert_session_attempt_reconciled({
        "session_attempt": {"session_date": "2025-01-03", "state": "acknowledged"}
    })


def test_failed_session_recovery_refuses_active_orders_until_explicit_cancel(tmp_path):
    from argparse import Namespace
    from quant_next.bot.cli import _manifest_paths, _write_json_atomic, init_paper_account, resolve_session_attempt
    from quant_next.execution.events import OrderSide, OrderType
    from quant_next.paper.trading_engine import PaperTradingEngine

    init_paper_account(Namespace(state_dir=tmp_path, initial_cash=Decimal("250000")))
    journal_path, manifest_path = _manifest_paths(tmp_path)
    engine = PaperTradingEngine(
        initial_cash=Decimal("250000"), execution_journal_path=str(journal_path)
    )
    sid = uuid4()
    order_id = engine.portfolio.order_manager.create_order(
        security_id=sid, side=OrderSide.BUY, order_type=OrderType.LIMIT,
        quantity=Decimal("1"), price=Decimal("100"),
    )
    engine.portfolio.order_manager.submit_order(order_id)
    engine.close()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["session_attempt"] = {
        "session_date": "2025-01-03", "state": "failed",
        "started_at": "2025-01-03T10:00:00+00:00",
    }
    _write_json_atomic(manifest_path, manifest)
    base_args = dict(
        state_dir=tmp_path, initial_cash=Decimal("250000"),
        session_date=date(2025, 1, 3), reason="Reviewed pending order state",
        confirm_journal_reconciled=True,
    )
    with pytest.raises(ValueError, match="active order"):
        resolve_session_attempt(Namespace(**base_args, cancel_active_orders=False))

    assert resolve_session_attempt(Namespace(**base_args, cancel_active_orders=True)) == 0
    recovered = PaperTradingEngine(
        initial_cash=Decimal("250000"), execution_journal_path=str(journal_path)
    )
    assert recovered.portfolio.order_manager.get_order(order_id).status.value == "cancelled"
    assert recovered.portfolio.order_manager.get_active_orders() == []
    recovered.close()


def test_status_reconstructs_cash_nav_from_matching_completed_market_snapshot(tmp_path, capsys):
    from argparse import Namespace
    from quant_next.bot.cli import _manifest_paths, _write_json_atomic, show_status
    from quant_next.paper.trading_engine import PaperTradingEngine

    initial_cash = Decimal("1000000")
    journal_path, manifest_path = _manifest_paths(tmp_path)
    instrument = uuid4()
    engine = PaperTradingEngine(initial_cash=initial_cash, execution_journal_path=str(journal_path))
    engine.update_market_data(
        date(2025, 1, 3), {instrument: Decimal("125.50")},
        market_snapshot_id="bundle-xyz", market_provenance_ref="provider:sample",
    )
    engine.close()
    _write_json_atomic(manifest_path, {
        "schema_version": 1, "initial_cash": str(initial_cash),
        "last_completed_session": "2025-01-03",
        "session_attempt": {"session_date": "2025-01-03", "state": "completed"},
    })
    rc = show_status(Namespace(state_dir=tmp_path, initial_cash=initial_cash))
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["valuation"]["status"] == "RECONSTRUCTED"
    assert payload["valuation"]["nav_inr"] == "1000000"
    assert payload["valuation"]["market_snapshot_id"] == "bundle-xyz"


def test_status_does_not_reconstruct_nav_for_unresolved_session(tmp_path, capsys):
    from argparse import Namespace
    from quant_next.bot.cli import _manifest_paths, _write_json_atomic, show_status
    from quant_next.paper.trading_engine import PaperTradingEngine

    initial_cash = Decimal("1000000")
    journal_path, manifest_path = _manifest_paths(tmp_path)
    engine = PaperTradingEngine(initial_cash=initial_cash, execution_journal_path=str(journal_path))
    instrument = uuid4()
    engine.update_market_data(
        date(2025, 1, 3), {instrument: Decimal("125.50")},
        market_snapshot_id="bundle-xyz", market_provenance_ref="provider:sample",
    )
    engine.close()
    _write_json_atomic(manifest_path, {
        "schema_version": 1, "initial_cash": str(initial_cash),
        "last_completed_session": "2025-01-03",
        "session_attempt": {"session_date": "2025-01-03", "state": "failed"},
    })
    rc = show_status(Namespace(state_dir=tmp_path, initial_cash=initial_cash))
    payload = json.loads(capsys.readouterr().out)
    assert rc == 2
    assert payload["valuation"]["status"] == "NOT_RECONSTRUCTED"

def test_bundle_loader_requires_and_parses_same_session_return_availability(tmp_path):
    payload = _bundle_payload()
    row = payload["return_panel"]["observations"][0]
    row["session_date"] = "2025-01-03"
    row["available_at"] = "2025-01-03T14:59:00+05:30"
    bundle_path = tmp_path / "same-session-available.json"
    bundle_path.write_text(json.dumps(payload), encoding="utf-8")

    bundle = load_paper_cycle_bundle(bundle_path)
    assert bundle.return_panel.observations[0].available_at.isoformat() == (
        "2025-01-03T14:59:00+05:30"
    )

    row.pop("available_at")
    bundle_path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="explicit available_at"):
        load_paper_cycle_bundle(bundle_path)



def test_bundle_loader_parses_pit_market_state_axes_with_bound_snapshot():
    payload = _bundle_payload()
    snapshot_id = payload["return_panel"]["snapshot_id"]

    def axis(value, *, sample_count=100, uncertainty="0.10"):
        return {
            "value": value,
            "uncertainty": uncertainty,
            "sample_count": sample_count,
            "quality_flags": [],
            "components": {"source_component": "0.50"},
        }

    payload["market_state_axes"] = {
        "as_of": "2025-01-03",
        "knowledge_cutoff": "2025-01-03T15:00:00+05:30",
        "version": "market-state-axes-v1",
        "input_snapshot_id": snapshot_id,
        "trend_breadth": axis("0.60"),
        "vol_stress": axis("0.80"),
        "dispersion_corr": axis("0.40"),
        "liquidity_surveillance": axis(None, sample_count=0, uncertainty="1"),
    }

    bundle = parse_paper_cycle_bundle(payload)
    assert bundle.market_state_axes is not None
    assert bundle.market_state_axes.as_of == date(2025, 1, 3)
    assert bundle.market_state_axes.input_snapshot_id == snapshot_id
    assert bundle.market_state_axes.vol_stress.value == Decimal("0.80")
    assert bundle.market_state_axes.liquidity_surveillance.value is None
    assert bundle.market_state_axes.trend_breadth.components == (
        ("source_component", Decimal("0.50")),
    )


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (
            lambda axes: axes.update(
                as_of="2025-01-02",
                knowledge_cutoff="2025-01-02T15:00:00+05:30",
            ),
            "market_state_axes.as_of must match",
        ),
        (
            lambda axes: axes.update(
                input_snapshot_id="different-snapshot"
            ),
            "input_snapshot_id must match",
        ),
        (
            lambda axes: axes.update(
                knowledge_cutoff="2025-01-03T15:01:00+05:30"
            ),
            "knowledge_cutoff cannot exceed",
        ),
        (
            lambda axes: axes["vol_stress"].update(uncertainty="NaN"),
            "must be finite",
        ),
    ],
)
def test_bundle_loader_rejects_invalid_market_state_axes(mutate, message):
    payload = _bundle_payload()
    snapshot_id = payload["return_panel"]["snapshot_id"]
    payload["market_state_axes"] = {
        "as_of": "2025-01-03",
        "knowledge_cutoff": "2025-01-03T15:00:00+05:30",
        "version": "market-state-axes-v1",
        "input_snapshot_id": snapshot_id,
        "trend_breadth": {
            "value": "0.60", "uncertainty": "0.10", "sample_count": 100,
        },
        "vol_stress": {
            "value": "0.80", "uncertainty": "0.10", "sample_count": 100,
        },
        "dispersion_corr": {
            "value": "0.40", "uncertainty": "0.10", "sample_count": 100,
        },
        "liquidity_surveillance": {
            "value": None, "uncertainty": "1", "sample_count": 0,
        },
    }
    mutate(payload["market_state_axes"])
    with pytest.raises(PaperBundleError, match=message):
        parse_paper_cycle_bundle(payload)
