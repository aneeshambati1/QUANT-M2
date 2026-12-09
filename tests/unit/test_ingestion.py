"""Unit tests for ingestion pipeline: dedup, provenance, idempotency."""

import pytest
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from quant_next.truth.providers.base import (
    RawObservation, CorporateActionEvent, DataProvenance, ExchangeCode,
)
from quant_next.truth.providers.ingestion import IngestionPipeline
from quant_next.truth.bi_temporal import BiTemporalStore


def _make_obs(symbol="TEST", trade_date=date(2024, 1, 1), close="100"):
    """Create an observation where observed_at > valid_from."""
    # Valid from: Market Close Time (15:30 IST equivalent UTC-ish)
    valid_time = datetime.combine(trade_date, datetime.min.time().replace(hour=15, minute=30))
    
    # Observed at: After Close (e.g., 18:00) - MUST be >= valid_time
    obs_time = datetime.combine(trade_date, datetime.min.time().replace(hour=18, minute=0))
    
    prov = DataProvenance(
        provider_name="test_provider", 
        source_file="mem.csv", 
        licence_tag="T",
        ingested_at=obs_time,       # When we saw it
        available_at=obs_time,      # When it became available
    )
    
    return RawObservation(
        exchange=ExchangeCode.NSE, symbol=symbol, isin=None,
        trade_date=trade_date, open=Decimal(close), high=Decimal(close),
        low=Decimal(close), close=Decimal(close), last=None, prev_close=None,
        volume=1000, turnover=Decimal("100000"), trades=None, series="EQ",
        provenance=prov,
    )


def _make_ca(symbol="TEST", ex_date=date(2024, 2, 1)):
    """Create a CA event where observed_at > valid_from."""
    valid_time = datetime.combine(ex_date, datetime.min.time())
    obs_time = datetime.combine(ex_date, datetime.min.time().replace(hour=10))
    
    prov = DataProvenance(
        provider_name="test_provider", 
        source_file="ca_feed.json", 
        licence_tag="T",
        ingested_at=obs_time,
        available_at=obs_time,
    )
    
    return CorporateActionEvent(
        exchange=ExchangeCode.NSE, symbol=symbol, isin=None,
        action_type="SPLIT", ex_date=ex_date, record_date=None,
        announcement_date=None, ratio_numerator=1, ratio_denominator=2,
        provenance=prov,
    )


class TestIngestionIdempotency:
    def setup_method(self):
        self.store = BiTemporalStore()
        self.pipeline = IngestionPipeline(self.store)

    def test_first_ingest_succeeds(self):
        obs = [_make_obs("A"), _make_obs("B")]
        ingested, skipped = self.pipeline.ingest_observations(obs, "unit_test_source")
        
        assert ingested == 2, f"Expected 2 ingested, got {ingested}"
        assert skipped == 0
        
        # Query with REQUIRED record_type argument
        recs_a = self.store.query_at(
            datetime(2024, 1, 1, 16, 0),  # Any time after valid_from
            entity_id="NSE:A",
            record_type=IngestionPipeline.RECORD_TYPE_DAILY
        )
        recs_b = self.store.query_at(
            datetime(2024, 1, 1, 16, 0),
            entity_id="NSE:B",
            record_type=IngestionPipeline.RECORD_TYPE_DAILY
        )
        
        assert len(recs_a) >= 1, "Record for 'A' not found"
        assert len(recs_b) >= 1, "Record for 'B' not found"
        
    def test_duplicate_rejected_by_record_id(self):
        obs = [_make_obs("A")]
        i1, s1 = self.pipeline.ingest_observations(obs, "run1")
        assert i1 == 1 and s1 == 0
        
        i2, s2 = self.pipeline.ingest_observations(obs, "run2")
        assert i2 == 0 and s2 == 1
        
    def test_different_symbols_both_ingested(self):
        a = _make_obs("AAPL")
        b = _make_obs("GOOG")
        i1, _ = self.pipeline.ingest_observations([a], "t")
        i2, _ = self.pipeline.ingest_observations([b], "t")
        assert i1 == 1 and i2 == 1

    def test_same_symbol_different_dates_both_ingested(self):
        d1 = _make_obs("X", trade_date=date(2024, 1, 1))
        d2 = _make_obs("X", trade_date=date(2024, 1, 2))
        
        # Both should ingest successfully without PointInTimeError
        ingested, skipped = self.pipeline.ingest_observations([d1, d2], "t")
        
        assert ingested == 2, f"Expected 2 ingested, got {ingested}"
        assert skipped == 0
        
        # Verify presence
        recs_jan1 = self.store.query_at(
            datetime(2024, 1, 1, 16, 0),
            entity_id="NSE:X",
            record_type=IngestionPipeline.RECORD_TYPE_DAILY
        )
        recs_jan2 = self.store.query_at(
            datetime(2024, 1, 2, 16, 0),
            entity_id="NSE:X",
            record_type=IngestionPipeline.RECORD_TYPE_DAILY
        )
        
        assert len(recs_jan1) >= 1, "Jan 1 record missing"
        assert len(recs_jan2) >= 1, "Jan 2 record missing"


class TestCORelatedActions:
    def setup_method(self):
        self.store = BiTemporalStore()
        self.pipeline = IngestionPipeline(self.store)

    def test_ca_dedup(self):
        ca = _make_ca("SPLITOR")
        i1, s1 = self.pipeline.ingest_corporate_actions([ca], "r1")
        i2, s2 = self.pipeline.ingest_corporate_actions([ca], "r2")
        assert i1 == 1 and s1 == 0
        assert i2 == 0 and s2 == 1

    def test_record_id_is_deterministic_uuid5(self):
        ca1 = _make_ca("SAME", ex_date=date(2024, 3, 1))
        ca2 = _make_ca("SAME", ex_date=date(2024, 3, 1))
        rid1 = IngestionPipeline.ca_record_id(ca1)
        rid2 = IngestionPipeline.ca_record_id(ca2)
        assert rid1 == rid2
        assert isinstance(rid1, UUID)

    def test_observation_record_id_stable(self):
        o1 = _make_obs("SYM", trade_date=date(2024, 5, 10))
        o2 = _make_obs("SYM", trade_date=date(2024, 5, 10))
        assert IngestionPipeline.observation_record_id(o1) == \
               IngestionPipeline.observation_record_id(o2)
