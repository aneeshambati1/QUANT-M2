"""Operator data CLI tests: local-only imports, attestation and coverage."""
import csv
import json
import pytest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

from quant_next.truth.cli import main
from quant_next.truth.pit_store import PersistentPITStore
from quant_next.truth.pit_security_master import PITSecurityMaster
from quant_next.truth.source_registry import (
    SourcePermissionStatus,
    SourceRegistration,
    SourceRegistry,
    SourceUse,
)




def _register_source(store_dir, source_id, data_types="eod_ohlcv"):
    rc = main([
        "register-source", "--store-dir", str(store_dir),
        "--source-id", source_id,
        "--provider-name", "Fixture Licensed Provider",
        "--source-type", "licensed_market_data",
        "--data-types", data_types,
        "--permission-status", "research_only",
        "--allowed-uses", "research,backtest",
        "--effective-from", "2020-01-01T00:00:00+00:00",
        "--public-available-at", "2026-12-16T08:00:00+00:00",
        "--system-ingested-at", "2026-12-16T08:05:00+00:00",
        "--revision-recorded-at", "2026-12-16T08:06:00+00:00",
        "--source-timezone", "Asia/Kolkata",
        "--timestamp-semantics", "exchange_event_time",
        "--terms-reference", "fixture:terms",
        "--licence-document-sha256", sha256(b"fixture licence").hexdigest(),
        "--review-reference", "fixture:legal-review",
        "--reviewed-by", "fixture:reviewer",
        "--reviewed-at", "2026-12-16T08:04:00+00:00",
        "--revision-reason", "test source permission",
        "--output", str(store_dir / "source-registration.json"),
    ])
    assert rc == 0


def _permission_args():
    return ["--permission-cutoff", "2026-12-17T09:00:00+00:00", "--use", "research"]


NSE_FIXTURE = (
    "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,"
    "TIMESTAMP,TOTALTRADES,ISIN\n"
    "RELIANCE,EQ,2500,2550,2480,2540,2538,2495,1000000,2500000000,"
    "01-JAN-2024,5000,INE002A01018\n"
)


def test_local_nse_ingestion_archives_and_reports_unverified_grade(tmp_path, capsys):
    input_dir = tmp_path / "nse"
    input_dir.mkdir()
    (input_dir / "PR010124.csv").write_text(NSE_FIXTURE, encoding="utf-8")
    store_dir = tmp_path / "pit"
    _register_source(store_dir, "fixture:nse-eod")

    rc = main([
        "ingest-local", "--exchange", "NSE",
        "--directory", str(input_dir),
        "--start-date", "2024-01-01", "--end-date", "2024-01-01",
        "--store-dir", str(store_dir),
        "--source-id", "fixture:nse-eod",
        "--license-tag", "OPERATOR_SUPPLIED",
        "--confirm-authorized-use",
        *_permission_args(),
    ])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["files_seen"] == 1
    assert payload["rows_persisted"] == 1
    assert payload["status"] == "INGESTED"
    assert payload["source_id"] == "fixture:nse-eod"
    assert payload["license_validation"] == "NOT_INDEPENDENTLY_PERFORMED"
    assert payload["network_access"] == "NOT_USED"
    assert payload["operator_authorized_use_attested"] is True

    store = PersistentPITStore(store_dir)
    try:
        row = store.con.execute(
            "SELECT COUNT(*) FROM fact_eod_ohlcv_raw"
        ).fetchone()
        assert row[0] == 1
    finally:
        store.close()


def test_local_ingestion_requires_operator_attestation(tmp_path, capsys):
    input_dir = tmp_path / "nse"
    input_dir.mkdir()
    (input_dir / "PR010124.csv").write_text(NSE_FIXTURE, encoding="utf-8")
    rc = main([
        "ingest-local", "--exchange", "NSE",
        "--directory", str(input_dir),
        "--start-date", "2024-01-01", "--end-date", "2024-01-01",
        "--store-dir", str(tmp_path / "pit"),
        *_permission_args(),
    ])
    assert rc == 2
    assert "--confirm-authorized-use" in capsys.readouterr().err


def test_date_mismatch_is_quarantined_and_returns_partial_status(tmp_path, capsys):
    input_dir = tmp_path / "nse"
    input_dir.mkdir()
    mismatched = NSE_FIXTURE.replace("01-JAN-2024", "02-JAN-2024")
    (input_dir / "PR010124.csv").write_text(mismatched, encoding="utf-8")
    _register_source(tmp_path / "pit", "nse_bhavcopy")
    rc = main([
        "ingest-local", "--exchange", "NSE",
        "--directory", str(input_dir),
        "--start-date", "2024-01-01", "--end-date", "2024-01-01",
        "--store-dir", str(tmp_path / "pit"),
        "--confirm-authorized-use",
        *_permission_args(),
    ])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 2
    assert payload["status"] == "PARTIAL_OR_REVIEW_REQUIRED"
    assert payload["files"][0]["quarantined"] is True
    store = PersistentPITStore(tmp_path / "pit")
    try:
        assert store.con.execute("SELECT COUNT(*) FROM fact_eod_ohlcv_raw").fetchone()[0] == 0
        assert store.con.execute("SELECT COUNT(*) FROM fact_source_files").fetchone()[0] == 1
    finally:
        store.close()


def test_coverage_command_reads_store_without_promoting_grade(tmp_path, capsys):
    store = PersistentPITStore(tmp_path / "pit")
    store.close()
    rc = main(["coverage", "--store-dir", str(tmp_path / "pit")])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    eod = next(row for row in payload["tables"] if row["table_name"] == "fact_eod_ohlcv_raw")
    assert eod["grade"] == "conservative_lag"
    assert eod["record_count"] == 0


def test_empty_source_directory_is_not_reported_as_success(tmp_path, capsys):
    input_dir = tmp_path / "nse"
    input_dir.mkdir()
    _register_source(tmp_path / "pit", "nse_bhavcopy")
    rc = main([
        "ingest-local", "--exchange", "NSE",
        "--directory", str(input_dir),
        "--start-date", "2024-01-01", "--end-date", "2024-01-02",
        "--store-dir", str(tmp_path / "pit"),
        "--confirm-authorized-use",
        *_permission_args(),
    ])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 2
    assert payload["files_seen"] == 0
    assert payload["status"] == "PARTIAL_OR_REVIEW_REQUIRED"


def test_local_bse_ingestion_uses_canonical_pipeline_and_preserves_delivery(tmp_path, capsys):
    input_dir = tmp_path / "bse"
    input_dir.mkdir()
    header = (
        "SC_CODE,SC_NAME,SC_GROUP,SC_ID,DATE,OPEN,HIGH,LOW,CLOSE,LAST,"
        "PREVCLOSE,NO_SH_SHD,NET_TRDVAL,NO_TRADES,DELIV_QTY,DELIV_PER,ISIN_CODE\n"
    )
    row = (
        "500325,RELIANCE,A,500325,01-Jan-2024,2500,2550,2480,2540,2538,"
        "2495,1000000,2500000000,5000,605000,60.5,INE002A01018\n"
    )
    (input_dir / "20240101.csv").write_text(header + row, encoding="utf-8")
    store_dir = tmp_path / "pit"
    _register_source(store_dir, "bse_bhavcopy")

    rc = main([
        "ingest-local", "--exchange", "BSE",
        "--directory", str(input_dir),
        "--start-date", "2024-01-01", "--end-date", "2024-01-01",
        "--store-dir", str(store_dir),
        "--license-tag", "OPERATOR_SUPPLIED",
        "--confirm-authorized-use",
        *_permission_args(),
    ])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["exchange"] == "BSE"
    assert payload["rows_persisted"] == 1
    assert payload["source_id"] == "bse_bhavcopy"

    store = PersistentPITStore(store_dir)
    try:
        row = store.con.execute(
            "SELECT exchange, volume, deliverable_qty, delivery_pct "
            "FROM fact_eod_ohlcv_raw"
        ).fetchone()
        assert row == ("BSE", 1000000, 605000, 60.5)
    finally:
        store.close()


def _register_backtest_source(store, source_id, data_type):
    registration_time = datetime(2024, 12, 20, 9, 0, tzinfo=timezone.utc)
    SourceRegistry(store).register(SourceRegistration(
        source_id=source_id,
        provider_name=f"Synthetic fixture source {source_id}",
        source_type="synthetic_unit_test_fixture",
        data_types=(data_type,),
        permission_status=SourcePermissionStatus.RESEARCH_ONLY,
        allowed_uses=(SourceUse.BACKTEST,),
        effective_from=datetime(2020, 1, 1, tzinfo=timezone.utc),
        public_available_at=registration_time,
        system_ingested_at=registration_time + timedelta(minutes=1),
        revision_recorded_at=registration_time + timedelta(minutes=2),
        source_timezone="Asia/Kolkata",
        timestamp_semantics="synthetic_fixture",
        terms_reference=f"fixture:terms:{source_id}",
        licence_document_sha256=sha256(source_id.encode()).hexdigest(),
        review_reference=f"fixture:review:{source_id}",
        reviewed_by="unit-test-only",
        reviewed_at=registration_time,
    ))


