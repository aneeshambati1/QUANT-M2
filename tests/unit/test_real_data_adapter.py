"""Tests for RealDataAdapter — real-data wiring (offline-safe).

Uses synthetic bhavcopy files on disk and embedded RSS XML.
No network calls in tests. Structural validation only.
"""
import pytest
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from quant_next.intelligence.real_data_adapter import RealDataAdapter, RealDataSnapshot
from quant_next.truth.providers.base import ExchangeCode

AS_OF = date(2024, 1, 12)
JAN_WEEKDAYS = [1, 2, 3, 4, 5, 8, 9, 10, 11, 12]

NSE_HEADER = ("SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,"
              "TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN\n")


def _row(sym, close, day=1):
    # Batch 1A: internal TIMESTAMP must match the file's trade date (real bhavcopy behaviour).
    return f"{sym},EQ,{close},{close},{close},{close},,{close},100000,10000000,{day:02d}-JAN-2024,100,INE000A01018\n"


def _write_archives(tmp_path, symbols, days=JAN_WEEKDAYS):
    for day in days:
        rows = [_row(s, 100 + day, day) for s in symbols]
        (tmp_path / f"PR{day:02d}0124.csv").write_text(NSE_HEADER + "".join(rows))


SAMPLE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Markets</title>
<item><title>RELIANCE beats profit estimates with record growth</title>
<link>https://example.com/r1</link>
<pubDate>Fri, 12 Jan 2024 10:00:00 GMT</pubDate>
<description>Reliance Industries reported record quarterly profit.</description></item>
<item><title>TCS wins large contract expansion</title>
<link>https://example.com/r2</link>
<pubDate>Fri, 12 Jan 2024 09:00:00 GMT</pubDate>
<description>TCS announced a major deal win.</description></item>
<item><title>Unknown company does something</title>
<link>https://example.com/r3</link>
<pubDate>Fri, 12 Jan 2024 08:00:00 GMT</pubDate>
<description>No known symbols here.</description></item>
</channel></rss>"""


class TestArchiveIngestion:
    def test_ingest_and_snapshot(self, tmp_path):
        symbols = ["AAA", "BBB", "CCC"]
        _write_archives(tmp_path, symbols)
        adapter = RealDataAdapter(tmp_path, min_turnover=Decimal("0"),
                                  min_seasoning_days=5, lookback_days=30)
        stats = adapter.ingest_archives(date(2024, 1, 1), date(2024, 1, 12))
        assert stats["symbols_discovered"] == 3
        snap = adapter.build_snapshot(AS_OF, fetch_news=False)
        assert isinstance(snap, RealDataSnapshot)
        assert snap.universe_size == 3
        assert set(snap.market_data.keys()) == {"AAA", "BBB", "CCC"}
        for sym, sd in snap.market_data.items():
            assert len(sd.prices) == 10
            assert sd.turnover > 0

    def test_snapshot_before_ingest_raises(self, tmp_path):
        adapter = RealDataAdapter(tmp_path)
        with pytest.raises(RuntimeError, match="ingest_archives"):
            adapter.build_snapshot(AS_OF)

    def test_pit_safety_no_future_prices(self, tmp_path):
        _write_archives(tmp_path, ["AAA"])
        adapter = RealDataAdapter(tmp_path, min_turnover=Decimal("0"),
                                  min_seasoning_days=5, lookback_days=30)
        adapter.ingest_archives(date(2024, 1, 1), date(2024, 1, 12))
        snap = adapter.build_snapshot(date(2024, 1, 8), fetch_news=False)
        for sym, sd in snap.market_data.items():
            assert all(d <= date(2024, 1, 8) for d, _ in sd.prices)


class TestRSSParsing:
    def test_parse_rss_items(self):
        items = RealDataAdapter._parse_rss_items(SAMPLE_RSS)
        assert len(items) == 3
        title, link, pub_dt, desc = items[0]
        assert "RELIANCE" in title
        assert pub_dt is not None
        assert pub_dt.year == 2024

    def test_parse_invalid_xml_empty(self):
        assert RealDataAdapter._parse_rss_items("not xml <<<") == []

    def test_entity_tagging(self):
        known = {"RELIANCE", "TCS", "INFY"}
        found = RealDataAdapter._tag_entities("RELIANCE beats estimates, TCS wins", known)
        assert "RELIANCE" in found and "TCS" in found
        assert "INFY" not in found

    def test_entity_tagging_no_match(self):
        assert RealDataAdapter._tag_entities("nothing relevant here", {"RELIANCE"}) == []

    def test_categorize(self):
        assert RealDataAdapter._categorize("Q3 results: profit jumps") == "earnings"
        assert RealDataAdapter._categorize("SEBI probe into fraud") == "fraud"
        assert RealDataAdapter._categorize("company wins order") == "order_win"
        assert RealDataAdapter._categorize("random headline") == "general"

    def test_pubdate_parsing(self):
        dt = RealDataAdapter._parse_pubdate("Fri, 12 Jan 2024 10:00:00 GMT")
        assert dt is not None and dt.day == 12
        assert RealDataAdapter._parse_pubdate("garbage") is None


class TestSnapshotStructure:
    def test_frozen_dataclass(self, tmp_path):
        _write_archives(tmp_path, ["AAA"])
        adapter = RealDataAdapter(tmp_path, min_turnover=Decimal("0"),
                                  min_seasoning_days=5, lookback_days=30)
        adapter.ingest_archives(date(2024, 1, 1), date(2024, 1, 12))
        snap = adapter.build_snapshot(AS_OF, fetch_news=False)
        with pytest.raises(AttributeError):
            snap.regime = "bull"

    def test_sparse_quality_flag(self, tmp_path):
        _write_archives(tmp_path, ["AAA", "BBB"])
        adapter = RealDataAdapter(tmp_path, min_turnover=Decimal("0"),
                                  min_seasoning_days=5, lookback_days=30)
        adapter.ingest_archives(date(2024, 1, 1), date(2024, 1, 12))
        snap = adapter.build_snapshot(AS_OF, fetch_news=False)
        assert snap.data_quality == "sparse"
