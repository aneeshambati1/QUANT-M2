"""Tests for NSEIngestionEngine (Stage 1D)."""
import pytest
from pathlib import Path
from datetime import date
from quant_next.truth.providers.raw_archive import RawArchive
from quant_next.truth.providers.nse_ingestion import NSEIngestionEngine

LEGACY_CSV = ("SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,"
              "TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN\n"
              "RELIANCE,EQ,2500,2550,2480,2540,2538,2495,"
              "1000000,2500000000,01-JAN-2024,5000,INE002A01018\n")

WRONG_DATE_CSV = ("SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,"
                   "TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN\n"
                   "RELIANCE,EQ,2500,2550,2480,2540,2538,2495,"
                   "1000000,2500000000,15-JAN-2024,5000,INE002A01018\n")


class TestNSEIngestion:
    def test_successful_ingest(self, tmp_path):
        arc = RawArchive(tmp_path)
        engine = NSEIngestionEngine(arc)
        f = tmp_path / "PR010124.csv"
        f.write_text(LEGACY_CSV)
        result = engine.ingest_file(f, date(2024, 1, 1))
        assert result.observations == 1
        assert result.parse_errors == 0
        assert not result.date_mismatch
        assert not result.skipped_duplicate

    def test_duplicate_skipped(self, tmp_path):
        arc = RawArchive(tmp_path)
        engine = NSEIngestionEngine(arc)
        f = tmp_path / "PR010124.csv"
        f.write_text(LEGACY_CSV)
        r1 = engine.ingest_file(f, date(2024, 1, 1))
        r2 = engine.ingest_file(f, date(2024, 1, 1))
        assert not r1.skipped_duplicate
        assert r2.skipped_duplicate

    def test_date_mismatch_detected(self, tmp_path):
        arc = RawArchive(tmp_path)
        engine = NSEIngestionEngine(arc)
        f = tmp_path / "PR010124.csv"
        f.write_text(WRONG_DATE_CSV)
        result = engine.ingest_file(f, date(2024, 1, 1))
        assert result.date_mismatch
        assert any(i.category == "date_mismatch" for i in engine.quality_issues)

    def test_directory_ingest(self, tmp_path):
        arc = RawArchive(tmp_path)
        engine = NSEIngestionEngine(arc)
        for day in [1, 2, 3]:
            f = tmp_path / f"PR{day:02d}0124.csv"
            f.write_text(LEGACY_CSV.replace("01-JAN-2024", f"{day:02d}-JAN-2024"))
        results = engine.ingest_directory(tmp_path, date(2024, 1, 1), date(2024, 1, 31))
        assert len(results) == 3
        assert all(r.observations == 1 for r in results)

    def test_filename_date_parsing(self):
        assert NSEIngestionEngine._parse_date_from_filename("PR010124") == date(2024, 1, 1)
        assert NSEIngestionEngine._parse_date_from_filename("PR151224") == date(2024, 12, 15)
        assert NSEIngestionEngine._parse_date_from_filename("bogus") is None
