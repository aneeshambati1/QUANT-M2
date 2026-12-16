"""Coverage report tests against a temporary DuckDB PIT store."""
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
duckdb = pytest.importorskip("duckdb")

from quant_next.truth.coverage_report import CoverageGrade, PITCoverageReporter
from quant_next.truth.pit_store import PersistentPITStore


@pytest.fixture
def pit_store(tmp_path):
    store = PersistentPITStore(tmp_path / "pit")
    try:
        yield store
    finally:
        store.close()


def test_empty_store_reports_all_tables_as_empty_and_unverified(pit_store):
    report = PITCoverageReporter(pit_store).build()
    rows = {row.table_name: row for row in report.tables}
    assert "fact_eod_ohlcv_raw" in rows
    assert rows["fact_eod_ohlcv_raw"].record_count == 0
    assert rows["fact_eod_ohlcv_raw"].grade is CoverageGrade.CONSERVATIVE_LAG
    assert rows["fact_fundamental_values_pit"].grade is CoverageGrade.UNVERIFIED
    assert rows["tax_policy_revisions"].record_count == 0
    assert rows["tax_policy_revisions"].grade is CoverageGrade.UNVERIFIED
    assert len(rows) >= 18


def test_eod_coverage_reports_actual_date_range_and_never_self_promotes(pit_store):
    pit_store.insert_eod({
        "instrument_id": "11111111111111111111111111111111",
        "exchange": "NSE",
        "symbol": "FIXTURE",
        "trade_date": date(2024, 1, 2),
        "series": "EQ",
        "open": Decimal("100"),
        "high": Decimal("102"),
        "low": Decimal("99"),
        "close": Decimal("101"),
        "volume": 1000,
        "turnover": Decimal("101000"),
        "identity_resolved": True,
        "source_file_hash": "a" * 64,
        "parser_version": "test",
        "public_available_at": datetime(2024, 1, 2, 13, 30, tzinfo=timezone.utc),
        "system_ingested_at": datetime(2024, 1, 2, 14, 0, tzinfo=timezone.utc),
    })
    report = PITCoverageReporter(pit_store).build()
    row = next(item for item in report.tables if item.table_name == "fact_eod_ohlcv_raw")
    assert row.record_count == 1
    assert row.first_date == date(2024, 1, 2)
    assert row.last_date == date(2024, 1, 2)
    assert row.grade is CoverageGrade.CONSERVATIVE_LAG


def test_source_grade_requires_explicit_override(pit_store):
    report = PITCoverageReporter(
        pit_store,
        grade_overrides={"fact_eod_ohlcv_raw": CoverageGrade.VERIFIED_EXCHANGE},
        notes_overrides={"fact_eod_ohlcv_raw": "Verified against exchange publication archive."},
    ).build()
    row = next(item for item in report.tables if item.table_name == "fact_eod_ohlcv_raw")
    assert row.grade is CoverageGrade.VERIFIED_EXCHANGE
    assert "Verified against" in row.note
    payload = report.as_dict()
    assert payload["tables"][0]["table_name"] == "pit_revisions"
