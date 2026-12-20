"""Tests for the explicitly research-only NSE RSS snapshot adapter."""
from datetime import datetime, timezone
from decimal import Decimal

from quant_next.market_data.nse_rss_feed import NSERSSFeedAdapter
from quant_next.market_data.intraday_feed import FeedStatus


class TestNSEFeedInterface:
    def test_initial_status_disconnected(self):
        feed = NSERSSFeedAdapter()
        assert feed.status == FeedStatus.DISCONNECTED

    def test_subscribe_unsubscribe(self):
        feed = NSERSSFeedAdapter()
        feed.subscribe(["RELIANCE", "TCS"])
        feed.unsubscribe(["TCS"])
        assert feed.get_snapshot("TCS") is None

    def test_disconnect_clears_snapshots(self):
        feed = NSERSSFeedAdapter()
        feed.disconnect()
        assert feed.status == FeedStatus.DISCONNECTED
        assert feed.get_all_snapshots() == {}

    def test_latency_zero_initially(self):
        feed = NSERSSFeedAdapter()
        assert feed.latency_ms == 0.0

    def test_poll_when_disconnected_returns_zero(self):
        feed = NSERSSFeedAdapter()
        assert feed.poll() == 0


class TestRSSParsing:
    SAMPLE_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
<channel>
<title>NSE Live Market</title>
<item>
<title>NIFTY 50</title>
<description>Last: 22000 | Open: 21900 | High: 22100 | Low: 21850 | Prev_Close: 21950 | Volume: 500000000 | Turnover: 150000000000</description>
</item>
<item>
<title>RELIANCE</title>
<description>Last: 2500 | Open: 2480 | High: 2520 | Low: 2475 | Prev_Close: 2490 | Volume: 10000000 | Turnover: 25000000000</description>
</item>
</channel>
</rss>"""

    def test_parse_valid_rss(self):
        feed = NSERSSFeedAdapter()
        feed.subscribe(["RELIANCE", "NIFTY"])
        feed._last_poll = datetime.now(timezone.utc)
        count = feed._parse_rss(self.SAMPLE_RSS)
        assert count == 2
        snap = feed.get_snapshot("RELIANCE")
        assert snap is not None
        assert snap.last_price == Decimal("2500")
        assert snap.as_of.tzinfo is timezone.utc

    def test_parse_filters_unsubscribed(self):
        feed = NSERSSFeedAdapter()
        feed.subscribe(["RELIANCE"])
        feed._last_poll = datetime.now(timezone.utc)
        count = feed._parse_rss(self.SAMPLE_RSS)
        assert count == 1
        assert feed.get_snapshot("NIFTY 50") is None

    def test_parse_invalid_xml_no_crash(self):
        feed = NSERSSFeedAdapter()
        feed._last_poll = datetime.now(timezone.utc)
        count = feed._parse_rss("not valid xml <<<>>>")
        assert count == 0

    def test_tick_callback_on_parse(self):
        feed = NSERSSFeedAdapter()
        feed.subscribe(["RELIANCE"])
        received = []
        feed.set_tick_callback(lambda tick: received.append(tick))
        feed._last_poll = datetime.now(timezone.utc)
        feed._parse_rss(self.SAMPLE_RSS)
        assert len(received) == 1
        assert received[0].symbol == "RELIANCE"
        assert received[0].timestamp.tzinfo is timezone.utc

    def test_poll_interval_must_be_positive(self):
        try:
            NSERSSFeedAdapter(poll_interval=0)
        except ValueError:
            pass
        else:
            raise AssertionError("poll interval must be positive")
