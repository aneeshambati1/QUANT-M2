"""Strict validation for raw cash-equity OHLCV observations.

This is an ingestion guard, not an outlier filter. It rejects impossible or
non-finite source rows while preserving valid zero-volume/no-turnover rows.
It never repairs, clamps, imputes, or silently drops invalid fields.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Optional


def _decimal(name: str, value: object, *, strictly_positive: bool) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"{name} must be a finite Decimal")
    if strictly_positive and value <= 0:
        raise ValueError(f"{name} must be greater than zero")
    if not strictly_positive and value < 0:
        raise ValueError(f"{name} cannot be negative")
    return value


def _nonnegative_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


def validate_cash_equity_ohlcv(
    *,
    open_price: Decimal,
    high_price: Decimal,
    low_price: Decimal,
    close_price: Decimal,
    volume: int,
    turnover: Decimal,
    last_price: Optional[Decimal] = None,
    previous_close: Optional[Decimal] = None,
    trades: Optional[int] = None,
    delivery_qty: Optional[int] = None,
    delivery_pct: Optional[Decimal] = None,
) -> None:
    """Raise ValueError when a source row violates basic market invariants."""
    opened = _decimal("open", open_price, strictly_positive=True)
    high = _decimal("high", high_price, strictly_positive=True)
    low = _decimal("low", low_price, strictly_positive=True)
    closed = _decimal("close", close_price, strictly_positive=True)
    traded_volume = _nonnegative_int("volume", volume)
    traded_value = _decimal("turnover", turnover, strictly_positive=False)

    if high < low:
        raise ValueError("high cannot be below low")
    if high < max(opened, closed):
        raise ValueError("high must be at least the open and close")
    if low > min(opened, closed):
        raise ValueError("low must be at most the open and close")
    if (traded_volume == 0) != (traded_value == 0):
        raise ValueError("zero volume and zero turnover must occur together")

    for name, value in (("last_price", last_price), ("previous_close", previous_close)):
        if value is not None:
            _decimal(name, value, strictly_positive=False)
    if trades is not None:
        trade_count = _nonnegative_int("trades", trades)
        if (traded_volume == 0) != (trade_count == 0):
            raise ValueError("zero volume and zero trade count must occur together")
    if delivery_qty is not None:
        delivered = _nonnegative_int("delivery_qty", delivery_qty)
        if delivered > traded_volume:
            raise ValueError("delivery_qty cannot exceed traded volume")
    if delivery_pct is not None:
        pct = _decimal("delivery_pct", delivery_pct, strictly_positive=False)
        if pct > Decimal("100"):
            raise ValueError("delivery_pct cannot exceed 100")
