"""Strict as-of ordering helpers for price-based discovery candidates."""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Iterable


def ordered_asof_prices(
    series: Iterable[tuple[date, Decimal]],
    *,
    as_of: date,
    start: date | None = None,
    end: date | None = None,
) -> tuple[tuple[date, Decimal], ...]:
    """Return unique, positive, finite Decimal closes in chronological order.

    Future-dated rows are ignored before price validation. Any malformed
    non-future row or duplicate session invalidates the entire input series;
    silently choosing one conflicting observation would hide source defects.
    """
    if type(as_of) is not date:
        raise TypeError("as_of must be datetime.date")
    if start is not None and (type(start) is not date or start > as_of):
        raise ValueError("start must be a date no later than as_of")
    if end is not None and (type(end) is not date or end > as_of):
        raise ValueError("end must be a date no later than as_of")
    if start is not None and end is not None and end < start:
        raise ValueError("end cannot precede start")

    rows = []
    seen: set[date] = set()
    try:
        iterator = iter(series)
    except TypeError:
        return ()
    for item in iterator:
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            return ()
        day, price = item
        if type(day) is not date:
            return ()
        if day > as_of:
            continue
        if day in seen:
            return ()
        seen.add(day)
        if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
            return ()
        if start is not None and day < start:
            continue
        if end is not None and day > end:
            continue
        rows.append((day, price))
    rows.sort(key=lambda row: row[0])
    return tuple(rows)
