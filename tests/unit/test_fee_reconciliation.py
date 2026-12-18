"""Tests for source-attributed contract-note reconciliation."""
from datetime import date
from decimal import Decimal

import pytest

from quant_next.accounting.fee_reconciliation import (
    BrokerChargeLine,
    BrokerContractNote,
    FeeReconciliationError,
    parse_normalized_contract_note_csv,
    reconcile_fee_breakdown,
)
from quant_next.accounting.fee_schedule import (
    FeeBreakdown,
    FeeChargeLine,
    FeeBasis,
    FeeScheduleGrade,
    FeeSide,
)


TRADE_DATE = date(2026, 12, 17)


def _expected():
    return FeeBreakdown(
        schedule_id="fixture-schedule",
        schedule_grade=FeeScheduleGrade.SOURCE_VERIFIED,
        exchange="NSE",
        side=FeeSide.BUY,
        trade_date=TRADE_DATE,
        quantity=Decimal("10"),
        price=Decimal("100"),
        lines=(
            FeeChargeLine("brokerage", Decimal("3.00"), "broker-tariff", FeeBasis.NOTIONAL_PERCENT, date(2026, 1, 1)),
            FeeChargeLine("exchange", Decimal("0.32"), "nse-circular", FeeBasis.NOTIONAL_PERCENT, date(2026, 1, 1)),
            FeeChargeLine("gst", Decimal("0.60"), "gst-rule", FeeBasis.PERCENT_OF_CHARGES, date(2026, 1, 1)),
        ),
    )


def _note(charges=None):
    return BrokerContractNote(
        broker_reference="BR-2026-12-17",
        trade_reference="TRADE-1",
        trade_date=TRADE_DATE,
        exchange="NSE",
        side=FeeSide.BUY,
        quantity=Decimal("10"),
        price=Decimal("100"),
        charges=tuple(charges or (
            BrokerChargeLine("brokerage", Decimal("3.00")),
            BrokerChargeLine("exchange", Decimal("0.32")),
            BrokerChargeLine("gst", Decimal("0.60")),
        )),
        source_id="broker:contract-note",
        source_sha256="a" * 64,
    )


def test_reconcile_exact_contract_note_matches_line_by_line():
    result = reconcile_fee_breakdown(_expected(), _note())

    assert result.matched is True
    assert result.expected_total == Decimal("3.92")
    assert result.actual_total == Decimal("3.92")
    assert result.total_difference == Decimal("0.00")
    assert len(result.differences) == 3
    assert all(row.difference == Decimal("0.00") for row in result.differences)
    assert result.as_dict()["schedule_promotion"] == "not_automatic"


def test_reconcile_reports_missing_extra_and_mismatched_charge_lines():
    actual = _note((
        BrokerChargeLine("brokerage", Decimal("3.00")),
        BrokerChargeLine("exchange", Decimal("0.50")),
        BrokerChargeLine("dp_charge", Decimal("13.50")),
    ))
    result = reconcile_fee_breakdown(_expected(), actual)

    assert result.matched is False
    by_code = {row.code: row for row in result.differences}
    assert by_code["exchange"].difference == Decimal("-0.18")
    assert by_code["gst"].actual is None
    assert by_code["dp_charge"].expected is None


def test_reconcile_rejects_a_different_trade_identity():
    note = _note()
    wrong = BrokerContractNote(
        broker_reference=note.broker_reference,
        trade_reference=note.trade_reference,
        trade_date=note.trade_date,
        exchange="BSE",
        side=note.side,
        quantity=note.quantity,
        price=note.price,
        charges=note.charges,
        source_id=note.source_id,
        source_sha256=note.source_sha256,
    )
    with pytest.raises(FeeReconciliationError, match="exchange"):
        reconcile_fee_breakdown(_expected(), wrong)


def test_reconcile_rejects_duplicate_charge_codes_and_bad_provenance():
    with pytest.raises(ValueError, match="duplicate broker charge"):
        BrokerContractNote(
            broker_reference="BR",
            trade_reference="T1",
            trade_date=TRADE_DATE,
            exchange="NSE",
            side=FeeSide.BUY,
            quantity=Decimal("1"),
            price=Decimal("100"),
            charges=(
                BrokerChargeLine("brokerage", Decimal("1")),
                BrokerChargeLine("brokerage", Decimal("1")),
            ),
            source_id="fixture",
            source_sha256="x",
        )


