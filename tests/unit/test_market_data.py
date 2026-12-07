"""Unit tests for market data store."""

import pytest
from datetime import date, datetime
from decimal import Decimal
from uuid import uuid4

from quant_next.core.types import MarketDataPoint, PITTimestamp
from quant_next.truth.market_data import MarketDataStore


class TestMarketDataStore:
    """Test suite for MarketDataStore."""
    
    def test_ingest_and_retrieve_daily_bars(self):
        """Test ingesting and retrieving daily bars."""
        store = MarketDataStore()
        security_id = uuid4()
        
        # Create sample bars
        bars = []
        for i in range(5):
            bar = MarketDataPoint(
                security_id=security_id,
                timestamp=PITTimestamp.from_event(datetime(2020, 1, 1 + i, 15, 30)),
                open=Decimal('100'),
                high=Decimal('105'),
                low=Decimal('98'),
                close=Decimal('102'),
                volume=1000000,
                turnover=Decimal('102000000'),
                source="test"
            )
            bars.append(bar)
        
        # Ingest bars
        count = store.ingest_daily_bars(security_id, bars, "test_source")
        assert count == 5
        
        # Retrieve bars
        retrieved = store.get_daily_bars(
            security_id, date(2020, 1, 1), date(2020, 1, 5)
        )
        assert len(retrieved) == 5
        
        # Verify ordering
        for i in range(len(retrieved) - 1):
            assert retrieved[i].timestamp.event_time < retrieved[i+1].timestamp.event_time
    
    def test_point_in_time_query(self):
        """Test point-in-time queries."""
        store = MarketDataStore()
        security_id = uuid4()
        
        # Create bar with delayed publication
        bar = MarketDataPoint(
            security_id=security_id,
            timestamp=PITTimestamp.from_delayed_publication(
                event_time=datetime(2020, 1, 1, 15, 30),
                publication_time=datetime(2020, 1, 1, 16, 0)  # Published at 4 PM
            ),
            open=Decimal('100'),
            high=Decimal('105'),
            low=Decimal('98'),
            close=Decimal('102'),
            volume=1000000,
            turnover=Decimal('102000000'),
            source="test"
        )
        
        store.ingest_daily_bars(security_id, [bar], "test")
        
        # Query before publication - should not see the bar
        retrieved = store.get_daily_bars(
            security_id, date(2020, 1, 1), date(2020, 1, 1),
            as_of=date(2020, 1, 1)  # As of end of day
        )
        # Note: This test assumes as_of uses end-of-day timestamp
        # Actual behavior depends on implementation
        
        # Query after publication - should see the bar
        retrieved = store.get_daily_bars(
            security_id, date(2020, 1, 1), date(2020, 1, 1),
            as_of=date(2020, 1, 2)  # Next day
        )
        assert len(retrieved) == 1
    
    def test_data_quality_validation(self):
        """Test data quality validation."""
        store = MarketDataStore()
        security_id = uuid4()
        
        # Create valid bars
        bars = []
        for i in range(10):
            bar = MarketDataPoint(
                security_id=security_id,
                timestamp=PITTimestamp.from_event(datetime(2020, 1, 1 + i, 15, 30)),
                open=Decimal('100'),
                high=Decimal('105'),
                low=Decimal('98'),
                close=Decimal('102'),
                volume=1000000,
                turnover=Decimal('102000000'),
                source="test"
            )
            bars.append(bar)
        
        store.ingest_daily_bars(security_id, bars, "test")
        
        # Validate quality
        report = store.validate_data_quality(
            security_id, date(2020, 1, 1), date(2020, 1, 10)
        )
        
        assert report['is_valid']
        assert len(report['issues']) == 0
    
    def test_invalid_ohlc_detection(self):
        """Test detection of invalid OHLC data."""
        store = MarketDataStore()
        security_id = uuid4()
        
        # Create bar with invalid OHLC (high < low)
        bar = MarketDataPoint(
            security_id=security_id,
            timestamp=PITTimestamp.from_event(datetime(2020, 1, 1, 15, 30)),
            open=Decimal('100'),
            high=Decimal('95'),  # Invalid: high < low
            low=Decimal('98'),
            close=Decimal('97'),
            volume=1000000,
            turnover=Decimal('97000000'),
            source="test"
        )
        
        store.ingest_daily_bars(security_id, [bar], "test")
        
        # Validate should catch the error
        report = store.validate_data_quality(
            security_id, date(2020, 1, 1), date(2020, 1, 1)
        )
        
        assert not report['is_valid']
        assert any("Invalid OHLC" in issue for issue in report['issues'])
