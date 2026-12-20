"""Provider-agnostic interfaces and immutable data records.

Batch 1A: RawObservation gains optional delivery fields (None when the exchange
source did not provide them -- never fabricated). Structured ParseErrorRecord /
ParseResult let parsers report malformed rows without silently dropping them.
"""
from abc import ABC, abstractmethod
from datetime import date, datetime
from decimal import Decimal
from typing import List, Optional, Dict, Any
from dataclasses import dataclass, field
from enum import Enum
import logging
logger = logging.getLogger(__name__)

class ExchangeCode(Enum):
    NSE = "NSE"
    BSE = "BSE"

@dataclass(frozen=True)
class ProviderMetadata:
    provider_name: str
    exchange: ExchangeCode
    licence_tag: str
    redistribution_allowed: bool = False
    earliest_available_date: Optional[date] = None
    latest_available_date: Optional[date] = None
    supports_corporate_actions: bool = False
    supports_listing_events: bool = False
    notes: str = ""

@dataclass(frozen=True)
class DataProvenance:
    provider_name: str
    source_file: str
    licence_tag: str
    ingested_at: datetime
    available_at: datetime

@dataclass(frozen=True)
class RawObservation:
    exchange: ExchangeCode
    symbol: str
    isin: Optional[str]
    trade_date: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    last: Optional[Decimal]
    prev_close: Optional[Decimal]
    volume: int
    turnover: Decimal
    trades: Optional[int]
    series: str = "EQ"
    provenance: Optional[DataProvenance] = None
    delivery_qty: Optional[int] = None
    delivery_pct: Optional[Decimal] = None

@dataclass(frozen=True)
class ParseErrorRecord:
    row_number: int
    category: str
    detail: str
    raw_row: Optional[str] = None
    severity: str = "error"

@dataclass(frozen=True)
class ParseResult:
    observations: List[RawObservation]
    parse_errors: List[ParseErrorRecord] = field(default_factory=list)
    internal_date: Optional[date] = None
    format_used: str = ""

@dataclass(frozen=True)
class CorporateActionEvent:
    exchange: ExchangeCode
    symbol: str
    isin: Optional[str]
    action_type: str
    ex_date: date
    record_date: Optional[date]
    announcement_date: Optional[date]
    ratio_numerator: int = 1
    ratio_denominator: int = 1
    cash_amount_per_share: Decimal = Decimal("0")
    description: str = ""
    provenance: Optional[DataProvenance] = None

    def __post_init__(self) -> None:
        if type(self.ex_date) is not date:
            raise TypeError("corporate-action ex_date must be a datetime.date")
        if self.record_date is not None and type(self.record_date) is not date:
            raise TypeError("corporate-action record_date must be a datetime.date or None")
        if self.record_date is not None and self.record_date < self.ex_date:
            raise ValueError("corporate-action record_date must be on or after ex_date")
        if self.announcement_date is not None and type(self.announcement_date) is not date:
            raise TypeError("corporate-action announcement_date must be a datetime.date or None")
        if (
            isinstance(self.ratio_numerator, bool)
            or not isinstance(self.ratio_numerator, int)
            or isinstance(self.ratio_denominator, bool)
            or not isinstance(self.ratio_denominator, int)
            or self.ratio_numerator <= 0
            or self.ratio_denominator <= 0
        ):
            raise ValueError("corporate-action ratios must be positive integers")
        if (
            not isinstance(self.cash_amount_per_share, Decimal)
            or not self.cash_amount_per_share.is_finite()
            or self.cash_amount_per_share < 0
        ):
            raise ValueError("cash_amount_per_share must be a non-negative finite Decimal")

    @property
    def price_adjustment_factor(self) -> Decimal:
        """Historical-price multiplier for a corporate action.

        Split ratios are expressed as new shares per old share (2:1 is 2/1),
        so historical prices move by the reciprocal. Bonus ratios are bonus
        shares per existing share (1:1 halves the old price).
        """
        if self.action_type == "SPLIT":
            return Decimal(self.ratio_denominator) / Decimal(self.ratio_numerator)
        if self.action_type == "BONUS":
            # numerator/denominator is bonus shares granted per existing share.
            # Price is diluted by the total post-bonus share count.
            return Decimal(self.ratio_denominator) / Decimal(
                self.ratio_numerator + self.ratio_denominator
            )
        return Decimal("1")

@dataclass(frozen=True)
class ListingEvent:
    exchange: ExchangeCode
    symbol: str
    isin: Optional[str]
    event_type: str
    event_date: date
    reason: str = ""
    provenance: Optional[DataProvenance] = None

class MarketDataProvider(ABC):
    @abstractmethod
    def metadata(self) -> ProviderMetadata: ...
    @abstractmethod
    def fetch_daily_observations(self, trade_date: date) -> List[RawObservation]: ...
    def fetch_corporate_actions(self, as_of: date) -> List[CorporateActionEvent]:
        return []
    def fetch_listing_events(self, as_of: date) -> List[ListingEvent]:
        return []
    def diagnostic_coverage_check(self, start_date: date, end_date: date) -> Dict[str, Any]:
        return {"error": "not implemented by this provider"}
