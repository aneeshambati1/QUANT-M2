"""Unit tests for core types."""

import pytest
from datetime import datetime, date
from decimal import Decimal
from uuid import uuid4

from quant_next.core.types import Security, PITTimestamp, MarketDataPoint
from quant_next.core.enums import SecurityType, Exchange

def test_security_creation():
    """Test basic security creation."""
    security = Security(
        id=uuid4(),
        symbol="RELIANCE",
        isin="INE002A01018",
        exchange=Exchange.NSE.value,
        security_type=SecurityType.EQUITY.value,
        listing_date=date(1996, 1, 1),
        lot_size=1,
        tick_size=Decimal('0.05')
    )
    
    assert security.symbol == "RELIANCE"
    assert security.isin == "INE002A01018"
    assert security.is_active_on(date(2020, 1, 1))
    assert not security.is_active_on(date(1995, 1, 1))

def test_pit_timestamp():
    """Test point-in-time timestamp functionality."""
    event_time = datetime(2020, 1, 1, 9, 0)
    publication_time = datetime(2020, 1, 1, 9, 15)
    
    timestamp = PITTimestamp.from_delayed_publication(event_time, publication_time)
    
    assert timestamp.event_time == event_time
    assert timestamp.publication_time == publication_time
    assert timestamp.is_available_at(datetime(2020, 1, 1, 9, 20))
    assert not timestamp.is_available_at(datetime(2020, 1, 1, 9, 10))

def test_market_data_point():
    """Test market data point creation."""
    security_id = uuid4()
    timestamp = PITTimestamp.from_event(datetime(2020, 1, 1, 9, 15))
    
    data_point = MarketDataPoint(
        security_id=security_id,
        timestamp=timestamp,
        open=Decimal('2500.00'),
        high=Decimal('2550.00'),
        low=Decimal('2480.00'),
        close=Decimal('2520.00'),
        volume=1000000,
        turnover=Decimal('2500000000'),
        source="NSE"
    )
    
    assert data_point.security_id == security_id
    assert data_point.close == Decimal('2520.00')
    assert data_point.volume == 1000000
