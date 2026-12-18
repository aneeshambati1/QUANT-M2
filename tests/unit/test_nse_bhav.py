"""Unit tests for NSE bhavcopy parser with inline fixtures."""

import pytest
from datetime import date
from decimal import Decimal
from pathlib import Path
import tempfile

from quant_next.truth.providers.nse_bhav import NSEBhavcopyProvider, NSEBhavcopyFormat


LEGACY_CSV_HEADER = (
    "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,"
    "TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN\n"
)

LEGACY_ROWS_GOOD = (
    "RELIANCE,EQ,2500,2550,2480,2540,2538,2495,1000000,2500000000,01-JAN-2024,5000,INE002A01018\n"
    "TCS,EQ,3500,3600,3450,3580,-,3490,500000,1750000000,01-JAN-2024,3000,INE467B01029\n"
    "INFY,BE,1400,1450,1390,1430,1428,1395,200000,280000000,01-JAN-2024,1500,INE009A01021\n"
)

LEGACY_ROWS_MALFORMED = (
    "GOOD,EQ,100,110,90,105,,95,1000,100000,01-JAN-2024,10,\n"
    "BAD,EQ,abc,xyz,,def,,,notanumber,,,,\n"
    "SKIP,FUT,100,110,90,105,,95,1000,100000,01-JAN-2024,10,\n"
)

UDIFF_HEADER = (
    "SEGMENT,SECURITY,ISIN,OPEN_PRICE,HIGH_PRICE,LOW_PRICE,CLOSE_PRICE,"
    "LAST_PRICE,PREV_CLOSE,TOTAL_TRADED_QTY,TOTAL_TRADED_VAL,NO_OF_TRADES\n"
)

UDIFF_ROWS = (
    "EQ,RELIANCE,INE002A01018,2500,2550,2480,2540,2538,2495,1000000,2500000000,5000\n"
    "BE,TATASTEEL,INE081A01020,150,155,148,152,151,149,800000,120000000,4000\n"
    "FUT,NIFTY,,22000,22100,21900,22050,,,50000,1100000000,2000\n"
)


class TestNSELegacyCSVParser:
    def setup_method(self):
        self.provider = NSEBhavcopyProvider(licence_tag="TEST_LICENCE")
        self.trade_date = date(2024, 1, 1)

    def test_parse_good_rows(self):
        text = LEGACY_CSV_HEADER + LEGACY_ROWS_GOOD
        obs = self.provider.load_from_bytes(text, self.trade_date, fmt=NSEBhavcopyFormat.LEGACY_CSV)
        assert len(obs) == 3
        reliance = next(o for o in obs if o.symbol == "RELIANCE")
        assert reliance.open == Decimal("2500")
        assert reliance.close == Decimal("2540")
        assert reliance.volume == 1000000
        assert reliance.isin == "INE002A01018"
        assert reliance.series == "EQ"
        assert reliance.provenance.licence_tag == "TEST_LICENCE"

    def test_non_equity_series_retained_as_raw(self):
        # Batch 1A (D17): parser retains ALL series; eligibility applied downstream.
        text = LEGACY_CSV_HEADER + "NIFTY,FUT,22000,22100,21900,22050,,21980,50000,1100000000,01-JAN-2024,2000,\n"
        obs = self.provider.load_from_bytes(text, self.trade_date, fmt=NSEBhavcopyFormat.LEGACY_CSV)
        assert len(obs) == 1 and obs[0].series == "FUT"

    def test_handles_malformed_gracefully(self):
        text = LEGACY_CSV_HEADER + LEGACY_ROWS_MALFORMED
        result = self.provider.parse_with_errors(text, self.trade_date, fmt=NSEBhavcopyFormat.LEGACY_CSV)
        symbols = {o.symbol for o in result.observations}
        # Batch 1A (D17): GOOD parses; BAD excluded with structured error; SKIP (FUT) retained as raw.
        assert "GOOD" in symbols and "BAD" not in symbols and "SKIP" in symbols
        assert any(e.category == "invalid_numeric" for e in result.parse_errors)

    def test_empty_dash_values(self):
        row = "X,EQ,100,110,90,105,-,-,1000,100000,01-JAN-2024,-,\n"
        text = LEGACY_CSV_HEADER + row
        obs = self.provider.load_from_bytes(text, self.trade_date, fmt=NSEBhavcopyFormat.LEGACY_CSV)
        assert len(obs) == 1
        assert obs[0].last is None
        assert obs[0].prev_close is None
        assert obs[0].trades is None

    def test_load_from_path(self):
        with tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False) as f:
            f.write(LEGACY_CSV_HEADER + LEGACY_ROWS_GOOD)
            path = Path(f.name)
        try:
            obs = self.provider.load_from_path(path, self.trade_date)
            assert len(obs) == 3
        finally:
            path.unlink()


