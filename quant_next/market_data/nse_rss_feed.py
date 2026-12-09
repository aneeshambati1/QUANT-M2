"""NSE RSS intraday feed adapter (concrete implementation).

Connects to NSE's public RSS feed for real-time/delayed market data.
Implements IntradayFeedAdapter interface.

DISCLAIMER: NSE RSS feeds are subject to NSE's terms of use. This
adapter is provided for RESEARCH AND TESTING ONLY. Production use
requires explicit permission from NSE and may require a commercial
data license. The operator is solely responsible for compliance.
"""

from datetime import datetime
from decimal import Decimal
from typing import Callable, Dict, List, Optional
import logging
import xml.etree.ElementTree as ET

from quant_next.market_data.intraday_feed import (
    IntradayFeedAdapter, FeedStatus, FeedSnapshot, Tick,
)

logger = logging.getLogger(__name__)

NSE_RSS_URL = "https://www.nseindia.com/api/rss/live-market-indices"
DEFAULT_POLL_INTERVAL_SEC = 5.0


class NSERSSFeedAdapter(IntradayFeedAdapter):
    def __init__(self, poll_interval: float = DEFAULT_POLL_INTERVAL_SEC,
                 rss_url: str = NSE_RSS_URL):
        self._poll_interval = poll_interval
        self._rss_url = rss_url
        self._status = FeedStatus.DISCONNECTED
        self._subscriptions: set = set()
        self._snapshots: Dict[str, FeedSnapshot] = {}
        self._tick_callback: Optional[Callable[[Tick], None]] = None
        self._last_poll: Optional[datetime] = None
        self._latency_ms = 0.0

    def connect(self) -> None:
        self._status = FeedStatus.CONNECTING
        try:
            self._fetch_and_parse()
            self._status = FeedStatus.LIVE
            logger.info("NSE RSS feed connected: %s", self._rss_url)
        except Exception as e:
            self._status = FeedStatus.ERROR
            logger.error("NSE RSS feed connection failed: %s", e)

    def disconnect(self) -> None:
        self._status = FeedStatus.DISCONNECTED
        self._snapshots.clear()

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
        return self._latency_ms

    def poll(self) -> int:
        if self._status not in (FeedStatus.LIVE, FeedStatus.STALE):
            return 0
        try:
            return self._fetch_and_parse()
        except Exception as e:
            self._status = FeedStatus.ERROR
            logger.error("NSE RSS poll failed: %s", e)
            return 0

    def _fetch_and_parse(self) -> int:
        import urllib.request
        start = datetime.utcnow()
        req = urllib.request.Request(self._rss_url, headers={
            "User-Agent": "QUANT-M2-Research/1.0", "Accept": "application/xml",
        })
        with urllib.request.urlopen(req, timeout=10) as resp:
            xml_data = resp.read().decode("utf-8")
        elapsed = (datetime.utcnow() - start).total_seconds() * 1000
        self._latency_ms = elapsed
        self._last_poll = datetime.utcnow()
        return self._parse_rss(xml_data)

    def _parse_rss(self, xml_data: str) -> int:
        updated = 0
        try:
            root = ET.fromstring(xml_data)
            for item in root.iter("item"):
                title = item.findtext("title", "").strip()
                if not title:
                    continue
                desc = item.findtext("description", "")
                snapshot = self._parse_item_to_snapshot(title, desc)
                if snapshot and snapshot.symbol in self._subscriptions:
                    self._snapshots[snapshot.symbol] = snapshot
                    self._emit_tick(Tick(
                        symbol=snapshot.symbol, timestamp=snapshot.as_of,
                        last_price=snapshot.last_price, bid=snapshot.bid,
                        ask=snapshot.ask, volume=snapshot.volume,
                        turnover=snapshot.turnover,
                    ))
                    updated += 1
        except ET.ParseError as e:
            logger.error("RSS XML parse error: %s", e)
        return updated

    def _parse_item_to_snapshot(self, title, description):
        try:
            parts = description.split("|") if "|" in description else [description]
            values = {}
            for part in parts:
                part = part.strip()
                if ":" in part:
                    key, val = part.split(":", 1)
                    values[key.strip().lower()] = val.strip()
            last_price = Decimal(values.get("last", values.get("ltp", "0")))
            if last_price <= 0:
                return None
            return FeedSnapshot(
                symbol=title.split()[0] if title else "UNKNOWN",
                as_of=self._last_poll or datetime.utcnow(),
                last_price=last_price,
                bid=Decimal(values.get("bid", "0")) or None,
                ask=Decimal(values.get("ask", "0")) or None,
                day_open=Decimal(values.get("open", "0")),
                day_high=Decimal(values.get("high", "0")),
                day_low=Decimal(values.get("low", "0")),
                prev_close=Decimal(values.get("prev_close", values.get("pc", "0"))),
                volume=int(values.get("volume", values.get("vol", "0"))),
                turnover=Decimal(values.get("turnover", values.get("val", "0"))),
                status=FeedStatus.LIVE,
            )
        except (ValueError, KeyError, IndexError) as e:
            logger.debug("Could not parse RSS item '%s': %s", title[:30], e)
            return None
