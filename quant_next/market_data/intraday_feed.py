"""Abstract intraday market data feed adapter.

Defines the interface for real-time and delayed market data feeds.
Concrete implementations connect to specific exchange/vendor APIs
(NSE RSS, BSE WebSocket, TrueData, Global Datafeeds, etc.).

This module provides the INTERFACE ONLY. No vendor-specific code lives
here. Each concrete adapter must implement all abstract methods and
handle its own authentication, reconnection, and error recovery.

All prices received through this interface MUST be validated against
PIT truth before entering any trading logic. Stale or out-of-order
ticks are rejected, never silently accepted.
"""

from abc import ABC, abstractmethod
from datetime import datetime
from decimal import Decimal
from typing import Callable, Dict, List, Optional
from dataclasses import dataclass
from enum import Enum
import logging

logger = logging.getLogger(__name__)


class FeedStatus(Enum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    LIVE = "live"
    STALE = "stale"
    ERROR = "error"


@dataclass(frozen=True)
class Tick:
    """One market data tick."""
    symbol: str
    timestamp: datetime
    last_price: Decimal
    bid: Optional[Decimal]
    ask: Optional[Decimal]
    volume: int
    turnover: Decimal
    sequence_number: Optional[int] = None


@dataclass(frozen=True)
class FeedSnapshot:
    """Point-in-time snapshot of one security's market state."""
    symbol: str
    as_of: datetime
    last_price: Decimal
    bid: Optional[Decimal]
    ask: Optional[Decimal]
    day_open: Decimal
    day_high: Decimal
    day_low: Decimal
    prev_close: Decimal
    volume: int
    turnover: Decimal
    status: FeedStatus


class IntradayFeedAdapter(ABC):
    """Abstract base for intraday market data feeds.

    Concrete adapters MUST implement all abstract methods.
    The orchestrator/paper trading engine consumes ticks via callbacks,
    never by polling.
    """

    @abstractmethod
    def connect(self) -> None:
        """Establish connection to the data source."""
        ...

    @abstractmethod
    def disconnect(self) -> None:
        """Gracefully close the connection."""
        ...

    @abstractmethod
    def subscribe(self, symbols: List[str]) -> None:
        """Subscribe to real-time updates for given symbols."""
        ...

    @abstractmethod
    def unsubscribe(self, symbols: List[str]) -> None:
        """Unsubscribe from updates for given symbols."""
        ...

    @abstractmethod
    def get_snapshot(self, symbol: str) -> Optional[FeedSnapshot]:
        """Get current snapshot for one symbol. Returns None if unavailable."""
        ...

    @abstractmethod
    def get_all_snapshots(self) -> Dict[str, FeedSnapshot]:
        """Get snapshots for all subscribed symbols."""
        ...

    @property
    @abstractmethod
    def status(self) -> FeedStatus:
        """Current connection status."""
        ...

    @property
    @abstractmethod
    def latency_ms(self) -> float:
        """Estimated feed latency in milliseconds."""
        ...

    def set_tick_callback(self, callback: Callable[[Tick], None]) -> None:
        """Register a callback invoked on each incoming tick.

        Default implementation stores the callback. Concrete adapters
        call this callback from their receive loop.
        """
        self._tick_callback = callback

    def _emit_tick(self, tick: Tick) -> None:
        """Internal: emit a validated tick to the registered callback."""
        if hasattr(self, '_tick_callback') and self._tick_callback:
            try:
                self._tick_callback(tick)
            except Exception as e:
                logger.error("Tick callback error for %s: %s", tick.symbol, e)


class SimulatedIntradayFeed(IntradayFeedAdapter):
    """Simulated intraday feed for testing and paper trading.

    Generates synthetic ticks from daily OHLCV data using a simple
    interpolation model. NOT suitable for production use.
    """

    def __init__(self):
        self._status = FeedStatus.DISCONNECTED
        self._subscriptions: set = set()
        self._snapshots: Dict[str, FeedSnapshot] = {}
        self._latency = 0.0
        self._tick_callback: Optional[Callable] = None

    def connect(self) -> None:
        self._status = FeedStatus.LIVE
        logger.info("SimulatedIntradayFeed connected")

    def disconnect(self) -> None:
        self._status = FeedStatus.DISCONNECTED
        logger.info("SimulatedIntradayFeed disconnected")

    def subscribe(self, symbols: List[str]) -> None:
        self._subscriptions.update(symbols)

    def unsubscribe(self, symbols: List[str]) -> None:
        self._subscriptions -= set(symbols)

    def get_snapshot(self, symbol: str) -> Optional[FeedSnapshot]:
        return self._snapshots.get(symbol)

    def get_all_snapshots(self) -> Dict[str, FeedSnapshot]:
        return dict(self._snapshots)

    @property
    def status(self) -> FeedStatus:
        return self._status

    @property
    def latency_ms(self) -> float:
        return self._latency

    def inject_snapshot(self, snapshot: FeedSnapshot) -> None:
        """Test helper: inject a snapshot and emit a corresponding tick."""
        self._snapshots[snapshot.symbol] = snapshot
        tick = Tick(
            symbol=snapshot.symbol, timestamp=snapshot.as_of,
            last_price=snapshot.last_price, bid=snapshot.bid,
            ask=snapshot.ask, volume=snapshot.volume,
            turnover=snapshot.turnover,
        )
        self._emit_tick(tick)
