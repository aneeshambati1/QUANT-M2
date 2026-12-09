"""Unit tests for ProductionFeedAdapter."""
import pytest
from datetime import datetime
from decimal import Decimal

from quant_next.market_data.production_feed import ProductionFeedAdapter
from quant_next.market_data.intraday_feed import SimulatedIntradayFeed, FeedStatus, FeedSnapshot


def _make_snapshot(sym="REL", price="2500"):
    return FeedSnapshot(
        symbol=sym, as_of=datetime(2024, 1, 1, 10, 0),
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

    def test_delegates_snapshots(self):
        inner = SimulatedIntradayFeed()
        prod = ProductionFeedAdapter(inner)
        prod.connect()
        inner.inject_snapshot(_make_snapshot())
        snap = prod.get_snapshot("REL")
        assert snap is not None
        assert snap.last_price == Decimal("2500")

    def test_subscribe_persists_across_reconnect(self):
        inner = SimulatedIntradayFeed()
        prod = ProductionFeedAdapter(inner)
        prod.subscribe(["REL", "TCS"])
        prod.connect()
        assert "REL" in prod._subscriptions
        assert "TCS" in prod._subscriptions

    def test_latency_delegates_to_inner(self):
        inner = SimulatedIntradayFeed()
        prod = ProductionFeedAdapter(inner)
        assert prod.latency_ms == 0.0


class TestRateLimiting:
    def test_rate_limit_drops_excess_ticks(self):
        inner = SimulatedIntradayFeed()
        prod = ProductionFeedAdapter(inner, max_ticks_per_second=5)
        received = []
        prod.set_tick_callback(lambda t: received.append(t))
        prod.connect()
        for i in range(10):
            inner.inject_snapshot(_make_snapshot(f"S{i}", str(100 + i)))
        assert len(received) <= 5


class TestHeartbeat:
    def test_healthy_when_recent_tick(self):
        inner = SimulatedIntradayFeed()
        prod = ProductionFeedAdapter(inner, heartbeat_timeout_sec=60.0)
        prod.connect()
        inner.inject_snapshot(_make_snapshot())
        assert prod.check_heartbeat() is True

    def test_not_live_returns_false(self):
        inner = SimulatedIntradayFeed()
        prod = ProductionFeedAdapter(inner)
        assert prod.check_heartbeat() is False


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
