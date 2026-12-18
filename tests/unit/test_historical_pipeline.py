"""Unit tests for HistoricalIngestionPipeline."""
import pytest
from datetime import date
from decimal import Decimal
from pathlib import Path

from quant_next.truth.historical_pipeline import HistoricalIngestionPipeline, IngestionSummary
from quant_next.truth.providers.base import ListingEvent, CorporateActionEvent, ExchangeCode
from quant_next.truth.providers.universe_builder import UniverseBuilder

NSE_HEADER = ("SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,"
              "TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN\n")

JAN_WEEKDAYS = [1, 2, 3, 4, 5, 8, 9, 10, 11, 12]


def _row(sym, close, day=1):
    # Batch 1A: internal TIMESTAMP must match the file's trade date (real bhavcopy behaviour).
    return f"{sym},EQ,{close},{close},{close},{close},,{close},100000,10000000,{day:02d}-JAN-2024,100,INE000A01018\n"


def _write_day(dirpath, day, rows):
    (dirpath / f"PR{day:02d}0124.csv").write_text(NSE_HEADER + "".join(rows))


def _lenient_builder():
    return UniverseBuilder(
        min_avg_turnover=Decimal("0"),
        min_seasoning_days=5,
        suspension_grace_days=3,
    )


class TestBasicIngestion:
    def test_ingest_builds_universe_and_prices(self, tmp_path):
        symbols = ["AAA", "BBB", "CCC"]
        for day in JAN_WEEKDAYS:
            _write_day(tmp_path, day, [_row(s, 100 + day, day) for s in symbols])

        pipe = HistoricalIngestionPipeline(licence_tag="TEST", universe_builder=_lenient_builder())
        summary = pipe.ingest_directory(tmp_path, date(2024, 1, 1), date(2024, 1, 12), ExchangeCode.NSE)

        assert summary.files_processed == 10
        assert summary.symbols_discovered == 3
        assert summary.observations_ingested == 30
        assert summary.parse_errors == 0

        universe = pipe.get_universe(date(2024, 1, 12))
        assert universe == {"AAA", "BBB", "CCC"}

        prices = pipe.get_adjusted_prices(date(2024, 1, 12), date(2024, 1, 1), date(2024, 1, 12))
        assert set(prices.keys()) == {"AAA", "BBB", "CCC"}
        assert len(prices["AAA"]) == 10
        # No corporate actions → adjusted equals raw
        assert prices["AAA"][0][1] == Decimal("101")
        assert prices["AAA"][-1][1] == Decimal("112")

    def test_missing_directory_raises(self, tmp_path):
        pipe = HistoricalIngestionPipeline()
        with pytest.raises(FileNotFoundError):
            pipe.ingest_directory(tmp_path / "nope", date(2024, 1, 1), date(2024, 1, 12), ExchangeCode.NSE)

    def test_duplicate_reingest_counted(self, tmp_path):
        for day in JAN_WEEKDAYS:
            _write_day(tmp_path, day, [_row("AAA", 100, day)])
        pipe = HistoricalIngestionPipeline(universe_builder=_lenient_builder())
        s1 = pipe.ingest_directory(tmp_path, date(2024, 1, 1), date(2024, 1, 12), ExchangeCode.NSE)
        s2 = pipe.ingest_directory(tmp_path, date(2024, 1, 1), date(2024, 1, 12), ExchangeCode.NSE)
        assert s1.observations_ingested == 10
        assert s2.duplicates_skipped >= 10


class TestCorporateActions:
    def test_split_produces_continuous_adjusted_series(self, tmp_path):
        # Pre-split close 1000 (Jan 1-5); post-split close 500 (Jan 8-12)
        for day in [1, 2, 3, 4, 5]:
            _write_day(tmp_path, day, [_row("SPL", 1000, day)])
        for day in [8, 9, 10, 11, 12]:
            _write_day(tmp_path, day, [_row("SPL", 500, day)])

        split = CorporateActionEvent(
            exchange=ExchangeCode.NSE, symbol="SPL", isin=None,
            action_type="SPLIT", ex_date=date(2024, 1, 8), record_date=None,
            announcement_date=date(2024, 1, 1), ratio_numerator=2, ratio_denominator=1,
        )

        pipe = HistoricalIngestionPipeline(universe_builder=_lenient_builder())
        summary = pipe.ingest_directory(
            tmp_path, date(2024, 1, 1), date(2024, 1, 12), ExchangeCode.NSE,
            corporate_actions=[split])
        assert summary.corporate_actions_registered == 1

        prices = pipe.get_adjusted_prices(date(2024, 1, 12), date(2024, 1, 1), date(2024, 1, 12))
        assert len(prices["SPL"]) == 10
        # Every adjusted value must be 500 → continuous across the split
        assert all(p == Decimal("500") for _, p in prices["SPL"])


class TestDelistingAndPIT:
    def test_delisted_symbol_excluded_after_delisting(self, tmp_path):
        for day in JAN_WEEKDAYS:
            _write_day(tmp_path, day, [_row("AAA", 100, day), _row("GONE", 100, day)])

        events = [
            ListingEvent(exchange=ExchangeCode.NSE, symbol="GONE", isin=None,
                         event_type="LISTING", event_date=date(2024, 1, 1), reason="", provenance=None),
            ListingEvent(exchange=ExchangeCode.NSE, symbol="GONE", isin=None,
                         event_type="DELISTING", event_date=date(2024, 1, 10), reason="", provenance=None),
        ]
        pipe = HistoricalIngestionPipeline(universe_builder=_lenient_builder())
        pipe.ingest_directory(tmp_path, date(2024, 1, 1), date(2024, 1, 12),
                              ExchangeCode.NSE, listing_events=events)

        assert "GONE" in pipe.get_universe(date(2024, 1, 9))
        assert "GONE" not in pipe.get_universe(date(2024, 1, 12))
        assert "AAA" in pipe.get_universe(date(2024, 1, 12))

    def test_pit_query_never_returns_future_prices(self, tmp_path):
        for day in JAN_WEEKDAYS:
            _write_day(tmp_path, day, [_row("AAA", 100 + day, day)])
        pipe = HistoricalIngestionPipeline(universe_builder=_lenient_builder())
        pipe.ingest_directory(tmp_path, date(2024, 1, 1), date(2024, 1, 12), ExchangeCode.NSE)

        # A query window extending beyond its knowledge cutoff is rejected.
        with pytest.raises(ValueError, match="end_date cannot be after"):
            pipe.get_adjusted_prices(
                date(2024, 1, 8), date(2024, 1, 1), date(2024, 1, 12)
            )
        # A valid window ending at the cutoff returns no future prices.
        prices = pipe.get_adjusted_prices(
            date(2024, 1, 8), date(2024, 1, 1), date(2024, 1, 8)
        )
        assert all(d <= date(2024, 1, 8) for d, _ in prices["AAA"])
        assert prices["AAA"][-1][0] == date(2024, 1, 8)


class TestSummaryStructure:
    def test_summary_frozen(self, tmp_path):
        for day in JAN_WEEKDAYS[:5]:
            _write_day(tmp_path, day, [_row("AAA", 100, day)])
        pipe = HistoricalIngestionPipeline(universe_builder=_lenient_builder())
        summary = pipe.ingest_directory(tmp_path, date(2024, 1, 1), date(2024, 1, 5), ExchangeCode.NSE)
        assert isinstance(summary, IngestionSummary)
        with pytest.raises(AttributeError):
            summary.files_processed = 999