class TestNSEUDiffParser:
    def setup_method(self):
        self.provider = NSEBhavcopyProvider(licence_tag="TEST_UDIFF")
        self.trade_date = date(2024, 1, 1)

    def test_parse_udiff_rows(self):
        text = UDIFF_HEADER + UDIFF_ROWS
        obs = self.provider.load_from_bytes(text, self.trade_date, fmt=NSEBhavcopyFormat.UDIFF)
        assert len(obs) == 3  # Batch 1A (D17): all series retained as raw
        reliance = next(o for o in obs if o.symbol == "RELIANCE")
        assert reliance.close == Decimal("2540")
        assert reliance.isin == "INE002A01018"

    def test_official_udiff_missing_row_date_is_rejected(self):
        row = NSE_OFFICIAL_UDIFF_ROW.replace("2024-01-01", "")
        result = self.provider.parse_with_errors(
            NSE_OFFICIAL_UDIFF_HEADER + row, self.trade_date, fmt=NSEBhavcopyFormat.UDIFF
        )
        assert result.observations == []
        assert result.internal_date is None
        assert len(result.parse_errors) == 1
        assert result.parse_errors[0].category == "invalid_internal_date"

    def test_official_udiff_file_without_traddt_column_is_rejected(self):
        header = NSE_OFFICIAL_UDIFF_HEADER.replace("TradDt,", "")
        row = NSE_OFFICIAL_UDIFF_ROW.replace("2024-01-01,", "")
        result = self.provider.parse_with_errors(
            header + row, self.trade_date, fmt=NSEBhavcopyFormat.UDIFF
        )
        assert result.observations == []
        assert result.parse_errors[0].category == "invalid_internal_date"

    def test_official_udiff_mixed_dates_are_reported(self):
        second = NSE_OFFICIAL_UDIFF_ROW.replace("2024-01-01", "2024-01-02").replace("TEST", "TEST2")
        result = self.provider.parse_with_errors(
            NSE_OFFICIAL_UDIFF_HEADER + NSE_OFFICIAL_UDIFF_ROW + second,
            self.trade_date, fmt=NSEBhavcopyFormat.UDIFF,
        )
        assert len(result.observations) == 2
        assert result.internal_date is None
        assert any(issue.category == "mixed_internal_dates" for issue in result.parse_errors)

    def test_unknown_format_raises(self):
        with pytest.raises(ValueError, match="Unknown format"):
            self.provider.load_from_bytes("", self.trade_date, fmt="bogus")


NSE_OFFICIAL_UDIFF_HEADER = (
    "TradDt,TckrSymb,SctySrs,ISIN,OpnPric,HghPric,LwPric,ClsPric,"
    "LastPric,PrvsClsgPric,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,DlvryQty,DlvryPct\n"
)
NSE_OFFICIAL_UDIFF_ROW = (
    "2024-01-01,TEST,EQ,INE117A01022,10,11,9,10,10,9,1000,10000,10,500,50\n"
)

class TestNSEProviderMetadata:
    def test_metadata_reflects_config(self):
        p = NSEBhavcopyProvider(licence_tag="DISPLAY_EOD", redistribution_allowed=True)
        m = p.metadata()
        assert m.provider_name == "nse_bhavcopy"
        assert m.licence_tag == "DISPLAY_EOD"
        assert m.redistribution_allowed is True
        assert m.supports_corporate_actions is False

    def test_fetch_daily_raises_notimplemented(self):
        from quant_next.truth.providers.nse_bhav import NSEBhavcopyProvider
        p = NSEBhavcopyProvider()
        with pytest.raises(NotImplementedError):
            p.fetch_daily_observations(date.today())
