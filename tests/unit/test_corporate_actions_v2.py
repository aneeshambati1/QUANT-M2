"""Tests for extended corporate actions (Stage 1D)."""
import pytest
from datetime import date, datetime, timezone
from decimal import Decimal
from quant_next.truth.corporate_actions_v2 import (
    ExtendedCorporateAction, ExtendedCAType, CorporateActionTimeline,
)


def dt(y, m, d, h=18):
    return datetime(y, m, d, h, tzinfo=timezone.utc)


def _ca(aid, iid, cat, ex, pub, num=2, den=1, successor=None, alloc_pct=None, revision=1, ingested=None):
    return ExtendedCorporateAction(
        action_id=aid, instrument_id=iid, issuer_id=None,
        action_type=cat, announced_at=pub, public_available_at=pub,
        system_ingested_at=ingested or pub, ex_date=ex, record_date=ex,
        effective_date=ex,
        ratio_numerator=num, ratio_denominator=den,
        demerger_allocation_pct=alloc_pct,
        successor_instrument_id=successor, revision_id=f"v{revision}", revision_number=revision,
        availability_uncertain=False)


class TestExtendedCA:
    def test_split_factor(self):
        ca = _ca("s1", "I1", ExtendedCAType.SPLIT, date(2024,6,1), dt(2024,5,15), 2, 1)
        assert ca.price_adjustment_factor() == Decimal("0.5")
        assert ca.quantity_multiplier() == Decimal("2")

    def test_bonus_factor(self):
        ca = _ca("b1", "I1", ExtendedCAType.BONUS, date(2024,6,1), dt(2024,5,15), 3, 2)
        assert ca.price_adjustment_factor() == Decimal("0.4")
        assert ca.quantity_multiplier() == Decimal("2.5")

    def test_dividend_factor_is_one(self):
        ca = _ca("d1", "I1", ExtendedCAType.DIVIDEND, date(2024,6,1), dt(2024,5,15))
        assert ca.price_adjustment_factor() == Decimal("1")

    def test_demeger_cost_allocation(self):
        ca = _ca("dm1", "I1", ExtendedCAType.DEMERGER, date(2024,6,1), dt(2024,5,15),
                 successor="CHILD1", alloc_pct=Decimal("0.3"))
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
        assert abs(factor - Decimal("0.2")) < Decimal("1e-27")


def test_demerger_requires_an_explicit_allocation_instead_of_assuming_half():
    with pytest.raises(ValueError, match="demerger_allocation_pct is required"):
        _ca(
            "dm-missing", "I1", ExtendedCAType.DEMERGER,
            date(2024, 6, 1), dt(2024, 5, 15), successor="CHILD1",
        )


def test_demerger_allocation_must_be_within_zero_and_one():
    with pytest.raises(ValueError, match=r"demerger_allocation_pct must be a finite Decimal in \[0, 1\]"):
        _ca(
            "dm-bad", "I1", ExtendedCAType.DEMERGER,
            date(2024, 6, 1), dt(2024, 5, 15), successor="CHILD1",
            alloc_pct=Decimal("1.2"),
        )


def test_invalid_split_ratio_fails_closed():
    with pytest.raises(ValueError, match="strictly positive"):
        _ca(
            "split-bad", "I1", ExtendedCAType.SPLIT,
            date(2024, 6, 1), dt(2024, 5, 15), num=2, den=0,
        )


def test_system_ingestion_clock_must_be_before_cutoff():
    tl = CorporateActionTimeline()
    tl.add(_ca(
        "split-late", "I1", ExtendedCAType.SPLIT,
        date(2024, 6, 1), dt(2024, 5, 15), num=2, den=1,
        ingested=dt(2024, 6, 21),
    ))
    assert tl.get_applicable("I1", date(2024, 6, 15), dt(2024, 6, 20)) == []
    assert tl.get_applicable("I1", date(2024, 6, 15), dt(2024, 6, 22))[0].action_id == "split-late"


def test_latest_known_revision_replaces_old_revision_before_ex_date_filter():
    tl = CorporateActionTimeline()
    tl.add(_ca(
        "split-corrected", "I1", ExtendedCAType.SPLIT,
        date(2024, 6, 1), dt(2024, 5, 15), num=2, den=1, revision=1,
    ))
    tl.add(_ca(
        "split-corrected", "I1", ExtendedCAType.SPLIT,
        date(2024, 7, 1), dt(2024, 6, 20), num=3, den=1, revision=2,
    ))
    before_correction = tl.get_applicable(
        "I1", date(2024, 6, 15), dt(2024, 6, 1)
    )
    after_correction = tl.get_applicable(
        "I1", date(2024, 6, 15), dt(2024, 6, 25)
    )
    assert len(before_correction) == 1
    assert before_correction[0].revision_number == 1
    assert after_correction == []
    assert tl.cumulative_adjustment_factor(
        "I1", date(2024, 6, 15), dt(2024, 6, 25)
    ) == Decimal("1")


