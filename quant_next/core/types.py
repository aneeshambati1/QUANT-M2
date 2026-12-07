"""Core data types for QUANT-NEXT."""

from dataclasses import dataclass, field
from datetime import datetime, date
from decimal import Decimal
from typing import Optional, Dict, Any
from uuid import UUID, uuid4
import json

@dataclass(frozen=True)
class Security:
    """Immutable security identifier with point-in-time validity.
    
    Attributes:
        id: Unique identifier for this security version
        symbol: Exchange symbol (e.g., 'RELIANCE')
        isin: International Securities Identification Number
        exchange: Exchange code ('NSE', 'BSE')
        security_type: Type of security
        listing_date: Date security was listed
        delisting_date: Date security was delisted (None if active)
        lot_size: Minimum trading lot size
        tick_size: Minimum price increment
    """
    id: UUID
    symbol: str
    isin: Optional[str]
    exchange: str
    security_type: str
    listing_date: date
    delisting_date: Optional[date] = None
    lot_size: int = 1
    tick_size: Decimal = Decimal('0.05')
    
    def is_active_on(self, check_date: date) -> bool:
        """Check if security was actively listed on given date."""
        if self.delisting_date and check_date > self.delisting_date:
            return False
        return check_date >= self.listing_date
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            'id': str(self.id),
            'symbol': self.symbol,
            'isin': self.isin,
            'exchange': self.exchange,
            'security_type': self.security_type,
            'listing_date': self.listing_date.isoformat(),
            'delisting_date': self.delisting_date.isoformat() if self.delisting_date else None,
            'lot_size': self.lot_size,
            'tick_size': str(self.tick_size)
        }
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'Security':
        """Create from dictionary."""
        return cls(
            id=UUID(data['id']),
            symbol=data['symbol'],
            isin=data['isin'],
            exchange=data['exchange'],
            security_type=data['security_type'],
            listing_date=date.fromisoformat(data['listing_date']),
            delisting_date=date.fromisoformat(data['delisting_date']) if data['delisting_date'] else None,
            lot_size=data['lot_size'],
            tick_size=Decimal(data['tick_size'])
        )

@dataclass(frozen=True)
class PITTimestamp:
    """Point-in-time timestamp with multiple temporal dimensions.
    
    This is critical for preventing look-ahead bias. Every piece of data
    must track when it actually occurred vs. when it became known.
    
    Attributes:
        event_time: When the event actually occurred
        publication_time: When information became publicly available
        ingestion_time: When QUANT recorded it
    """
    event_time: datetime
    publication_time: Optional[datetime] = None
    ingestion_time: Optional[datetime] = None
    
    @classmethod
    def from_event(cls, event_time: datetime) -> 'PITTimestamp':
        """Create PIT timestamp for immediately available data."""
        now = datetime.utcnow()
        return cls(
            event_time=event_time,
            publication_time=event_time,
            ingestion_time=now
        )
    
    @classmethod
    def from_delayed_publication(cls, event_time: datetime, 
                                publication_time: datetime) -> 'PITTimestamp':
        """Create PIT timestamp for delayed publication data."""
        return cls(
            event_time=event_time,
            publication_time=publication_time,
            ingestion_time=datetime.utcnow()
        )
    
    def is_available_at(self, query_time: datetime) -> bool:
        """Check if this data would have been available at query time."""
        if not self.publication_time:
            return False
        return self.publication_time <= query_time
    
    def to_dict(self) -> Dict[str, str]:
        """Convert to dictionary for serialization."""
        return {
            'event_time': self.event_time.isoformat(),
            'publication_time': self.publication_time.isoformat() if self.publication_time else None,
            'ingestion_time': self.ingestion_time.isoformat() if self.ingestion_time else None
        }
    
    @classmethod
    def from_dict(cls, data: Dict[str, Optional[str]]) -> 'PITTimestamp':
        """Create from dictionary."""
        return cls(
            event_time=datetime.fromisoformat(data['event_time']),
            publication_time=datetime.fromisoformat(data['publication_time']) if data['publication_time'] else None,
            ingestion_time=datetime.fromisoformat(data['ingestion_time']) if data['ingestion_time'] else None
        )

@dataclass
class MarketDataPoint:
    """Single point of market data with full provenance.
    
    Attributes:
        security_id: Reference to security
        timestamp: Point-in-time timestamp
        open: Opening price
        high: Highest price
        low: Lowest price
        close: Closing price
        volume: Trading volume
        turnover: Trading turnover in currency
        source: Data source identifier
        is_adjusted: Whether prices are adjusted for corporate actions
    """
    security_id: UUID
    timestamp: PITTimestamp
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    turnover: Decimal
    source: str
    is_adjusted: bool = False
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            'security_id': str(self.security_id),
            'timestamp': self.timestamp.to_dict(),
            'open': str(self.open),
            'high': str(self.high),
            'low': str(self.low),
            'close': str(self.close),
            'volume': self.volume,
            'turnover': str(self.turnover),
            'source': self.source,
            'is_adjusted': self.is_adjusted
        }
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'MarketDataPoint':
        """Create from dictionary."""
        return cls(
            security_id=UUID(data['security_id']),
            timestamp=PITTimestamp.from_dict(data['timestamp']),
            open=Decimal(data['open']),
            high=Decimal(data['high']),
            low=Decimal(data['low']),
            close=Decimal(data['close']),
            volume=data['volume'],
            turnover=Decimal(data['turnover']),
            source=data['source'],
            is_adjusted=data['is_adjusted']
        )

@dataclass(frozen=True)
class Position:
    """Current position in a security.
    
    Attributes:
        security_id: Reference to security
        quantity: Current quantity held
        average_cost: Average cost per unit
        timestamp: Point-in-time timestamp
    """
    security_id: UUID
    quantity: Decimal
    average_cost: Decimal
    timestamp: PITTimestamp
    
    @property
    def cost_basis(self) -> Decimal:
        """Total cost basis of position."""
        return self.quantity * self.average_cost
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            'security_id': str(self.security_id),
            'quantity': str(self.quantity),
            'average_cost': str(self.average_cost),
            'timestamp': self.timestamp.to_dict()
        }

@dataclass(frozen=True)
class Fill:
    """Record of an order fill.
    
    Attributes:
        fill_id: Unique fill identifier
        order_id: Reference to originating order
        security_id: Reference to security
        side: Buy or sell
        quantity: Fill quantity
        price: Fill price
        timestamp: Point-in-time timestamp
        fees: Total fees charged
    """
    fill_id: UUID
    order_id: UUID
    security_id: UUID
    side: str  # 'buy' or 'sell'
    quantity: Decimal
    price: Decimal
    timestamp: PITTimestamp
    fees: Decimal = Decimal('0')
    
    @property
    def notional(self) -> Decimal:
        """Notional value of fill."""
        return self.quantity * self.price
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            'fill_id': str(self.fill_id),
            'order_id': str(self.order_id),
            'security_id': str(self.security_id),
            'side': self.side,
            'quantity': str(self.quantity),
            'price': str(self.price),
            'timestamp': self.timestamp.to_dict(),
            'fees': str(self.fees)
        }