def test_audit_coverage_cli_uses_archived_csv_and_reports_complete_synthetic_fixture(tmp_path, capsys):
    store_dir = tmp_path / "pit"
    store = PersistentPITStore(store_dir)
    _register_backtest_source(store, "calendar_fixture", "exchange_calendar")
    _register_backtest_source(store, "universe_fixture", "historical_universe_status")
    _register_backtest_source(store, "eod_fixture", "eod_ohlcv")

    eod_bytes = (
        b"trade_date,instrument_id,series,close\n"
        b"2025-01-02,INS-A,EQ,101\n"
    )
    eod_hash = store.store_raw_file(
        eod_bytes,
        "eod_fixture",
        "eod-fixture.csv",
        license_tag="SYNTHETIC_TEST_FIXTURE",
        acquired_method="test_fixture",
    )
    now = datetime.now(timezone.utc)
    store.insert_eod({
        "instrument_id": "INS-A",
        "exchange": "NSE",
        "symbol": "INS-A",
        "trade_date": date(2025, 1, 2),
        "series": "EQ",
        "open": Decimal("100"),
        "high": Decimal("102"),
        "low": Decimal("99"),
        "close": Decimal("101"),
        "volume": 1000,
        "turnover": Decimal("101000"),
        "identity_resolved": True,
        "source_file_hash": eod_hash,
        "source_id": "eod_fixture",
        "parser_version": "synthetic-test-v1",
        "public_available_at": datetime(2025, 1, 2, 13, 30, tzinfo=timezone.utc),
        "system_ingested_at": now,
    })
    store.close()

    calendar_file = tmp_path / "calendar.csv"
    calendar_file.write_text(
        "session_date\n2025-01-02\n",
        encoding="utf-8",
    )
    universe_file = tmp_path / "universe.csv"
    universe_file.write_text(
        "session_date,instrument_id,status,series\n"
        "2025-01-02,INS-A,trading_required,EQ\n"
        "2025-01-02,INS-B,delisted,\n",
        encoding="utf-8",
    )

    cutoff = datetime.now(timezone.utc) + timedelta(days=1)
    rc = main([
        "audit-coverage",
        "--exchange", "NSE",
        "--start-date", "2025-01-02",
        "--end-date", "2025-01-02",
        "--store-dir", str(store_dir),
        "--calendar-file", str(calendar_file),
        "--calendar-source-id", "calendar_fixture",
        "--calendar-public-available-at", "2024-12-20T10:00:00+00:00",
        "--calendar-grade", "verified_exchange",
        "--universe-file", str(universe_file),
        "--universe-source-id", "universe_fixture",
        "--universe-public-available-at", "2024-12-20T10:00:00+00:00",
        "--universe-grade", "verified_exchange",
        "--knowledge-cutoff", cutoff.isoformat(),
        "--scope", "Synthetic one-session complete-universe fixture",
        "--eod-source-grade", "eod_fixture=verified_exchange",
        "--attest-delisted-history-complete",
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    report = payload["report"]
    assert report["status"] == "complete"
    assert report["grade"] == "verified_exchange"
    assert report["expected_observations"] == 1
    assert report["observed_expected_observations"] == 1
    assert report["delisted_instrument_count"] == 1
    assert report["survivorship_free_claim"] is False
    assert report["eod_source_grades"] == [
        {"source_id": "eod_fixture", "grade": "verified_exchange"}
    ]


def test_local_nse_ingestion_can_attach_archived_publication_evidence(tmp_path, capsys):
    input_dir = tmp_path / "nse"
    input_dir.mkdir()
    (input_dir / "PR010124.csv").write_text(NSE_FIXTURE, encoding="utf-8")
    evidence = tmp_path / "publication.csv"
    evidence.write_text(
        "trade_date,public_available_at\n"
        "2024-01-01,2024-01-01T19:00:00+05:30\n",
        encoding="utf-8",
    )
    store_dir = tmp_path / "pit"
    _register_source(store_dir, "nse_bhavcopy")
    rc = main([
        "ingest-local", "--exchange", "NSE",
        "--directory", str(input_dir),
        "--start-date", "2024-01-01", "--end-date", "2024-01-01",
        "--store-dir", str(store_dir),
        "--license-tag", "OPERATOR_SUPPLIED",
        "--confirm-authorized-use",
        "--publication-evidence-csv", str(evidence),
        *_permission_args(),
    ])
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    expected_hash = sha256(evidence.read_bytes()).hexdigest()
    assert report["publication_evidence_sha256"] == expected_hash
    assert report["files"][0]["availability_uncertain"] is False
    store = PersistentPITStore(store_dir)
    try:
        row = store.con.execute(
            """SELECT public_available_at, availability_uncertain, availability_evidence_hash
               FROM fact_eod_ohlcv_raw"""
        ).fetchone()
        assert row[0] == datetime(2024, 1, 1, 13, 30)
        assert row[1] is False
        assert row[2] == expected_hash
    finally:
        store.close()


def test_corporate_action_cli_persists_source_authorized_revision(tmp_path, capsys):
    from uuid import uuid4

    store_dir = tmp_path / "pit"
    store = PersistentPITStore(store_dir)
    _register_backtest_source(store, "ca_fixture", "corporate_actions")
    store.close()
    instrument_id = uuid4()
    actions_file = tmp_path / "actions.json"
    actions_file.write_text(json.dumps([{
        "action_id": "fixture-split",
        "instrument_id": instrument_id.hex,
        "issuer_id": "fixture-issuer",
        "action_type": "SPLIT",
        "announced_at": "2024-01-03T10:00:00+05:30",
        "public_available_at": "2024-01-03T10:00:00+05:30",
        "system_ingested_at": "2026-12-17T20:00:00+00:00",
        "ex_date": "2024-01-10",
        "record_date": "2024-01-10",
        "effective_date": "2024-01-10",
        "ratio_numerator": 2,
        "ratio_denominator": 1,
        "source_url": "https://fixture.example/corporate-action",
        "revision_id": "fixture-split-r1",
        "revision_number": 1,
        "availability_uncertain": False,
    }]), encoding="utf-8")
    rc = main([
        "ingest-corporate-actions",
        "--store-dir", str(store_dir),
        "--exchange", "NSE",
        "--source-id", "ca_fixture",
        "--actions-json", str(actions_file),
        "--permission-cutoff", "2026-12-18T01:00:00+00:00",
        "--use", "backtest",
    ])
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report["revisions_persisted"] == 1
    assert report["input_sha256"] == sha256(actions_file.read_bytes()).hexdigest()

    store = PersistentPITStore(store_dir)
    try:
        revisions = store.list_corporate_action_revisions(instrument_id.hex)
        assert len(revisions) == 1
        assert revisions[0].action_id == "fixture-split"
        assert revisions[0].source_hash == report["input_sha256"]
        assert revisions[0].source_id == "ca_fixture"
    finally:
        store.close()


def test_materialize_features_cli_runs_canonical_system_replay(tmp_path, capsys):
    from datetime import time
    from uuid import uuid4
    from zoneinfo import ZoneInfo

    IST = ZoneInfo("Asia/Kolkata")
    from quant_next.truth.exchange_calendar import ExchangeCalendar
    from quant_next.truth.pit_store import PersistentPITStore

    store_dir = tmp_path / "pit"
    store = PersistentPITStore(store_dir)
    source_id = "eod_feature_fixture"
    _register_backtest_source(store, source_id, "eod_ohlcv")
    instrument_id = uuid4()
    raw_hash = store.store_raw_file(
        b"SYNTHETIC FIXTURE ONLY - not exchange market data",
        source_id,
        "synthetic-eod-fixture.csv",
        license_tag="SYNTHETIC_TEST_FIXTURE",
        acquired_method="test_fixture",
    )

    # 253 consecutive weekdays are enough for the default 12-1 momentum feature.
    calendar_helper = ExchangeCalendar("NSE")
    sessions = calendar_helper.trading_days(date(2024, 1, 1), date(2025, 2, 1))[-253:]
    for index, day in enumerate(sessions):
        price = Decimal(100 + index)
        store.insert_eod({
            "instrument_id": instrument_id.hex,
            "exchange": "NSE",
            "symbol": "FIXTURE",
            "isin": "INE002A01018",
            "trade_date": day,
            "series": "EQ",
            "open": price,
            "high": price,
            "low": price,
            "close": price,
            "last_price": price,
            "volume": 1000,
            "turnover": price * 1000,
            "identity_resolved": True,
            "source_file_hash": raw_hash,
            "source_id": source_id,
            "parser_version": "fixture-1",
            "public_available_at": datetime.combine(day, time(19), IST),
            "system_ingested_at": datetime.combine(day, time(16), IST),
            "availability_uncertain": True,
        })
    store.close()

    sessions_file = tmp_path / "sessions.csv"
    with sessions_file.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["session_date"])
        writer.writerows([[day.isoformat()] for day in sessions])
    as_of = sessions[-1]
    rc = main([
        "materialize-features",
        "--store-dir", str(store_dir),
        "--exchange", "NSE",
        "--instrument-id", str(instrument_id),
        "--series", "EQ",
        "--currency", "INR",
        "--start-date", sessions[0].isoformat(),
        "--as-of-date", as_of.isoformat(),
        "--decision-cutoff", datetime.combine(as_of, time(20), IST).isoformat(),
        "--permission-cutoff", "2026-12-18T01:00:00+00:00",
        "--mode", "system_replay",
        "--use", "backtest",
        "--calendar-sessions-csv", str(sessions_file),
        "--calendar-source-id", "fixture:verified-calendar-attestation",
        "--calendar-grade", "verified_official",
    ])
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report["operation"] == "canonical_pit_feature_materialization"
    assert report["raw_bar_count"] == 253
    assert report["adjusted_bar_count"] == 253
    assert {feature["feature_name"] for feature in report["feature_snapshots"]} == {
        "momentum_12_1",
        "momentum_6_2",
        "momentum_12_7",
        "short_term_reversal_1m",
        "realized_volatility_63",
        "realized_volatility_252",
        "average_daily_turnover_20",
        "price_vs_sma_50",
    }
    assert report["calendar_grade"] == "verified_official"
    assert report["forecast_training"] == "NOT_PERFORMED"





def test_ingest_security_master_cli_requires_permission_and_imports_effective_dated_rows(tmp_path):
    from quant_next.truth.pit_security_master import PITSecurityMaster
    store_dir = tmp_path / "pit"
    store = PersistentPITStore(store_dir)
    _register_backtest_source(store, "fixture:security-master", "security_master")
    store.close()

    csv_file = tmp_path / "security-master.csv"
    csv_file.write_text(
        "exchange,symbol,instrument_id,series,effective_from,listing_date,delisting_date,"
        "issuer_id,public_available_at,availability_uncertain\n"
        "NSE,ACTIVE,00000000-0000-0000-0000-000000000001,EQ,2020-01-01,2020-01-01,,,"
        "2024-12-20T09:00:00+05:30,false\n"
        "NSE,DELISTED,00000000-0000-0000-0000-000000000002,EQ,2020-01-01,2020-01-01,"
        "2024-12-01,,2024-12-20T09:00:00+05:30,false\n",
        encoding="utf-8",
    )
    output = tmp_path / "import.json"
    rc = main([
        "ingest-security-master",
        "--store-dir", str(store_dir),
        "--security-master-csv", str(csv_file),
        "--source-id", "fixture:security-master",
        "--permission-cutoff", "2025-01-10T15:30:00+05:30",
        "--use", "backtest",
        "--confirm-authorized-use",
        "--output", str(output),
    ])
    assert rc == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["operation"] == "pit_security_master_import"
    assert report["rows_imported"] == 2
    assert report["nse_rows"] == 2
    assert report["availability_uncertain_rows"] == 0
    assert len(report["archive_file_sha256"]) == 64
    assert len(report["security_revision_ids"]) == 2

    store = PersistentPITStore(store_dir)
    try:
        master = PITSecurityMaster(store)
        active = master.list_securities(
            "NSE",
            datetime(2025, 1, 10, 15, 30, tzinfo=timezone.utc),
            date(2025, 1, 10),
            allowed_series={"EQ"},
        )
        assert len(active) == 1
        assert active[0].symbol == "ACTIVE"
    finally:
        store.close()



def test_security_master_import_rolls_back_entire_batch_when_later_row_is_invalid(tmp_path):
    store_dir = tmp_path / "pit"
    store = PersistentPITStore(store_dir)
    _register_backtest_source(store, "fixture:security-master", "security_master")
    store.close()

    csv_file = tmp_path / "security-master-invalid.csv"
    with csv_file.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "exchange", "symbol", "instrument_id", "isin", "series",
            "effective_from", "listing_date", "public_available_at",
            "availability_uncertain",
        ])
        writer.writerow([
            "NSE", "VALID", "00000000-0000-0000-0000-000000000001", "",
            "EQ", "2020-01-01", "2020-01-01", "2024-12-20T09:00:00+00:00", "false",
        ])
        writer.writerow([
            "NSE", "IDENTITY-MISMATCH", "00000000-0000-0000-0000-000000000002",
            "INE002A01018", "EQ", "2020-01-01", "2020-01-01",
            "2024-12-20T09:00:00+00:00", "false",
        ])

    output = tmp_path / "must-not-exist.json"
    rc = main([
        "ingest-security-master",
        "--store-dir", str(store_dir),
        "--security-master-csv", str(csv_file),
        "--source-id", "fixture:security-master",
        "--permission-cutoff", "2025-01-10T15:30:00+05:30",
        "--use", "backtest",
        "--confirm-authorized-use",
        "--output", str(output),
    ])
    assert rc == 2
    assert not output.exists()

    store = PersistentPITStore(store_dir)
    try:
        assert store.con.execute(
            "SELECT COUNT(*) FROM pit_revisions WHERE record_type='security_master'"
        ).fetchone()[0] == 0
        assert store.con.execute(
            "SELECT COUNT(*) FROM fact_source_files WHERE source_id='fixture:security-master'"
        ).fetchone()[0] == 0
    finally:
        store.close()


