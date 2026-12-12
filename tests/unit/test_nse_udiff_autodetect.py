"""Regression test: UDiFF auto-detection (the 56-files-0-observations bug)."""
import pytest
from datetime import date
from decimal import Decimal

from quant_next.truth.providers.nse_bhav import NSEBhavcopyProvider, NSEBhavcopyFormat

LEGACY_CSV = ("SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN\n"
              "RELIANCE,EQ,2500,2550,2480,2540,2538,2495,1000000,2500000000,01-JAN-2024,5000,INE002A01018\n")

# Real NSE UDiFF column names (post July 2024)
UDIFF_CSV = ("TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,StrkPric,OptnTp,"
             "FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,ChngInOpnIntrst,"
             "TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,Rmks,Rsvd1,Rsvd2,Rsvd3,Rsvd4\n"
             "2024-12-20,2024-12-20,CM,NSE,STK,2885,INE002A01018,RELIANCE,EQ,,,,,RELIANCE INDUSTRIES LTD,"
             "2500.00,2550.00,2480.00,2540.00,2538.00,2495.00,,,0,,1000000,2500000000.00,50000,F1,1,,,\n")


class TestFormatAutoDetection:
    def test_detect_legacy(self):
        assert NSEBhavcopyProvider._detect_format(LEGACY_CSV) == NSEBhavcopyFormat.LEGACY_CSV

    def test_detect_udiff(self):
        assert NSEBhavcopyProvider._detect_format(UDIFF_CSV) == NSEBhavcopyFormat.UDIFF

    def test_legacy_parses_without_fmt(self):
        provider = NSEBhavcopyProvider()
        obs = provider.load_from_bytes(LEGACY_CSV, date(2024, 1, 1))
        assert len(obs) == 1
        assert obs[0].symbol == "RELIANCE"
        assert obs[0].close == Decimal("2540")

    def test_udiff_parses_without_fmt(self):
        """THE BUG FIX: UDiFF content with fmt=None must auto-detect and parse."""
        provider = NSEBhavcopyProvider()
        obs = provider.load_from_bytes(UDIFF_CSV, date(2024, 12, 20))
        assert len(obs) == 1
        assert obs[0].symbol == "RELIANCE"
        assert obs[0].close == Decimal("2540.00")
        assert obs[0].volume == 1000000
        assert obs[0].turnover == Decimal("2500000000.00")
        assert obs[0].open == Decimal("2500.00")
        assert obs[0].prev_close == Decimal("2495.00")

    def test_udiff_explicit_fmt_still_works(self):
        provider = NSEBhavcopyProvider()
        obs = provider.load_from_bytes(UDIFF_CSV, date(2024, 12, 20), fmt=NSEBhavcopyFormat.UDIFF)
        assert len(obs) == 1

    def test_udiff_retains_non_eq_series_as_raw(self):
        # Batch 1A (D17): non-EQ series retained as raw; eligibility applied downstream.
        modified = UDIFF_CSV.replace(",RELIANCE,EQ,", ",RELIANCE,GB,")
        provider = NSEBhavcopyProvider()
        obs = provider.load_from_bytes(modified, date(2024, 12, 20))
        assert len(obs) == 1 and obs[0].series == "GB"
