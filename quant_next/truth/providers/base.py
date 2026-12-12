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
    @property
    def price_adjustment_factor(self) -> Decimal:
        if self.action_type in ("SPLIT", "BONUS"):
            return Decimal(self.ratio_numerator) / Decimal(self.ratio_denominator)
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