def test_export_pit_universe_cli_uses_pit_security_master_and_permissions(tmp_path):
    from datetime import time
    from uuid import uuid4
    from zoneinfo import ZoneInfo
    from quant_next.truth.exchange_calendar import ExchangeCalendar
    from quant_next.truth.pit_security_master import PITSecurityMaster

    ist = ZoneInfo("Asia/Kolkata")
    store_dir = tmp_path / "pit"
    store = PersistentPITStore(store_dir)
    _register_backtest_source(store, "fixture:security-master", "security_master")
    _register_backtest_source(store, "fixture:calendar", "exchange_calendar")
    master = PITSecurityMaster(store)
    active_id, delisted_id, be_id = str(uuid4()), str(uuid4()), str(uuid4())
    source_hash = sha256(b"synthetic security master fixture").hexdigest()
    published = datetime(2024, 12, 20, 9, tzinfo=ist)
    ingested = datetime(2024, 12, 20, 10, tzinfo=ist)
    common = {
        "effective_from": date(2020, 1, 1),
        "listing_date": date(2020, 1, 1),
        "public_available_at": published,
        "system_ingested_at": ingested,
        "source_id": "fixture:security-master",
        "source_hash": source_hash,
    }
    master.register_security(exchange="NSE", symbol="ACTIVE", instrument_id=active_id,
                             series="EQ", **common)
    master.register_security(exchange="NSE", symbol="DELISTED", instrument_id=delisted_id,
                             series="EQ", delisting_date=date(2024, 12, 1), **common)
    master.register_security(exchange="NSE", symbol="BE-SERIES", instrument_id=be_id,
                             series="BE", **common)
    store.close()

    sessions = ExchangeCalendar("NSE").trading_days(date(2024, 1, 1), date(2025, 1, 10))
    sessions_file = tmp_path / "sessions.csv"
    sessions_file.write_text(
        "session_date\n" + "".join(f"{day.isoformat()}\n" for day in sessions),
        encoding="utf-8",
    )
    output, report_path = tmp_path / "universe.csv", tmp_path / "universe.json"
    rc = main([
        "export-pit-universe",
        "--store-dir", str(store_dir),
        "--exchange", "NSE",
        "--as-of-date", "2025-01-10",
        "--knowledge-cutoff", "2025-01-10T15:30:00+05:30",
        "--permission-cutoff", "2025-01-10T15:30:00+05:30",
        "--mode", "historical_public",
        "--use", "backtest",
        "--allowed-series", "EQ",
        "--minimum-listing-sessions", "20",
        "--data-grade", "reconstructed",
        "--calendar-sessions-csv", str(sessions_file),
        "--calendar-source-id", "fixture:calendar",
        "--calendar-grade", "verified_official",
        "--output", str(output),
        "--report-output", str(report_path),
    ])

    assert rc == 0
    with output.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert [row["instrument_id"] for row in rows] == [active_id]
    assert rows[0]["symbol"] == "ACTIVE"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["operation"] == "pit_universe_export"
    assert report["members"] == 1
    assert report["data_grade"] == "reconstructed"
    assert report["security_source_permissions"]["fixture:security-master"]["permission_revision_id"]
    assert report["calendar_permission_revision_id"]
    assert len(report["instrument_ids_csv_sha256"]) == 64


def test_export_pit_universe_verified_grade_requires_operator_attestation(tmp_path, capsys):
    store_dir = tmp_path / "pit"
    store = PersistentPITStore(store_dir)
    store.close()
    sessions_file = tmp_path / "sessions.csv"
    with sessions_file.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["session_date"])
        writer.writerow(["2025-01-10"])
    rc = main([
            "export-pit-universe",
            "--store-dir", str(store_dir),
            "--exchange", "NSE",
            "--as-of-date", "2025-01-10",
            "--knowledge-cutoff", "2025-01-10T15:30:00+05:30",
            "--permission-cutoff", "2025-01-10T15:30:00+05:30",
            "--allowed-series", "EQ",
            "--data-grade", "verified_exchange",
            "--calendar-sessions-csv", str(sessions_file),
            "--calendar-source-id", "fixture:calendar",
            "--output", str(tmp_path / "universe.csv"),
        ])
    assert rc == 2
    assert "requires --confirm-verified-exchange-universe" in capsys.readouterr().err


def test_materialize_features_batch_cli_reports_partial_universe_without_fabricating_rows(tmp_path, capsys):
    from datetime import time
    from uuid import uuid4
    from zoneinfo import ZoneInfo
    from quant_next.truth.exchange_calendar import ExchangeCalendar

    ist = ZoneInfo("Asia/Kolkata")
    store_dir = tmp_path / "pit"
    store = PersistentPITStore(store_dir)
    source_id = "eod_batch_fixture"
    _register_backtest_source(store, source_id, "eod_ohlcv")
    instrument_id = uuid4()
    missing_id = uuid4()
    raw_hash = store.store_raw_file(
        b"SYNTHETIC FIXTURE ONLY - not exchange market data",
        source_id,
        "synthetic-batch-eod.csv",
        license_tag="SYNTHETIC_TEST_FIXTURE",
        acquired_method="test_fixture",
    )
    sessions = ExchangeCalendar("NSE").trading_days(
        date(2024, 1, 1), date(2025, 2, 1)
    )[-253:]
    for index, day in enumerate(sessions):
        price = Decimal(100 + index)
        store.insert_eod({
            "instrument_id": instrument_id.hex,
            "exchange": "NSE",
            "symbol": "FIXTURE",
            "isin": "INE002A01018",
            "trade_date": day,
            "series": "EQ",
            "open": price,
            "high": price,
            "low": price,
            "close": price,
            "last_price": price,
            "volume": 1000,
            "turnover": price * 1000,
            "identity_resolved": True,
            "source_file_hash": raw_hash,
            "source_id": source_id,
            "parser_version": "fixture-1",
            "public_available_at": datetime.combine(day, time(19), ist),
            "system_ingested_at": datetime.combine(day, time(16), ist),
            "availability_uncertain": True,
        })
    store.close()

    ids_file = tmp_path / "instrument_ids.csv"
    ids_file.write_text(
        f"instrument_id\n{instrument_id}\n{missing_id}\n",
        encoding="utf-8",
    )
    sessions_file = tmp_path / "sessions.csv"
    sessions_file.write_text(
        "session_date\n" + "".join(f"{day.isoformat()}\n" for day in sessions),
        encoding="utf-8",
    )
    as_of = sessions[-1]
    output = tmp_path / "batch.json"

    rc = main([
        "materialize-features-batch",
        "--store-dir", str(store_dir),
        "--exchange", "NSE",
        "--instrument-ids-file", str(ids_file),
        "--series", "EQ",
        "--currency", "INR",
        "--start-date", sessions[0].isoformat(),
        "--as-of-date", as_of.isoformat(),
        "--decision-cutoff", datetime.combine(as_of, time(20), ist).isoformat(),
        "--permission-cutoff", "2026-12-18T01:00:00+00:00",
        "--mode", "system_replay",
        "--use", "backtest",
        "--calendar-sessions-csv", str(sessions_file),
        "--calendar-source-id", "fixture:verified-calendar-attestation",
        "--calendar-grade", "verified_official",
        "--output", str(output),
    ])

    assert rc == 1
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["operation"] == "canonical_pit_feature_batch_materialization"
    assert payload["status"] == "partial"
    assert payload["requested_instruments"] == 2
    assert payload["materialized_instruments"] == 1
    assert payload["failed_instruments"] == 1
    assert payload["results"][0]["instrument_id"] == str(instrument_id)
    assert payload["results"][0]["status"] == "materialized"
    assert payload["results"][0]["adjusted_bar_count"] == 253
    assert payload["results"][1]["instrument_id"] == str(missing_id)
    assert payload["results"][1]["status"] == "failed"
    assert payload["results"][1]["error_type"] == "HistoricalMaterializationError"
    assert payload["forecast_training"] == "NOT_PERFORMED"
    assert capsys.readouterr().out == ""


def test_build_pit_training_dataset_cli_materializes_features_and_matured_labels(tmp_path, capsys):
    from datetime import time
    from uuid import uuid4
    from zoneinfo import ZoneInfo
    from quant_next.truth.exchange_calendar import ExchangeCalendar

    ist = ZoneInfo("Asia/Kolkata")
    store_dir = tmp_path / "pit"
    store = PersistentPITStore(store_dir)
    source_id = "eod_training_fixture"
    _register_backtest_source(store, source_id, "eod_ohlcv")
    instrument_id = uuid4()
    raw_hash = store.store_raw_file(
        b"SYNTHETIC FIXTURE ONLY - not exchange market data",
        source_id,
        "synthetic-history.csv",
        license_tag="SYNTHETIC_TEST_FIXTURE",
        acquired_method="test_fixture",
    )
    sessions = ExchangeCalendar("NSE").trading_days(
        date(2024, 1, 1), date(2025, 2, 15)
    )[:275]
    for index, day in enumerate(sessions):
        price = Decimal("100") + Decimal(index) / Decimal("10")
        store.insert_eod({
            "instrument_id": instrument_id.hex,
            "exchange": "NSE",
            "symbol": "FIXTURE",
            "isin": "INE002A01018",
            "trade_date": day,
            "series": "EQ",
            "open": price,
            "high": price,
            "low": price,
            "close": price,
            "last_price": price,
            "volume": 100_000 + index,
            "turnover": price * Decimal(100_000 + index),
            "identity_resolved": True,
            "source_file_hash": raw_hash,
            "source_id": source_id,
            "parser_version": "fixture-1",
            "public_available_at": datetime.combine(day, time(19), ist),
            "system_ingested_at": datetime.combine(day, time(16), ist),
            "availability_uncertain": True,
        })
    store.close()

    ids_file = tmp_path / "instruments.csv"
    ids_file.write_text(f"instrument_id\n{instrument_id}\n", encoding="utf-8")
    sessions_file = tmp_path / "sessions.csv"
    sessions_file.write_text(
        "session_date\n" + "".join(f"{day.isoformat()}\n" for day in sessions),
        encoding="utf-8",
    )
    dataset_cutoff = sessions[-1]
    cutoff = datetime.combine(dataset_cutoff, time(23, 59), ist)
    output = tmp_path / "dataset.json"

    rc = main([
        "build-pit-training-dataset",
        "--store-dir", str(store_dir),
        "--exchange", "NSE",
        "--instrument-ids-file", str(ids_file),
        "--series", "EQ",
        "--currency", "INR",
        "--start-date", sessions[0].isoformat(),
        "--dataset-cutoff", dataset_cutoff.isoformat(),
        "--training-knowledge-cutoff", cutoff.isoformat(),
        "--horizon-sessions", "21",
        "--permission-cutoff", "2026-12-18T01:00:00+00:00",
        "--mode", "system_replay",
        "--use", "backtest",
        "--calendar-sessions-csv", str(sessions_file),
        "--calendar-source-id", "fixture:calendar-attestation",
        "--calendar-grade", "verified_official",
        "--output", str(output),
    ])
    assert rc == 0
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["operation"] == "pit_training_dataset"
    assert payload["instrument_ids"] == [str(instrument_id)]
    assert payload["dataset_report"]["accepted_examples"] == 1
    assert payload["examples"][0]["target_horizon_sessions"] == 21
    assert len(payload["examples"][0]["label_snapshot_id"]) == 64
    assert len(payload["dataset_bundle_sha256"]) == 64
    assert payload["source_hashes"] == [raw_hash]
    assert capsys.readouterr().out == ""