def test_conflicting_payload_for_same_action_revision_is_rejected():
    tl = CorporateActionTimeline()
    first = _ca(
        "same-action", "I1", ExtendedCAType.SPLIT,
        date(2024, 6, 1), dt(2024, 5, 15), num=2, den=1, revision=1,
    )
    conflicting = _ca(
        "same-action", "I1", ExtendedCAType.SPLIT,
        date(2024, 6, 1), dt(2024, 5, 15), num=3, den=1, revision=1,
    )
    tl.add(first)
    with pytest.raises(ValueError, match="conflicting payloads"):
        tl.add(conflicting)


def test_naive_decision_cutoff_is_rejected():
    tl = CorporateActionTimeline()
    tl.add(_ca("s1", "I1", ExtendedCAType.SPLIT, date(2024, 6, 1), dt(2024, 5, 15)))
    with pytest.raises(ValueError, match="timezone-aware"):
        tl.get_applicable("I1", date(2024, 6, 15), datetime(2024, 6, 20))

@pytest.mark.parametrize(
    "kwargs,match",
    [
        ({"action_id": None}, "action_id is required"),
        ({"instrument_id": " "}, "instrument_id is required"),
        ({"revision_number": True}, "revision_number must be a positive integer"),
        ({"ratio_numerator": True}, "ratio_numerator must be an integer"),
        ({"cash_amount_per_share": Decimal("NaN")}, "cash_amount_per_share"),
        ({"public_available_at": dt(2024, 5, 14), "announced_at": dt(2024, 5, 15)}, "cannot precede announced_at"),
    ],
)
def test_extended_corporate_action_rejects_malformed_contract_values(kwargs, match):
    base = dict(
        action_id="valid",
        instrument_id="I1",
        issuer_id=None,
        action_type=ExtendedCAType.SPLIT,
        announced_at=dt(2024, 5, 15),
        public_available_at=dt(2024, 5, 15),
        system_ingested_at=dt(2024, 5, 15),
        ex_date=date(2024, 6, 1),
        record_date=date(2024, 6, 1),
        effective_date=date(2024, 6, 1),
    )
    base.update(kwargs)
    with pytest.raises((ValueError, TypeError), match=match):
        ExtendedCorporateAction(**base)


def test_rights_issue_requires_subscription_terms_and_validates_them():
    with pytest.raises(ValueError, match="require rights_ratio"):
        _ca(
            "rights-missing", "I1", ExtendedCAType.RIGHTS,
            date(2024, 6, 1), dt(2024, 5, 15),
        )

    rights = ExtendedCorporateAction(
        action_id="rights-valid",
        instrument_id="I1",
        issuer_id=None,
        action_type=ExtendedCAType.RIGHTS,
        announced_at=dt(2024, 5, 15),
        public_available_at=dt(2024, 5, 15),
        system_ingested_at=dt(2024, 5, 15),
        ex_date=date(2024, 6, 1),
        record_date=date(2024, 6, 1),
        effective_date=None,
        rights_ratio="1:4",
        rights_subscription_price=Decimal("100"),
    )
    assert rights.rights_ratio == "1:4"


def test_demerger_allocation_rejects_non_finite_and_invalid_original_cost():
    ca = _ca(
        "dm-finite", "I1", ExtendedCAType.DEMERGER,
        date(2024, 6, 1), dt(2024, 5, 15),
        successor="CHILD1", alloc_pct=Decimal("0.3"),
    )
    with pytest.raises(ValueError, match="finite Decimal"):
        ExtendedCorporateAction(
            action_id="dm-nan",
            instrument_id="I1",
            issuer_id=None,
            action_type=ExtendedCAType.DEMERGER,
            announced_at=dt(2024, 5, 15),
            public_available_at=dt(2024, 5, 15),
            system_ingested_at=dt(2024, 5, 15),
            ex_date=date(2024, 6, 1),
            record_date=date(2024, 6, 1),
            effective_date=date(2024, 6, 1),
            successor_instrument_id="CHILD1",
            demerger_allocation_pct=Decimal("NaN"),
        )
    with pytest.raises(ValueError, match="original_cost"):
        ca.demerger_cost_allocation(Decimal("NaN"))


def test_corporate_action_timeline_rejects_untyped_records_and_queries():
    timeline = CorporateActionTimeline()
    with pytest.raises(TypeError, match="ExtendedCorporateAction"):
        timeline.add("not-an-action")
    with pytest.raises(ValueError, match="instrument_id"):
        timeline.get_applicable(" ", date(2024, 6, 1), dt(2024, 6, 2))
    with pytest.raises(TypeError, match="trade_date"):
        timeline.get_applicable("I1", "2024-06-01", dt(2024, 6, 2))

