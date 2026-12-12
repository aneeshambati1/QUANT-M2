"""Tests for extended corporate actions (Stage 1D)."""
import pytest
from datetime import date, datetime, timezone
from decimal import Decimal
from quant_next.truth.corporate_actions_v2 import (
    ExtendedCorporateAction, ExtendedCAType, CorporateActionTimeline,
)


def dt(y, m, d, h=18):
    return datetime(y, m, d, h, tzinfo=timezone.utc)


def _ca(aid, iid, cat, ex, pub, num=2, den=1, successor=None):
    return ExtendedCorporateAction(
        action_id=aid, instrument_id=iid, issuer_id=None,
        action_type=cat, announced_at=pub, public_available_at=pub,
        system_ingested_at=pub, ex_date=ex, record_date=ex,
        ratio_numerator=num, ratio_denominator=den,
        successor_instrument_id=successor, revision_id="v1")


class TestExtendedCA:
    def test_split_factor(self):
        ca = _ca("s1", "I1", ExtendedCAType.SPLIT, date(2024,6,1), dt(2024,5,15), 2, 1)
        assert ca.price_adjustment_factor() == Decimal("2")

    def test_bonus_factor(self):
        ca = _ca("b1", "I1", ExtendedCAType.BONUS, date(2024,6,1), dt(2024,5,15), 3, 2)
        assert ca.price_adjustment_factor() == Decimal("1.5")

    def test_dividend_factor_is_one(self):
        ca = _ca("d1", "I1", ExtendedCAType.DIVIDEND, date(2024,6,1), dt(2024,5,15))
        assert ca.price_adjustment_factor() == Decimal("1")

    def test_demeger_cost_allocation(self):
        ca = _ca("dm1", "I1", ExtendedCAType.DEMERGER, date(2024,6,1), dt(2024,5,15),
                 successor="CHILD1")
        ca = ExtendedCorporateAction(
            action_id="dm1", instrument_id="I1", issuer_id=None,
            action_type=ExtendedCAType.DEMERGER, announced_at=dt(2024,5,15),
            public_available_at=dt(2024,5,15), system_ingested_at=dt(2024,5,15),
            ex_date=date(2024,6,1), record_date=date(2024,6,1),
            demerger_allocation_pct=Decimal("0.3"),
            successor_instrument_id="CHILD1", revision_id="v1")
        alloc = ca.demerger_cost_allocation(Decimal("1000"))
        assert alloc["parent"] == Decimal("700")
        assert alloc["CHILD1"] == Decimal("300")

    def test_pit_future_ca_excluded(self):
        tl = CorporateActionTimeline()
        ca_known = _ca("s1", "I1", ExtendedCAType.SPLIT, date(2024,6,1), dt(2024,5,15), 2, 1)
        ca_future = _ca("s2", "I1", ExtendedCAType.SPLIT, date(2024,6,1), dt(2024,7,1), 3, 1)
        tl.add(ca_known)
        tl.add(ca_future)
        applicable = tl.get_applicable("I1", date(2024,6,15), dt(2024,6,20))
        assert len(applicable) == 1
        assert applicable[0].action_id == "s1"

    def test_cumulative_factor(self):
        tl = CorporateActionTimeline()
        tl.add(_ca("s1", "I1", ExtendedCAType.SPLIT, date(2024,3,1), dt(2024,2,15), 2, 1))
        tl.add(_ca("s2", "I1", ExtendedCAType.BONUS, date(2024,6,1), dt(2024,5,15), 3, 2))
        factor = tl.cumulative_adjustment_factor("I1", date(2024,7,1), dt(2024,7,1))
        assert factor == Decimal("3")  # 2 * 1.5