def _write_forecaster_fixture_bundle(path):
    from uuid import UUID

    examples = []
    base = date(2020, 1, 1)
    for sample in range(50):
        feature_day = base + timedelta(days=sample * 45)
        for security in range(6):
            instrument_id = UUID(int=security + 1)
            momentum = Decimal(sample % 13 - 6) / Decimal("100")
            reversal = Decimal((sample * 2 + security) % 9 - 4) / Decimal("100")
            volatility = Decimal((sample * 3 + security) % 11 + 1) / Decimal("100")
            turnover = Decimal((sample * 5 + security) % 19 + 2) / Decimal("100")
            trend = Decimal((sample * 7 + security * 2) % 17 - 8) / Decimal("100")
            noise = Decimal((sample * 5 + security * 3) % 9 - 4) / Decimal("10000")
            target = (
                Decimal("0.08") * momentum
                - Decimal("0.05") * volatility
                + Decimal("0.03") * trend
                + Decimal("0.02") * reversal
                + Decimal("0.001") * turnover
                + noise
            )
            examples.append({
                "instrument_id": str(instrument_id),
                "feature_as_of": feature_day.isoformat(),
                "target_start": (feature_day + timedelta(days=1)).isoformat(),
                "target_end": (feature_day + timedelta(days=30)).isoformat(),
                "target_horizon_sessions": 21,
                "feature_snapshot_id": sha256(
                    f"feature:{security}:{sample}".encode()
                ).hexdigest(),
                "label_snapshot_id": sha256(
                    f"label:{security}:{sample}".encode()
                ).hexdigest(),
                "feature_version": "pit-feature-v1",
                "features": {
                    "average_daily_turnover_20": str(turnover),
                    "momentum_12_1": str(momentum),
                    "price_vs_sma_50": str(trend),
                    "realized_volatility_63": str(volatility),
                    "short_term_reversal_1m": str(reversal),
                },
                "target_return": str(target),
            })
    payload = {
        "schema_version": 1,
        "operation": "pit_training_dataset",
        "dataset_cutoff": "2026-01-01",
        "examples": examples,
    }
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    payload["dataset_bundle_sha256"] = sha256(canonical.encode("utf-8")).hexdigest()
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_fit_pit_forecaster_cli_verifies_bundle_and_writes_frozen_model(tmp_path):
    dataset = tmp_path / "dataset.json"
    model = tmp_path / "model.json"
    report = tmp_path / "report.json"
    _write_forecaster_fixture_bundle(dataset)
    rc = main([
        "fit-pit-forecaster",
        "--dataset-json", str(dataset),
        "--training-cutoff", "2022-01-01",
        "--evaluation-start", "2023-07-01",
        "--evaluation-cutoff", "2026-01-01",
        "--minimum-training-samples", "30",
        "--minimum-residual-samples", "40",
        "--minimum-evaluation-samples", "40",
        "--model-output", str(model),
        "--report-output", str(report),
    ])
    assert rc == 0
    model_payload = json.loads(model.read_text(encoding="utf-8"))
    report_payload = json.loads(report.read_text(encoding="utf-8"))
    assert model_payload["model_id"] == report_payload["model_id"]
    assert report_payload["training_sample_count"] >= 30
    assert report_payload["residual_sample_count"] >= 40
    assert report_payload["evaluation_sample_count"] >= 40
    assert report_payload["approval_required"] is True
    assert report_payload["allocation_eligible"] is False
    assert report_payload["promotion"] == "NOT_PERFORMED"
    assert report_payload["real_money_execution"] == "NOT_PERFORMED"


def test_fit_pit_forecaster_cli_rejects_tampered_dataset_bundle(tmp_path, capsys):
    dataset = tmp_path / "dataset.json"
    _write_forecaster_fixture_bundle(dataset)
    payload = json.loads(dataset.read_text(encoding="utf-8"))
    payload["examples"][0]["target_return"] = "0.123"
    dataset.write_text(json.dumps(payload), encoding="utf-8")
    rc = main([
        "fit-pit-forecaster",
        "--dataset-json", str(dataset),
        "--training-cutoff", "2022-01-01",
        "--evaluation-start", "2023-07-01",
        "--evaluation-cutoff", "2026-01-01",
        "--model-output", str(tmp_path / "model.json"),
        "--report-output", str(tmp_path / "report.json"),
    ])
    assert rc == 2
    assert "dataset bundle integrity check failed" in capsys.readouterr().err


def test_walk_forward_pit_forecaster_cli_fits_sequential_disjoint_folds(tmp_path):
    dataset = tmp_path / "dataset.json"
    _write_forecaster_fixture_bundle(dataset)
    manifest = tmp_path / "folds.json"
    manifest.write_text(json.dumps([
        {
            "training_cutoff": "2021-01-01",
            "evaluation_start": "2022-01-01",
            "evaluation_cutoff": "2023-01-01",
        },
        {
            "training_cutoff": "2022-01-01",
            "evaluation_start": "2023-01-01",
            "evaluation_cutoff": "2024-01-01",
        },
    ]), encoding="utf-8")
    output_dir = tmp_path / "fold-artifacts"
    report_path = tmp_path / "walk-forward.json"
    rc = main([
        "walk-forward-pit-forecaster",
        "--dataset-json", str(dataset),
        "--split-manifest-json", str(manifest),
        "--model-output-dir", str(output_dir),
        "--report-output", str(report_path),
        "--minimum-training-samples", "30",
        "--minimum-residual-samples", "30",
        "--minimum-evaluation-samples", "30",
    ])
    assert rc == 0
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["fold_count"] == 2
    assert report["total_oos_observations"] >= 60
    assert report["allocation_eligible"] is False
    assert (output_dir / "fold-01-model.json").exists()
    assert (output_dir / "fold-02-model.json").exists()
    assert all(fold["approval_required"] for fold in report["folds"])
    assert all(not fold["allocation_eligible"] for fold in report["folds"])


def test_walk_forward_pit_forecaster_cli_rejects_overlapping_oos_windows(tmp_path, capsys):
    dataset = tmp_path / "dataset.json"
    _write_forecaster_fixture_bundle(dataset)
    manifest = tmp_path / "folds.json"
    manifest.write_text(json.dumps([
        {
            "training_cutoff": "2021-01-01",
            "evaluation_start": "2022-01-01",
            "evaluation_cutoff": "2023-01-01",
        },
        {
            "training_cutoff": "2022-01-01",
            "evaluation_start": "2022-12-01",
            "evaluation_cutoff": "2024-01-01",
        },
    ]), encoding="utf-8")
    rc = main([
        "walk-forward-pit-forecaster",
        "--dataset-json", str(dataset),
        "--split-manifest-json", str(manifest),
        "--model-output-dir", str(tmp_path / "models"),
        "--report-output", str(tmp_path / "report.json"),
    ])
    assert rc == 2
    assert "OOS evaluation windows must not overlap" in capsys.readouterr().err


def test_download_nse_range_cli_requires_attestation_and_emits_archive_hashes(tmp_path, monkeypatch, capsys):
    from quant_next.truth.providers.nse_downloader import DownloadReport, DownloadResult
    from quant_next.truth.cli import NSEArchiveDownloader

    captured = {}
    def fake_download_sessions(self, sessions):
        captured["sessions"] = sessions
        day = sessions[0]
        return DownloadReport(
            requested=1, downloaded=1, failed=0, skipped_existing=0,
            results=[DownloadResult(day, "downloaded", str(tmp_path / "PR010124.csv"), 120,
                archive_path=str(tmp_path / "archives" / "bhav.zip"),
                archive_sha256="a" * 64, csv_sha256="b" * 64)],
        )
    monkeypatch.setattr(NSEArchiveDownloader, "download_sessions", fake_download_sessions)
    sessions_file = tmp_path / "sessions.csv"
    sessions_file.write_text("session_date\n2024-01-01\n2024-01-02\n2024-01-03\n", encoding="utf-8")
    store_dir = tmp_path / "pit"
    output = tmp_path / "download.json"
    common = [
        "download-nse-range", "--start-date", "2024-01-01", "--end-date", "2024-01-03",
        "--directory", str(tmp_path / "downloads"), "--store-dir", str(store_dir),
        "--source-id", "fixture:nse-eod", "--permission-cutoff", "2026-12-17T09:00:00+00:00",
        "--use", "backtest", "--calendar-sessions-csv", str(sessions_file),
        "--calendar-source-id", "fixture:nse-calendar", "--calendar-grade", "verified_official",
        "--output", str(output),
    ]
    rc = main(common + ["--confirm-public-report-use"])
    assert rc == 2
    assert "no source permission revision" in capsys.readouterr().err
    assert "sessions" not in captured

    _register_source(store_dir, "fixture:nse-eod", "eod_ohlcv")
    rc = main(common + ["--confirm-public-report-use"])
    assert rc == 2
    assert "no source permission revision" in capsys.readouterr().err
    assert "sessions" not in captured

    _register_source(store_dir, "fixture:nse-calendar", "exchange_calendar")
    rc = main(common)
    assert rc == 2
    assert "requires --confirm-public-report-use" in capsys.readouterr().err
    assert "sessions" not in captured

    rc = main(common + ["--confirm-public-report-use"])
    assert rc == 0
    assert captured["sessions"] == (date(2024, 1, 1), date(2024, 1, 2), date(2024, 1, 3))
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["operator_use_attestation"] == "CONFIRMED_NOT_INDEPENDENTLY_VERIFIED"
    assert report["source_id"] == "fixture:nse-eod"
    assert report["source_permission_revision_id"]
    assert report["calendar_permission_revision_id"]
    assert report["files"][0]["archive_sha256"] == "a" * 64
    assert report["files"][0]["csv_sha256"] == "b" * 64


def test_download_nse_range_cli_reports_failed_dates_with_nonzero_exit(tmp_path, monkeypatch):
    from quant_next.truth.providers.nse_downloader import DownloadReport, DownloadResult
    from quant_next.truth.cli import NSEArchiveDownloader

    def fake_download_sessions(self, sessions):
        return DownloadReport(requested=len(sessions), downloaded=0, failed=len(sessions),
            skipped_existing=0, failed_dates=list(sessions),
            results=[DownloadResult(day, "failed", None, 0, "fixture failure") for day in sessions])
    monkeypatch.setattr(NSEArchiveDownloader, "download_sessions", fake_download_sessions)
    store_dir = tmp_path / "pit"
    _register_source(store_dir, "fixture:nse-eod", "eod_ohlcv")
    _register_source(store_dir, "fixture:nse-calendar", "exchange_calendar")
    sessions_file = tmp_path / "sessions.csv"
    sessions_file.write_text("session_date\n2024-01-01\n", encoding="utf-8")
    rc = main([
        "download-nse-range", "--start-date", "2024-01-01", "--end-date", "2024-01-01",
        "--directory", str(tmp_path / "downloads"), "--store-dir", str(store_dir),
        "--source-id", "fixture:nse-eod", "--permission-cutoff", "2026-12-17T09:00:00+00:00",
        "--use", "backtest", "--calendar-sessions-csv", str(sessions_file),
        "--calendar-source-id", "fixture:nse-calendar", "--confirm-public-report-use",
        "--output", str(tmp_path / "report.json"),
    ])
    assert rc == 1
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert report["failed"] == 1
    assert report["failed_dates"] == ["2024-01-01"]

