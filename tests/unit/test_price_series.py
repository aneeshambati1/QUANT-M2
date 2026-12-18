from datetime import date, timedelta
from decimal import Decimal

from quant_next.discovery.price_series import ordered_asof_prices


AS_OF = date(2026, 12, 18)


def test_unsorted_series_is_returned_in_date_order():
    rows = [
        (AS_OF, Decimal("102")),
        (AS_OF - timedelta(days=2), Decimal("100")),
        (AS_OF - timedelta(days=1), Decimal("101")),
    ]
    result = ordered_asof_prices(rows, as_of=AS_OF)
    assert [day for day, _ in result] == sorted(day for day, _ in rows)


def test_future_prices_are_excluded_before_validation():
    rows = [
        (AS_OF - timedelta(days=1), Decimal("100")),
        (AS_OF + timedelta(days=1), Decimal("-999")),
    ]
    assert ordered_asof_prices(rows, as_of=AS_OF) == (
        (AS_OF - timedelta(days=1), Decimal("100")),
    )


def test_duplicate_or_invalid_historical_rows_invalidate_series():
    duplicate = [
        (AS_OF - timedelta(days=1), Decimal("100")),
        (AS_OF - timedelta(days=1), Decimal("101")),
    ]
    invalid = [(AS_OF, Decimal("0"))]
    assert ordered_asof_prices(duplicate, as_of=AS_OF) == ()
    assert ordered_asof_prices(invalid, as_of=AS_OF) == ()


def test_date_range_is_applied_after_asof_filtering():
    rows = [
        (AS_OF - timedelta(days=4), Decimal("96")),
        (AS_OF - timedelta(days=2), Decimal("98")),
        (AS_OF, Decimal("100")),
    ]
    assert ordered_asof_prices(
        rows, as_of=AS_OF, start=AS_OF - timedelta(days=2), end=AS_OF - timedelta(days=1)
    ) == ((AS_OF - timedelta(days=2), Decimal("98")),)
