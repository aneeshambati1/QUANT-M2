"""Point-in-time eligible universe construction."""

from datetime import date
from typing import Dict, List, Set, FrozenSet, Optional, Tuple
from decimal import Decimal
import logging

from quant_next.truth.providers.base import RawObservation, ListingEvent, ExchangeCode

logger = logging.getLogger(__name__)


class UniverseBuilder:
    """Builds PIT-eligible universes from raw observations + listing events.

    A symbol is eligible on date D if:
      1. It has a listing event with event_date <= D and no delisting before D
      2. It traded on date D (present in observations) OR within the
         suspension_grace_days window
      3. It meets minimum liquidity thresholds
      4. It has been listed for >= min_seasoning_days
    """

    def __init__(self, min_avg_turnover: Decimal = Decimal("5000000"),
                 min_seasoning_days: int = 60,
                 suspension_grace_days: int = 5,
                 allowed_series: FrozenSet[str] = frozenset({"EQ", "BE"})):
        self._min_turnover = min_avg_turnover
        self._min_seasoning = min_seasoning_days
        self._grace = suspension_grace_days
        self._allowed_series = allowed_series
        self._listings: Dict[Tuple[str, str], List[ListingEvent]] = {}
        self._observations: Dict[Tuple[str, str], List[RawObservation]] = {}

    def add_listing_event(self, event: ListingEvent) -> None:
        key = (event.exchange.value, event.symbol)
        self._listings.setdefault(key, []).append(event)

    def add_observation(self, obs: RawObservation) -> None:
        if obs.series not in self._allowed_series:
            return
        key = (obs.exchange.value, obs.symbol)
        self._observations.setdefault(key, []).append(obs)

    def build_eligible_universe(self, as_of: date,
                                 exchange: ExchangeCode = ExchangeCode.NSE
                                 ) -> Set[str]:
        """Return set of symbols eligible on as_of."""
        eligible: Set[str] = set()
        for (exch, sym), obs_list in self._observations.items():
            if exch != exchange.value:
                continue
            # Check listing
            listings = self._listings.get((exch, sym), [])
            listed = any(e.event_type == "LISTING" and e.event_date <= as_of for e in listings)
            delisted = any(e.event_type == "DELISTING" and e.event_date <= as_of for e in listings)
            if not listed or delisted:
                continue
            # Seasoning
            first_trade = min(o.trade_date for o in obs_list)
            if (as_of - first_trade).days < self._min_seasoning:
                continue
            # Recent trading (not suspended beyond grace)
            recent = [o for o in obs_list if (as_of - o.trade_date).days <= self._grace]
            if not recent:
                continue
            # Liquidity
            avg_turnover = sum(o.turnover for o in recent) / len(recent)
            if avg_turnover < self._min_turnover:
                continue
            eligible.add(sym)
        return eligible
