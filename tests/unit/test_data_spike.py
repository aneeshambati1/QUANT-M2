"""Unit tests for DataSpikeRunner connectivity diagnostics."""
import pytest, tempfile
from datetime import date
from pathlib import Path
from quant_next.truth.providers.data_spike import DataSpikeRunner, CoverageDiagnostic
from quant_next.truth.providers.base import ExchangeCode

NSE_HEADER = "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN\n"
NSE_ROW = "RELIANCE,EQ,2500,2550,2480,2540,2538,2495,1000000,2500000000,01-JAN-2024,5000,INE002A01018\n"
BSE_HEADER = "SC_CODE,SC_NAME,SC_GROUP,SC_ID,DATE,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,NO_SH_SHD,NET_TRDVAL,NO_TRADES,DELIV_PER,ISIN_CODE\n"
BSE_ROW = "532540,RELIANCE,A,INE002A01018,01-Jan-2024,2500,2550,2480,2540,2538,2495,1000000,2500000000,5000,60.5,INE002A01018\n"

class TestContentDiagnostic:
    def test_nse_valid_content_passes(self):
        runner = DataSpikeRunner(licence_tag="TEST")
        diag = runner.diagnose_content(NSE_HEADER + NSE_ROW, date(2024,1,1), ExchangeCode.NSE)
        assert diag.status == "pass"
        assert diag.total_observations == 1
        assert diag.unique_symbols == 1
        assert diag.has_isin is True
        assert diag.coverage_pct == 100.0

    def test_bse_valid_content_passes(self):
        runner = DataSpikeRunner(licence_tag="TEST")
        diag = runner.diagnose_content(BSE_HEADER + BSE_ROW, date(2024,1,1), ExchangeCode.BSE)
        assert diag.status == "pass"
        assert diag.total_observations == 1

    def test_empty_content_no_data(self):
        runner = DataSpikeRunner()
        diag = runner.diagnose_content(NSE_HEADER, date(2024,1,1), ExchangeCode.NSE)
        assert diag.status == "no_data"
        assert diag.total_observations == 0

    def test_malformed_content_fails(self):
        runner = DataSpikeRunner()
        diag = runner.diagnose_content("not,csv,data\n1,2,3\n", date(2024,1,1), ExchangeCode.NSE)
        assert diag.total_observations == 0

class TestDirectoryDiagnostic:
    def test_nonexistent_directory(self):
        runner = DataSpikeRunner()
        diag = runner.diagnose_directory(Path("/nonexistent"), date(2024,1,1), date(2024,1,5), ExchangeCode.NSE)
        assert diag.status == "no_data"
        assert diag.trading_days_found == 0

    def test_directory_with_valid_files(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "PR010124.csv").write_text(NSE_HEADER + NSE_ROW)
            runner = DataSpikeRunner(licence_tag="DIR_TEST")
            diag = runner.diagnose_directory(p, date(2024,1,1), date(2024,1,1), ExchangeCode.NSE)
            assert diag.status == "pass"
            assert diag.trading_days_found == 1
            assert diag.total_observations == 1

    def test_coverage_gap_detection(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / "PR010124.csv").write_text(NSE_HEADER + NSE_ROW)
            runner = DataSpikeRunner()
            diag = runner.diagnose_directory(p, date(2024,1,1), date(2024,1,5), ExchangeCode.NSE)
            assert diag.status in ("partial", "fail")
            assert len(diag.gaps) > 0
            assert diag.coverage_pct < 100.0

class TestCrossValidation:
    def test_both_exchanges_viable(self):
        with tempfile.TemporaryDirectory() as td:
            nse_dir = Path(td) / "nse"
            bse_dir = Path(td) / "bse"
            nse_dir.mkdir()
            bse_dir.mkdir()
            (nse_dir / "PR010124.csv").write_text(NSE_HEADER + NSE_ROW)
            (bse_dir / "EQ010124.csv").write_text(BSE_HEADER + BSE_ROW)
            runner = DataSpikeRunner()
            result = runner.cross_validate_exchanges(nse_dir, bse_dir, date(2024,1,1), date(2024,1,1))
            assert result["nse"]["status"] == "pass"
            assert result["bse"]["status"] == "pass"
            assert "Both exchanges viable" in result["recommendation"]

class TestDateExtraction:
    def test_ddmmyy_pattern(self):
        assert DataSpikeRunner._extract_date_from_filename("PR010124.csv") == date(2024, 1, 1)

    def test_iso_pattern(self):
        assert DataSpikeRunner._extract_date_from_filename("bhav_2024-01-01.csv") == date(2024, 1, 1)

    def test_no_date_returns_none(self):
        assert DataSpikeRunner._extract_date_from_filename("readme.txt") is None

class TestDiagnosticStructure:
    def test_frozen_dataclass(self):
        runner = DataSpikeRunner()
        diag = runner.diagnose_content(NSE_HEADER + NSE_ROW, date(2024,1,1), ExchangeCode.NSE)
        with pytest.raises(AttributeError):
            diag.status = "fail"
