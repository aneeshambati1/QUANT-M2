"""Operator data CLI tests: local-only imports, attestation and coverage."""
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256

from quant_next.truth.cli import main
from quant_next.truth.pit_store import PersistentPITStore
from quant_next.truth.source_registry import (
    SourcePermissionStatus,
    SourceRegistration,
    SourceRegistry,
    SourceUse,
)




def _register_source(store_dir, source_id):
    rc = main([
        "register-source", "--store-dir", str(store_dir),
        "--source-id", source_id,
        "--provider-name", "Fixture Licensed Provider",
        "--source-type", "licensed_market_data",
        "--data-types", "eod_ohlcv",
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
    _register_source(store_dir, "nse_bhavcopy")

    rc = main([
        "ingest-local", "--exchange", "NSE",
        "--directory", str(input_dir),
        "--start-date", "2024-01-01", "--end-date", "2024-01-01",
        "--store-dir", str(store_dir),
        "--license-tag", "OPERATOR_SUPPLIED",
        "--confirm-authorized-use",
        *_permission_args(),
    ])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["files_seen"] == 1
    assert payload["rows_persisted"] == 1
    assert payload["status"] == "INGESTED"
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
        b"trade_date,instrument_id,series,close\\n"
        b"2025-01-02,INS-A,EQ,101\\n"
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
        "session_date\\n2025-01-02\\n",
        encoding="utf-8",
    )
    universe_file = tmp_path / "universe.csv"
    universe_file.write_text(
        "session_date,instrument_id,status,series\\n"
        "2025-01-02,INS-A,trading_required,EQ\\n"
        "2025-01-02,INS-B,delisted,\\n",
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
