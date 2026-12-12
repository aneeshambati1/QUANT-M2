"""Tests for SurveillanceStore (Stage 1E)."""
import pytest
from datetime import date, datetime, timezone
from quant_next.truth.surveillance import (
    SurveillanceStore, SurveillanceRecord, SurveillanceCategory,
)


def dt(y, m, d, h=18):
    return datetime(y, m, d, h, tzinfo=timezone.utc)


def _rec(sid, iid, cat, eff, end=None, pub=None, rev=None):
    return SurveillanceRecord(
        surveillance_id=sid, instrument_id=iid, exchange="NSE",
        category=cat, stage=None, restrictions=None,
        announced_at=pub, public_available_at=pub,
        effective_date=eff, end_date=end, series=None,
        price_band=None, source_circular=None, source_file_hash=None,
        system_ingested_at=dt(2024,1,1), revision_id=rev or sid,
        availability_uncertain=False)


class TestSurveillance:
    def test_active_on_date(self):
        store = SurveillanceStore()
        store.add(_rec("s1", "I1", SurveillanceCategory.ASM, date(2024,1,1), date(2024,6,1), dt(2024,1,1)))
        assert store.has_restriction("I1", date(2024,3,1))
        assert not store.has_restriction("I1", date(2024,7,1))

    def test_unknown_public_time_excluded_with_cutoff(self):
        store = SurveillanceStore()
        rec = _rec("s1", "I1", SurveillanceCategory.GSM, date(2024,1,1), pub=None)
        store.add(rec)
        assert store.has_restriction("I1", date(2024,3,1))
        assert not store.has_restriction("I1", date(2024,3,1), knowledge_cutoff=dt(2024,6,1))

    def test_category_filter(self):
        store = SurveillanceStore()
        store.add(_rec("s1", "I1", SurveillanceCategory.ASM, date(2024,1,1), pub=dt(2024,1,1), rev="r1"))
        store.add(_rec("s2", "I1", SurveillanceCategory.GSM, date(2024,1,1), pub=dt(2024,1,1), rev="r2"))
        assert store.has_restriction("I1", date(2024,3,1), SurveillanceCategory.ASM)
        assert store.has_restriction("I1", date(2024,3,1), SurveillanceCategory.GSM)
        assert not store.has_restriction("I1", date(2024,3,1), SurveillanceCategory.ESM_STAGE_I)

    def test_multiple_categories_returned(self):
        store = SurveillanceStore()
        store.add(_rec("s1", "I1", SurveillanceCategory.ASM, date(2024,1,1), pub=dt(2024,1,1), rev="r1"))
        store.add(_rec("s2", "I1", SurveillanceCategory.TRADE_FOR_TRADE, date(2024,1,1), pub=dt(2024,1,1), rev="r2"))
        cats = store.get_all_categories("I1", date(2024,3,1))
        assert SurveillanceCategory.ASM in cats
        assert SurveillanceCategory.TRADE_FOR_TRADE in cats

    def test_idempotent_add(self):
        store = SurveillanceStore()
        rec = _rec("s1", "I1", SurveillanceCategory.ASM, date(2024,1,1), pub=dt(2024,1,1), rev="r1")
        store.add(rec)
        store.add(rec)
        assert len(store.query_active("I1", date(2024,3,1))) == 1

    def test_no_silent_none_conversion(self):
        store = SurveillanceStore()
        assert not store.has_restriction("NONEXISTENT", date(2024,3,1))
        assert store.get_all_categories("NONEXISTENT", date(2024,3,1)) == []
