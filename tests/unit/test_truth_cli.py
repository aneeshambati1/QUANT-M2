"""Operator data CLI tests: local-only imports, attestation and coverage."""
import json

from quant_next.truth.cli import main
from quant_next.truth.pit_store import PersistentPITStore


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

    rc = main([
        "ingest-local", "--exchange", "NSE",
        "--directory", str(input_dir),
        "--start-date", "2024-01-01", "--end-date", "2024-01-01",
        "--store-dir", str(store_dir),
        "--license-tag", "OPERATOR_SUPPLIED",
        "--confirm-authorized-use",
    ])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["files_seen"] == 1
    assert payload["rows_persisted"] == 1
    assert payload["status"] == "INGESTED"
    assert payload["license_validation"] == "NOT_PERFORMED"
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
    ])
    assert rc == 2
    assert "--confirm-authorized-use" in capsys.readouterr().err


def test_date_mismatch_is_quarantined_and_returns_partial_status(tmp_path, capsys):
    input_dir = tmp_path / "nse"
    input_dir.mkdir()
    mismatched = NSE_FIXTURE.replace("01-JAN-2024", "02-JAN-2024")
    (input_dir / "PR010124.csv").write_text(mismatched, encoding="utf-8")
    rc = main([
        "ingest-local", "--exchange", "NSE",
        "--directory", str(input_dir),
        "--start-date", "2024-01-01", "--end-date", "2024-01-01",
        "--store-dir", str(tmp_path / "pit"),
        "--confirm-authorized-use",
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
    rc = main([
        "ingest-local", "--exchange", "NSE",
        "--directory", str(input_dir),
        "--start-date", "2024-01-01", "--end-date", "2024-01-02",
        "--store-dir", str(tmp_path / "pit"),
        "--confirm-authorized-use",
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

    rc = main([
        "ingest-local", "--exchange", "BSE",
        "--directory", str(input_dir),
        "--start-date", "2024-01-01", "--end-date", "2024-01-01",
        "--store-dir", str(store_dir),
        "--license-tag", "OPERATOR_SUPPLIED",
        "--confirm-authorized-use",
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