def test_download_bse_range_cli_requires_permissions_and_attestation(tmp_path, monkeypatch, capsys):
    from quant_next.truth.providers.bse_downloader import BSEDownloadReport, BSEDownloadResult
    from quant_next.truth.cli import BSEUDiffArchiveDownloader

    captured = {}
    def fake_download_sessions(self, sessions):
        captured["sessions"] = sessions
        day = sessions[0]
        return BSEDownloadReport(
            requested=len(sessions),
            downloaded=1,
            failed=0,
            skipped_existing=len(sessions) - 1,
            results=[
                BSEDownloadResult(
                    day,
                    "downloaded",
                    str(tmp_path / "BhavCopy_BSE_CM_0_0_0_20261218_F_0000.CSV"),
                    1024,
                    archive_path=str(tmp_path / "archives" / "source.raw"),
                    archive_sha256="a" * 64,
                    csv_sha256="b" * 64,
                    row_count=1,
                )
            ],
        )
    monkeypatch.setattr(BSEUDiffArchiveDownloader, "download_sessions", fake_download_sessions)

    sessions_file = tmp_path / "bse-sessions.csv"
    sessions_file.write_text("session_date\n2026-12-18\n", encoding="utf-8")
    store_dir = tmp_path / "pit"
    output = tmp_path / "bse-download.json"
    common = [
        "download-bse-range",
        "--start-date", "2026-12-18",
        "--end-date", "2026-12-18",
        "--directory", str(tmp_path / "downloads"),
        "--store-dir", str(store_dir),
        "--source-id", "fixture:bse-eod",
        "--permission-cutoff", "2026-12-17T09:00:00+00:00",
        "--use", "backtest",
        "--calendar-sessions-csv", str(sessions_file),
        "--calendar-source-id", "fixture:bse-calendar",
        "--calendar-grade", "verified_official",
        "--output", str(output),
    ]

    rc = main(common + ["--confirm-public-report-use"])
    assert rc == 2
    assert "no source permission revision" in capsys.readouterr().err
    assert "sessions" not in captured

    _register_source(store_dir, "fixture:bse-eod", "eod_ohlcv")
    rc = main(common + ["--confirm-public-report-use"])
    assert rc == 2
    assert "no source permission revision" in capsys.readouterr().err
    assert "sessions" not in captured

    _register_source(store_dir, "fixture:bse-calendar", "exchange_calendar")
    rc = main(common)
    assert rc == 2
    assert "requires --confirm-public-report-use" in capsys.readouterr().err
    assert "sessions" not in captured

    rc = main(common + ["--confirm-public-report-use"])
    assert rc == 0
    assert captured["sessions"] == (date(2026, 12, 18),)
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["operation"] == "bse_public_report_download"
    assert report["exchange"] == "BSE"
    assert report["format"] == "UDIFF_EQUITY"
    assert report["operator_use_attestation"] == "CONFIRMED_NOT_INDEPENDENTLY_VERIFIED"
    assert report["source_permission_revision_id"]
    assert report["calendar_permission_revision_id"]
    assert report["files"][0]["row_count"] == 1
    assert report["files"][0]["archive_sha256"] == "a" * 64
    assert report["files"][0]["csv_sha256"] == "b" * 64


def test_download_bse_range_cli_reports_failed_dates_with_nonzero_exit(tmp_path, monkeypatch):
    from quant_next.truth.providers.bse_downloader import BSEDownloadReport, BSEDownloadResult
    from quant_next.truth.cli import BSEUDiffArchiveDownloader

    def fake_download_sessions(self, sessions):
        return BSEDownloadReport(
            requested=len(sessions),
            downloaded=0,
            failed=len(sessions),
            skipped_existing=0,
            failed_dates=list(sessions),
            results=[
                BSEDownloadResult(day, "failed", None, 0, "fixture failure")
                for day in sessions
            ],
        )
    monkeypatch.setattr(BSEUDiffArchiveDownloader, "download_sessions", fake_download_sessions)
    store_dir = tmp_path / "pit"
    _register_source(store_dir, "fixture:bse-eod", "eod_ohlcv")
    _register_source(store_dir, "fixture:bse-calendar", "exchange_calendar")
    sessions_file = tmp_path / "bse-sessions.csv"
    sessions_file.write_text("session_date\n2026-12-18\n", encoding="utf-8")

    rc = main([
        "download-bse-range",
        "--start-date", "2026-12-18",
        "--end-date", "2026-12-18",
        "--directory", str(tmp_path / "downloads"),
        "--store-dir", str(store_dir),
        "--source-id", "fixture:bse-eod",
        "--permission-cutoff", "2026-12-17T09:00:00+00:00",
        "--use", "backtest",
        "--calendar-sessions-csv", str(sessions_file),
        "--calendar-source-id", "fixture:bse-calendar",
        "--confirm-public-report-use",
        "--output", str(tmp_path / "report.json"),
    ])

    assert rc == 1
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert report["failed"] == 1
    assert report["failed_dates"] == ["2026-12-18"]


def test_forecast_pit_session_cli_builds_paper_compatible_forecasts(tmp_path):
    from datetime import time
    from zoneinfo import ZoneInfo

    from quant_next.evaluation.pit_distributional_forecaster import PITDistributionalForecaster
    from quant_next.truth.pit_feature_store import PITFeatureSnapshot, PITFeatureStore

    dataset = tmp_path / "dataset.json"
    model_path = tmp_path / "model.json"
    report = tmp_path / "fit-report.json"
    _write_forecaster_fixture_bundle(dataset)
    assert main([
        "fit-pit-forecaster",
        "--dataset-json", str(dataset),
        "--training-cutoff", "2022-01-01",
        "--evaluation-start", "2023-07-01",
        "--evaluation-cutoff", "2026-01-01",
        "--minimum-training-samples", "30",
        "--minimum-residual-samples", "40",
        "--minimum-evaluation-samples", "40",
        "--model-output", str(model_path),
        "--report-output", str(report),
    ]) == 0
    model = PITDistributionalForecaster.load(model_path)
    feature_day = model.evaluation_end + timedelta(days=10)
    ist = ZoneInfo("Asia/Kolkata")
    close = datetime.combine(feature_day, time(15, 30), ist)
    cutoff = datetime.combine(feature_day, time(17, 0), ist)
    store_dir = tmp_path / "pit"
    store = PersistentPITStore(store_dir)
    feature_store = PITFeatureStore(store)
    input_id = sha256(b"forecast-session-input").hexdigest()
    values = {
        "average_daily_turnover_20": Decimal("1000000"),
        "momentum_12_1": Decimal("0.08"),
        "price_vs_sma_50": Decimal("0.03"),
        "realized_volatility_63": Decimal("0.04"),
        "short_term_reversal_1m": Decimal("-0.01"),
    }
    for name, value in values.items():
        feature_store.append(PITFeatureSnapshot(
            instrument_id=UUID(int=101),
            feature_name=name,
            value=value,
            unit="fixture_unit",
            feature_version=model.point_model.feature_version,
            input_snapshot_id=input_id,
            effective_at=close,
            public_available_at=close + timedelta(minutes=5),
            system_ingested_at=close + timedelta(minutes=10),
            source_id="reviewed-feature-pipeline",
        ))
    store.close()

    request_path = tmp_path / "forecast-request.json"
    request_path.write_text(json.dumps({
        "schema_version": 1,
        "operation": "pit_forecast_session",
        "requests": [{
            "instrument_id": str(UUID(int=101)),
            "feature_as_of": feature_day.isoformat(),
            "cutoff_at": cutoff.isoformat(),
            "data_grade": "unverified",
            "out_of_distribution_score": "0.05",
            "estimated_round_trip_cost": "0.002",
            "duration": {
                "expected_sessions": "63",
                "q10_sessions": "21",
                "q50_sessions": "63",
                "q90_sessions": "126",
            },
        }],
    }), encoding="utf-8")
    output = tmp_path / "forecasts.json"
    rc = main([
        "forecast-pit-session",
        "--store-dir", str(store_dir),
        "--model-json", str(model_path),
        "--request-json", str(request_path),
        "--mode", "historical_public",
        "--output", str(output),
    ])
    assert rc == 0
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["operation"] == "pit_forecast_session"
    assert result["approval_supplied"] is False
    assert result["promotion"] == "NOT_PERFORMED"
    assert len(result["forecasts"]) == 1
    forecast = result["forecasts"][0]["forecast"]
    assert forecast["instrument_id"] == str(UUID(int=101))
    assert forecast["data_grade"] == "unverified"
    assert len(forecast["horizons"][0]["quantiles"]) == 5
    assert result["forecasts"][0]["provenance"]["allocation_eligible"] is False


def test_ingest_market_restrictions_imports_multiple_sessions_into_persistent_pit_store(tmp_path):
    from uuid import uuid4

    store_dir = tmp_path / "pit"
    store = PersistentPITStore(store_dir)
    _register_backtest_source(store, "fixture:security-master-restrictions", "security_master")
    _register_backtest_source(store, "fixture:market-restrictions", "market_restrictions")
    instrument_id = uuid4()
    master = PITSecurityMaster(store)
    master.register_security(
        exchange="NSE",
        symbol="RESTRTEST",
        effective_from=date(2020, 1, 1),
        public_available_at=datetime(2020, 1, 1, 9, 0, tzinfo=timezone.utc),
        source_id="fixture:security-master-restrictions",
        instrument_id=str(instrument_id),
        listing_date=date(2020, 1, 1),
        system_ingested_at=datetime(2024, 12, 20, 9, 0, tzinfo=timezone.utc),
        source_hash=sha256(b"synthetic security master").hexdigest(),
        availability_uncertain=False,
    )
    store.close()

    csv_file = tmp_path / "restrictions.csv"
    csv_file.write_text(
        "instrument_id,trade_date,market_status,buy_allowed,sell_allowed,source_ref,"
        "public_available_at,system_ingested_at,lower_price_band,upper_price_band,"
        "auction_only,surveillance_code\n"
        f"{instrument_id},2026-12-16,OPEN,true,true,exchange:circular-1,"
        "2026-12-16T09:00:00+05:30,2026-12-16T09:01:00+05:30,90,110,false,NONE\n"
        f"{instrument_id},2026-12-17,SUSPENDED,false,false,exchange:circular-2,"
        "2026-12-17T09:00:00+05:30,2026-12-17T09:01:00+05:30,,,false,GSM\n",
        encoding="utf-8",
    )
    output = tmp_path / "restrictions-import.json"
    args = [
        "ingest-market-restrictions",
        "--store-dir", str(store_dir),
        "--exchange", "NSE",
        "--restrictions-csv", str(csv_file),
        "--source-id", "fixture:market-restrictions",
        "--start-date", "2026-12-16",
        "--end-date", "2026-12-17",
        "--permission-cutoff", "2025-01-10T15:30:00+05:30",
        "--use", "backtest",
        "--confirm-authorized-use",
        "--output", str(output),
    ]

    assert main(args) == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["rows_in_file"] == 2
    assert report["revisions_persisted"] == 2
    assert report["distinct_sessions"] == 2

    store = PersistentPITStore(store_dir)
    try:
        first_key = f"{instrument_id}|2026-12-16"
        second_key = f"{instrument_id}|2026-12-17"
        first = store.query_at(
            first_key, "market_execution_restrictions",
            knowledge_cutoff=datetime.now(timezone.utc),
            effective_at=datetime(2026, 12, 16, tzinfo=timezone.utc),
            mode=__import__("quant_next.truth.pit_model", fromlist=["TemporalMode"]).TemporalMode.SYSTEM_REPLAY,
        )
        second = store.query_at(
            second_key, "market_execution_restrictions",
            knowledge_cutoff=datetime.now(timezone.utc),
            effective_at=datetime(2026, 12, 17, tzinfo=timezone.utc),
            mode=__import__("quant_next.truth.pit_model", fromlist=["TemporalMode"]).TemporalMode.SYSTEM_REPLAY,
        )
        assert first.payload["market_status"] == "OPEN"
        assert first.payload["buy_allowed"] is True
        assert first.payload["lower_price_band"] == "90"
        assert second.payload["market_status"] == "SUSPENDED"
        assert second.payload["buy_allowed"] is False
        assert second.payload["surveillance_code"] == "GSM"
        assert first.vendor_available_at is not None
        assert first.public_available_at is not None
        assert store.con.execute(
            "SELECT COUNT(*) FROM pit_revisions WHERE record_type='market_execution_restrictions'"
        ).fetchone()[0] == 2
    finally:
        store.close()

    # Re-importing the exact same source file is idempotent by source hash.
    assert main(args) == 0
    duplicate_report = json.loads(output.read_text(encoding="utf-8"))
    assert duplicate_report["revisions_persisted"] == 0
    assert duplicate_report["already_imported_rows"] == 2


