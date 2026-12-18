"""Integration tests for the canonical PIT discovery runner."""
import hashlib
import json
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

from quant_next.truth.cli import main
from quant_next.truth.pit_security_master import PITSecurityMaster
from quant_next.truth.pit_store import PersistentPITStore
from quant_next.truth.source_registry import (
    SourcePermissionStatus,
    SourceRegistration,
    SourceRegistry,
    SourceUse,
)


IST = ZoneInfo("Asia/Kolkata")


def _sessions(start, count):
    values = []
    day = start
    while len(values) < count:
        if day.weekday() < 5:
            values.append(day)
        day += timedelta(days=1)
    return values


def _register_source(store, source_id, data_types):
    reviewed_at = datetime(2020, 1, 2, 9, 0, tzinfo=timezone.utc)
    SourceRegistry(store).register(SourceRegistration(
        source_id=source_id,
        provider_name="PIT discovery integration fixture",
        source_type="synthetic_unit_test_fixture",
        data_types=tuple(data_types),
        permission_status=SourcePermissionStatus.RESEARCH_ONLY,
        allowed_uses=(SourceUse.BACKTEST,),
        effective_from=datetime(2020, 1, 1, tzinfo=timezone.utc),
        public_available_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
        system_ingested_at=reviewed_at,
        revision_recorded_at=reviewed_at + timedelta(minutes=1),
        source_timezone="Asia/Kolkata",
        timestamp_semantics="fixture_exchange_event_time",
        terms_reference=f"fixture:terms:{source_id}",
        licence_document_sha256=hashlib.sha256(source_id.encode()).hexdigest(),
        review_reference=f"fixture:review:{source_id}",
        reviewed_by="unit-test-only",
        reviewed_at=reviewed_at,
    ))


def _build_pit_fixture(store_dir, calendar_csv, market_input, sessions, *, with_sector=False):
    store = PersistentPITStore(store_dir)
    try:
        _register_source(store, "fixture:eod", ("eod_ohlcv",))
        _register_source(store, "fixture:calendar", ("exchange_calendar",))
        _register_source(store, "fixture:security", ("security_master",))
        if with_sector:
            _register_source(store, "fixture:issuer", ("issuer_master",))

        instrument_id = uuid4()
        master = PITSecurityMaster(store)
        if with_sector:
            master.register_issuer(
                issuer_id="issuer-fixture",
                legal_name="Fixture Industries Limited",
                effective_from=sessions[0],
                public_available_at=datetime.combine(sessions[0], time(15, 40), IST),
                source_id="fixture:issuer",
                sector="Industrials",
                system_ingested_at=datetime(2026, 12, 18, 10, 0, tzinfo=IST),
                source_hash="f" * 64,
            )
        master.register_security(
            exchange="NSE",
            symbol="FIXTURE",
            effective_from=sessions[0],
            public_available_at=datetime.combine(sessions[0], time(15, 45), IST),
            source_id="fixture:security",
            instrument_id=str(instrument_id),
            issuer_id="issuer-fixture" if with_sector else None,
            series="EQ",
            listing_date=sessions[0],
            system_ingested_at=datetime(2026, 12, 18, 10, 0, tzinfo=IST),
            source_hash="d" * 64,
        )

        previous = Decimal("100")
        for index, day in enumerate(sessions):
            # Alternating daily returns give the volatility family a finite,
            # non-zero long-window reference without using future observations.
            change = Decimal("1.004") if index % 2 == 0 else Decimal("0.997")
            close = previous * change
            previous = close
            store.insert_eod({
                "instrument_id": instrument_id.hex,
                "issuer_id": None,
                "isin": None,
                "exchange": "NSE",
                "symbol": "FIXTURE",
                "trade_date": day,
                "series": "EQ",
                "prev_close": previous / change if index else None,
                "open": close,
                "high": close * Decimal("1.01"),
                "low": close * Decimal("0.99"),
                "close": close,
                "last_price": close,
                "volume": 100_000,
                "turnover": Decimal("6000000"),
                "num_trades": 1000,
                "deliverable_qty": 50_000,
                "delivery_pct": Decimal("50"),
                "trading_status": "ACTIVE",
                "identity_resolved": True,
                "source_file_hash": hashlib.sha256(f"eod:{day}".encode()).hexdigest(),
                "source_id": "fixture:eod",
                "parser_version": "fixture-v1",
                "public_available_at": datetime.combine(day, time(15, 50), IST),
                "system_ingested_at": datetime.combine(day, time(16, 5), IST),
                "availability_uncertain": False,
                "availability_evidence_hash": "e" * 64,
            })
        store.close()

    except Exception:
        store.close()
        raise

    calendar_csv.write_text(
        "session_date\n" + "".join(f"{day.isoformat()}\n" for day in sessions),
        encoding="utf-8",
    )
    paper_cycle = {
        "as_of": datetime.combine(sessions[-1], time(16, 0), IST).isoformat(),
    }
    if with_sector:
        paper_cycle["quotes"] = [{"security_id": str(instrument_id)}]
        paper_cycle["sectors"] = {str(instrument_id): "STALE_CALLER_SECTOR"}
    market_input.write_text(json.dumps({
        "schema_version": 1,
        "operation": "paper_session_market_inputs",
        "paper_cycle": paper_cycle,
        "backtest_metadata": {
            "delisted_security_count": 0,
            "data_snapshot_id": "fixture-data",
        },
    }), encoding="utf-8")
    return instrument_id


