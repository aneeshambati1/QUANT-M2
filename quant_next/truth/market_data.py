"""Market data storage with provider abstraction."""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable
from uuid import UUID, uuid5, NAMESPACE_URL
import logging

from quant_next.core.types import MarketDataPoint, PITTimestamp
from quant_next.core.exceptions import DataQualityError
from quant_next.truth.bi_temporal import BiTemporalStore, BiTemporalRecord

logger = logging.getLogger(__name__)


@runtime_checkable
class MarketDataProvider(Protocol):
    """Protocol for market data providers."""
    
    def get_daily_bars(self, security_id: UUID, 
                      start_date: date, end_date: date) -> List[MarketDataPoint]:
        ...
    
    def get_intraday_bars(self, security_id: UUID,
                         date: date, interval_minutes: int = 5) -> List[MarketDataPoint]:
        ...


class MarketDataStore:
    """Market data storage with point-in-time integrity."""
    
    RECORD_TYPE_DAILY = "market_data_daily"
    RECORD_TYPE_INTRADAY = "market_data_intraday"
    
    def __init__(self, store: Optional[BiTemporalStore] = None):
        self.store = store or BiTemporalStore()
        self._providers: Dict[str, MarketDataProvider] = {}
    
    def register_provider(self, name: str, provider: MarketDataProvider) -> None:
        """Register a market data provider."""
        self._providers[name] = provider
        logger.info(f"Registered market data provider: {name}")
    
    def ingest_daily_bars(self, security_id: UUID, bars: List[MarketDataPoint],
                         source: str) -> int:
        """Ingest daily OHLCV bars.

        Record identity is a deterministic UUID5 of (security_id, event_time).
        Re-ingesting the same bar therefore yields the same record_id, preserving
        idempotency without relying on Python's salted, unbounded ``hash()``.
        """
        count = 0
        for bar in bars:
            if bar.security_id != security_id:
                raise DataQualityError(
                    f"Bar security_id {bar.security_id} doesn't match {security_id}"
                )
            
            record = BiTemporalRecord(
                record_id=uuid5(
                    NAMESPACE_URL, f"{security_id}|{bar.timestamp.event_time.isoformat()}"
                ),
                entity_id=str(security_id),
                record_type=self.RECORD_TYPE_DAILY,
                valid_from=bar.timestamp.event_time,
                valid_to=None,
                observed_at=bar.timestamp.ingestion_time or datetime.utcnow(),
                data=bar,
                source=source,
                revision=1
            )
            
            self.store.add_record(record)
            count += 1
        
        logger.info(f"Ingested {count} daily bars for {security_id}")
        return count
    
    def get_daily_bars(self, security_id: UUID,
                      start_date: date, end_date: date,
                      as_of: Optional[date] = None) -> List[MarketDataPoint]:
        """Get daily bars for a date range."""
        if as_of is None:
            as_of = end_date
        
        query_dt = datetime.combine(as_of, datetime.max.time())
        start_dt = datetime.combine(start_date, datetime.min.time())
        end_dt = datetime.combine(end_date, datetime.max.time())
        
        records = self.store.query_range(
            str(security_id), self.RECORD_TYPE_DAILY, start_dt, end_dt
        )
        
        bars = []
        for record in records:
            if record.valid_from <= query_dt:
                bars.append(record.data)
        
        bars.sort(key=lambda b: b.timestamp.event_time)
        return bars
    
    def get_latest_bar(self, security_id: UUID, 
                      as_of: date) -> Optional[MarketDataPoint]:
        """Get the latest available bar at a point in time."""
        query_dt = datetime.combine(as_of, datetime.max.time())
        record = self.store.query_at(str(security_id), self.RECORD_TYPE_DAILY, query_dt)
        
        if record:
            return record.data
        return None
    
    def validate_data_quality(self, security_id: UUID,
                            start_date: date, end_date: date) -> Dict[str, Any]:
        """Validate data quality for a security over a date range.

        Continuity checks (missing days, gaps) require at least two bars.
        Internal-consistency checks (OHLC ordering) apply to EVERY bar,
        including a single-bar series, and are never short-circuited.
        ``is_valid`` is always present in the returned report.
        """
        bars = self.get_daily_bars(security_id, start_date, end_date)
        
        report: Dict[str, Any] = {
            'security_id': str(security_id),
            'start_date': start_date.isoformat(),
            'end_date': end_date.isoformat(),
            'total_bars': len(bars),
            'issues': []
        }
        
        if len(bars) == 0:
            report['issues'].append("No data")
            report['is_valid'] = False
            return report
        
        if len(bars) < 2:
            # A single bar cannot be checked for continuity, but it can still be
            # internally inconsistent.  Do NOT short-circuit OHLC validation.
            report['issues'].append("Insufficient data points")
        
        if len(bars) >= 2:
            expected_days = (end_date - start_date).days + 1
            if len(bars) < expected_days * 0.9:
                report['issues'].append(
                    f"Missing data: {len(bars)} bars vs {expected_days} expected days"
                )
        
        max_gap_pct = Decimal('0.20')
        for i in range(1, len(bars)):
            prev_close = bars[i-1].close
            curr_open = bars[i].open
            
            if prev_close > 0:
                gap_pct = abs(curr_open - prev_close) / prev_close
                if gap_pct > max_gap_pct:
                    report['issues'].append(
                        f"Large gap on {bars[i].timestamp.event_time.date()}: "
                        f"{gap_pct:.1%}"
                    )
        
        for bar in bars:
            if bar.high < bar.low:
                report['issues'].append(
                    f"Invalid OHLC on {bar.timestamp.event_time.date()}: high < low"
                )
            if bar.open < bar.low or bar.open > bar.high:
                report['issues'].append(
                    f"Invalid open on {bar.timestamp.event_time.date()}"
                )
            if bar.close < bar.low or bar.close > bar.high:
                report['issues'].append(
                    f"Invalid close on {bar.timestamp.event_time.date()}"
                )
        
        report['is_valid'] = len(report['issues']) == 0
        return report