def test_dividend_and_rights_price_factors_require_reference_close():
    dividend = _ca(
        "div-ref", "I1", ExtendedCAType.DIVIDEND,
        date(2024, 6, 1), dt(2024, 5, 15),
    )
    dividend = ExtendedCorporateAction(
        **{
            **dividend.__dict__,
            "cash_amount_per_share": Decimal("5"),
        }
    )
    assert dividend.price_adjustment_factor() == Decimal("1")
    assert dividend.price_adjustment_factor_for_reference(
        Decimal("100")
    ) == Decimal("0.95")

    rights = ExtendedCorporateAction(
        action_id="rights-ref",
        instrument_id="I1",
        issuer_id=None,
        action_type=ExtendedCAType.RIGHTS,
        announced_at=dt(2024, 5, 15),
        public_available_at=dt(2024, 5, 15),
        system_ingested_at=dt(2024, 5, 15),
        ex_date=date(2024, 6, 1),
        record_date=date(2024, 6, 1),
        effective_date=None,
        rights_ratio="1:4",
        rights_subscription_price=Decimal("80"),
        availability_uncertain=False,
    )
    assert rights.price_adjustment_factor_for_reference(
        Decimal("100")
    ) == Decimal("0.96")


def test_reference_price_adjustment_rejects_invalid_close_and_invalid_rights_ratio():
    dividend = _ca(
        "div-invalid-close", "I1", ExtendedCAType.DIVIDEND,
        date(2024, 6, 1), dt(2024, 5, 15),
    )
    with pytest.raises(ValueError, match="previous_close"):
        dividend.price_adjustment_factor_for_reference(Decimal("NaN"))

    with pytest.raises(ValueError, match="rights_ratio must be positive"):
        ExtendedCorporateAction(
            action_id="rights-bad-ratio",
            instrument_id="I1",
            issuer_id=None,
            action_type=ExtendedCAType.RIGHTS,
            announced_at=dt(2024, 5, 15),
            public_available_at=dt(2024, 5, 15),
            system_ingested_at=dt(2024, 5, 15),
            ex_date=date(2024, 6, 1),
            record_date=date(2024, 6, 1),
            effective_date=None,
            rights_ratio="four for one",
            rights_subscription_price=Decimal("80"),
        )

def test_record_date_must_not_precede_ex_date():
    with pytest.raises(ValueError, match="record_date must be on or after ex_date"):
        ExtendedCorporateAction(
            action_id="bad-record-date",
            instrument_id="I1",
            issuer_id=None,
            action_type=ExtendedCAType.DIVIDEND,
            announced_at=dt(2024, 5, 15),
            public_available_at=dt(2024, 5, 15),
            system_ingested_at=dt(2024, 5, 15),
            ex_date=date(2024, 6, 1),
            record_date=date(2024, 5, 31),
            effective_date=None,
        )


def test_historical_price_factor_applies_only_actions_after_bar_and_known_by_cutoff():
    timeline = CorporateActionTimeline()
    timeline.add(_ca(
        "split-known", "I1", ExtendedCAType.SPLIT,
        date(2024, 6, 1), dt(2024, 5, 15), 2, 1,
    ))
    timeline.add(_ca(
        "split-future-known", "I1", ExtendedCAType.SPLIT,
        date(2024, 7, 1), dt(2024, 6, 25), 3, 1,
    ))
    timeline.add(_ca(
        "split-not-yet-ingested", "I1", ExtendedCAType.SPLIT,
        date(2024, 8, 1), dt(2024, 6, 20), 4, 1,
        ingested=dt(2024, 7, 5),
    ))
    factor = timeline.historical_price_factor(
        "I1", date(2024, 5, 1), date(2024, 7, 10), dt(2024, 7, 1),
    )
    assert abs(factor - (Decimal("1") / Decimal("6"))) < Decimal("1e-27")


def test_historical_price_factor_uses_prior_close_for_dividend_and_rights():
    timeline = CorporateActionTimeline()
    dividend = ExtendedCorporateAction(
        action_id="div", instrument_id="I1", issuer_id=None,
        action_type=ExtendedCAType.DIVIDEND,
        announced_at=dt(2024, 5, 1), public_available_at=dt(2024, 5, 1),
        system_ingested_at=dt(2024, 5, 1), ex_date=date(2024, 6, 1),
        record_date=date(2024, 6, 1), effective_date=None,
        cash_amount_per_share=Decimal("5"),
        availability_uncertain=False,
    )
    timeline.add(dividend)
    factor = timeline.historical_price_factor(
        "I1", date(2024, 5, 1), date(2024, 6, 10), dt(2024, 6, 10),
        previous_close_by_ex_date={date(2024, 6, 1): Decimal("100")},
    )
    assert factor == Decimal("0.95")