def test_market_restriction_import_fails_without_explicit_source_permission(tmp_path):
    from uuid import uuid4

    store_dir = tmp_path / "pit"
    store = PersistentPITStore(store_dir)
    store.close()
    instrument_id = uuid4()
    csv_file = tmp_path / "restrictions.csv"
    csv_file.write_text(
        "instrument_id,trade_date,market_status,buy_allowed,sell_allowed,source_ref,"
        "public_available_at,system_ingested_at\n"
        f"{instrument_id},2026-12-17,OPEN,true,true,exchange:circular-1,"
        "2026-12-17T09:00:00+05:30,2026-12-17T09:01:00+05:30\n",
        encoding="utf-8",
    )
    output = tmp_path / "must-not-exist.json"
    rc = main([
        "ingest-market-restrictions",
        "--store-dir", str(store_dir),
        "--exchange", "NSE",
        "--restrictions-csv", str(csv_file),
        "--source-id", "unregistered:market-restrictions",
        "--start-date", "2026-12-17",
        "--end-date", "2026-12-17",
        "--permission-cutoff", "2025-01-10T15:30:00+05:30",
        "--use", "backtest",
        "--confirm-authorized-use",
        "--output", str(output),
    ])
    assert rc == 2
    assert not output.exists()
    store = PersistentPITStore(store_dir)
    try:
        assert store.con.execute(
            "SELECT COUNT(*) FROM fact_source_files"
        ).fetchone()[0] == 0
        assert store.con.execute(
            "SELECT COUNT(*) FROM pit_revisions WHERE record_type='market_execution_restrictions'"
        ).fetchone()[0] == 0
    finally:
        store.close()


def test_ingest_sector_classifications_creates_pit_issuer_sector_revisions(tmp_path):
    from quant_next.truth.pit_model import TemporalMode
    from uuid import uuid4

    store_dir = tmp_path / "pit"
    store = PersistentPITStore(store_dir)
    _register_backtest_source(store, "fixture:sector-security-master", "security_master")
    _register_backtest_source(store, "fixture:sector-classifications", "sector_classification")
    instrument_id = uuid4()
    master = PITSecurityMaster(store)
    master.register_security(
        exchange="NSE",
        symbol="SECTORTEST",
        effective_from=date(2020, 1, 1),
        public_available_at=datetime(2020, 1, 1, 9, 0, tzinfo=timezone.utc),
        source_id="fixture:sector-security-master",
        instrument_id=str(instrument_id),
        issuer_id="ISSUER-SECTOR-1",
        listing_date=date(2020, 1, 1),
        system_ingested_at=datetime(2024, 12, 20, 9, 0, tzinfo=timezone.utc),
        source_hash=sha256(b"synthetic sector-linked security master").hexdigest(),
        availability_uncertain=False,
    )
    store.close()

    csv_file = tmp_path / "sectors.csv"
    csv_file.write_text(
        "issuer_id,legal_name,sector,effective_from,public_available_at,availability_uncertain\n"
        "ISSUER-SECTOR-1,Synthetic Sector Issuer,Information Technology,2020-01-01,"
        "2020-01-02T09:00:00+05:30,false\n",
        encoding="utf-8",
    )
    output = tmp_path / "sector-import.json"
    rc = main([
        "ingest-sector-classifications",
        "--store-dir", str(store_dir),
        "--classifications-csv", str(csv_file),
        "--source-id", "fixture:sector-classifications",
        "--permission-cutoff", "2025-01-10T15:30:00+05:30",
        "--use", "backtest",
        "--confirm-authorized-use",
        "--output", str(output),
    ])
    assert rc == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["rows_in_file"] == 1
    assert report["revisions_persisted"] == 1

    store = PersistentPITStore(store_dir)
    try:
        master = PITSecurityMaster(store)
        classification = master.get_sector_classification(
            str(instrument_id),
            knowledge_cutoff=datetime.now(timezone.utc),
            effective_at=date(2024, 1, 1),
            mode=TemporalMode.SYSTEM_REPLAY,
        )
        assert classification is not None
        assert classification.sector == "Information Technology"
        assert len(classification.source_hash) == 64
        assert store.con.execute(
            "SELECT COUNT(*) FROM pit_revisions WHERE record_type='issuer_master'"
        ).fetchone()[0] == 1
    finally:
        store.close()


def _prepare_market_input_enrichment_store(store_dir, *, include_restriction=True):
    from uuid import uuid4

    decision_time = datetime(2026, 12, 17, 15, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    store = PersistentPITStore(store_dir)
    security_source = "fixture:enrich-security-master"
    sector_source = "fixture:enrich-sector"
    restriction_source = "fixture:enrich-restrictions"
    quote_source = "fixture:enrich-quotes"
    _register_backtest_source(store, security_source, "security_master")
    _register_backtest_source(store, sector_source, "sector_classification")
    _register_backtest_source(store, restriction_source, "market_restrictions")
    _register_backtest_source(store, quote_source, "historical_quotes")

    instrument_id = uuid4()
    master = PITSecurityMaster(store)
    master.register_security(
        exchange="NSE",
        symbol="ENRICHTEST",
        effective_from=date(2020, 1, 1),
        public_available_at=datetime(2020, 1, 1, 9, 0, tzinfo=timezone.utc),
        source_id=security_source,
        instrument_id=str(instrument_id),
        issuer_id="ISSUER-ENRICH-1",
        listing_date=date(2020, 1, 1),
        system_ingested_at=datetime(2024, 12, 20, 9, 0, tzinfo=timezone.utc),
        source_hash=sha256(b"enrichment security master").hexdigest(),
        availability_uncertain=False,
    )
    master.register_issuer(
        issuer_id="ISSUER-ENRICH-1",
        legal_name="Synthetic Enrichment Issuer",
        effective_from=date(2020, 1, 1),
        public_available_at=datetime(2026, 12, 17, 9, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))),
        source_id=sector_source,
        sector="Information Technology",
        system_ingested_at=datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc),
        source_hash=sha256(b"enrichment issuer sector").hexdigest(),
        availability_uncertain=False,
    )
    store.close()

    quotes_csv = store_dir.parent / "enrichment-quotes.csv"
    quotes_csv.write_text(
        "instrument_id,exchange,symbol,timestamp,last_price,bid,ask,volume,volatility,"
        "tick_size,source_ref,public_available_at,system_ingested_at,bid_size,ask_size\n"
        f"{instrument_id},NSE,ENRICHTEST,2026-12-17T15:29:00+05:30,100,99,101,"
        "10000,0.02,0.05,exchange:quote-enrich,2026-12-17T15:29:00+05:30,"
        "2026-12-17T15:29:01+05:30,500,600\n",
        encoding="utf-8",
    )
    quote_rc = main([
        "ingest-historical-quotes",
        "--store-dir", str(store_dir),
        "--exchange", "NSE",
        "--quotes-csv", str(quotes_csv),
        "--source-id", quote_source,
        "--start-date", "2026-12-17",
        "--end-date", "2026-12-17",
        "--permission-cutoff", "2026-12-18T17:00:00+05:30",
        "--use", "backtest",
        "--confirm-authorized-use",
        "--output", str(store_dir.parent / "quote-import.json"),
    ])
    assert quote_rc == 0

    if include_restriction:
        restrictions_csv = store_dir.parent / "enrichment-restrictions.csv"
        restrictions_csv.write_text(
            "instrument_id,trade_date,market_status,buy_allowed,sell_allowed,source_ref,"
            "public_available_at,system_ingested_at,lower_price_band,upper_price_band,"
            "auction_only,surveillance_code\n"
            f"{instrument_id},2026-12-17,OPEN,true,true,exchange:circular-enrich,"
            "2026-12-17T09:00:00+05:30,2026-12-17T09:01:00+05:30,90,110,false,NONE\n",
            encoding="utf-8",
        )
        rc = main([
            "ingest-market-restrictions",
            "--store-dir", str(store_dir),
            "--exchange", "NSE",
            "--restrictions-csv", str(restrictions_csv),
            "--source-id", restriction_source,
            "--start-date", "2026-12-17",
            "--end-date", "2026-12-17",
            "--permission-cutoff", "2026-12-18T17:00:00+05:30",
            "--use", "backtest",
            "--confirm-authorized-use",
            "--output", str(store_dir.parent / "restriction-import.json"),
        ])
        assert rc == 0
    return instrument_id, decision_time, security_source, sector_source, restriction_source


def test_enrich_pit_market_input_attaches_decision_time_restrictions_and_issuer_sector(tmp_path):

    store_dir = tmp_path / "pit"
    instrument_id, decision_time, _, _, _ = _prepare_market_input_enrichment_store(store_dir)
    input_file = tmp_path / "market-input.json"
    input_file.write_text(json.dumps({
        "schema_version": 1,
        "operation": "paper_session_market_inputs",
        "exchange": "NSE",
        "paper_cycle": {
            "exchange": "NSE",
            "as_of": decision_time.isoformat(),
            "quotes": [{
                "security_id": str(instrument_id),
                "symbol": "ENRICHTEST",
                "exchange": "NSE",
            }],
        },
        "backtest_metadata": {"fixture": "synthetic-test-only"},
    }), encoding="utf-8")
    output_file = tmp_path / "market-input-enriched.json"

    rc = main([
        "enrich-pit-market-input",
        "--store-dir", str(store_dir),
        "--market-input", str(input_file),
        "--permission-cutoff", "2026-12-18T17:00:00+05:30",
        "--use", "backtest",
        "--output", str(output_file),
    ])

    assert rc == 0
    assert input_file.read_text(encoding="utf-8").find('"market_restrictions"') == -1
    enriched = json.loads(output_file.read_text(encoding="utf-8"))
    quote = enriched["paper_cycle"]["quotes"][0]
    assert quote["timestamp"] == "2026-12-17T15:29:00+05:30"
    assert quote["last_price"] == "100"
    assert quote["bid"] == "99"
    assert quote["ask"] == "101"
    assert quote["bid_size"] == "500"
    assert quote["ask_size"] == "600"
    assert quote["market_restrictions"]["market_status"] == "OPEN"
    assert quote["market_restrictions"]["buy_allowed"] is True
    assert quote["market_restrictions"]["source_ref"] == "exchange:circular-enrich"
    assert quote["market_restrictions"]["upper_price_band"] == "110"
    assert enriched["paper_cycle"]["sectors"] == {
        str(instrument_id): "Information Technology"
    }
    provenance = enriched["backtest_metadata"]["pit_enrichment"]
    assert provenance["status"] == "ENRICHED_REQUIRES_RETURN_PANEL_BENCHMARK_TAX_AND_COVERAGE_REVIEW"
    assert provenance["restriction_snapshot_count"] == 1
    assert provenance["sector_classification_count"] == 1
    assert len(provenance["permission_revision_ids"]) == 4
    assert len(provenance["source_hashes"]) == 4
    assert len(provenance["quote_revision_ids"]) == 1
    assert input_file.read_text(encoding="utf-8").find('"market_restrictions"') == -1

    # The enrichment command never overwrites an existing output file.
    existing_bytes = output_file.read_bytes()
    assert main([
        "enrich-pit-market-input",
        "--store-dir", str(store_dir),
        "--market-input", str(input_file),
        "--permission-cutoff", "2026-12-18T17:00:00+05:30",
        "--use", "backtest",
        "--output", str(output_file),
    ]) == 2
    assert output_file.read_bytes() == existing_bytes


