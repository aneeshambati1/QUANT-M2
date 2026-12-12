"""Instrument-based PIT universe builder (Stage 1C).

Replaces symbol-keyed eligibility with stable instrument identity.
Uses trailing PIT liquidity (20D/63D windows) computed only from
observations available at the decision cutoff.

All source series are preserved in raw data. Mainboard EQ eligibility
is a configurable filter applied downstream; BE/BZ/SME/T2T records
are never destroyed.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Dict, List, Set, Optional, FrozenSet, Tuple
from dataclasses import dataclass
import logging

from quant_next.truth.providers.base import RawObservation, ListingEvent, ExchangeCode

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class InstrumentListing:
    instrument_id: str
    exchange: str
    symbol: str
    series: str
    listing_date: date
    delisting_date: Optional[date] = None
    isin: Optional[str] = None


class InstrumentUniverseBuilder:
    """PIT universe using instrument identity instead of symbol keys."""

    def __init__(self, min_avg_turnover_20d: Decimal = Decimal("10000000"),
                 min_avg_turnover_63d: Decimal = Decimal("5000000"),
                 min_seasoning_days: int = 60,
                 suspension_grace_days: int = 5,
                 eligible_series: FrozenSet[str] = frozenset({"EQ"})):
        self._min_turnover_20d = min_avg_turnover_20d
        self._min_turnover_63d = min_avg_turnover_63d
        self._min_seasoning = min_seasoning_days
        self._grace = suspension_grace_days
        self._eligible_series = eligible_series
        self._listings: Dict[str, List[InstrumentListing]] = {}
        self._observations: Dict[str, List[RawObservation]] = {}

    def add_listing(self, listing: InstrumentListing) -> None:
        self._listings.setdefault(listing.instrument_id, []).append(listing)

    def add_observation(self, obs: RawObservation, instrument_id: str) -> None:
        self._observations.setdefault(instrument_id, []).append(obs)

    def build_eligible_universe(self, as_of: date,
                                 exchange: ExchangeCode = ExchangeCode.NSE
                                 ) -> Set[str]:
        eligible: Set[str] = set()
        for iid, listings in self._listings.items():
            active = [l for l in listings
                      if l.exchange == exchange.value
                      and l.series in self._eligible_series
                      and l.listing_date <= as_of
                      and (l.delisting_date is None or l.delisting_date > as_of)]
            if not active:
                continue

            obs_list = self._observations.get(iid, [])
            if not obs_list:
                continue

            first_trade = min(o.trade_date for o in obs_list)
            if (as_of - first_trade).days < self._min_seasoning:
                continue

            recent_grace = [o for o in obs_list if (as_of - o.trade_date).days <= self._grace]
            if not recent_grace:
                continue

            window_20 = [o for o in obs_list if 0 <= (as_of - o.trade_date).days < 20]
            window_63 = [o for o in obs_list if 0 <= (as_of - o.trade_date).days < 63]

            if window_20:
                avg_20 = sum(o.turnover for o in window_20) / len(window_20)
                if avg_20 >= self._min_turnover_20d:
                    eligible.add(iid)
                    continue
            if window_63:
                avg_63 = sum(o.turnover for o in window_63) / len(window_63)
                if avg_63 >= self._min_turnover_63d:
                    eligible.add(iid)

        return eligible

    def get_symbol_for_instrument(self, instrument_id: str, as_of: date,
                                   exchange: str = "NSE") -> Optional[str]:
        listings = self._listings.get(instrument_id, [])
        active = [l for l in listings
                  if l.exchange == exchange and l.listing_date <= as_of
                  and (l.delisting_date is None or l.delisting_date > as_of)]
        if not active:
            return None
        return sorted(active, key=lambda l: l.listing_date, reverse=True)[0].symbol
