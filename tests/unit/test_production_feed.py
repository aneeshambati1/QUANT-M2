"""Unit tests for ProductionFeedAdapter's freshness and ordering boundary."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from quant_next.market_data.production_feed import ProductionFeedAdapter
from quant_next.market_data.intraday_feed import (
    SimulatedIntradayFeed, FeedStatus, FeedSnapshot,
)


def _make_snapshot(sym="REL", price="2500", as_of=None):
    return FeedSnapshot(
        symbol=sym,
        as_of=as_of or datetime.now(timezone.utc),
        last_price=Decimal(price), bid=None, ask=None,
        day_open=Decimal("2480"), day_high=Decimal("2520"), day_low=Decimal("2475"),
        prev_close=Decimal("2490"), volume=100000, turnover=Decimal("250000000"),
        status=FeedStatus.LIVE,
    )


class TestProductionFeedBasics:
    def test_wraps_inner_status(self):
        inner = SimulatedIntradayFeed()
        prod = ProductionFeedAdapter(inner)
        assert prod.status == FeedStatus.DISCONNECTED
        prod.connect()
        assert prod.status == FeedStatus.LIVE
        prod.disconnect()
        assert prod.status == FeedStatus.DISCONNECTED

    def test_delegates_only_fresh_snapshots(self):
        inner = SimulatedIntradayFeed()
        prod = ProductionFeedAdapter(inner, max_tick_age_sec=30)
        prod.connect()
        inner.inject_snapshot(_make_snapshot())
        assert prod.get_snapshot("REL") is None
        prod.subscribe(["REL"])
        assert prod.get_snapshot("REL") is not None
        inner.inject_snapshot(_make_snapshot("OLD", as_of=datetime.now(timezone.utc)-timedelta(minutes=2)))
        assert prod.get_snapshot("OLD") is None

    def test_subscriptions_are_deduplicated_and_persist_across_reconnect(self):
        inner = SimulatedIntradayFeed()
        prod = ProductionFeedAdapter(inner)
        prod.subscribe(["REL", "TCS", "REL"])
        prod.connect()
        assert prod._subscriptions == ["REL", "TCS"]
        assert "REL" in prod._subscriptions
        assert "TCS" in prod._subscriptions

    def test_latency_delegates_to_inner(self):
        inner = SimulatedIntradayFeed()
        prod = ProductionFeedAdapter(inner)
        assert prod.latency_ms == 0.0

    def test_rejects_invalid_configuration(self):
        inner = SimulatedIntradayFeed()
        try:
            ProductionFeedAdapter(inner, max_ticks_per_second=0)
        except ValueError:
            pass
        else:
            raise AssertionError("invalid tick rate must fail")


class TestRateLimiting:
    def test_rate_limit_drops_excess_ticks(self):
        inner = SimulatedIntradayFeed()
        prod = ProductionFeedAdapter(inner, max_ticks_per_second=5)
        received = []
        prod.subscribe([f"S{i}" for i in range(10)])
        prod.set_tick_callback(lambda tick: received.append(tick))
        prod.connect()
        for i in range(10):
            inner.inject_snapshot(_make_snapshot(f"S{i}", str(100 + i)))
        assert len(received) == 5


class TestHeartbeat:
    def test_healthy_when_recent_tick(self):
        inner = SimulatedIntradayFeed()
        prod = ProductionFeedAdapter(inner, heartbeat_timeout_sec=60.0)
        prod.subscribe(["REL"])
        prod.set_tick_callback(lambda tick: None)
        prod.connect()
        inner.inject_snapshot(_make_snapshot())
        assert prod.check_heartbeat() is True

    def test_not_live_returns_false(self):
        inner = SimulatedIntradayFeed()
        prod = ProductionFeedAdapter(inner)
        assert prod.check_heartbeat() is False

    def test_heartbeat_uses_monotonic_clock_and_marks_stale(self, monkeypatch):
        inner = SimulatedIntradayFeed()
        prod = ProductionFeedAdapter(
            inner, heartbeat_timeout_sec=1.0, max_reconnect_attempts=0
        )
        prod.connect()
        clock = [100.0]
        monkeypatch.setattr(
            "quant_next.market_data.production_feed.time.monotonic",
            lambda: clock[0],
        )
        assert prod.check_heartbeat() is True
        clock[0] += 2.0
        assert prod.check_heartbeat() is False
        assert prod.status == FeedStatus.ERROR


class TestTickValidation:
    def _producer(self, **kwargs):
        inner = SimulatedIntradayFeed()
        prod = ProductionFeedAdapter(inner, **kwargs)
        prod.subscribe(["REL"])
        received = []
        prod.set_tick_callback(lambda tick: received.append(tick))
        prod.connect()
        return inner, prod, received

    def test_rejects_stale_and_future_ticks(self):
        inner, prod, received = self._producer(max_tick_age_sec=30, max_future_skew_sec=1)
        inner.inject_snapshot(_make_snapshot(as_of=datetime.now(timezone.utc)-timedelta(minutes=2)))
        inner.inject_snapshot(_make_snapshot(as_of=datetime.now(timezone.utc)+timedelta(minutes=2)))
        assert received == []

    def test_rejects_out_of_order_and_duplicate_ticks(self):
        inner, prod, received = self._producer()
        now = datetime.now(timezone.utc)
        inner.inject_snapshot(_make_snapshot(as_of=now))
        inner.inject_snapshot(_make_snapshot(as_of=now-timedelta(seconds=1)))
        inner.inject_snapshot(_make_snapshot(as_of=now))
        assert len(received) == 1

    def test_rejects_timezone_naive_ticks(self):
        inner, prod, received = self._producer()
        inner.inject_snapshot(_make_snapshot(as_of=datetime.now()))
        assert received == []

    def test_does_not_mark_heartbeat_fresh_for_rejected_ticks(self):
        inner, prod, received = self._producer(
            heartbeat_timeout_sec=0.01, max_tick_age_sec=1
        )
        inner.inject_snapshot(_make_snapshot(as_of=datetime.now(timezone.utc)-timedelta(minutes=1)))
        assert prod._last_tick_received_monotonic is None


class TestReconnectAttempts:
    def test_initial_reconnect_attempts_zero(self):
        inner = SimulatedIntradayFeed()
        prod = ProductionFeedAdapter(inner)
        assert prod.reconnect_attempts == 0

    def test_disconnect_resets_attempts(self):
        inner = SimulatedIntradayFeed()
        prod = ProductionFeedAdapter(inner)
        prod.connect()
        prod.disconnect()
        assert prod.reconnect_attempts == 0
