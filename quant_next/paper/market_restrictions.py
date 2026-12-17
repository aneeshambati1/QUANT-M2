"""Source-attributed market restrictions for conservative paper execution."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from quant_next.execution.events import OrderSide


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class MarketExecutionRestrictions:
    trade_date: date
    market_status: str
    buy_allowed: bool
    sell_allowed: bool
    source_ref: str
    source_sha256: str
    public_available_at: datetime
    system_ingested_at: datetime
    lower_price_band: Optional[Decimal] = None
    upper_price_band: Optional[Decimal] = None
    auction_only: bool = False
    surveillance_code: Optional[str] = None

    def __post_init__(self) -> None:
        if type(self.trade_date) is not date:
            raise TypeError("trade_date must be a datetime.date")
        if not isinstance(self.market_status, str):
            raise TypeError("market_status must be a string")
        status = self.market_status.strip().upper()
        if status not in {"OPEN", "CLOSED", "SUSPENDED", "UNKNOWN"}:
            raise ValueError("market_status must be OPEN, CLOSED, SUSPENDED or UNKNOWN")
        object.__setattr__(self, "market_status", status)
        if not isinstance(self.buy_allowed, bool) or not isinstance(self.sell_allowed, bool):
            raise TypeError("buy_allowed and sell_allowed must be booleans")
        if not isinstance(self.auction_only, bool):
            raise TypeError("auction_only must be a boolean")
        if not isinstance(self.source_ref, str) or not self.source_ref.strip():
            raise ValueError("source_ref is required")
        if not isinstance(self.source_sha256, str) or not _SHA256.fullmatch(self.source_sha256):
            raise ValueError("source_sha256 must be a lowercase SHA-256 digest")
        for name, value in (
            ("public_available_at", self.public_available_at),
            ("system_ingested_at", self.system_ingested_at),
        ):
            if (
                not isinstance(value, datetime)
                or value.tzinfo is None
                or value.utcoffset() is None
            ):
                raise ValueError(f"{name} must be a timezone-aware datetime")
        for name, value in (
            ("lower_price_band", self.lower_price_band),
            ("upper_price_band", self.upper_price_band),
        ):
            if value is not None and (
                not isinstance(value, Decimal) or not value.is_finite() or value <= 0
            ):
                raise ValueError(f"{name} must be a positive finite Decimal")
        if (
            self.lower_price_band is not None
            and self.upper_price_band is not None
            and self.lower_price_band > self.upper_price_band
        ):
            raise ValueError("lower_price_band cannot exceed upper_price_band")
        if self.surveillance_code is not None and (
            not isinstance(self.surveillance_code, str) or not self.surveillance_code.strip()
        ):
            raise ValueError("surveillance_code must be non-empty when supplied")


def restriction_rejection_reason(
    restrictions: Optional[MarketExecutionRestrictions],
    *,
    trade_date: Optional[date],
    side: OrderSide,
    reference_price: Decimal,
    modeled_fill_price: Optional[Decimal] = None,
    required: bool = False,
) -> Optional[str]:
    """Return a fail-closed rejection reason, or None when restrictions permit.

    This validator does not infer exchange rules from a surveillance code.
    The provider adapter must translate the applicable circular into explicit
    buy_allowed/sell_allowed flags and preserve its source reference and hash.
    Auction-only instruments are not simulated until auction price/volume inputs
    are supported by the paper broker.
    """
    if restrictions is None:
        return "source-attributed market restriction snapshot is required" if required else None
    if not isinstance(restrictions, MarketExecutionRestrictions):
        raise TypeError("restrictions must be MarketExecutionRestrictions")
    if not isinstance(side, OrderSide):
        raise TypeError("side must be an OrderSide")
    if trade_date is None or restrictions.trade_date != trade_date:
        return "market restriction date does not match the execution session"
    if restrictions.market_status != "OPEN":
        return f"market status {restrictions.market_status} does not permit continuous fills"
    if side is OrderSide.BUY and not restrictions.buy_allowed:
        return "official surveillance restriction blocks buys"
    if side is OrderSide.SELL and not restrictions.sell_allowed:
        return "official surveillance restriction blocks sells"
    if restrictions.auction_only:
        return "auction-only instrument requires auction execution data"
    if restrictions.lower_price_band is not None and reference_price < restrictions.lower_price_band:
        return "reference price is below the official lower price band"
    if restrictions.upper_price_band is not None and reference_price > restrictions.upper_price_band:
        return "reference price is above the official upper price band"
    if modeled_fill_price is not None:
        if (
            restrictions.lower_price_band is not None
            and modeled_fill_price < restrictions.lower_price_band
        ) or (
            restrictions.upper_price_band is not None
            and modeled_fill_price > restrictions.upper_price_band
        ):
            return "modeled fill price would violate the official price band"
    return None