def test_enrich_pit_market_input_fails_closed_when_restriction_session_is_missing(tmp_path):

    store_dir = tmp_path / "pit"
    instrument_id, decision_time, _, _, _ = _prepare_market_input_enrichment_store(
        store_dir, include_restriction=False
    )
    input_file = tmp_path / "market-input.json"
    input_file.write_text(json.dumps({
        "schema_version": 1,
        "operation": "paper_session_market_inputs",
        "exchange": "NSE",
        "paper_cycle": {
            "exchange": "NSE",
            "as_of": decision_time.isoformat(),
            "quotes": [{
                "security_id": str(instrument_id),
                "symbol": "ENRICHTEST",
                "exchange": "NSE",
            }],
        },
    }), encoding="utf-8")
    output_file = tmp_path / "must-not-exist.json"

    rc = main([
        "enrich-pit-market-input",
        "--store-dir", str(store_dir),
        "--market-input", str(input_file),
        "--permission-cutoff", "2026-12-18T17:00:00+05:30",
        "--use", "backtest",
        "--output", str(output_file),
    ])
    assert rc == 2
    assert not output_file.exists()


def _write_return_panel_fixture_files(tmp_path, instrument_ids):
    ids_file = tmp_path / "instrument-ids.csv"
    ids_file.write_text(
        "instrument_id\n" + "".join(f"{item}\n" for item in instrument_ids),
        encoding="utf-8",
    )
    returns_file = tmp_path / "returns.csv"
    rows = [
        "session_date,instrument_id,simple_return,public_available_at,vendor_available_at,source_ref\n"
    ]
    for day, multiplier in ((date(2026, 12, 16), 1), (date(2026, 12, 17), 2)):
        for index, instrument_id in enumerate(instrument_ids):
            rows.append(
                f"{day.isoformat()},{instrument_id},{Decimal('0.01') * multiplier * (index + 1)},"
                f"{day.isoformat()}T16:00:00+05:30,{day.isoformat()}T16:01:00+05:30,"
                f"vendor:return:{instrument_id}:{day.isoformat()}\n"
            )
    returns_file.write_text("".join(rows), encoding="utf-8")

    calendar_file = tmp_path / "sessions.csv"
    calendar_file.write_text(chr(10).join(["session_date", "2026-12-16", "2026-12-17"]) + chr(10), encoding="utf-8")
    cash_file = tmp_path / "cash-returns.csv"
    cash_file.write_text(
        "session_date,cash_return,public_available_at,vendor_available_at,source_ref\n"
        "2026-12-16,0.0001,2026-12-16T16:00:00+05:30,2026-12-16T16:01:00+05:30,cash:16\n"
        "2026-12-17,0.0001,2026-12-17T16:00:00+05:30,2026-12-17T16:01:00+05:30,cash:17\n",
        encoding="utf-8",
    )
    return ids_file, returns_file, cash_file, calendar_file


def test_ingest_pit_return_panel_imports_complete_aligned_asset_and_cash_grid(tmp_path):
    from uuid import uuid4

    store_dir = tmp_path / "pit"
    store = PersistentPITStore(store_dir)
    _register_backtest_source(store, "fixture:returns", "historical_return_panel")
    _register_backtest_source(store, "fixture:cash", "cash_rate")
    _register_backtest_source(store, "fixture:return-calendar", "exchange_calendar")
    _register_backtest_source(store, "fixture:return-security-master", "security_master")
    instrument_ids = (uuid4(), uuid4())
    master = PITSecurityMaster(store)
    for index, instrument_id in enumerate(instrument_ids, start=1):
        master.register_security(
            exchange="NSE",
            symbol=f"RETURN{index}",
            effective_from=date(2020, 1, 1),
            public_available_at=datetime(2020, 1, 1, 9, 0, tzinfo=timezone.utc),
            source_id="fixture:return-security-master",
            instrument_id=str(instrument_id),
            listing_date=date(2020, 1, 1),
            system_ingested_at=datetime(2024, 12, 20, 9, 0, tzinfo=timezone.utc),
            source_hash=sha256(f"return security {index}".encode()).hexdigest(),
            availability_uncertain=False,
        )
    store.close()
    ids_file, returns_file, cash_file, calendar_file = _write_return_panel_fixture_files(tmp_path, instrument_ids)
    output = tmp_path / "panel.json"
    rc = main([
        "ingest-pit-return-panel",
        "--store-dir", str(store_dir),
        "--exchange", "NSE",
        "--instrument-ids-file", str(ids_file),
        "--calendar-sessions-csv", str(calendar_file),
        "--calendar-source-id", "fixture:return-calendar",
        "--calendar-grade", "verified_official",
        "--returns-csv", str(returns_file),
        "--cash-returns-csv", str(cash_file),
        "--return-source-id", "fixture:returns",
        "--cash-source-id", "fixture:cash",
        "--start-date", "2026-12-16",
        "--end-date", "2026-12-17",
        "--cutoff-at", "2026-12-17T23:59:00+05:30",
        "--permission-cutoff", "2026-12-18T17:00:00+05:30",
        "--use", "backtest",
        "--confirm-authorized-use",
        "--output", str(output),
    ])
    assert rc == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    panel = report["return_panel"]
    assert report["operation"] == "pit_historical_return_panel"
    assert report["return_source_id"] == "fixture:returns"
    assert report["cash_source_id"] == "fixture:cash"
    assert len(panel["instrument_ids"]) == 2
    assert len(panel["observations"]) == 2
    assert len(panel["observations"][0]["instrument_returns"]) == 2
    assert panel["observations"][0]["cash_return"] == "0.0001"
    assert panel["observations"][1]["instrument_returns"][str(instrument_ids[0])] == "0.02"
    assert len(report["return_revision_ids"]) == 4
    assert len(report["cash_revision_ids"]) == 2
    assert len(report["return_panel_sha256"]) == 64

    store = PersistentPITStore(store_dir)
    try:
        assert store.con.execute(
            "SELECT COUNT(*) FROM pit_revisions WHERE record_type='daily_return_observation'"
        ).fetchone()[0] == 4
        assert store.con.execute(
            "SELECT COUNT(*) FROM pit_revisions WHERE record_type='daily_cash_return'"
        ).fetchone()[0] == 2
        assert store.con.execute(
            "SELECT COUNT(*) FROM fact_source_files"
        ).fetchone()[0] == 3  # return file, cash file, verified calendar
    finally:
        store.close()

    # Exact same files must be idempotent.
    assert main([
        "ingest-pit-return-panel",
        "--store-dir", str(store_dir),
        "--exchange", "NSE",
        "--instrument-ids-file", str(ids_file),
        "--calendar-sessions-csv", str(calendar_file),
        "--calendar-source-id", "fixture:return-calendar",
        "--calendar-grade", "verified_official",
        "--returns-csv", str(returns_file),
        "--cash-returns-csv", str(cash_file),
        "--return-source-id", "fixture:returns",
        "--cash-source-id", "fixture:cash",
        "--start-date", "2026-12-16",
        "--end-date", "2026-12-17",
        "--cutoff-at", "2026-12-17T23:59:00+05:30",
        "--permission-cutoff", "2026-12-18T17:00:00+05:30",
        "--use", "backtest",
        "--confirm-authorized-use",
        "--output", str(tmp_path / "panel-repeat.json"),
    ]) == 0
    repeat = json.loads((tmp_path / "panel-repeat.json").read_text(encoding="utf-8"))
    assert repeat["already_imported_return_rows"] == 4
    assert repeat["already_imported_cash_rows"] == 2
    assert repeat["return_rows_imported"] == 0
    assert repeat["cash_rows_imported"] == 0
    assert repeat["return_rows_total"] == 4
    assert repeat["cash_rows_total"] == 2


def test_ingest_pit_return_panel_rejects_missing_instrument_session_without_writes(tmp_path):
    from uuid import uuid4

    store_dir = tmp_path / "pit"
    store = PersistentPITStore(store_dir)
    _register_backtest_source(store, "fixture:returns", "historical_return_panel")
    _register_backtest_source(store, "fixture:cash", "cash_rate")
    _register_backtest_source(store, "fixture:return-calendar", "exchange_calendar")
    store.close()
    instrument_ids = (uuid4(), uuid4())
    ids_file, returns_file, cash_file, calendar_file = _write_return_panel_fixture_files(tmp_path, instrument_ids)
    lines = returns_file.read_text(encoding="utf-8").splitlines()
    returns_file.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
    output = tmp_path / "rejected-panel.json"
    rc = main([
        "ingest-pit-return-panel",
        "--store-dir", str(store_dir),
        "--exchange", "NSE",
        "--instrument-ids-file", str(ids_file),
        "--calendar-sessions-csv", str(calendar_file),
        "--calendar-source-id", "fixture:return-calendar",
        "--calendar-grade", "verified_official",
        "--returns-csv", str(returns_file),
        "--cash-returns-csv", str(cash_file),
        "--return-source-id", "fixture:returns",
        "--cash-source-id", "fixture:cash",
        "--start-date", "2026-12-16",
        "--end-date", "2026-12-17",
        "--cutoff-at", "2026-12-17T23:59:00+05:30",
        "--permission-cutoff", "2026-12-18T17:00:00+05:30",
        "--use", "backtest",
        "--confirm-authorized-use",
        "--output", str(output),
    ])
    assert rc == 2
    assert not output.exists()
    store = PersistentPITStore(store_dir)
    try:
        assert store.con.execute(
            "SELECT COUNT(*) FROM pit_revisions WHERE record_type IN ('daily_return_observation','daily_cash_return')"
        ).fetchone()[0] == 0
        assert store.con.execute("SELECT COUNT(*) FROM fact_source_files").fetchone()[0] == 0
    finally:
        store.close()



