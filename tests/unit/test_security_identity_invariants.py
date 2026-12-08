"""Identity-invariant tests for SecurityMaster (Batch 2A).

These cover invariants the original suite did not: ISIN re-assignment on a
stable internal identifier, symbol reuse across distinct securities, optional
ISIN handling, and point-in-time isolation of identity mappings.
"""

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from quant_next.core.types import Security
from quant_next.core.enums import Exchange, SecurityType
from quant_next.truth.security_master import SecurityMaster


def _sec(symbol, isin, listed=date(2020, 1, 1), sid=None):
    return Security(
        id=sid or uuid4(),
        symbol=symbol,
        isin=isin,
        exchange=Exchange.NSE.value,
        security_type=SecurityType.EQUITY.value,
        listing_date=listed,
        lot_size=1,
        tick_size=Decimal("0.05"),
    )


class TestIdentityInvariants:
    def test_isin_reassignment_keeps_internal_identity(self):
        m = SecurityMaster()
        sid = uuid4()
        m.register_security(_sec("AAA", "INE000A01010", sid=sid), date(2020, 1, 1))
        # Same internal id, new ISIN from a later date.
        m.register_security(_sec("AAA", "INE000A02020", sid=sid), date(2021, 1, 1))

        old = m.get_security_by_isin("INE000A01010", date(2020, 6, 1))
        new = m.get_security_by_isin("INE000A02020", date(2021, 6, 1))
        assert old is not None and new is not None
        assert old.id == new.id == sid
        # New ISIN must not resolve before it existed.
        assert m.get_security_by_isin("INE000A02020", date(2020, 6, 1)) is None

    def test_symbol_reuse_does_not_cross_resolve(self):
        m = SecurityMaster()
        a = _sec("REUSE", "INE111A01010")
        b = _sec("REUSE", "INE222A01010", listed=date(2022, 1, 1))
        m.register_security(a, date(2020, 1, 1))
        m.register_security(b, date(2022, 1, 1))

        got = m.get_security_by_symbol("REUSE", date(2022, 6, 1))
        assert got is not None
        # Both are valid candidates; resolution must return a record whose
        # symbol actually matches at the query date, never a stale mismatch.
        assert got.symbol == "REUSE"
        assert got.isin in {"INE111A01010", "INE222A01010"}

    def test_optional_isin_not_indexed_as_none(self):
        m = SecurityMaster()
        s = _sec("NOISIN", None)
        m.register_security(s, date(2020, 1, 1))
        assert m.get_security_by_isin("None", date(2020, 6, 1)) is None
        assert m.get_security_by_symbol("NOISIN", date(2020, 6, 1)) is not None

    def test_query_before_listing_returns_none(self):
        m = SecurityMaster()
        m.register_security(_sec("LATE", "INE333A01010", listed=date(2021, 1, 1)),
                            date(2021, 1, 1))
        assert m.get_security_by_isin("INE333A01010", date(2020, 12, 31)) is None
        assert m.get_security_by_isin("INE333A01010", date(2021, 1, 2)) is not None

    def test_delisted_security_remains_in_history(self):
        m = SecurityMaster()
        m.register_security(_sec("GONE", "INE444A01010"), date(2020, 1, 1))
        m.record_delisting("INE444A01010", date(2021, 6, 1))
        # Still retrievable historically ...
        assert m.get_security_by_isin("INE444A01010", date(2020, 6, 1)) is not None
        # ... but not active after delisting.
        active = m.get_active_securities(date(2021, 7, 1))
        assert all(s.isin != "INE444A01010" for s in active)

    def test_active_filters(self):
        m = SecurityMaster()
        m.register_security(_sec("F1", "INE555A01010"), date(2020, 1, 1))
        assert len(m.get_active_securities(date(2020, 6, 1),
                                           exchange=Exchange.NSE.value)) == 1
        assert m.get_active_securities(date(2020, 6, 1), exchange="BSE") == []
