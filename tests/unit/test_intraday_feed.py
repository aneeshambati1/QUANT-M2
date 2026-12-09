"""Unit tests for IntradayFeedAdapter interface and SimulatedIntradayFeed."""
import pytest
from datetime import datetime
from decimal import Decimal

from quant_next.market_data.intraday_feed import (
    IntradayFeedAdapter, SimulatedIntradayFeed, FeedStatus, FeedSnapshot, Tick,
)


class TestSimulatedFeed:
    def test_connect_disconnect(self):
        feed = SimulatedIntradayFeed()
        assert feed.status == FeedStatus.DISCONNECTED
        feed.connect()
        assert feed.status == FeedStatus.LIVE
        feed.disconnect()
        assert feed.status == FeedStatus.DISCONNECTED

    def test_subscribe_unsubscribe(self):
        feed = SimulatedIntradayFeed()
        feed.subscribe(["RELIANCE", "TCS"])
        feed.unsubscribe(["TCS"])
        # Internal state check via snapshot (empty since no injection)
        assert feed.get_snapshot("TCS") is None

    def test_inject_and_retrieve_snapshot(self):
        feed = SimulatedIntradayFeed()
        snap = FeedSnapshot(
            symbol="RELIANCE", as_of=datetime(2024, 1, 1, 10, 0),
            last_price=Decimal("2500"), bid=Decimal("2499"), ask=Decimal("2501"),
            day_open=Decimal("2480"), day_high=Decimal("2520"), day_low=Decimal("2475"),
            prev_close=Decimal("2490"), volume=100000, turnover=Decimal("250000000"),
            status=FeedStatus.LIVE,
        )
        feed.inject_snapshot(snap)
        retrieved = feed.get_snapshot("RELIANCE")
        assert retrieved is not None
        assert retrieved.last_price == Decimal("2500")

    def test_tick_callback_invoked(self):
        feed = SimulatedIntradayFeed()
        received = []
        feed.set_tick_callback(lambda t: received.append(t))
        snap = FeedSnapshot(
            symbol="INFY", as_of=datetime(2024, 1, 1, 10, 0),
            last_price=Decimal("3500"), bid=None, ask=None,
            day_open=Decimal("3480"), day_high=Decimal("3520"), day_low=Decimal("3475"),
            prev_close=Decimal("3490"), volume=50000, turnover=Decimal("175000000"),
            status=FeedStatus.LIVE,
        )
        feed.inject_snapshot(snap)
        assert len(received) == 1
        assert received[0].symbol == "INFY"
        assert received[0].last_price == Decimal("3500")

    def test_get_all_snapshots(self):
        feed = SimulatedIntradayFeed()
        for sym in ["A", "B"]:
            feed.inject_snapshot(FeedSnapshot(
                symbol=sym, as_of=datetime(2024, 1, 1), last_price=Decimal("100"),
                bid=None, ask=None, day_open=Decimal("100"), day_high=Decimal("100"),
                day_low=Decimal("100"), prev_close=Decimal("100"),
                volume=1000, turnover=Decimal("100000"), status=FeedStatus.LIVE))
        all_snaps = feed.get_all_snapshots()
        assert set(all_snaps.keys()) == {"A", "B"}

    def test_latency_zero_for_simulated(self):
        feed = SimulatedIntradayFeed()
        assert feed.latency_ms == 0.0


class TestFeedInterface:
    def test_cannot_instantiate_abstract(self):
        with pytest.raises(TypeError):
            IntradayFeedAdapter()

    def test_snapshot_frozen(self):
        snap = FeedSnapshot(
            symbol="X", as_of=datetime(2024, 1, 1), last_price=Decimal("100"),
            bid=None, ask=None, day_open=Decimal("100"), day_high=Decimal("100"),
            day_low=Decimal("100"), prev_close=Decimal("100"),
            volume=1000, turnover=Decimal("100000"), status=FeedStatus.LIVE)
        with pytest.raises(AttributeError):
            snap.last_price = Decimal("999")

    def test_tick_frozen(self):
        tick = Tick(symbol="X", timestamp=datetime(2024, 1, 1),
                    last_price=Decimal("100"), bid=None, ask=None,
                    volume=1000, turnover=Decimal("100000"))
        with pytest.raises(AttributeError):
            tick.volume = 999