def test_ingest_nifty_500_tri_requires_complete_official_calendar_and_stores_daily_returns(tmp_path):
    store_dir = tmp_path / "pit"
    store = PersistentPITStore(store_dir)
    _register_backtest_source(store, "fixture:nifty-tri", "benchmark_tri")
    _register_backtest_source(store, "fixture:benchmark-calendar", "exchange_calendar")
    store.close()

    calendar_file = tmp_path / "sessions.csv"
    calendar_file.write_text(
        chr(10).join(["session_date", "2026-12-15", "2026-12-16", "2026-12-17"]) + chr(10),
        encoding="utf-8",
    )
    benchmark_file = tmp_path / "nifty500-tri.csv"
    benchmark_file.write_text(
        "session_date,benchmark_level,previous_session_date,previous_benchmark_level,"
        "public_available_at,vendor_available_at,source_ref\n"
        "2026-12-16,100.00,2026-12-15,99.00,2026-12-16T18:00:00+05:30,"
        "2026-12-16T18:01:00+05:30,nse-indices:tri:2026-12-16\n"
        "2026-12-17,101.00,2026-12-16,100.00,2026-12-17T18:00:00+05:30,"
        "2026-12-17T18:01:00+05:30,nse-indices:tri:2026-12-17\n",
        encoding="utf-8",
    )
    output = tmp_path / "nifty-tri-import.json"
    rc = main([
        "ingest-benchmark-returns",
        "--store-dir", str(store_dir),
        "--exchange", "NSE",
        "--benchmark-kind", "nifty_500_tri",
        "--benchmark-csv", str(benchmark_file),
        "--source-id", "fixture:nifty-tri",
        "--start-date", "2026-12-16",
        "--end-date", "2026-12-17",
        "--calendar-sessions-csv", str(calendar_file),
        "--calendar-source-id", "fixture:benchmark-calendar",
        "--calendar-grade", "verified_official",
        "--cutoff-at", "2026-12-17T23:59:00+05:30",
        "--permission-cutoff", "2026-12-18T17:00:00+05:30",
        "--use", "backtest",
        "--confirm-authorized-use",
        "--output", str(output),
    ])
    assert rc == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["benchmark_id"] == "NIFTY_500_TRI"
    assert report["benchmark_kind"] == "nifty_500_tri"
    assert report["observation_count"] == 2
    assert report["calendar_grade"] == "verified_official"
    assert len(report["revision_ids"]) == 2
    assert report["observations"][0]["simple_return"] == str((Decimal("100") / Decimal("99")) - 1)
    assert report["observations"][1]["simple_return"] == "0.01"

    store = PersistentPITStore(store_dir)
    try:
        # The importer records the real system-ingestion clock. Query just after
        # that clock so this test remains valid when the calendar date advances.
        first = store.query_at(
            "NIFTY_500_TRI|2026-12-16",
            "benchmark_return_observation",
            knowledge_cutoff=datetime.now(timezone.utc) + timedelta(seconds=1),
            effective_at=datetime(2026, 12, 16, tzinfo=timezone(timedelta(hours=5, minutes=30))),
            mode=__import__("quant_next.truth.pit_model", fromlist=["TemporalMode"]).TemporalMode.SYSTEM_REPLAY,
        )
        assert first is not None
        assert first.payload["simple_return"] == str((Decimal("100") / Decimal("99")) - 1)
        assert first.payload["benchmark_id"] == "NIFTY_500_TRI"
        assert store.con.execute(
            "SELECT COUNT(*) FROM pit_revisions WHERE record_type='benchmark_return_observation'"
        ).fetchone()[0] == 2
    finally:
        store.close()


def test_ingest_benchmark_returns_rejects_missing_exchange_session(tmp_path):
    store_dir = tmp_path / "pit"
    store = PersistentPITStore(store_dir)
    _register_backtest_source(store, "fixture:nifty-tri", "benchmark_tri")
    _register_backtest_source(store, "fixture:benchmark-calendar", "exchange_calendar")
    store.close()
    calendar_file = tmp_path / "sessions.csv"
    calendar_file.write_text(
        chr(10).join(["session_date", "2026-12-15", "2026-12-16", "2026-12-17"]) + chr(10),
        encoding="utf-8",
    )
    benchmark_file = tmp_path / "nifty500-tri-incomplete.csv"
    benchmark_file.write_text(
        "session_date,benchmark_level,previous_session_date,previous_benchmark_level,"
        "public_available_at,vendor_available_at,source_ref\\n"
        "2026-12-16,100.00,2026-12-15,99.00,2026-12-16T18:00:00+05:30,"
        "2026-12-16T18:01:00+05:30,nse-indices:tri:2026-12-16\\n",
        encoding="utf-8",
    )
    output = tmp_path / "missing-session.json"
    rc = main([
        "ingest-benchmark-returns",
        "--store-dir", str(store_dir),
        "--exchange", "NSE",
        "--benchmark-kind", "nifty_500_tri",
        "--benchmark-csv", str(benchmark_file),
        "--source-id", "fixture:nifty-tri",
        "--start-date", "2026-12-16",
        "--end-date", "2026-12-17",
        "--calendar-sessions-csv", str(calendar_file),
        "--calendar-source-id", "fixture:benchmark-calendar",
        "--calendar-grade", "verified_official",
        "--cutoff-at", "2026-12-17T23:59:00+05:30",
        "--permission-cutoff", "2026-12-18T17:00:00+05:30",
        "--use", "backtest",
        "--confirm-authorized-use",
        "--output", str(output),
    ])
    assert rc == 2
    assert not output.exists()
    store = PersistentPITStore(store_dir)
    try:
        assert store.con.execute(
            "SELECT COUNT(*) FROM pit_revisions WHERE record_type='benchmark_return_observation'"
        ).fetchone()[0] == 0
        assert store.con.execute("SELECT COUNT(*) FROM fact_source_files").fetchone()[0] == 0
    finally:
        store.close()


def test_enrich_pit_market_input_attaches_return_panel_and_both_benchmarks_with_provenance(tmp_path):
    from uuid import uuid4

    store_dir = tmp_path / "pit"
    instrument_id, decision_time, _, _, _ = _prepare_market_input_enrichment_store(store_dir)
    store = PersistentPITStore(store_dir)
    _register_backtest_source(store, "fixture:enrich-return-panel", "historical_return_panel")
    _register_backtest_source(store, "fixture:enrich-cash-rate", "cash_rate")
    _register_backtest_source(store, "fixture:enrich-calendar", "exchange_calendar")
    _register_backtest_source(store, "fixture:enrich-nifty-tri", "benchmark_tri")
    _register_backtest_source(store, "fixture:enrich-investable-benchmark", "universe_benchmark")
    store.close()

    calendar_file = tmp_path / "official-sessions.csv"
    calendar_file.write_text(
        chr(10).join(["session_date", "2026-12-15", "2026-12-16", "2026-12-17"]) + chr(10),
        encoding="utf-8",
    )

    instrument_ids_file = tmp_path / "instrument-ids.csv"
    instrument_ids_file.write_text(
        chr(10).join(["instrument_id", str(instrument_id)]) + chr(10),
        encoding="utf-8",
    )
    returns_file = tmp_path / "asset-returns.csv"
    returns_file.write_text(
        "session_date,instrument_id,simple_return,public_available_at,vendor_available_at,source_ref\n"
        f"2026-12-16,{instrument_id},0.02,2026-12-16T14:00:00+05:30,2026-12-16T14:01:00+05:30,asset:return:16\n"
        f"2026-12-17,{instrument_id},0.03,2026-12-17T14:00:00+05:30,2026-12-17T14:01:00+05:30,asset:return:17\n",
        encoding="utf-8",
    )
    cash_file = tmp_path / "cash-returns.csv"
    cash_file.write_text(
        "session_date,cash_return,public_available_at,vendor_available_at,source_ref\n"
        "2026-12-16,0.0001,2026-12-16T14:00:00+05:30,2026-12-16T14:01:00+05:30,cash:16\n"
        "2026-12-17,0.0001,2026-12-17T14:00:00+05:30,2026-12-17T14:01:00+05:30,cash:17\n",
        encoding="utf-8",
    )
    return_panel_file = tmp_path / "return-panel.json"
    assert main([
        "ingest-pit-return-panel",
        "--store-dir", str(store_dir),
        "--exchange", "NSE",
        "--instrument-ids-file", str(instrument_ids_file),
        "--returns-csv", str(returns_file),
        "--cash-returns-csv", str(cash_file),
        "--return-source-id", "fixture:enrich-return-panel",
        "--cash-source-id", "fixture:enrich-cash-rate",
        "--start-date", "2026-12-16",
        "--end-date", "2026-12-17",
        "--calendar-sessions-csv", str(calendar_file),
        "--calendar-source-id", "fixture:enrich-calendar",
        "--calendar-grade", "verified_official",
        "--cutoff-at", decision_time.isoformat(),
        "--permission-cutoff", "2026-12-18T17:00:00+05:30",
        "--use", "backtest",
        "--confirm-authorized-use",
        "--output", str(return_panel_file),
    ]) == 0

    benchmark_files = [
        (
            "nifty_500_tri",
            "fixture:enrich-nifty-tri",
            "nifty-tri.csv",
            "100.00",
            "99.00",
            "101.00",
            "100.00",
        ),
        (
            "investable_universe",
            "fixture:enrich-investable-benchmark",
            "investable.csv",
            "50.50",
            "50.00",
            "51.00",
            "50.50",
        ),
    ]
    for kind, source_id, filename, first_level, first_previous, second_level, second_previous in benchmark_files:
        benchmark_file = tmp_path / filename
        benchmark_file.write_text(
            "session_date,benchmark_level,previous_session_date,previous_benchmark_level,"
            "public_available_at,vendor_available_at,source_ref\n"
            f"2026-12-16,{first_level},2026-12-15,{first_previous},"
            "2026-12-16T15:00:00+05:30,2026-12-16T15:01:00+05:30,benchmark:16\n"
            f"2026-12-17,{second_level},2026-12-16,{second_previous},"
            "2026-12-17T15:00:00+05:30,2026-12-17T15:01:00+05:30,benchmark:17\n",
            encoding="utf-8",
        )
        assert main([
            "ingest-benchmark-returns",
            "--store-dir", str(store_dir),
            "--exchange", "NSE",
            "--benchmark-kind", kind,
            "--benchmark-csv", str(benchmark_file),
            "--source-id", source_id,
            "--start-date", "2026-12-16",
            "--end-date", "2026-12-17",
            "--calendar-sessions-csv", str(calendar_file),
            "--calendar-source-id", "fixture:enrich-calendar",
            "--calendar-grade", "verified_official",
            "--cutoff-at", "2026-12-17T23:59:00+05:30",
            "--permission-cutoff", "2026-12-18T17:00:00+05:30",
            "--use", "backtest",
            "--confirm-authorized-use",
            "--output", str(tmp_path / f"{kind}-import.json"),
        ]) == 0

    market_input = tmp_path / "market-input.json"
    market_input.write_text(json.dumps({
        "schema_version": 1,
        "operation": "paper_session_market_inputs",
        "exchange": "NSE",
        "paper_cycle": {
            "exchange": "NSE",
            "as_of": decision_time.isoformat(),
            "quotes": [{
                "security_id": str(instrument_id),
                "symbol": "ENRICHTEST",
                "exchange": "NSE",
            }],
        },
        "backtest_metadata": {},
    }), encoding="utf-8")
    enriched_path = tmp_path / "market-input-enriched.json"

    assert main([
        "enrich-pit-market-input",
        "--store-dir", str(store_dir),
        "--market-input", str(market_input),
        "--return-panel-json", str(return_panel_file),
        "--permission-cutoff", "2026-12-18T17:00:00+05:30",
        "--use", "backtest",
        "--nifty-500-tri-source-id", "fixture:enrich-nifty-tri",
        "--investable-universe-source-id", "fixture:enrich-investable-benchmark",
        "--output", str(enriched_path),
    ]) == 0

    enriched = json.loads(enriched_path.read_text(encoding="utf-8"))
    assert enriched["paper_cycle"]["return_panel"]["snapshot_id"] == json.loads(
        return_panel_file.read_text(encoding="utf-8")
    )["return_panel"]["snapshot_id"]
    assert enriched["backtest_metadata"]["nifty_500_tri_source_ref"] == "benchmark:17"
    assert enriched["backtest_metadata"]["investable_universe_source_ref"] == "benchmark:17"
    assert enriched["backtest_metadata"]["pit_enrichment"]["status"] == "ENRICHED_REQUIRES_TAX_AND_COVERAGE_REVIEW"
    provenance = enriched["backtest_metadata"]["pit_enrichment"]
    assert len(provenance["benchmark_revision_ids"]) == 2
    assert provenance["return_panel"]["observation_count"] == 2
    assert len(provenance["permission_revision_ids"]) >= 7
    assert len(provenance["source_ids"]) >= 7
    assert len(provenance["source_hashes"]) >= 7
