"""Point-in-time eligible universe construction."""

from datetime import date, datetime, timezone
from typing import Dict, List, Set, FrozenSet, Optional, Tuple
from decimal import Decimal
import logging

from quant_next.truth.providers.base import RawObservation, ListingEvent, ExchangeCode

logger = logging.getLogger(__name__)


class UniverseBuilder:
    """Builds PIT-eligible universes from raw observations + listing events.

    A symbol is eligible on date D if:
      1. Its latest known effective listing-status event is LISTING
      2. It has a non-future observation within the suspension-grace window
      3. It meets minimum liquidity thresholds using only observations on or
         before D (and, when supplied, publicly/system-known by knowledge_cutoff)
      4. The active listing event has met the seasoning requirement

    This is a compatibility builder, not a replacement for the canonical
    instrument-keyed PIT universe. Supplying knowledge_cutoff activates strict
    provenance filtering; records without aware public and ingestion timestamps
    are excluded. Without it, future trade dates are still excluded, but full
    bitemporal guarantees are not claimed.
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

    @staticmethod
    def _known_by(provenance, cutoff_utc: datetime) -> bool:
        """Return true only when both public and system clocks are known by cutoff."""
        if provenance is None:
            return False
        available_at = provenance.available_at
        ingested_at = provenance.ingested_at
        for value in (available_at, ingested_at):
            if value.tzinfo is None or value.utcoffset() is None:
                return False
        return (
            available_at.astimezone(timezone.utc) <= cutoff_utc
            and ingested_at.astimezone(timezone.utc) <= cutoff_utc
        )

    def build_eligible_universe(
        self,
        as_of: date,
        exchange: ExchangeCode = ExchangeCode.NSE,
        knowledge_cutoff: Optional[datetime] = None,
    ) -> Set[str]:
        """Return eligible symbols without allowing future facts into the view.

        When knowledge_cutoff is supplied, observations and listing events must
        carry timezone-aware provenance whose public-availability and system-
        ingestion timestamps are both at or before the cutoff.
        """
        cutoff_utc = None
        if knowledge_cutoff is not None:
            if knowledge_cutoff.tzinfo is None or knowledge_cutoff.utcoffset() is None:
                raise ValueError("knowledge_cutoff must be timezone-aware")
            cutoff_utc = knowledge_cutoff.astimezone(timezone.utc)

        eligible: Set[str] = set()
        for (exch, sym), obs_list in self._observations.items():
            if exch != exchange.value:
                continue

            # A later trade row must never qualify a symbol in an earlier view.
            known_observations = [
                observation for observation in obs_list
                if observation.trade_date <= as_of
                and (
                    cutoff_utc is None
                    or self._known_by(observation.provenance, cutoff_utc)
                )
            ]
            if not known_observations:
                continue

            # Determine status from the latest effective event, not from the
            # existence of any historical DELISTING event. A later relisting
            # starts a new seasoning period. If events share a date, delisting
            # takes precedence rather than assuming an active listing.
            listings = [
                event for event in self._listings.get((exch, sym), [])
                if event.event_type in {"LISTING", "DELISTING"}
                and event.event_date <= as_of
                and (
                    cutoff_utc is None
                    or self._known_by(event.provenance, cutoff_utc)
                )
            ]
            if not listings:
                continue
            latest_event = max(
                listings,
                key=lambda event: (
                    event.event_date,
                    1 if event.event_type == "DELISTING" else 0,
                ),
            )
            if latest_event.event_type != "LISTING":
                continue

            # Seasoning begins at the active listing/relisting date rather
            # than the first row present in the loaded dataset.
            if (as_of - latest_event.event_date).days < self._min_seasoning:
                continue

            recent = [
                observation for observation in known_observations
                if 0 <= (as_of - observation.trade_date).days <= self._grace
            ]
            if not recent:
                continue

            avg_turnover = sum(
                (observation.turnover for observation in recent), Decimal("0")
            ) / Decimal(len(recent))
            if avg_turnover < self._min_turnover:
                continue
            eligible.add(sym)
        return eligible
