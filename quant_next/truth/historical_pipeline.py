"""LEGACY symbol-keyed historical pipeline retained for compatibility.

This module still uses the BiTemporal facade and legacy symbol-keyed universe
builder. Do not use it for new backtests or production decisions. New code must
use quant_next.truth.canonical_pipeline.CanonicalHistoricalPipeline, which is
availability-aware and instrument-keyed. Existing callers are migrated in
separate, tested changes before this compatibility module is retired.
"""

Wires the Phase 3A components into one production path:

    raw bhavcopy directory
        → provider adapter (parse + provenance)
        → IngestionPipeline (dedup + BiTemporalStore)
        → UniverseBuilder (PIT eligibility)
        → PriceAdjuster (as-of-correct adjusted series)

LISTING/DELISTING events: if the operator does not supply them, this
pipeline SYNTHESIZES a LISTING event at each symbol's first observed
trade date. That is a synthetic-grade default suitable for testing and
early research; production deployments MUST supply verified listing and
delisting records to avoid survivorship bias.

PIT guarantee: get_adjusted_prices() never returns observations dated
after the as_of query date, regardless of the requested end_date.
"""

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple
from dataclasses import dataclass
import logging

from quant_next.truth.providers.base import (
    RawObservation, CorporateActionEvent, ListingEvent, ExchangeCode,
)
from quant_next.truth.providers.nse_bhav import NSEBhavcopyProvider
from quant_next.truth.providers.bse_bhav import BSEBhavcopyProvider
from quant_next.truth.providers.ingestion import IngestionPipeline
from quant_next.truth.providers.universe_builder import UniverseBuilder
from quant_next.truth.providers.price_adjuster import PriceAdjuster
from quant_next.truth.providers.data_spike import DataSpikeRunner
from quant_next.truth.bi_temporal import BiTemporalStore

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class IngestionSummary:
    files_processed: int
    observations_ingested: int
    duplicates_skipped: int
    parse_errors: int
    symbols_discovered: int
    corporate_actions_registered: int


class HistoricalIngestionPipeline:
    """Deprecated compatibility facade; not point-in-time canonical."""
    """End-to-end historical data pipeline over provider adapters."""

    def __init__(self, licence_tag: str = "UNVERIFIED",
                 universe_builder: Optional[UniverseBuilder] = None):
        self._licence_tag = licence_tag
        self._store = BiTemporalStore()
        self._ingestion = IngestionPipeline(self._store)
        self._universe = universe_builder or UniverseBuilder()
        self._adjuster = PriceAdjuster()
        self._nse = NSEBhavcopyProvider(licence_tag=licence_tag)
        self._bse = BSEBhavcopyProvider(licence_tag=licence_tag)
        self._obs_by_symbol: Dict[str, Dict[date, RawObservation]] = {}
        self._listing_provided: Set[str] = set()
        self._files_processed = 0
        self._total_ingested = 0
        self._total_duplicates = 0
        self._parse_errors = 0

    def ingest_directory(self, directory: Path, start_date: date, end_date: date,
                         exchange: ExchangeCode, fmt: Optional[str] = None,
                         listing_events: Optional[List[ListingEvent]] = None,
                         corporate_actions: Optional[List[CorporateActionEvent]] = None,
                         ) -> IngestionSummary:
        if not directory.exists():
            raise FileNotFoundError(f"Directory does not exist: {directory}")

        listing_events = listing_events or []
        corporate_actions = corporate_actions or []

        for ev in listing_events:
            self._universe.add_listing_event(ev)
            self._listing_provided.add(f"{ev.exchange.value}:{ev.symbol}")

        provider = self._nse if exchange == ExchangeCode.NSE else self._bse
        ca_registered = 0

        for f in sorted(directory.iterdir()):
            if not f.is_file():
                continue
            file_date = DataSpikeRunner._extract_date_from_filename(f.name)
            if file_date is None or file_date < start_date or file_date > end_date:
                continue
            try:
                if exchange == ExchangeCode.NSE:
                    obs = provider.load_from_path(f, file_date, fmt=fmt)
                else:
                    obs = provider.load_from_path(f, file_date)
            except Exception as e:
                self._parse_errors += 1
                logger.warning("Parse failed for %s: %s", f.name, e)
                continue

            self._files_processed += 1
            if not obs:
                continue

            ingested, skipped = self._ingestion.ingest_observations(obs, f.name)
            self._total_ingested += ingested
            self._total_duplicates += skipped

            for o in obs:
                self._obs_by_symbol.setdefault(o.symbol, {})[o.trade_date] = o

        # Auto-synthesize LISTING events where operator supplied none
        for sym, date_map in self._obs_by_symbol.items():
            key = f"{exchange.value}:{sym}"
            if key not in self._listing_provided:
                first = min(date_map.keys())
                self._universe.add_listing_event(ListingEvent(
                    exchange=exchange, symbol=sym, isin=None,
                    event_type="LISTING", event_date=first,
                    reason="synthesized_from_first_observation", provenance=None,
                ))

        for sym, date_map in self._obs_by_symbol.items():
            obs_list = [date_map[d] for d in sorted(date_map.keys())]
            for o in obs_list:
                self._universe.add_observation(o)
            self._adjuster.add_observations(sym, obs_list)

        if corporate_actions:
            _, ca_skipped = self._ingestion.ingest_corporate_actions(
                corporate_actions, "operator_supplied")
            cas_by_symbol: Dict[str, List[CorporateActionEvent]] = {}
            for ca in corporate_actions:
                cas_by_symbol.setdefault(ca.symbol, []).append(ca)
            for sym, cas in cas_by_symbol.items():
                self._adjuster.add_corporate_actions(sym, cas)
            ca_registered = len(corporate_actions) - ca_skipped

        return IngestionSummary(
            files_processed=self._files_processed,
            observations_ingested=self._total_ingested,
            duplicates_skipped=self._total_duplicates,
            parse_errors=self._parse_errors,
            symbols_discovered=len(self._obs_by_symbol),
            corporate_actions_registered=ca_registered,
        )

    def get_universe(self, as_of: date,
                     exchange: ExchangeCode = ExchangeCode.NSE) -> Set[str]:
        return self._universe.build_eligible_universe(as_of, exchange)

    def get_adjusted_prices(self, as_of: date, start_date: date, end_date: date,
                            universe: Optional[Set[str]] = None,
                            ) -> Dict[str, List[Tuple[date, Decimal]]]:
        """Corporate-action-adjusted series; NEVER returns dates after as_of."""
        symbols = universe if universe is not None else set(self._obs_by_symbol.keys())
        result: Dict[str, List[Tuple[date, Decimal]]] = {}
        for sym in symbols:
            series = self._adjuster.get_adjusted_prices(sym, as_of, start_date, end_date)
            series = [(d, p) for d, p in series if d <= as_of]
            if series:
                result[sym] = series
        return result

    def statistics(self) -> Dict[str, int]:
        return {
            "files_processed": self._files_processed,
            "observations_ingested": self._total_ingested,
            "duplicates_skipped": self._total_duplicates,
            "parse_errors": self._parse_errors,
            "symbols_discovered": len(self._obs_by_symbol),
        }