def test_run_pit_discovery_attaches_routing_to_canonical_market_input(tmp_path, capsys):
    sessions = _sessions(date(2025, 1, 2), 130)
    store_dir = tmp_path / "pit"
    calendar_csv = tmp_path / "sessions.csv"
    market_input = tmp_path / "market-input.json"
    routed_output = tmp_path / "routed-market-input.json"
    report_output = tmp_path / "discovery-report.json"
    _build_pit_fixture(store_dir, calendar_csv, market_input, sessions)

    permission_cutoff = "2026-12-18T20:00:00+05:30"
    knowledge_cutoff = datetime.combine(sessions[-1], time(16, 0), IST).isoformat()
    rc = main([
        "run-pit-discovery",
        "--store-dir", str(store_dir),
        "--exchange", "NSE",
        "--start-date", sessions[0].isoformat(),
        "--as-of-date", sessions[-1].isoformat(),
        "--knowledge-cutoff", knowledge_cutoff,
        "--permission-cutoff", permission_cutoff,
        "--mode", "historical_public",
        "--use", "backtest",
        "--calendar-sessions-csv", str(calendar_csv),
        "--calendar-source-id", "fixture:calendar",
        "--calendar-grade", "verified_official",
        "--families", "volatility_timing",
        "--market-input", str(market_input),
        "--output", str(routed_output),
        "--report-output", str(report_output),
    ])

    assert rc == 0, capsys.readouterr().err
    routed = json.loads(routed_output.read_text(encoding="utf-8"))
    report = json.loads(report_output.read_text(encoding="utf-8"))
    original = json.loads(market_input.read_text(encoding="utf-8"))

    assert "strategy_routing" not in original["backtest_metadata"]
    routing = routed["backtest_metadata"]["strategy_routing"]
    assert routing["schema_version"] == 1
    assert routing["aggregate_market_state"]["as_of"] == sessions[-1].isoformat()
    assert routing["source_sha256"] == report["scan"]["input_sha256"]
    assert report["operation"] == "pit_discovery_run"
    assert report["universe"]["security_master_members"] == 1
    assert report["universe"]["backtest_quote_universe_members"] == 1
    assert report["universe"]["eligible_instrument_count"] == 1
    assert len(report["universe"]["security_master_revision_ids"]) == 1
    assert report["universe"]["security_master_source_ids"] == ["fixture:security"]
    assert report["calendar"]["source_sha256"] == hashlib.sha256(calendar_csv.read_bytes()).hexdigest()
    assert report["market_data"]["adjusted_bar_count"] == len(sessions)
    assert report["market_data"]["eod_source_ids"] == ["fixture:eod"]
    assert report["backtest_handoff"]["assembler_field"] == "backtest_metadata.strategy_routing"
    assert report["evidence_classification"]["profitability"] == "NOT_VALIDATED"


