"""Reliability and data-quality boundary for intraday feed adapters.

This wrapper does not make an unlicensed or low-grade source production-grade.
It rejects stale, future-dated, invalid, duplicate and out-of-order observations
before forwarding them to downstream consumers. It also adds bounded reconnects,
heartbeat checks and monotonic-clock tick rate limiting.
"""
from datetime import datetime, timezone
from decimal import Decimal
from typing import Callable, Dict, List, Optional
import logging
import time

from quant_next.market_data.intraday_feed import (
    IntradayFeedAdapter, FeedStatus, FeedSnapshot, Tick,
)

logger = logging.getLogger(__name__)


class ProductionFeedAdapter(IntradayFeedAdapter):
    """Guard an inner feed with freshness, ordering, rate and reconnect checks."""

    def __init__(
        self,
        inner: IntradayFeedAdapter,
        max_reconnect_attempts: int = 10,
        base_reconnect_delay_sec: float = 1.0,
        max_reconnect_delay_sec: float = 60.0,
        heartbeat_timeout_sec: float = 30.0,
        max_ticks_per_second: int = 100,
        max_tick_age_sec: float = 30.0,
        max_future_skew_sec: float = 2.0,
    ):
        if max_reconnect_attempts < 0:
            raise ValueError("max_reconnect_attempts cannot be negative")
        if base_reconnect_delay_sec < 0 or max_reconnect_delay_sec < 0:
            raise ValueError("reconnect delays cannot be negative")
        if heartbeat_timeout_sec <= 0 or max_tick_age_sec <= 0:
            raise ValueError("heartbeat and tick-age limits must be positive")
        if max_future_skew_sec < 0:
            raise ValueError("max_future_skew_sec cannot be negative")
        if max_ticks_per_second < 1:
            raise ValueError("max_ticks_per_second must be at least one")
        self._inner = inner
        self._max_attempts = max_reconnect_attempts
        self._base_delay = base_reconnect_delay_sec
        self._max_delay = max_reconnect_delay_sec
        self._heartbeat_timeout = heartbeat_timeout_sec
        self._max_tps = max_ticks_per_second
        self._max_tick_age = max_tick_age_sec
        self._max_future_skew = max_future_skew_sec
        self._status = FeedStatus.DISCONNECTED
        self._last_tick_time: Optional[datetime] = None
        self._last_tick_received_monotonic: Optional[float] = None
        self._connected_monotonic: Optional[float] = None
        self._last_event_time_by_symbol: Dict[str, datetime] = {}
        self._last_sequence_by_symbol: Dict[str, int] = {}
        self._tick_count_window = 0
        self._window_start = time.monotonic()
        self._reconnect_attempts = 0
        self._tick_callback: Optional[Callable[[Tick], None]] = None
        self._subscriptions: List[str] = []

    @staticmethod
    def _utc(value: datetime) -> Optional[datetime]:
        if value.tzinfo is None or value.utcoffset() is None:
            return None
        return value.astimezone(timezone.utc)

    @staticmethod
    def _finite_positive(value: Decimal) -> bool:
        return isinstance(value, Decimal) and value.is_finite() and value > 0

    def _is_fresh(self, timestamp: datetime) -> bool:
        event_time = self._utc(timestamp)
        if event_time is None:
            return False
        age = (datetime.now(timezone.utc) - event_time).total_seconds()
        return -self._max_future_skew <= age <= self._max_tick_age

    def _valid_snapshot(self, snapshot: FeedSnapshot) -> bool:
        if not isinstance(snapshot, FeedSnapshot):
            return False
        if snapshot.status is not FeedStatus.LIVE:
            return False
        if not self._is_fresh(snapshot.as_of):
            return False
        if not self._finite_positive(snapshot.last_price):
            return False
        if (
            isinstance(snapshot.volume, bool)
            or not isinstance(snapshot.volume, int)
            or snapshot.volume < 0
            or not isinstance(snapshot.turnover, Decimal)
            or not snapshot.turnover.is_finite()
            or snapshot.turnover < 0
        ):
            return False
        if snapshot.bid is not None and not self._finite_positive(snapshot.bid):
            return False
        if snapshot.ask is not None and not self._finite_positive(snapshot.ask):
            return False
        if snapshot.bid is not None and snapshot.ask is not None and snapshot.bid > snapshot.ask:
            return False
        return True

    def connect(self) -> None:
        self._status = FeedStatus.CONNECTING
        self._reconnect_attempts = 0
        try:
            self._inner.connect()
            if self._inner.status is not FeedStatus.LIVE:
                raise RuntimeError("inner feed did not reach LIVE status")
            if self._subscriptions:
                self._inner.subscribe(list(self._subscriptions))
            self._mark_connected()
            logger.info("ProductionFeed connected (inner=%s)", type(self._inner).__name__)
        except Exception as exc:
            self._status = FeedStatus.ERROR
            logger.error("ProductionFeed connect failed (%s)", type(exc).__name__)
            self._attempt_reconnect()

    def _mark_connected(self) -> None:
        self._status = FeedStatus.LIVE
        self._connected_monotonic = time.monotonic()
        self._last_tick_received_monotonic = None
        self._last_tick_time = None
        self._last_event_time_by_symbol.clear()
        self._last_sequence_by_symbol.clear()

    def disconnect(self) -> None:
        try:
            self._inner.disconnect()
        except Exception as exc:
            logger.warning("Inner disconnect failed (%s)", type(exc).__name__)
        self._status = FeedStatus.DISCONNECTED
        self._connected_monotonic = None
        self._last_tick_received_monotonic = None
        self._last_tick_time = None
        self._reconnect_attempts = 0
        logger.info("ProductionFeed disconnected")

    def subscribe(self, symbols: List[str]) -> None:
        cleaned = [symbol.strip() for symbol in symbols if isinstance(symbol, str) and symbol.strip()]
        new_symbols = [symbol for symbol in dict.fromkeys(cleaned) if symbol not in self._subscriptions]
        if not new_symbols:
            return
        self._subscriptions.extend(new_symbols)
        if self._status == FeedStatus.LIVE:
            try:
                self._inner.subscribe(new_symbols)
            except Exception as exc:
                self._status = FeedStatus.ERROR
                logger.error("ProductionFeed subscribe failed (%s)", type(exc).__name__)
                raise

    def unsubscribe(self, symbols: List[str]) -> None:
        removed = set(symbols)
        self._subscriptions = [symbol for symbol in self._subscriptions if symbol not in removed]
        for symbol in removed:
            self._last_event_time_by_symbol.pop(symbol, None)
            self._last_sequence_by_symbol.pop(symbol, None)
        if self._status == FeedStatus.LIVE:
            try:
                self._inner.unsubscribe(list(removed))
            except Exception as exc:
                self._status = FeedStatus.ERROR
                logger.error("ProductionFeed unsubscribe failed (%s)", type(exc).__name__)
                raise

    def get_snapshot(self, symbol: str) -> Optional[FeedSnapshot]:
        if symbol not in self._subscriptions:
            return None
        snapshot = self._inner.get_snapshot(symbol)
        if snapshot is None or not self._valid_snapshot(snapshot):
            return None
        return snapshot

    def get_all_snapshots(self) -> Dict[str, FeedSnapshot]:
        return {
            symbol: snapshot
            for symbol, snapshot in self._inner.get_all_snapshots().items()
            if symbol in self._subscriptions and self._valid_snapshot(snapshot)
        }

    @property
    def status(self) -> FeedStatus:
        return self._status

    @property
    def latency_ms(self) -> float:
        return self._inner.latency_ms

    def _accept_tick(self, tick: Tick) -> bool:
        if (
            not isinstance(tick, Tick)
            or not isinstance(tick.symbol, str)
            or tick.symbol not in self._subscriptions
            or not isinstance(tick.timestamp, datetime)
        ):
            return False
        event_time = self._utc(tick.timestamp)
        if event_time is None or not self._is_fresh(tick.timestamp):
            logger.warning("Rejecting stale, future-dated, or timezone-naive tick")
            return False
        if not self._finite_positive(tick.last_price):
            logger.warning("Rejecting non-positive or non-finite tick price")
            return False
        if isinstance(tick.volume, bool) or not isinstance(tick.volume, int) or tick.volume < 0:
            return False
        if not isinstance(tick.turnover, Decimal) or not tick.turnover.is_finite() or tick.turnover < 0:
            return False
        if tick.bid is not None and not self._finite_positive(tick.bid):
            return False
        if tick.ask is not None and not self._finite_positive(tick.ask):
            return False
        if tick.bid is not None and tick.ask is not None and tick.bid > tick.ask:
            return False
        previous_time = self._last_event_time_by_symbol.get(tick.symbol)
        previous_sequence = self._last_sequence_by_symbol.get(tick.symbol)
        if previous_time is not None:
            if event_time < previous_time:
                logger.warning("Rejecting out-of-order tick for %s", tick.symbol)
                return False
            if event_time == previous_time and tick.sequence_number is None:
                logger.warning("Rejecting duplicate timestamp tick for %s", tick.symbol)
                return False
        if tick.sequence_number is not None:
            if (
                isinstance(tick.sequence_number, bool)
                or not isinstance(tick.sequence_number, int)
                or tick.sequence_number < 0
            ):
                return False
            if previous_sequence is not None and tick.sequence_number <= previous_sequence:
                logger.warning("Rejecting non-increasing sequence for %s", tick.symbol)
                return False

        now = time.monotonic()
        elapsed = now - self._window_start
        if elapsed >= 1.0:
            self._tick_count_window = 0
            self._window_start = now
        if self._tick_count_window >= self._max_tps:
            logger.warning("Tick rate limit exceeded (%d/s); dropping", self._max_tps)
            return False
        self._tick_count_window += 1
        self._last_event_time_by_symbol[tick.symbol] = event_time
        if tick.sequence_number is not None:
            self._last_sequence_by_symbol[tick.symbol] = tick.sequence_number
        self._last_tick_time = datetime.now(timezone.utc)
        self._last_tick_received_monotonic = now
        return True

    def set_tick_callback(self, callback: Callable[[Tick], None]) -> None:
        self._tick_callback = callback

        def wrapped(tick: Tick):
            if self._accept_tick(tick) and self._tick_callback:
                self._tick_callback(tick)

        self._inner.set_tick_callback(wrapped)

    def check_heartbeat(self) -> bool:
        if self._status != FeedStatus.LIVE:
            return False
        reference = self._last_tick_received_monotonic
        if reference is None:
            reference = self._connected_monotonic
        if reference is None:
            self._status = FeedStatus.ERROR
            return False
        elapsed = time.monotonic() - reference
        if elapsed > self._heartbeat_timeout:
            logger.warning("Feed heartbeat timeout: %.1fs", elapsed)
            self._status = FeedStatus.STALE
            self._attempt_reconnect()
            return False
        return True

    def _attempt_reconnect(self) -> None:
        self._status = FeedStatus.CONNECTING
        while self._reconnect_attempts < self._max_attempts:
            delay = min(self._base_delay * (2 ** self._reconnect_attempts), self._max_delay)
            self._reconnect_attempts += 1
            logger.info(
                "Reconnect attempt %d/%d in %.1fs",
                self._reconnect_attempts, self._max_attempts, delay,
            )
            if delay:
                time.sleep(delay)
            try:
                self._inner.disconnect()
            except Exception:
                pass
            try:
                self._inner.connect()
                if self._inner.status is not FeedStatus.LIVE:
                    raise RuntimeError("inner feed did not reach LIVE status")
                if self._subscriptions:
                    self._inner.subscribe(list(self._subscriptions))
                self._mark_connected()
                self._reconnect_attempts = 0
                logger.info("ProductionFeed reconnected")
                return
            except Exception as exc:
                self._status = FeedStatus.CONNECTING
                logger.error(
                    "Reconnect attempt %d failed (%s)",
                    self._reconnect_attempts, type(exc).__name__,
                )
        self._status = FeedStatus.ERROR
        logger.error("All %d reconnect attempts exhausted", self._max_attempts)

    @property
    def reconnect_attempts(self) -> int:
        return self._reconnect_attempts
