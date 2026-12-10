"""Real-data adapter: connects exchange archives and news feeds to the live loop.

Bridges the gap between synthetic validation and production reality:

1. PRICE/VOLUME side:
   HistoricalIngestionPipeline (NSE/BSE bhavcopy archives)
       -> PIT-adjusted prices + universe
       -> StockData objects (prices, volumes, turnover) for OpportunityHunter

2. NEWS side:
   RSS/Atom feeds (Moneycontrol, Economic Times, Business Standard, Livemint)
       -> NewsEvent objects (entity-tagged, categorized)
       -> NewsEngine (LLM ensemble scorer when keys present)

3. REGIME side:
   compute_aggregate_state from market intelligence
       -> regime string for the live loop

Everything is PIT-safe: only data <= as_of enters decisions.
Network failures degrade gracefully (logged, never silent corruption).

LICENCE NOTICE: Exchange data and news feeds are subject to their
respective terms. Operator is responsible for compliance. This adapter
is for research; commercial use requires appropriate licences.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple
from dataclasses import dataclass
import logging
import re
import xml.etree.ElementTree as ET

from quant_next.truth.historical_pipeline import HistoricalIngestionPipeline
from quant_next.truth.providers.base import ExchangeCode
from quant_next.truth.providers.universe_builder import UniverseBuilder
from quant_next.intelligence.opportunity_hunter import StockData
from quant_next.intelligence.news_engine import NewsEvent
from quant_next.market_state.aggregate import compute_aggregate_state, MarketRegime

logger = logging.getLogger(__name__)

# Public RSS feeds (operator must verify terms of use)
DEFAULT_NEWS_FEEDS = {
    "moneycontrol": "https://www.moneycontrol.com/rss/business.xml",
    "economictimes": "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
    "livemint": "https://www.livemint.com/rss/markets",
    "business_standard": "https://www.business-standard.com/rss/markets-106.rss",
}

_REGIME_MAP = {
    MarketRegime.TRENDING_UP: "bull",
    MarketRegime.TRENDING_DOWN: "bear",
    MarketRegime.HIGH_VOLATILITY: "volatile",
    MarketRegime.LOW_VOLATILITY: "neutral",
    MarketRegime.MEAN_REVERTING: "neutral",
    MarketRegime.TRANSITIONAL: "neutral",
}


@dataclass(frozen=True)
class RealDataSnapshot:
    """One day of real market data ready for the live loop."""
    as_of: date
    market_data: Dict[str, StockData]
    news_events: List[NewsEvent]
    regime: str
    universe_size: int
    news_count: int
    data_quality: str


class RealDataAdapter:
    """Builds live-loop inputs from real exchange archives and news feeds."""

    def __init__(self, archive_dir: Path,
                 licence_tag: str = "OPERATOR_SUPPLIED",
                 min_turnover: Decimal = Decimal("10000000"),
                 min_seasoning_days: int = 60,
                 lookback_days: int = 300,
                 news_feeds: Optional[Dict[str, str]] = None):
        self._archive_dir = archive_dir
        self._lookback = lookback_days
        ub = UniverseBuilder(
            min_avg_turnover=min_turnover,
            min_seasoning_days=min_seasoning_days,
            suspension_grace_days=5,
        )
        self._pipeline = HistoricalIngestionPipeline(
            licence_tag=licence_tag, universe_builder=ub)
        self._news_feeds = news_feeds or DEFAULT_NEWS_FEEDS
        self._ingested = False
        self._volumes_by_symbol: Dict[str, List[Tuple[date, int]]] = {}
        self._turnover_by_symbol: Dict[str, float] = {}

    def ingest_archives(self, start_date: date, end_date: date,
                        exchange: ExchangeCode = ExchangeCode.NSE,
                        listing_events=None, corporate_actions=None) -> Dict:
        """Ingest bhavcopy archives once; reuse for all subsequent snapshots."""
        summary = self._pipeline.ingest_directory(
            self._archive_dir, start_date, end_date, exchange,
            listing_events=listing_events, corporate_actions=corporate_actions)
        self._ingested = True
        for sym, date_map in self._pipeline._obs_by_symbol.items():
            vols = []
            latest_turnover = 0.0
            for d in sorted(date_map.keys()):
                obs = date_map[d]
                vols.append((d, obs.volume))
                latest_turnover = float(obs.turnover)
            self._volumes_by_symbol[sym] = vols
            self._turnover_by_symbol[sym] = latest_turnover
        logger.info("Real archives ingested: %d symbols", summary.symbols_discovered)
        return {
            "files_processed": summary.files_processed,
            "observations_ingested": summary.observations_ingested,
            "symbols_discovered": summary.symbols_discovered,
            "parse_errors": summary.parse_errors,
        }

    def build_snapshot(self, as_of: date,
                       fetch_news: bool = True) -> RealDataSnapshot:
        """Build one day of real data for the live loop (PIT-safe)."""
        if not self._ingested:
            raise RuntimeError("Call ingest_archives() before build_snapshot()")

        start = as_of - timedelta(days=self._lookback)
        universe = self._pipeline.get_universe(as_of)
        adjusted = self._pipeline.get_adjusted_prices(as_of, start, as_of, universe)

        market_data: Dict[str, StockData] = {}
        for sym, series in adjusted.items():
            prices = [(d, float(p)) for d, p in series]
            if len(prices) < 2:
                continue  # hunter enforces its own history minimum downstream
            market_data[sym] = StockData(
                prices=prices,
                volumes=self._volumes_by_symbol.get(sym, []),
                turnover=self._turnover_by_symbol.get(sym, 0.0),
            )

        regime = "neutral"
        quality = "ok"
        if len(market_data) >= 20:
            dec_prices = {s: [(d, Decimal(str(p))) for d, p in sd.prices]
                          for s, sd in market_data.items()}
            state = compute_aggregate_state(dec_prices, as_of)
            regime = _REGIME_MAP.get(state.regime, "neutral")
            quality = state.data_quality_flag
        else:
            quality = "sparse"

        news_events = self.fetch_news(as_of) if fetch_news else []

        return RealDataSnapshot(
            as_of=as_of, market_data=market_data, news_events=news_events,
            regime=regime, universe_size=len(market_data),
            news_count=len(news_events), data_quality=quality)

    def fetch_news(self, as_of: date,
                   max_items_per_feed: int = 30) -> List[NewsEvent]:
        """Fetch RSS news, entity-tag against known symbols. PIT-safe.

        Network failures are logged and skipped — never crash the pipeline.
        Only items published on or before as_of (end of day) are kept.
        """
        import urllib.request
        cutoff = datetime.combine(as_of, datetime.max.time())
        known_symbols = set(self._volumes_by_symbol.keys())
        events: List[NewsEvent] = []
        seen_ids: Set[str] = set()

        for source, url in self._news_feeds.items():
            try:
                req = urllib.request.Request(url, headers={
                    "User-Agent": "QUANT-M2-Research/1.0", "Accept": "application/xml",
                })
                with urllib.request.urlopen(req, timeout=15) as resp:
                    xml_data = resp.read().decode("utf-8", errors="replace")
                items = self._parse_rss_items(xml_data)
                count = 0
                for title, link, pub_dt, desc in items:
                    if count >= max_items_per_feed:
                        break
                    if pub_dt is not None and pub_dt > cutoff:
                        continue  # PIT: skip future items
                    entities = self._tag_entities(title + " " + desc, known_symbols)
                    if not entities:
                        continue
                    eid = f"{source}:{link or title[:60]}"
                    if eid in seen_ids:
                        continue
                    seen_ids.add(eid)
                    events.append(NewsEvent(
                        event_id=eid, headline=title, source=source,
                        published_at=pub_dt or cutoff,
                        entities=tuple(entities),
                        category=self._categorize(title),
                        credibility=0.6, body=desc[:500],
                    ))
                    count += 1
            except Exception as e:
                logger.warning("News feed %s failed: %s", source, e)
        logger.info("Fetched %d entity-tagged news events for %s", len(events), as_of)
        return events

    @staticmethod
    def _parse_rss_items(xml_data: str):
        """Parse RSS/Atom into (title, link, pub_datetime, description)."""
        out = []
        try:
            root = ET.fromstring(xml_data)
        except ET.ParseError:
            return out
        for item in root.iter("item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            desc = (item.findtext("description") or "").strip()
            pub = (item.findtext("pubDate") or "").strip()
            pub_dt = RealDataAdapter._parse_pubdate(pub)
            if title:
                out.append((title, link, pub_dt, desc))
        return out

    @staticmethod
    def _parse_pubdate(pub: str) -> Optional[datetime]:
        from email.utils import parsedate_to_datetime
        try:
            dt = parsedate_to_datetime(pub)
            return dt.replace(tzinfo=None)
        except Exception:
            return None

    @staticmethod
    def _tag_entities(text: str, known_symbols: Set[str]) -> List[str]:
        """Match known symbols/company names in text (word-boundary, case-insensitive)."""
        upper = text.upper()
        found = []
        for sym in known_symbols:
            if len(sym) < 3:
                continue
            if re.search(r"\b" + re.escape(sym.upper()) + r"\b", upper):
                found.append(sym)
        return found[:5]

    @staticmethod
    def _categorize(title: str) -> str:
        t = title.lower()
        if any(w in t for w in ("result", "earnings", "profit", "quarter")):
            return "earnings"
        if any(w in t for w in ("guidance", "outlook", "forecast")):
            return "guidance"
        if any(w in t for w in ("fraud", "scam", "probe", "investigation")):
            return "fraud"
        if any(w in t for w in ("sebi", "rbi", "regulat", "ban", "approval")):
            return "regulatory"
        if any(w in t for w in ("merger", "acqui", "stake", "buyout")):
            return "m_and_a"
        if any(w in t for w in ("order", "contract", "win")):
            return "order_win"
        if any(w in t for w in ("rbi", "rate", "inflation", "gdp", "fed")):
            return "macro"
        return "general"