def test_run_pit_discovery_fails_closed_without_calendar_permission(tmp_path, capsys):
    sessions = _sessions(date(2025, 1, 2), 130)
    store_dir = tmp_path / "pit"
    calendar_csv = tmp_path / "sessions.csv"
    market_input = tmp_path / "market-input.json"
    routed_output = tmp_path / "routed-market-input.json"
    report_output = tmp_path / "discovery-report.json"
    _build_pit_fixture(store_dir, calendar_csv, market_input, sessions)

    # Remove the calendar permission revision after fixture construction.
    store = PersistentPITStore(store_dir)
    try:
        store.con.execute(
            "DELETE FROM pit_revisions WHERE entity_key=? AND record_type=?",
            ["fixture:calendar", "source_registry"],
        )
    finally:
        store.close()

    rc = main([
        "run-pit-discovery",
        "--store-dir", str(store_dir),
        "--exchange", "NSE",
        "--start-date", sessions[0].isoformat(),
        "--as-of-date", sessions[-1].isoformat(),
        "--knowledge-cutoff", datetime.combine(sessions[-1], time(16, 0), IST).isoformat(),
        "--permission-cutoff", "2026-12-18T20:00:00+05:30",
        "--calendar-sessions-csv", str(calendar_csv),
        "--calendar-source-id", "fixture:calendar",
        "--calendar-grade", "verified_official",
        "--families", "volatility_timing",
        "--market-input", str(market_input),
        "--output", str(routed_output),
        "--report-output", str(report_output),
    ])

    assert rc == 2
    assert "no source permission revision was knowable" in capsys.readouterr().err
    assert not routed_output.exists()
    assert not report_output.exists()



def test_run_pit_discovery_authorizes_and_uses_pit_issuer_sector_evidence(tmp_path, capsys):
    sessions = _sessions(date(2025, 1, 2), 130)
    store_dir = tmp_path / "pit"
    calendar_csv = tmp_path / "sessions.csv"
    market_input = tmp_path / "market-input.json"
    routed_output = tmp_path / "routed-market-input.json"
    report_output = tmp_path / "discovery-report.json"
    _build_pit_fixture(
        store_dir,
        calendar_csv,
        market_input,
        sessions,
        with_sector=True,
    )

    rc = main([
        "run-pit-discovery",
        "--store-dir", str(store_dir),
        "--exchange", "NSE",
        "--start-date", sessions[0].isoformat(),
        "--as-of-date", sessions[-1].isoformat(),
        "--knowledge-cutoff", datetime.combine(sessions[-1], time(16, 0), IST).isoformat(),
        "--permission-cutoff", "2026-12-18T20:00:00+05:30",
        "--mode", "historical_public",
        "--use", "backtest",
        "--calendar-sessions-csv", str(calendar_csv),
        "--calendar-source-id", "fixture:calendar",
        "--calendar-grade", "verified_official",
        "--families", "sector_rotation",
        "--market-input", str(market_input),
        "--output", str(routed_output),
        "--report-output", str(report_output),
    ])

    assert rc == 0, capsys.readouterr().err
    report = json.loads(report_output.read_text(encoding="utf-8"))
    routed = json.loads(routed_output.read_text(encoding="utf-8"))

    assert report["sector_evidence"]["classified_instruments"] == 1
    assert report["sector_evidence"]["missing_or_unclassified_instruments"] == 0
    assert report["sector_evidence"]["authorized_issuer_sources"] == ["fixture:issuer"]
    assert report["backtest_handoff"]["pit_sector_map_written_to_paper_cycle"] is True
    assert list(routed["paper_cycle"]["sectors"].values()) == ["Industrials"]
    assert routed["backtest_metadata"]["strategy_routing"]["discovery_signals"] == []
