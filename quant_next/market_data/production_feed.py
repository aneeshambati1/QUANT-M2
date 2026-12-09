"""Production-grade intraday feed adapter with reconnection and heartbeat.

Wraps any IntradayFeedAdapter implementation with:
- Automatic reconnection on disconnect/error (exponential backoff)
- Heartbeat monitoring (detects stale feeds)
- Tick rate limiting (prevents downstream overload)
- Structured logging of connection lifecycle events

This adapter does NOT implement its own data source. It decorates an
existing concrete adapter (e.g., NSERSSFeedAdapter) with production
reliability features.
"""

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Callable, Dict, List, Optional
import time
import logging

from quant_next.market_data.intraday_feed import (
    IntradayFeedAdapter, FeedStatus, FeedSnapshot, Tick,
)

logger = logging.getLogger(__name__)


class ProductionFeedAdapter(IntradayFeedAdapter):
    """Production wrapper adding reconnection, heartbeat, and rate limiting."""

    def __init__(self, inner: IntradayFeedAdapter,
                 max_reconnect_attempts: int = 10,
                 base_reconnect_delay_sec: float = 1.0,
                 max_reconnect_delay_sec: float = 60.0,
                 heartbeat_timeout_sec: float = 30.0,
                 max_ticks_per_second: int = 100):
        self._inner = inner
        self._max_attempts = max_reconnect_attempts
        self._base_delay = base_reconnect_delay_sec
        self._max_delay = max_reconnect_delay_sec
        self._heartbeat_timeout = heartbeat_timeout_sec
        self._max_tps = max_ticks_per_second
        self._status = FeedStatus.DISCONNECTED
        self._last_tick_time: Optional[datetime] = None
        self._tick_count_window = 0
        self._window_start = datetime.utcnow()
        self._reconnect_attempts = 0
        self._tick_callback: Optional[Callable[[Tick], None]] = None
        self._subscriptions: List[str] = []

    def connect(self) -> None:
        self._status = FeedStatus.CONNECTING
        self._reconnect_attempts = 0
        try:
            self._inner.connect()
            if self._subscriptions:
                self._inner.subscribe(self._subscriptions)
            self._status = FeedStatus.LIVE
            self._last_tick_time = datetime.utcnow()
            logger.info("ProductionFeed connected (inner=%s)", type(self._inner).__name__)
        except Exception as e:
            self._status = FeedStatus.ERROR
            logger.error("ProductionFeed connect failed: %s", e)
            self._attempt_reconnect()

    def disconnect(self) -> None:
        try:
            self._inner.disconnect()
        except Exception as e:
            logger.warning("Inner disconnect error: %s", e)
        self._status = FeedStatus.DISCONNECTED
        self._reconnect_attempts = 0
        logger.info("ProductionFeed disconnected")

    def subscribe(self, symbols: List[str]) -> None:
        self._subscriptions.extend(symbols)
        if self._status == FeedStatus.LIVE:
            try:
                self._inner.subscribe(symbols)
            except Exception as e:
                logger.error("Subscribe failed: %s", e)

    def unsubscribe(self, symbols: List[str]) -> None:
        self._subscriptions = [s for s in self._subscriptions if s not in symbols]
        if self._status == FeedStatus.LIVE:
            try:
                self._inner.unsubscribe(symbols)
            except Exception as e:
                logger.error("Unsubscribe failed: %s", e)

    def get_snapshot(self, symbol: str) -> Optional[FeedSnapshot]:
        return self._inner.get_snapshot(symbol)

    def get_all_snapshots(self) -> Dict[str, FeedSnapshot]:
        return self._inner.get_all_snapshots()

    @property
    def status(self) -> FeedStatus:
        return self._status

    @property
    def latency_ms(self) -> float:
        return self._inner.latency_ms

    def set_tick_callback(self, callback: Callable[[Tick], None]) -> None:
        self._tick_callback = callback
        def wrapped(tick: Tick):
            now = datetime.utcnow()
            elapsed = (now - self._window_start).total_seconds()
            if elapsed >= 1.0:
                self._tick_count_window = 0
                self._window_start = now
            self._tick_count_window += 1
            if self._tick_count_window > self._max_tps:
                logger.warning("Tick rate limit exceeded (%d/s); dropping", self._max_tps)
                return
            self._last_tick_time = now
            if self._tick_callback:
                self._tick_callback(tick)
        self._inner.set_tick_callback(wrapped)

    def check_heartbeat(self) -> bool:
        if self._status != FeedStatus.LIVE:
            return False
        if self._last_tick_time is None:
            return True
        elapsed = (datetime.utcnow() - self._last_tick_time).total_seconds()
        if elapsed > self._heartbeat_timeout:
            logger.warning("Heartbeat timeout: %.1fs since last tick", elapsed)
            self._status = FeedStatus.STALE
            self._attempt_reconnect()
            return False
        return True

    def _attempt_reconnect(self) -> None:
        while self._reconnect_attempts < self._max_attempts:
            delay = min(self._base_delay * (2 ** self._reconnect_attempts), self._max_delay)
            self._reconnect_attempts += 1
            logger.info("Reconnect attempt %d/%d in %.1fs",
                        self._reconnect_attempts, self._max_attempts, delay)
            time.sleep(delay)
            try:
                self._inner.disconnect()
            except Exception:
                pass
            try:
                self._inner.connect()
                if self._subscriptions:
                    self._inner.subscribe(self._subscriptions)
                self._status = FeedStatus.LIVE
                self._last_tick_time = datetime.utcnow()
                self._reconnect_attempts = 0
                logger.info("Reconnected successfully")
                return
            except Exception as e:
                logger.error("Reconnect attempt %d failed: %s", self._reconnect_attempts, e)
        self._status = FeedStatus.ERROR
        logger.error("All %d reconnect attempts exhausted", self._max_attempts)

    @property
    def reconnect_attempts(self) -> int:
        return self._reconnect_attempts
