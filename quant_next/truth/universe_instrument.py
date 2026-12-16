"""Instrument-based PIT universe builder (Stage 1C).

Replaces symbol-keyed eligibility with stable instrument identity.
Uses trailing PIT liquidity (20D/63D windows) computed only from
observations available at the decision cutoff.

All source series are preserved in raw data. Mainboard EQ eligibility
is a configurable filter applied downstream; BE/BZ/SME/T2T records
are never destroyed.
"""
from __future__ import annotations

from bisect import bisect_left
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Dict, List, Set, Optional, FrozenSet, Tuple
from enum import Enum
from uuid import UUID
from dataclasses import dataclass
import logging

from quant_next.truth.providers.base import RawObservation, ListingEvent, ExchangeCode
from quant_next.truth.exchange_calendar import CalendarGrade, ExchangeCalendar
from quant_next.truth.pit_model import TemporalMode
from quant_next.truth.pit_security_master import PITSecurityMaster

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


class PITUniverseDataGrade(str, Enum):
    VERIFIED_EXCHANGE = "verified_exchange"
    RECONSTRUCTED = "reconstructed"
    CONSERVATIVE_LAG = "conservative_lag"
    UNVERIFIED = "unverified"


@dataclass(frozen=True)
class PITUniverseMember:
    instrument_id: UUID
    exchange: str
    symbol: str
    isin: Optional[str]
    issuer_id: Optional[str]
    series: Optional[str]
    listing_date: date
    sessions_since_listing: int
    history_window_20: Tuple[date, ...]
    history_window_63: Tuple[date, ...]
    security_revision_id: str
    source_id: str


@dataclass(frozen=True)
class PITUniverseSnapshot:
    exchange: str
    as_of: date
    knowledge_cutoff: datetime
    members: Tuple[PITUniverseMember, ...]
    session_window_20: Tuple[date, ...]
    session_window_63: Tuple[date, ...]
    data_grade: PITUniverseDataGrade
    calendar_grade: CalendarGrade
    excluded_unknown_listing_date: int
    excluded_below_minimum_seasoning: int

    @property
    def instrument_ids(self) -> Tuple[UUID, ...]:
        return tuple(member.instrument_id for member in self.members)

    @property
    def is_production_grade(self) -> bool:
        return (
            self.data_grade is PITUniverseDataGrade.VERIFIED_EXCHANGE
            and self.calendar_grade is CalendarGrade.VERIFIED_OFFICIAL
        )


class PITInstrumentUniverseBuilder:
    """Security-master-backed universe; no ticker IDs or synthetic listing dates."""

    def __init__(
        self,
        security_master: PITSecurityMaster,
        calendar: ExchangeCalendar,
        data_grade: PITUniverseDataGrade = PITUniverseDataGrade.UNVERIFIED,
    ) -> None:
        if not isinstance(security_master, PITSecurityMaster):
            raise TypeError("security_master must be a PITSecurityMaster")
        if not isinstance(calendar, ExchangeCalendar):
            raise TypeError("calendar must be an ExchangeCalendar")
        self.security_master = security_master
        self.calendar = calendar
        self.data_grade = PITUniverseDataGrade(data_grade)

    def build(
        self,
        exchange: str,
        as_of: date,
        knowledge_cutoff: datetime,
        allowed_series: FrozenSet[str],
        minimum_listing_sessions: int = 1,
        mode: TemporalMode = TemporalMode.HISTORICAL_PUBLIC,
    ) -> PITUniverseSnapshot:
        ex = exchange.strip().upper()
        if not ex or ex != self.calendar.exchange:
            raise ValueError("exchange must match the configured exchange calendar")
        if knowledge_cutoff.tzinfo is None or knowledge_cutoff.utcoffset() is None:
            raise ValueError("knowledge_cutoff must be timezone-aware")
        if knowledge_cutoff.date() > as_of:
            raise ValueError("knowledge_cutoff cannot be after as_of")
        if minimum_listing_sessions < 0:
            raise ValueError("minimum_listing_sessions cannot be negative")
        series_policy = frozenset(value.strip().upper() for value in allowed_series)
        if not series_policy:
            raise ValueError("allowed_series must be an explicit non-empty policy")

        # Trading sessions are built independently of prices and never inferred
        # from first observed trade dates.
        window_63 = tuple(self.calendar.last_n_trading_days(as_of, 63))
        window_20 = window_63[-20:]
        records = self.security_master.list_securities(
            exchange=ex,
            knowledge_cutoff=knowledge_cutoff,
            effective_at=as_of,
            mode=mode,
            allowed_series=set(series_policy),
        )

        members: List[PITUniverseMember] = []
        excluded_unknown_listing = 0
        excluded_below_seasoning = 0
        known_listing_dates = [
            record.listing_date for record in records if record.listing_date is not None
        ]
        full_session_history = (
            self._calendar.trading_days(min(known_listing_dates), as_of)
            if known_listing_dates else []
        )
        for record in records:
            if record.listing_date is None:
                excluded_unknown_listing += 1
                continue
            listing_offset = bisect_left(full_session_history, record.listing_date)
            listing_age = len(full_session_history) - listing_offset
            active_sessions = tuple(day for day in window_63 if day >= record.listing_date)
            if listing_age < minimum_listing_sessions:
                excluded_below_seasoning += 1
                continue
            try:
                instrument_id = UUID(record.instrument_id)
            except ValueError as exc:
                raise ValueError(
                    f"non-canonical instrument ID from PIT master: {record.instrument_id}"
                ) from exc
            members.append(PITUniverseMember(
                instrument_id=instrument_id,
                exchange=record.exchange,
                symbol=record.symbol,
                isin=record.isin,
                issuer_id=record.issuer_id,
                series=record.series,
                listing_date=record.listing_date,
                sessions_since_listing=listing_age,
                history_window_20=tuple(day for day in window_20 if day >= record.listing_date),
                history_window_63=active_sessions,
                security_revision_id=record.revision_id,
                source_id=record.source_id,
            ))

        members.sort(key=lambda member: str(member.instrument_id))
        return PITUniverseSnapshot(
            exchange=ex,
            as_of=as_of,
            knowledge_cutoff=knowledge_cutoff,
            members=tuple(members),
            session_window_20=window_20,
            session_window_63=window_63,
            data_grade=self.data_grade,
            calendar_grade=self.calendar.grade,
            excluded_unknown_listing_date=excluded_unknown_listing,
            excluded_below_minimum_seasoning=excluded_below_seasoning,
        )