def test_normalized_contract_note_csv_is_hashed_and_grouped_by_trade():
    payload = (
        "broker_reference,trade_reference,trade_date,exchange,side,quantity,price,charge_code,charge_amount\n"
        "BR-1,T-1,2026-12-17,NSE,buy,10,100,brokerage,3.00\n"
        "BR-1,T-1,2026-12-17,NSE,buy,10,100,exchange,0.32\n"
        "BR-1,T-2,2026-12-17,NSE,sell,5,101,brokerage,1.52\n"
    ).encode("utf-8")
    notes = parse_normalized_contract_note_csv(payload, source_id="broker:csv")

    assert len(notes) == 2
    assert notes[0].trade_reference == "T-1"
    assert notes[0].source_sha256 == __import__("hashlib").sha256(payload).hexdigest()
    assert len(notes[0].charges) == 2
    assert notes[1].side is FeeSide.SELL


def test_normalized_contract_note_csv_rejects_identity_disagreement_and_bad_schema():
    inconsistent = (
        "broker_reference,trade_reference,trade_date,exchange,side,quantity,price,charge_code,charge_amount\n"
        "BR-1,T-1,2026-12-17,NSE,buy,10,100,brokerage,3.00\n"
        "BR-1,T-1,2026-12-17,BSE,buy,10,100,exchange,0.32\n"
    ).encode()
    with pytest.raises(FeeReconciliationError, match="inconsistent identity"):
        parse_normalized_contract_note_csv(inconsistent, source_id="broker:csv")

    with pytest.raises(FeeReconciliationError, match="missing required columns"):
        parse_normalized_contract_note_csv(b"reference,amount\nT1,1\n", source_id="broker:csv")


def test_batch_reconciliation_keeps_missing_and_unexpected_notes_in_coverage():
    from quant_next.accounting.fee_reconciliation import reconcile_fee_batch

    expected = {
        "TRADE-1": _expected(),
        "TRADE-2": _expected(),
    }
    actual = (_note(),)
    report = reconcile_fee_batch(expected, actual)

    assert report.expected_trade_count == 2
    assert report.actual_trade_count == 1
    assert report.matched_trade_count == 1
    assert report.missing_note_trade_references == ("TRADE-2",)
    assert report.unexpected_note_trade_references == ()
    assert report.fully_reconciled is False
    assert report.match_rate == Decimal("0.5")


def test_batch_reconciliation_reports_unexpected_notes_and_duplicate_trade_refs():
    from quant_next.accounting.fee_reconciliation import reconcile_fee_batch

    extra = BrokerContractNote(
        broker_reference="BR-EXTRA",
        trade_reference="UNEXPECTED",
        trade_date=TRADE_DATE,
        exchange="NSE",
        side=FeeSide.BUY,
        quantity=Decimal("10"),
        price=Decimal("100"),
        charges=_note().charges,
        source_id="broker:contract-note",
        source_sha256="b" * 64,
    )
    report = reconcile_fee_batch({"TRADE-1": _expected()}, (_note(), extra))
    assert report.unexpected_note_trade_references == ("UNEXPECTED",)
    assert report.fully_reconciled is False

    with pytest.raises(FeeReconciliationError, match="duplicate broker contract note"):
        reconcile_fee_batch({"TRADE-1": _expected()}, (_note(), _note()))

def test_fee_schedule_review_requires_large_fully_reconciled_sample_and_never_promotes():
    from quant_next.accounting.fee_reconciliation import (
        reconcile_fee_batch,
        assess_fee_schedule_for_independent_review,
    )

    expected = {f"TRADE-{index}": _expected() for index in range(100)}
    notes = tuple(
        BrokerContractNote(
            broker_reference=f"BR-{index}",
            trade_reference=f"TRADE-{index}",
            trade_date=TRADE_DATE,
            exchange="NSE",
            side=FeeSide.BUY,
            quantity=Decimal("10"),
            price=Decimal("100"),
            charges=_note().charges,
            source_id="broker:monthly-contract-note",
            source_sha256=("a" if index < 50 else "b") * 64,
        )
        for index in range(100)
    )
    batch = reconcile_fee_batch(expected, notes)
    assessment = assess_fee_schedule_for_independent_review(batch)

    assert batch.fully_reconciled is True
    assert assessment.status == "ELIGIBLE_FOR_INDEPENDENT_REVIEW"
    assert assessment.automatic_schedule_promotion is False
    assert assessment.independent_review_required is True
    assert len(assessment.reconciliation_sha256) == 64


def test_fee_schedule_review_blocks_incomplete_or_small_reconciliation():
    from quant_next.accounting.fee_reconciliation import (
        reconcile_fee_batch,
        assess_fee_schedule_for_independent_review,
    )

    batch = reconcile_fee_batch(
        {"TRADE-1": _expected(), "TRADE-2": _expected()},
        (_note(),),
    )
    assessment = assess_fee_schedule_for_independent_review(
        batch,
        minimum_trade_count=100,
    )

    assert assessment.status == "BLOCKED"
    assert len(assessment.blocking_reasons) == 2
    assert assessment.automatic_schedule_promotion is False