def test_historical_price_factor_fails_closed_on_missing_reference_and_merger():
    timeline = CorporateActionTimeline()
    timeline.add(ExtendedCorporateAction(
        action_id="div", instrument_id="I1", issuer_id=None,
        action_type=ExtendedCAType.DIVIDEND,
        announced_at=dt(2024, 5, 1), public_available_at=dt(2024, 5, 1),
        system_ingested_at=dt(2024, 5, 1), ex_date=date(2024, 6, 1),
        record_date=date(2024, 6, 1), effective_date=None,
        cash_amount_per_share=Decimal("5"),
        availability_uncertain=False,
    ))
    with pytest.raises(ValueError, match="missing prior-session raw close"):
        timeline.historical_price_factor(
            "I1", date(2024, 5, 1), date(2024, 6, 10), dt(2024, 6, 10),
        )
    timeline.add(_ca(
        "demerger", "I1", ExtendedCAType.DEMERGER,
        date(2024, 6, 5), dt(2024, 5, 1), successor="I2",
        alloc_pct=Decimal("0.3"),
    ))
    with pytest.raises(ValueError, match="requires explicit successor-series"):
        timeline.historical_price_factor(
            "I1", date(2024, 5, 1), date(2024, 6, 10), dt(2024, 6, 10),
            previous_close_by_ex_date={date(2024, 6, 1): Decimal("100")},
        )


def test_historical_price_factor_uses_explicit_temporal_mode_and_excludes_uncertain_publication():
    timeline = CorporateActionTimeline()
    uncertain = ExtendedCorporateAction(
        action_id="uncertain-split", instrument_id="I1", issuer_id=None,
        action_type=ExtendedCAType.SPLIT,
        announced_at=dt(2024, 5, 15), public_available_at=dt(2024, 5, 15),
        system_ingested_at=dt(2024, 5, 16), ex_date=date(2024, 6, 1),
        record_date=date(2024, 6, 1), effective_date=date(2024, 6, 1),
        ratio_numerator=2, ratio_denominator=1, availability_uncertain=True,
    )
    timeline.add(uncertain)
    from quant_next.truth.pit_model import TemporalMode
    assert timeline.historical_price_factor(
        "I1", date(2024, 5, 1), date(2024, 6, 10), dt(2024, 6, 10),
    ) == Decimal("1")
    assert timeline.historical_price_factor(
        "I1", date(2024, 5, 1), date(2024, 6, 10), dt(2024, 5, 17),
        mode=TemporalMode.SYSTEM_REPLAY,
    ) == Decimal("0.5")


def test_historical_adjustment_uses_latest_revision_visible_in_selected_clock():
    timeline = CorporateActionTimeline()
    timeline.add(_ca(
        "revision", "I1", ExtendedCAType.SPLIT,
        date(2024, 6, 1), dt(2024, 5, 15), 2, 1, revision=1,
    ))
    timeline.add(_ca(
        "revision", "I1", ExtendedCAType.SPLIT,
        date(2024, 7, 1), dt(2024, 6, 20), 3, 1, revision=2,
    ))
    from quant_next.truth.pit_model import TemporalMode
    assert timeline.historical_price_factor(
        "I1", date(2024, 5, 1), date(2024, 6, 15), dt(2024, 6, 1),
        mode=TemporalMode.HISTORICAL_PUBLIC,
    ) == Decimal("0.5")
    assert timeline.historical_price_factor(
        "I1", date(2024, 5, 1), date(2024, 6, 15), dt(2024, 6, 25),
        mode=TemporalMode.HISTORICAL_PUBLIC,
    ) == Decimal("1")


def test_corporate_action_availability_defaults_to_uncertain_for_public_replay():
    from quant_next.truth.pit_model import TemporalMode

    action = ExtendedCorporateAction(
        action_id="default-uncertain",
        instrument_id="I1",
        issuer_id=None,
        action_type=ExtendedCAType.SPLIT,
        announced_at=dt(2024, 5, 15),
        public_available_at=dt(2024, 5, 15),
        system_ingested_at=dt(2024, 5, 16),
        ex_date=date(2024, 6, 1),
        record_date=date(2024, 6, 1),
        effective_date=date(2024, 6, 1),
        ratio_numerator=2,
        ratio_denominator=1,
    )
    assert action.availability_uncertain is True
    timeline = CorporateActionTimeline()
    timeline.add(action)
    assert timeline.historical_price_factor(
        "I1", date(2024, 5, 1), date(2024, 6, 10), dt(2024, 6, 10),
        mode=TemporalMode.HISTORICAL_PUBLIC,
    ) == Decimal("1")
    assert timeline.historical_price_factor(
        "I1", date(2024, 5, 1), date(2024, 6, 10), dt(2024, 5, 17),
        mode=TemporalMode.SYSTEM_REPLAY,
    ) == Decimal("0.5")
